<p align="center">
  <img src="docs/zotero-devtools-banner.svg" width="820" alt="zotero-devtools-mcp — Live Mozilla Marionette DevTools MCP Server and Air-Gapped CoW Sandbox for Zotero 7-11">
</p>

<h1 align="center">zotero-devtools-mcp</h1>

<p align="center">
  <strong>Chrome-DevTools-style live UI automation, DOM/XUL/XHTML inspection, Dark/Light theme switching, screenshots, Gecko console diagnostics, and <code>.xpi</code> hot-staging for Zotero 7–11 (and Firefox / Thunderbird) — powered by pure Python 3.10+ stdlib.</strong>
</p>

---

## Why This Exists

Chromium and Electron apps (`Obsidian`, `VS Code`, web browsers) give AI coding agents live visual feedback through `chrome-devtools-mcp`. **Zotero 7–11** runs on **Mozilla Gecko (`Firefox ESR`)**, leaving Zotero plugin authors and AI assistants blind to real XUL/XHTML layout geometry, Dark/Light `@media (prefers-color-scheme)` contrast, Item-Pane card clipping, and runtime XPCOM deprecations unless they mock the DOM in Node.

Existing `zotero-mcp` servers solve *scholarly literature search* over Zotero's Web or Local HTTP API. **`zotero-devtools-mcp`** solves **live Zotero UI engineering and visual QA** over Mozilla's native **Marionette Protocol v3** (`127.0.0.1:2828`, supporting both privileged `chrome` and `content` contexts), paired with a 1-command **Air-Gapped Copy-on-Write Dev Sandbox** (`~/Zotero-Dev`).

### How It Unlocks Stock Zotero 7–11 Marionette

