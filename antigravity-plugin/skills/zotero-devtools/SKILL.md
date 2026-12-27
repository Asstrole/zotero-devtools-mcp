---
name: zotero-devtools
description: Uses the zotero-devtools MCP server (Mozilla Marionette Protocol v3) for live visual UI testing, DOM/XUL/XHTML bounding-box inspection, Dark/Light theme switching, screenshots, Gecko console debugging, and .xpi hot-staging inside an air-gapped Copy-on-Write Zotero 7-11 Dev Sandbox (~/Zotero-Dev). Use whenever testing, debugging, or visually inspecting Zotero plugins or dialogs live.
---

# Live Zotero 7–11 UI Debugging & Automation (`zotero-devtools`)

Use the `zotero-devtools` MCP server to interact visually and programmatically with a live **Zotero 7–11** desktop window on the user's screen — mirroring how `chrome-devtools` drives Chromium/Electron apps.

## Standard Workflow

1. **Check or Launch the Air-Gapped Dev Sandbox (`status` → `launch_sandbox`):**
   - Call `status` first. If `sandboxInitialized` is `false`, call `init_or_reset_sandbox` (uses Copy-on-Write reflinks + online SQLite backup to clone the user's library into `~/Zotero-Dev` with Cloud/WebDAV sync disabled and HTTP Local API moved to `:23120`).
   - Call `launch_sandbox` (`headless: false` by default so the user can watch live alongside you; `[DEV SANDBOX · :23120]` appears in the titlebar and toolbar).
2. **Target Windows & Dialogs (`list_windows` → `select_window`):**
   - Call `list_windows` to enumerate `zoteroPane.xhtml`, open standalone `.xhtml` plugin dialogs (e.g. `command-center.xhtml`, `sentinel-window.xhtml`, `constellation.xhtml`, `audit-window.xhtml`, `organon-window.xhtml`, `preferences.xhtml`), and PDF Reader tabs.
   - Use `select_window` (`urlContains` or `titleContains` or `index`) before running DOM selectors or taking screenshots on a child dialog.
3. **Inspect, Interact & Verify Visually (`take_snapshot`, `click`, `fill`, `emulate_theme`, `take_screenshot`):**
   - Use `take_snapshot` to inspect DOM structure, labels, `aria-*` attributes, and bounding boxes.
   - Use `click`, `fill`, `press_key`, and `evaluate_script` (supports top-level `await` with full privileged `chrome` access to `Zotero`, `ZoteroPane`, `Services`, `AddonManager`, `window`, and `document`).
   - Use `emulate_theme` (`"dark"`, `"light"`, `"system"`) to verify Dark and Light mode CSS (`@media (prefers-color-scheme: light)`) live, and `take_screenshot` to visually inspect rendered pixels.
   - Check `get_console_messages` (`onlyErrors: true`) after UI interactions to confirm zero Gecko/XUL/JS runtime errors.
4. **Hot-Stage Built Add-Ons (`install_xpi`):**
   - After building a Zotero `.xpi`, call `install_xpi` to install/reload it directly inside the running `Zotero-Dev` Sandbox without touching Production Zotero.
