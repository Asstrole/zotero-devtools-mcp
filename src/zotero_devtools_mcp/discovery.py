"""Cross-platform Zotero 7-11 binary, profile, and data-directory auto-discovery.

Zero third-party dependencies. Supports:
- Linux: Native binary (/usr/bin/zotero, /opt/zotero/zotero, ~/Zotero_linux-*/zotero),
  Flatpak (org.zotero.Zotero), and Snap.
- macOS: /Applications/Zotero.app/Contents/MacOS/zotero and ~/Applications/Zotero.app.
- Windows: C:\\Program Files\\Zotero\\zotero.exe, Program Files (x86), LocalAppData.
"""

from __future__ import annotations

import configparser
import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class ZoteroBinary:
    """Resolved command vector needed to invoke Zotero with Gecko flags."""

    kind: str  # "native" | "flatpak" | "snap" | "macos-app" | "windows"
    command: tuple[str, ...]
    display: str

    def build_launch_cmd(
        self,
        profile_dir: Path,
        marionette_port: int,
        headless: bool = False,
        remote_debugging_port: Optional[int] = None,
    ) -> tuple[list[str], dict[str, str]]:
        """Build an isolated `--no-remote --new-instance --marionette` launch command."""
        env = dict(os.environ)
        env["MOZ_NO_REMOTE"] = "1"
        # Distinct remoting token prevents Gecko DBus collisions with a running daily-driver Zotero
        env["MOZ_APP_REMOTINGNAME"] = f"org.zotero.ZoteroDevSandbox.{marionette_port}"

        gecko_args: list[str] = [
            "--no-remote",
            "--new-instance",
            "--marionette",
            "--remote-allow-system-access",
            "--profile",
            str(profile_dir),
        ]
        if headless:
            gecko_args.append("--headless")
        if remote_debugging_port:
            gecko_args.extend(
                [
                    "--remote-debugging-port",
                    str(int(remote_debugging_port)),
                ]
            )

        if self.kind == "flatpak":
            cmd = [
                "flatpak",
                "run",
                "--env=MOZ_NO_REMOTE=1",
                f"--env=MOZ_APP_REMOTINGNAME=org.zotero.ZoteroDevSandbox.{marionette_port}",
                "--command=/app/share/zotero/zotero-bin",
                "org.zotero.Zotero",
                "-app",
                "/app/share/zotero/app/application.ini",
                *gecko_args,
            ]
            return cmd, env

        return [*self.command, *gecko_args], env


@dataclass(frozen=True)
class ZoteroInstallation:
    """Discovered production Zotero installation (treated strictly read-only)."""

    binary: Optional[ZoteroBinary]
    profiles_root: Optional[Path]
    default_profile_dir: Optional[Path]
    data_dir: Optional[Path]


_PREF_RE = re.compile(r'^\s*user_pref\(\s*"([^"]+)"\s*,\s*(.+?)\s*\)\s*;\s*$')


def _parse_js_string(raw: str) -> Optional[str]:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        inner = raw[1:-1]
        return (
            inner.replace(r"\\", "\\")
            .replace(r"\"", '"')
            .replace(r"\n", "\n")
            .replace(r"\r", "\r")
            .replace(r"\t", "\t")
        )
    return None