Stock Zotero 7–11 ships with `--marionette` and `--remote-allow-system-access` compiled in, yet standard `geckodriver` / Marionette `WebDriver:NewSession` connections hang indefinitely out of the box because Mozilla's `Marionette.sys.mjs` waits for Firefox's `"browser-idle-startup-tasks-finished"` (or Thunderbird's `"mail-idle-startup-tasks-finished"`) observer notification — neither of which Zotero emits.

During `sandbox init`, `zotero-devtools-mcp` auto-generates a 1.5 KB bootstrapped bridge add-on (`zotero-devtools-bridge@aporia-atelier.xpi`) inside the sandbox profile that awaits `Zotero.uiReadyPromise`, stamps a visible **`DEV SANDBOX · :23129 · SYNC OFF`** toolbar pill, and emits `"browser-delayed-startup-finished"` + `"browser-idle-startup-tasks-finished"`, unlocking 100% of native Marionette on unmodified Zotero 7–11 builds.

---

## Key Capabilities

1. **1–2 Second Air-Gapped Copy-on-Write Library Clone (`sandbox init` / `init_or_reset_sandbox`):**
   - Clones a real Zotero library (`zotero.sqlite`, `fulltext.sqlite`, `better-bibtex`, `storage/`, and installed `.xpi` add-ons) into `~/Zotero-Dev` **even while Production Zotero is running** (`PRAGMA locking_mode = EXCLUSIVE`-safe CoW snapshot + `PRAGMA quick_check` verification, with `?immutable=1` online backup fallback).
   - Uses OS Copy-on-Write reflinks (`cp -a --reflink=auto` on Linux Btrfs/XFS, `cp -cR` on macOS APFS) so multi-gigabyte PDF libraries clone in ~1–2 seconds with near-zero extra disk space (`--metadata-only` available on ext4/NTFS).
   - **Hard Credential & Sync Air-Gap:** Physically excludes `key4.db`, `logins.json`, `cert9.db`, `cookies.sqlite`, and `localAPIKeys.json`; scrubs `account`/`sync` rows from the cloned `zotero.sqlite` `settings`, `syncCache`, and `syncQueue` tables; strips sync/WebDAV/proxy/API-key lines from `prefs.js`; and enforces `user.js` disabling Cloud & WebDAV sync.
   - **Side-by-Side Multi-Monitor Coexistence:** Launches with `MOZ_NO_REMOTE=1 --no-remote --new-instance`, binds Zotero's Local HTTP API to `:23129` (leaving `:23119` free for your daily-driver Zotero), binds Marionette to `127.0.0.1:2828`, preserves `xulstore.json` window placement across resets, and defaults `select_window(focus=False)` so automated checks never steal focus across multi-monitor desktops.

2. **16 Live `chrome-devtools`-Style MCP Tools (`stdio` JSON-RPC 2.0):**
   - **Sandbox Lifecycle:** `status`, `init_or_reset_sandbox`, `launch_sandbox`, `stop_sandbox`
   - **Windows & Reader Tabs:** `list_windows`, `select_window` (target `zoteroPane.xhtml`, standalone `.xhtml` plugin dialogs, Preferences, or PDF/EPUB Reader tabs)
   - **Visual & Structural Inspection:** `take_screenshot` (full window or CSS-selected element, returning both a PNG file and an inline MCP `image/png` block), `take_snapshot` (DOM + accessibility + bounding-box tree)
   - **Live Privileged Execution & Interaction:** `evaluate_script` (async `await` JS inside privileged `chrome` context with full access to `Zotero`, `ZoteroPane`, `Services`, `AddonManager`, `window`, `document`, or `content` context), `click`, `fill`, `press_key`, `emulate_theme` (`dark` / `light` / `system`)
   - **Diagnostics & Hot-Staging:** `get_console_messages` (`Services.console` + `Zotero.getErrors()`), `list_addons`, `install_xpi` (hot-install/reload built `.xpi` files via `AddonManager`)

3. **Cross-Platform Zotero Auto-Discovery + Bonus Firefox / Thunderbird Attach Support:**
   - **Linux:** Native (`/usr/bin/zotero`, `/opt/zotero`, `~/Zotero_linux-x86_64`), **Flatpak** (`org.zotero.Zotero`), and Snap
   - **macOS:** `/Applications/Zotero.app` and `~/Applications/Zotero.app`
   - **Windows:** `C:\Program Files\Zotero\zotero.exe` and `%LOCALAPPDATA%\Zotero`
   - **Firefox / Thunderbird:** Because Firefox and Thunderbird emit Mozilla's Marionette startup topics natively, pointing `zotero-devtools-mcp` (`--marionette-port 2828`) at `firefox --no-remote --marionette --remote-allow-system-access --profile <dev-profile>` lets you drive both web pages (`context="content"`) and browser chrome / WebExtensions (`context="chrome"`).

---

## Quick Start

### Install

```bash
git clone https://github.com/Asstrole/zotero-devtools-mcp.git
cd zotero-devtools-mcp
python3 -m pip install -e .
```

*(Or run directly without `pip install` via `PYTHONPATH=/path/to/zotero-devtools-mcp/src python3 -m zotero_devtools_mcp`.)*

### CLI Usage

```bash
# 1. Provision an air-gapped Copy-on-Write clone of your library at ~/Zotero-Dev
zotero-devtools-mcp sandbox init

# 2. Launch the visible Dev Sandbox window alongside Production Zotero
zotero-devtools-mcp sandbox launch

# 3. Inspect live status, open windows, add-ons, evaluate privileged JS, and capture a PNG
zotero-devtools-mcp sandbox status
zotero-devtools-mcp windows
zotero-devtools-mcp addons
zotero-devtools-mcp eval "const items = await Zotero.Items.getAll(Zotero.Libraries.userLibraryID, true, false, true); return { totalTopLevelItems: items.length, version: Zotero.version };"
zotero-devtools-mcp screenshot ./zotero-dev.png

# 4. Reset back to a clean snapshot anytime, or stop the Dev Sandbox
zotero-devtools-mcp sandbox reset
zotero-devtools-mcp sandbox stop
```

---

## MCP Client Configuration

### Claude Code / Cursor / Windsurf / Claude Desktop / VS Code (`mcpServers`)

```json
{
  "mcpServers": {
    "zotero-devtools": {
      "command": "zotero-devtools-mcp",
      "args": ["serve"]
    }
  }
}
```

### Google Antigravity Plugin

Copy `antigravity-plugin/` to `~/.gemini/config/plugins/zotero-devtools/` (updating `mcp_config.json` if running from a source checkout instead of `zotero-devtools-mcp` on `PATH`). It bundles the MCP server, the `zotero-devtools` workflow skill, and air-gap safety rules.

---

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `ZOTERO_DEVTOOLS_SANDBOX_DIR` | `~/Zotero-Dev` | Root directory for the air-gapped sandbox (`data/` and `profile/`). Placed under `~/` so Linux Flatpak (`filesystems=home`) resolves the identical host path. |
| `ZOTERO_DEVTOOLS_MARIONETTE_PORT` | `2828` | Loopback TCP port for Mozilla Marionette (`127.0.0.1`). |
| `ZOTERO_DEVTOOLS_HTTP_PORT` | `23129` | Isolated Zotero Local HTTP API port for the Dev Sandbox (avoids Production `:23119`). |
| `ZOTERO_DEVTOOLS_BIN` | *(auto-discovered)* | Explicit path to `zotero` binary, or `flatpak:org.zotero.Zotero`. |

---

## Testing

See [TESTING.md](TESTING.md) for offline unit test coverage and scope notes:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

---

## Citation

### APA 7th Edition (§10.10)

> Aporia Atelier. (2026). *zotero-devtools-mcp: Live Mozilla Marionette DevTools MCP server & air-gapped sandbox for Zotero 7–11* (Version 0.1.0) [Computer software]. GitHub. https://github.com/Asstrole/zotero-devtools-mcp

### BibTeX

```bibtex
@software{aporia_atelier_zotero_devtools_mcp_2026,
  author       = {{Aporia Atelier}},
  title        = {{zotero-devtools-mcp}: Live Mozilla Marionette DevTools MCP Server \& Air-Gapped Sandbox for Zotero 7--11},
  version      = {0.1.0},
  year         = {2026},
  url          = {https://github.com/Asstrole/zotero-devtools-mcp},
  license      = {MIT}
}
```

---

## License

MIT License — Copyright (c) 2026 Aporia Atelier.
