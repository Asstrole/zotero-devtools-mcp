# Security Policy

## Architectural Safety Model

`zotero-devtools-mcp` connects to Mozilla's **Marionette** automation server (`127.0.0.1:2828`) in privileged `chrome` context so AI coding agents and plugin authors can inspect live XUL/XHTML windows, take screenshots, evaluate UI state, and hot-reload `.xpi` add-ons.

Because `chrome`-context script evaluation carries full application privileges inside the target Zotero process, `zotero-devtools-mcp` enforces three layers of isolation by default:

1. **Loopback-Only Transport (`127.0.0.1`):** Marionette and the Sandbox HTTP server bind strictly to `127.0.0.1` and are never exposed on LAN interfaces.
2. **Air-Gapped Copy-on-Write Dev Sandbox (`~/Zotero-Dev`):**
   - Production `zotero.sqlite` and `profiles.ini` are **never** modified; databases are cloned via SQLite's read-only online backup API (`mode=ro`).
   - Mozilla NSS credential stores (`key4.db`, `logins.json`, `cert9.db`, `cookies.sqlite`, `localAPIKeys.json`) are physically excluded from the sandbox profile.
   - Cloned `zotero.sqlite` `settings`, `syncCache`, and `syncQueue` tables are scrubbed of `account` and `sync` entries, and `prefs.js` is stripped of sync, WebDAV, proxy, and API-key lines.
   - An enforced `user.js` locks `extensions.zotero.sync.autoSync = false`, clears `sync.server.username`, disables cloud/WebDAV storage sync, and moves Zotero's Local HTTP API to `:23129` so Production Zotero (`:23119`) runs side-by-side undisturbed.
3. **Explicit Visual Sandbox Branding:** Every Dev Sandbox window is stamped `[DEV SANDBOX · :23129]` in both the OS window title and top Zotero toolbar (`DEV SANDBOX · :23129 · SYNC OFF`).

## Reporting a Vulnerability

Please report security issues privately via **GitHub Private Vulnerability Reporting** on `https://github.com/Asstrole/zotero-devtools-mcp/security/advisories/new` rather than opening a public issue.