def discover_zotero_binary(explicit_bin: Optional[str] = None) -> Optional[ZoteroBinary]:
    """Locate a runnable Zotero 7-11 executable across Linux, macOS, and Windows."""
    override = explicit_bin or os.environ.get("ZOTERO_DEVTOOLS_BIN", "").strip()
    if override:
        if override.startswith("flatpak:"):
            app_id = override.split(":", 1)[1] or "org.zotero.Zotero"
            return ZoteroBinary("flatpak", ("flatpak", "run", app_id), f"flatpak ({app_id})")
        p = Path(override).expanduser()
        if p.exists():
            return ZoteroBinary("native", (str(p),), str(p))

    sys_name = platform.system().lower()

    if sys_name == "darwin":
        for cand in (
            Path("/Applications/Zotero.app/Contents/MacOS/zotero"),
            Path.home() / "Applications/Zotero.app/Contents/MacOS/zotero",
        ):
            if cand.is_file():
                return ZoteroBinary("macos-app", (str(cand),), str(cand))

    if sys_name == "windows":
        env_paths = [
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        for base in env_paths:
            if not base:
                continue
            cand = Path(base) / "Zotero" / "zotero.exe"
            if cand.is_file():
                return ZoteroBinary("windows", (str(cand),), str(cand))

    # Linux & generic PATH checks
    which_zot = shutil.which("zotero")
    if which_zot:
        real = Path(which_zot).resolve()
        if "snap" in real.parts:
            return ZoteroBinary("snap", (which_zot,), f"snap ({which_zot})")
        # Prefer zotero-bin next to wrapper script when available so flags pass cleanly
        sibling_bin = real.parent / "zotero-bin"
        if sibling_bin.is_file():
            app_ini = real.parent / "app" / "application.ini"
            if app_ini.is_file():
                return ZoteroBinary(
                    "native",
                    (str(sibling_bin), "-app", str(app_ini)),
                    str(sibling_bin),
                )
        return ZoteroBinary("native", (which_zot,), which_zot)

    for cand in (
        Path("/opt/zotero/zotero-bin"),
        Path("/opt/zotero/zotero"),
        Path("/usr/lib/zotero/zotero-bin"),
        Path("/usr/lib/zotero/zotero"),
        Path.home() / "Zotero_linux-x86_64" / "zotero",
        Path.home() / ".local" / "opt" / "zotero" / "zotero",
    ):
        if cand.is_file():
            if cand.name == "zotero-bin" and (cand.parent / "app" / "application.ini").is_file():
                return ZoteroBinary(
                    "native",
                    (str(cand), "-app", str(cand.parent / "app" / "application.ini")),
                    str(cand),
                )
            return ZoteroBinary("native", (str(cand),), str(cand))

    # Check Flatpak on Linux
    if sys_name == "linux" and shutil.which("flatpak"):
        try:
            proc = subprocess.run(
                ["flatpak", "info", "org.zotero.Zotero"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                return ZoteroBinary(
                    "flatpak",
                    ("flatpak", "run", "org.zotero.Zotero"),
                    "flatpak (org.zotero.Zotero)",
                )
        except (OSError, subprocess.TimeoutExpired):
            pass

    return None


def discover_profiles_root() -> Optional[Path]:
    """Locate the OS-specific Zotero profiles root directory containing profiles.ini."""
    sys_name = platform.system().lower()
    home = Path.home()
    candidates: list[Path] = []

    if sys_name == "darwin":
        candidates.append(home / "Library" / "Application Support" / "Zotero")
    elif sys_name == "windows":
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidates.append(Path(appdata) / "Zotero" / "Zotero")
        candidates.append(home / "AppData" / "Roaming" / "Zotero" / "Zotero")
    else:
        candidates.extend(
            [
                home / ".zotero" / "zotero",
                home / ".var" / "app" / "org.zotero.Zotero" / ".zotero" / "zotero",
                home / "snap" / "zotero-snap" / "common" / ".zotero" / "zotero",
            ]
        )

    for root in candidates:
        if (root / "profiles.ini").is_file():
            return root
    for root in candidates:
        if root.is_dir():
            return root
    return None


def resolve_default_profile(profiles_root: Optional[Path]) -> Optional[Path]:
    """Parse profiles.ini read-only to locate the active user profile directory."""
    if not profiles_root:
        return None
    ini_path = profiles_root / "profiles.ini"
    if ini_path.is_file():
        cp = configparser.RawConfigParser()
        cp.read(ini_path, encoding="utf-8")
        chosen: Optional[Path] = None
        fallback: Optional[Path] = None
        for sec in cp.sections():
            if not sec.lower().startswith("profile"):
                continue
            raw_path = cp.get(sec, "Path", fallback="").strip()
            if not raw_path:
                continue
            is_rel = cp.get(sec, "IsRelative", fallback="1").strip() == "1"
            resolved = (profiles_root / raw_path) if is_rel else Path(raw_path).expanduser()
            if resolved.is_dir():
                if fallback is None:
                    fallback = resolved
                if cp.get(sec, "Default", fallback="0").strip() == "1":
                    chosen = resolved
        if chosen or fallback:
            return chosen or fallback

    # Fallback: first *.default* directory
    for child in sorted(profiles_root.iterdir()):
        if child.is_dir() and ".default" in child.name:
            return child
    return None


def resolve_data_dir(profile_dir: Optional[Path]) -> Optional[Path]:
    """Determine Zotero's active data directory from prefs.js or standard ~/Zotero fallback."""
    custom_dir: Optional[Path] = None
    use_custom: Optional[bool] = None

    if profile_dir and (profile_dir / "prefs.js").is_file():
        try:
            with (profile_dir / "prefs.js").open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = _PREF_RE.match(line)
                    if not m:
                        continue
                    key, val = m.group(1), m.group(2).strip()
                    if key == "extensions.zotero.useDataDir":
                        use_custom = val == "true"
                    elif key == "extensions.zotero.dataDir":
                        parsed = _parse_js_string(val)
                        if parsed:
                            custom_dir = Path(parsed).expanduser()
        except OSError:
            pass

    if use_custom and custom_dir and (custom_dir / "zotero.sqlite").is_file():
        return custom_dir
    if custom_dir and (custom_dir / "zotero.sqlite").is_file():
        return custom_dir

    for cand in (
        Path.home() / "Zotero",
        (profile_dir / "zotero") if profile_dir else None,
    ):
        if cand and (cand / "zotero.sqlite").is_file():
            return cand
    return None


def discover_installation(
    explicit_bin: Optional[str] = None,
    explicit_profile: Optional[str] = None,
    explicit_data_dir: Optional[str] = None,
) -> ZoteroInstallation:
    """Discover the host Zotero binary, default profile, and library data directory."""
    binary = discover_zotero_binary(explicit_bin)
    profiles_root = discover_profiles_root()
    profile_dir = (
        Path(explicit_profile).expanduser().resolve()
        if explicit_profile
        else resolve_default_profile(profiles_root)
    )
    data_dir = (
        Path(explicit_data_dir).expanduser().resolve()
        if explicit_data_dir
        else resolve_data_dir(profile_dir)
    )
    return ZoteroInstallation(
        binary=binary,
        profiles_root=profiles_root,
        default_profile_dir=profile_dir,
        data_dir=data_dir,
    )
