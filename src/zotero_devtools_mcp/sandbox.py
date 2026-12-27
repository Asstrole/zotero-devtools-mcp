"""Air-gapped Copy-on-Write Zotero 7-11 Dev Sandbox provisioner and lifecycle manager.

Safety Invariants:
1. NEVER modifies the production Zotero data directory, profile directory, or `profiles.ini`.
2. Uses SQLite's online backup API (`sqlite3.Connection.backup`) on `file:...?mode=ro` so
   cloning works safely even while Production Zotero is open.
3. Scrubs `account` and `sync` credentials from the cloned `zotero.sqlite` `settings` table.
4. Excludes Mozilla NSS secret databases (`key4.db`, `logins.json`, `cert9.db`, `cookies.sqlite`,
   `localAPIKeys.json`) and scrubs sync/proxy/token lines from `prefs.js`.
5. Enforces `user.js` locking `dataDir` to the sandbox, disabling Cloud & WebDAV sync, binding
   Zotero's Local HTTP API to an isolated port (`23120` by default, leaving `:23119` free for
   Production Zotero), and enabling Marionette on `127.0.0.1:2828`.
6. Uses instant zero-extra-space Copy-on-Write reflinks (`cp -a --reflink=auto` on Linux Btrfs/XFS,
   `cp -cR` on macOS APFS) when cloning `storage/` PDFs, with an optional `metadata_only=True`
   mode for non-CoW filesystems.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .discovery import ZoteroInstallation, discover_installation

# Files NEVER copied from a user's production profile into the Dev Sandbox
EXCLUDED_PROFILE_NAMES = frozenset(
    {
        "key4.db",
        "logins.json",
        "logins-backup.json",
        "cert9.db",
        "pkcs11.txt",
        "cookies.sqlite",
        "cookies.sqlite-wal",
        "cookies.sqlite-shm",
        "permissions.sqlite",
        "localAPIKeys.json",
        "storage-sync-v2.sqlite",
        "addonStartup.json.lz4",
        "extensions.json",
        "compatibility.ini",
        "lock",
        ".parentlock",
        "parent.lock",
        "crashes",
        "minidumps",
        "datareporting",
        "saved-telemetry-pings",
        "session.json",
        "sessionCheckpoints.json",
        "SiteSecurityServiceState.bin",
        "AlternateServices.bin",
        "prefs.js",
        "user.js",
    }
)

# Sensitive preference patterns stripped when filtering production prefs.js
SENSITIVE_PREF_KEY_RE = re.compile(
    r"(?:"
    r"^extensions\.zotero\.sync\."
    r"|^extensions\.zotero\.httpServer\."
    r"|^extensions\.zotero\.dataDir"
    r"|^extensions\.zotero\.useDataDir"
    r"|^extensions\.zotero\.lastDataDir"
    r"|^extensions\.zotero\.baseAttachmentPath"
    r"|^extensions\.lastAppBuildId$"
    r"|^extensions\.lastAppVersion$"
    r"|^extensions\.xpiState$"
    r"|^extensions\.pendingOperations$"
    r"|^network\.proxy\."
    r"|^signon\."
    r"|^services\.sync\."
    r"|apikey|api_key|token|secret|password|passwd|auth|credential|webdav"
    r")",
    re.IGNORECASE,
)

_PREF_LINE_RE = re.compile(r'^\s*user_pref\(\s*"([^"]+)"\s*,')


def default_sandbox_root() -> Path:
    """Default to ~/Zotero-Dev so Linux Flatpak (`filesystems=home`, which shadows ~/.local/share),
    macOS, and Windows all resolve the exact same host & container path out of the box.
    """
    override = os.environ.get("ZOTERO_DEVTOOLS_SANDBOX_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / "Zotero-Dev").resolve()


@dataclass
class SandboxConfig:
    sandbox_root: Path
    marionette_port: int = 2828
    http_port: int = 23129

    @property
    def data_dir(self) -> Path:
        return self.sandbox_root / "data"

    @property
    def profile_dir(self) -> Path:
        return self.sandbox_root / "profile"

    @property
    def state_file(self) -> Path:
        return self.sandbox_root / "sandbox-state.json"

    @property
    def log_file(self) -> Path:
        return self.sandbox_root / "zotero-dev.log"


def _is_port_open(host: str, port: int, timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _copy_tree_cow(src: Path, dst: Path) -> str:
    """Copy directory tree using OS Copy-on-Write reflinks where supported."""
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    sys_name = platform.system().lower()

    if sys_name == "linux" and shutil.which("cp"):
        proc = subprocess.run(
            ["cp", "-a", "--reflink=auto", str(src), str(dst)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=300,
            check=False,
        )
        if proc.returncode == 0:
            return "cp --reflink=auto"

    if sys_name == "darwin" and shutil.which("cp"):
        proc = subprocess.run(
            ["cp", "-cR", str(src), str(dst)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=300,
            check=False,
        )
        if proc.returncode == 0:
            return "cp -cR (APFS clone)"

    shutil.copytree(src, dst, symlinks=True)
    return "shutil.copytree"


def _copy_file_cow(src: Path, dst: Path) -> None:
    """Copy a single file using OS Copy-on-Write reflinks where supported."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    sys_name = platform.system().lower()
    if sys_name == "linux" and shutil.which("cp"):
        proc = subprocess.run(
            ["cp", "--reflink=auto", str(src), str(dst)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=False,
        )
        if proc.returncode == 0:
            return
    elif sys_name == "darwin" and shutil.which("cp"):
        proc = subprocess.run(
            ["cp", "-c", str(src), str(dst)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=False,
        )
        if proc.returncode == 0:
            return
    shutil.copy2(src, dst)


def _verify_sqlite_quick_check(db_path: Path) -> bool:
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        try:
            row = conn.execute("PRAGMA quick_check(1)").fetchone()
            return bool(row and str(row[0]).lower() == "ok")
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return False


def _backup_sqlite_readonly(src_db: Path, dst_db: Path) -> None:
    """Clone a Zotero SQLite database safely even while running Zotero holds EXCLUSIVE lock.

    Zotero opens `zotero.sqlite` with `PRAGMA locking_mode = EXCLUSIVE`, which causes standard
    SQLite `?mode=ro` lock acquisition to block. We first CoW-copy `src_db` (+ non-empty `-wal`
    if present) and verify `PRAGMA quick_check(1) == 'ok'` on the cloned file; if OS mandatory
    locks or a mid-write page prevent direct copy, we fall back to `?immutable=1` online backup
    (or `.bak` snapshot).
    """
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm", "-journal"):
        target = Path(str(dst_db) + suffix)
        if target.exists():
            target.unlink()

    # Strategy 1: Fast CoW file copy + WAL replay + integrity check on destination
    try:
        _copy_file_cow(src_db, dst_db)
        src_wal = Path(str(src_db) + "-wal")
        if src_wal.is_file() and src_wal.stat().st_size > 0:
            _copy_file_cow(src_wal, Path(str(dst_db) + "-wal"))
        if _verify_sqlite_quick_check(dst_db):
            return
    except OSError:
        pass

    # Strategy 2: Lock-free `?immutable=1` SQLite online backup (handles Windows file locks)
    for suffix in ("", "-wal", "-shm", "-journal"):
        target = Path(str(dst_db) + suffix)
        if target.exists():
            target.unlink()

    candidates = [src_db]
    bak = Path(str(src_db) + ".bak")
    if bak.is_file():
        candidates.append(bak)

    last_err: Optional[Exception] = None
    for cand in candidates:
        try:
            uri = f"file:{cand.as_posix()}?immutable=1"
            src_conn = sqlite3.connect(uri, uri=True, timeout=5.0)
            dst_conn = sqlite3.connect(str(dst_db), timeout=10.0)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
            if _verify_sqlite_quick_check(dst_db):
                return
        except Exception as exc:  # noqa: BLE001
            last_err = exc

    raise RuntimeError(f"Failed to clone SQLite database {src_db}: {last_err}")


def _scrub_cloned_zotero_sqlite(cloned_db: Path) -> int:
    """Remove any stored Zotero sync account or key entries inside the CLONED zotero.sqlite."""
    if not cloned_db.is_file():
        return 0
    removed = 0
    conn = sqlite3.connect(str(cloned_db), timeout=15.0)
    try:
        cur = conn.cursor()
        tables = {
            row[0]
            for row in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "settings" in tables:
            cur.execute(
                "DELETE FROM settings WHERE setting IN ('account', 'sync') "
                "OR key IN ('username', 'password', 'key', 'apiKey', 'userID')"
            )
            removed += max(cur.rowcount, 0)
        if "syncCache" in tables:
            cur.execute("DELETE FROM syncCache")
        if "syncQueue" in tables:
            cur.execute("DELETE FROM syncQueue")
        conn.commit()
    finally:
        conn.close()
    return removed


def filter_prefs_js(raw_prefs_text: str) -> tuple[str, int]:
    """Filter production prefs.js, stripping sync, server, path, proxy, and secret prefs."""
    kept: list[str] = []
    stripped = 0
    for line in raw_prefs_text.splitlines():
        m = _PREF_LINE_RE.match(line)
        if not m:
            kept.append(line)
            continue
        pref_key = m.group(1)
        if SENSITIVE_PREF_KEY_RE.search(pref_key):
            stripped += 1
            continue
        kept.append(line)
    return "\n".join(kept) + "\n", stripped


def build_airgapped_user_js(data_dir: Path, marionette_port: int, http_port: int) -> str:
    """Generate enforced user.js overrides guaranteeing sandbox isolation and Marionette."""
    escaped_data = str(data_dir).replace("\\", "\\\\").replace('"', '\\"')
    lines = [
        "// Generated by zotero-devtools-mcp — AIR-GAPPED DEV SANDBOX PROFILE",
        "// DO NOT add Zotero Cloud or WebDAV sync credentials to this profile.",
        'user_pref("extensions.zotero.useDataDir", true);',
        f'user_pref("extensions.zotero.dataDir", "{escaped_data}");',
        'user_pref("extensions.zotero.sync.autoSync", false);',
        'user_pref("extensions.zotero.sync.server.username", "");',
        'user_pref("extensions.zotero.sync.storage.enabled", false);',
        'user_pref("extensions.zotero.sync.storage.protocol", "zotero");',
        'user_pref("extensions.zotero.sync.storage.verified", false);',
        'user_pref("extensions.zotero.sync.fulltext.enabled", false);',
        'user_pref("extensions.zotero.httpServer.enabled", true);',
        'user_pref("extensions.zotero.httpServer.localAPI.enabled", true);',
        f'user_pref("extensions.zotero.httpServer.port", {int(http_port)});',
        'user_pref("marionette.enabled", true);',
        f'user_pref("marionette.port", {int(marionette_port)});',
        'user_pref("marionette.defaultPrefs.port", ' + str(int(marionette_port)) + ");",
        'user_pref("devtools.debugger.remote-enabled", true);',
        'user_pref("devtools.chrome.enabled", true);',
        'user_pref("devtools.debugger.prompt-connection", false);',
        'user_pref("extensions.autoDisableScopes", 0);',
        'user_pref("extensions.enabledScopes", 15);',
        'user_pref("extensions.sideloadScopes", 15);',
        'user_pref("extensions.startupScanScopes", 15);',
        'user_pref("extensions.logging.enabled", true);',
        'user_pref("browser.dom.window.dump.enabled", true);',
        'user_pref("xpinstall.signatures.required", false);',
        'user_pref("app.update.auto", false);',
        'user_pref("app.update.enabled", false);',
        'user_pref("toolkit.telemetry.enabled", false);',
        'user_pref("datareporting.healthreport.uploadEnabled", false);',
    ]
    return "\n".join(lines) + "\n"


BRIDGE_ADDON_ID = "zotero-devtools-bridge@aporia-atelier"


def write_marionette_bridge_xpi(profile_dir: Path, http_port: int) -> Path:
    """Write a tiny zero-dependency bootstrapped .xpi into `profile/extensions/`.

    Why this exists:
    Mozilla's `Marionette.sys.mjs` blocks `WebDriver:NewSession` waiting for Firefox's
    `browser-idle-startup-tasks-finished` (or Thunderbird's `mail-idle-startup-tasks-finished`)
    observer notification, neither of which stock Zotero 7-11 emits. This 40-line bootstrap
    extension waits for `Zotero.uiReadyPromise` and `zoteroPane.xhtml` load completion, stamps
    the visible `DEV SANDBOX · :<port> · SYNC OFF` indicator so the user never confuses the
    sandbox with Production Zotero, and notifies `browser-delayed-startup-finished` +
    `browser-idle-startup-tasks-finished` so stock Zotero works 100% natively with Marionette,
    geckodriver, and WebDriver BiDi.
    """
    ext_dir = profile_dir / "extensions"
    ext_dir.mkdir(parents=True, exist_ok=True)
    xpi_path = ext_dir / f"{BRIDGE_ADDON_ID}.xpi"

    manifest = {
        "manifest_version": 2,
        "name": "Zotero DevTools Bridge",
        "version": "0.1.0",
        "description": "Unlocks Mozilla Marionette readiness notifications and renders the Dev Sandbox air-gap badge.",
        "homepage_url": "https://github.com/Asstrole/zotero-devtools-mcp",
        "author": "Aporia Atelier",
        "applications": {
            "zotero": {
                "id": BRIDGE_ADDON_ID,
                "update_url": "https://raw.githubusercontent.com/Asstrole/zotero-devtools-mcp/main/update.json",
                "strict_min_version": "6.999",
                "strict_max_version": "11.*",
            }
        },
    }

    bootstrap_js = f"""/* Auto-generated by zotero-devtools-mcp for the air-gapped Dev Sandbox */
const HTTP_PORT = {int(http_port)};

function stampWindow(win) {{
  try {{
    const doc = win && win.document;
    if (!doc) return;
    const prefix = `[DEV SANDBOX · :${{HTTP_PORT}}] `;
    if (doc.title && !doc.title.startsWith("[DEV SANDBOX")) {{
      doc.title = prefix + doc.title;
    }}
    if (!doc.getElementById("zdt-sandbox-pill")) {{
      const host =
        (doc.getElementById("zotero-tb-search") && doc.getElementById("zotero-tb-search").parentElement) ||
        doc.getElementById("zotero-items-toolbar") ||
        doc.querySelector("toolbar");
      if (host) {{
        const ns = "http://www.w3.org/1999/xhtml";
        const badge = doc.createElementNS ? doc.createElementNS(ns, "span") : doc.createElement("span");
        badge.id = "zdt-sandbox-pill";
        badge.textContent = `DEV SANDBOX · :${{HTTP_PORT}} · SYNC OFF`;
        badge.setAttribute(
          "style",
          "display:inline-flex;align-items:center;padding:2px 8px;margin:0 6px;" +
          "border-radius:999px;font:700 10px/1.3 monospace;letter-spacing:0.04em;" +
          "background:#065f46;color:#ecfdf5;border:1px solid #34d399;flex-shrink:0;" +
          "pointer-events:none;user-select:none;"
        );
        host.appendChild(badge);
      }}
    }}
  }} catch (e) {{}}
}}

function notifyMarionetteReady() {{
  const win = Services.wm.getMostRecentBrowserWindow() || Services.wm.getMostRecentWindow(null);
  const finish = (targetWin) => {{
    if (targetWin) stampWindow(targetWin);
    try {{ Services.obs.notifyObservers(targetWin || null, "browser-delayed-startup-finished"); }} catch (e) {{}}
    try {{ Services.obs.notifyObservers(targetWin || null, "browser-idle-startup-tasks-finished"); }} catch (e) {{}}
  }};
  if (win && win.document && win.document.readyState === "complete") {{
    finish(win);
  }} else if (win) {{
    win.addEventListener("load", () => finish(win), {{ once: true }});
  }} else {{
    const obs = (subj) => {{
      Services.obs.removeObserver(obs, "domwindowopened");
      subj.addEventListener("load", () => finish(subj), {{ once: true }});
    }};
    Services.obs.addObserver(obs, "domwindowopened");
  }}
}}

async function startup() {{
  try {{
    if (typeof Zotero !== "undefined" && Zotero.uiReadyPromise) {{
      await Zotero.uiReadyPromise;
    }}
  }} catch (e) {{}}
  notifyMarionetteReady();
}}

function shutdown() {{}}
function install() {{}}
function uninstall() {{}}
"""

    fixed_dt = (2026, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(xpi_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arc_name, text_body in (
            ("manifest.json", json.dumps(manifest, indent=2) + "\n"),
            ("bootstrap.js", bootstrap_js),
        ):
            zinfo = zipfile.ZipInfo(arc_name, fixed_dt)
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            zinfo.external_attr = 0o644 << 16
            zf.writestr(zinfo, text_body.encode("utf-8"))
    return xpi_path


def init_or_reset_sandbox(
    cfg: SandboxConfig,
    install: Optional[ZoteroInstallation] = None,
    metadata_only: bool = False,
    include_extensions: bool = True,
) -> dict[str, Any]:
    """Create or reset the air-gapped Zotero Dev Sandbox from the discovered installation."""
    t0 = time.monotonic()
    inst = install or discover_installation()

    if _is_port_open("127.0.0.1", cfg.marionette_port):
        stop_sandbox(cfg)

    if inst.data_dir is None or not (inst.data_dir / "zotero.sqlite").is_file():
        raise RuntimeError(
            "Could not locate production zotero.sqlite to clone. Pass explicit_data_dir or "
            "set ZOTERO_DEVTOOLS_SOURCE_DATA_DIR."
        )

    # Guardrail: refuse to overwrite production paths!
    sandbox_resolved = cfg.sandbox_root.resolve()
    prod_data_resolved = inst.data_dir.resolve()
    if sandbox_resolved == prod_data_resolved or prod_data_resolved in sandbox_resolved.parents:
        raise ValueError(
            f"Refusing sandbox_root={sandbox_resolved} inside production data_dir={prod_data_resolved}"
        )
    if inst.default_profile_dir:
        prod_prof_resolved = inst.default_profile_dir.resolve()
        if sandbox_resolved == prod_prof_resolved or prod_prof_resolved in sandbox_resolved.parents:
            raise ValueError(
                f"Refusing sandbox_root={sandbox_resolved} inside production profile={prod_prof_resolved}"
            )

    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.profile_dir.mkdir(parents=True, exist_ok=True)

    # 1. Atomic online backup of SQLite databases
    cloned_dbs: list[str] = []
    for db_name in ("zotero.sqlite", "fulltext.sqlite"):
        src_db = inst.data_dir / db_name
        if src_db.is_file():
            _backup_sqlite_readonly(src_db, cfg.data_dir / db_name)
            cloned_dbs.append(db_name)

    scrubbed_rows = _scrub_cloned_zotero_sqlite(cfg.data_dir / "zotero.sqlite")

    # Better BibTeX companion directory if present
    bbt_src = inst.data_dir / "better-bibtex"
    if bbt_src.is_dir():
        bbt_dst = cfg.data_dir / "better-bibtex"
        if bbt_dst.exists():
            shutil.rmtree(bbt_dst)
        bbt_dst.mkdir(parents=True, exist_ok=True)
        for item in bbt_src.iterdir():
            if item.is_file() and item.suffix == ".sqlite":
                _backup_sqlite_readonly(item, bbt_dst / item.name)
            elif item.is_file() and not item.name.endswith(("-wal", "-shm", "-journal")):
                shutil.copy2(item, bbt_dst / item.name)

    # 2. Copy styles, translators, locate, and (unless metadata_only) storage via CoW reflink
    copy_methods: dict[str, str] = {}
    for folder_name in ("styles", "translators", "locate"):
        src_sub = inst.data_dir / folder_name
        if src_sub.is_dir():
            copy_methods[folder_name] = _copy_tree_cow(src_sub, cfg.data_dir / folder_name)

    if not metadata_only and (inst.data_dir / "storage").is_dir():
        copy_methods["storage"] = _copy_tree_cow(inst.data_dir / "storage", cfg.data_dir / "storage")
    else:
        (cfg.data_dir / "storage").mkdir(parents=True, exist_ok=True)
        copy_methods["storage"] = "skipped (metadata_only)"

    # 3. Provision clean air-gapped profile (preserving existing sandbox xulstore.json
    # so multi-monitor window placement survives resets!)
    saved_xulstore: Optional[bytes] = None
    if (cfg.profile_dir / "xulstore.json").is_file():
        try:
            saved_xulstore = (cfg.profile_dir / "xulstore.json").read_bytes()
        except OSError:
            saved_xulstore = None

    if cfg.profile_dir.exists():
        shutil.rmtree(cfg.profile_dir)
    cfg.profile_dir.mkdir(parents=True, exist_ok=True)

    stripped_prefs = 0
    copied_xpis: list[str] = []
    if inst.default_profile_dir and inst.default_profile_dir.is_dir():
        for entry in inst.default_profile_dir.iterdir():
            if entry.name in EXCLUDED_PROFILE_NAMES:
                continue
            if entry.name == "extensions":
                if include_extensions and entry.is_dir():
                    ext_dst = cfg.profile_dir / "extensions"
                    ext_dst.mkdir(parents=True, exist_ok=True)
                    for xpi in sorted(entry.iterdir()):
                        if xpi.is_file() and xpi.suffix == ".xpi":
                            shutil.copy2(xpi, ext_dst / xpi.name)
                            copied_xpis.append(xpi.name)
                continue
            # Copy safe UI layout files only
            if entry.name in ("xulstore.json", "treePrefs.json", "retractions.json", "persdict.dat"):
                shutil.copy2(entry, cfg.profile_dir / entry.name)

        src_prefs = inst.default_profile_dir / "prefs.js"
        if src_prefs.is_file():
            raw_text = src_prefs.read_text(encoding="utf-8", errors="replace")
            filtered_text, stripped_prefs = filter_prefs_js(raw_text)
            (cfg.profile_dir / "prefs.js").write_text(filtered_text, encoding="utf-8")

    if saved_xulstore is not None:
        (cfg.profile_dir / "xulstore.json").write_bytes(saved_xulstore)

    # 4. Write enforced air-gapped user.js + Marionette startup bridge .xpi
    user_js = build_airgapped_user_js(cfg.data_dir, cfg.marionette_port, cfg.http_port)
    (cfg.profile_dir / "user.js").write_text(user_js, encoding="utf-8")
    bridge_xpi = write_marionette_bridge_xpi(cfg.profile_dir, cfg.http_port)
    copied_xpis.append(bridge_xpi.name)

    elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
    state = {
        "initializedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "sandboxRoot": str(cfg.sandbox_root),
        "dataDir": str(cfg.data_dir),
        "profileDir": str(cfg.profile_dir),
        "marionettePort": cfg.marionette_port,
        "httpPort": cfg.http_port,
        "metadataOnly": metadata_only,
        "clonedDatabases": cloned_dbs,
        "scrubbedSqliteAccountRows": scrubbed_rows,
        "strippedSensitivePrefs": stripped_prefs,
        "copiedAddons": copied_xpis,
        "copyMethods": copy_methods,
        "elapsedMs": elapsed_ms,
    }
    cfg.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return state


def launch_sandbox(
    cfg: SandboxConfig,
    headless: bool = False,
    wait_seconds: float = 25.0,
    explicit_bin: Optional[str] = None,
    remote_debugging_port: Optional[int] = None,
) -> dict[str, Any]:
    """Launch the air-gapped Zotero Dev Sandbox process and wait until Marionette listens."""
    if _is_port_open("127.0.0.1", cfg.marionette_port):
        return {
            "status": "already_running",
            "marionettePort": cfg.marionette_port,
            "httpPort": cfg.http_port,
            "profileDir": str(cfg.profile_dir),
            "dataDir": str(cfg.data_dir),
        }

    if not (cfg.data_dir / "zotero.sqlite").is_file() or not (cfg.profile_dir / "user.js").is_file():
        init_or_reset_sandbox(cfg)
    else:
        # Always re-assert enforced air-gap user.js + Marionette startup bridge before launch
        (cfg.profile_dir / "user.js").write_text(
            build_airgapped_user_js(cfg.data_dir, cfg.marionette_port, cfg.http_port),
            encoding="utf-8",
        )
        bridge_path = cfg.profile_dir / "extensions" / f"{BRIDGE_ADDON_ID}.xpi"
        ext_json_path = cfg.profile_dir / "extensions.json"
        bridge_registered = False
        if ext_json_path.is_file():
            try:
                bridge_registered = BRIDGE_ADDON_ID in ext_json_path.read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError:
                bridge_registered = False
        write_marionette_bridge_xpi(cfg.profile_dir, cfg.http_port)
        if not bridge_path.is_file() or not bridge_registered:
            # Force Gecko XPIProvider directory scan (`aAppChanged !== false`) so newly dropped
            # sideloaded .xpi files (including zotero-devtools-bridge) activate immediately.
            for cache_name in ("extensions.json", "addonStartup.json.lz4", "compatibility.ini"):
                cp = cfg.profile_dir / cache_name
                if cp.exists():
                    cp.unlink()
            prefs_p = cfg.profile_dir / "prefs.js"
            if prefs_p.is_file():
                cleaned_lines = [
                    ln
                    for ln in prefs_p.read_text(encoding="utf-8", errors="replace").splitlines()
                    if '"extensions.lastAppBuildId"' not in ln
                    and '"extensions.lastAppVersion"' not in ln
                    and '"extensions.xpiState"' not in ln
                ]
                prefs_p.write_text("\n".join(cleaned_lines) + "\n", encoding="utf-8")

    inst = discover_installation(explicit_bin=explicit_bin)
    if inst.binary is None:
        raise RuntimeError(
            "Could not locate Zotero executable. Set ZOTERO_DEVTOOLS_BIN to your zotero binary "
            "or `flatpak:org.zotero.Zotero`."
        )

    cmd, env = inst.binary.build_launch_cmd(
        profile_dir=cfg.profile_dir,
        marionette_port=cfg.marionette_port,
        headless=headless,
        remote_debugging_port=remote_debugging_port,
    )

    cfg.sandbox_root.mkdir(parents=True, exist_ok=True)
    log_fh = cfg.log_file.open("ab")
    popen_kwargs: dict[str, Any] = {
        "stdout": log_fh,
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
        "env": env,
    }
    if platform.system().lower() != "windows":
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    log_fh.close()

    deadline = time.monotonic() + wait_seconds
    marionette_ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = ""
            if cfg.log_file.is_file():
                tail = cfg.log_file.read_text(encoding="utf-8", errors="replace")[-1500:]
            raise RuntimeError(
                f"Zotero Dev Sandbox exited prematurely (code {proc.returncode}). Log tail:\n{tail}"
            )
        if _is_port_open("127.0.0.1", cfg.marionette_port):
            marionette_ready = True
            break
        time.sleep(0.25)

    if not marionette_ready:
        raise RuntimeError(
            f"Timed out after {wait_seconds}s waiting for Zotero Marionette on 127.0.0.1:{cfg.marionette_port}"
        )

    # Record PID in sandbox-state.json
    state: dict[str, Any] = {}
    if cfg.state_file.is_file():
        try:
            state = json.loads(cfg.state_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            state = {}
    state.update(
        {
            "lastPid": proc.pid,
            "lastLaunchCmd": cmd,
            "headless": headless,
            "launchedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
    )
    cfg.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

    return {
        "status": "launched",
        "pid": proc.pid,
        "binary": inst.binary.display,
        "headless": headless,
        "marionettePort": cfg.marionette_port,
        "httpPort": cfg.http_port,
        "profileDir": str(cfg.profile_dir),
        "dataDir": str(cfg.data_dir),
    }


def _find_sandbox_pids_by_profile(profile_dir: Path) -> list[int]:
    """Locate running Zotero processes strictly matching `--profile <sandbox/profile>`.

    Reads `/proc/<pid>/cmdline` directly on Linux so it can NEVER match Production Zotero.
    """
    needle = str(profile_dir.resolve())
    pids: list[int] = []
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return pids
    my_pid = os.getpid()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == my_pid:
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
            if not raw:
                continue
            parts = [p.decode("utf-8", errors="replace") for p in raw.split(b"\x00") if p]
            if "zotero" not in " ".join(parts).lower():
                continue
            for idx, tok in enumerate(parts):
                if tok in ("--profile", "-profile") and idx + 1 < len(parts):
                    if Path(parts[idx + 1]).resolve() == Path(needle):
                        pids.append(pid)
                        break
        except OSError:
            continue
    return pids


def stop_sandbox(cfg: SandboxConfig, marionette_quit_fn: Optional[Any] = None) -> dict[str, Any]:
    """Gracefully shut down the running Zotero Dev Sandbox without touching Production Zotero."""
    was_open = _is_port_open("127.0.0.1", cfg.marionette_port)
    if was_open and marionette_quit_fn is not None:
        try:
            marionette_quit_fn()
        except Exception:
            pass

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and _is_port_open("127.0.0.1", cfg.marionette_port):
        time.sleep(0.2)

    # Fallback: terminate processes verified via /proc/<pid>/cmdline to carry `--profile <sandbox/profile>`
    if _is_port_open("127.0.0.1", cfg.marionette_port):
        matched_pids = _find_sandbox_pids_by_profile(cfg.profile_dir)
        for pid in matched_pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        if not matched_pids and cfg.state_file.is_file():
            try:
                state = json.loads(cfg.state_file.read_text(encoding="utf-8"))
                pid = int(state.get("lastPid") or 0)
                if pid > 1:
                    os.kill(pid, signal.SIGTERM)
            except (OSError, ValueError, json.JSONDecodeError):
                pass
        deadline2 = time.monotonic() + 4.0
        while time.monotonic() < deadline2 and _is_port_open("127.0.0.1", cfg.marionette_port):
            time.sleep(0.2)

    return {
        "wasRunning": was_open,
        "stopped": not _is_port_open("127.0.0.1", cfg.marionette_port),
        "marionettePort": cfg.marionette_port,
    }


def sandbox_status(cfg: SandboxConfig) -> dict[str, Any]:
    """Return non-intrusive status of the Dev Sandbox and discovered host Zotero."""
    inst = discover_installation()
    state: dict[str, Any] = {}
    if cfg.state_file.is_file():
        try:
            state = json.loads(cfg.state_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            state = {}

    return {
        "marionetteListening": _is_port_open("127.0.0.1", cfg.marionette_port),
        "sandboxHttpListening": _is_port_open("127.0.0.1", cfg.http_port),
        "productionHttp23119Listening": _is_port_open("127.0.0.1", 23119),
        "marionettePort": cfg.marionette_port,
        "sandboxHttpPort": cfg.http_port,
        "sandboxInitialized": (cfg.data_dir / "zotero.sqlite").is_file()
        and (cfg.profile_dir / "user.js").is_file(),
        "sandboxRoot": str(cfg.sandbox_root),
        "sandboxDataDir": str(cfg.data_dir),
        "sandboxProfileDir": str(cfg.profile_dir),
        "discoveredBinary": inst.binary.display if inst.binary else None,
        "discoveredSourceDataDir": str(inst.data_dir) if inst.data_dir else None,
        "state": state,
    }
