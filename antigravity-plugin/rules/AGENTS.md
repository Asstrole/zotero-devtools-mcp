# Zotero DevTools Sandbox & Marionette Safety Rules

- Always run `zotero-devtools` live UI automation, `.xpi` experimental hot-staging, and destructive test mutations against the air-gapped **Zotero Dev Sandbox** (`~/Zotero-Dev`, HTTP Local API `:23129`, Marionette `127.0.0.1:2828`) — never attach Marionette to the user's daily-driver Production Zotero profile (`:23119`) unless the user explicitly asks to debug their live production window.
- Never copy NSS credential files (`key4.db`, `logins.json`, `cert9.db`, `localAPIKeys.json`) or re-enable Zotero Cloud / WebDAV sync inside `~/Zotero-Dev/profile`.
- Remember that `zotero` MCP tools (`zotero_zotero`) query the user's real Production Zotero library on `:23119` for scholarly research, whereas `zotero-devtools` drives the air-gapped `~/Zotero-Dev` UI sandbox on `:2828` / `:23129` for plugin engineering and live UI testing.
