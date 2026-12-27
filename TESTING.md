# Testing & Verification (`zotero-devtools-mcp`)

`zotero-devtools-mcp` separates offline deterministic protocol/air-gap unit tests from live Gecko/Zotero UI verification so CI runs cleanly on Linux, macOS, and Windows without requiring a GUI display server.

## 1. Offline Deterministic Unit Tests (`Python 3.10+ stdlib`)

Run the full unit test suite with zero external packages:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

### What Is Covered Offline
- **`tests/test_marionette_protocol.py`:** Starts an in-process loopback TCP mock implementing Mozilla Marionette Protocol v3 (`<utf8_byte_len>:<json>`) to verify handshake parsing, multi-byte UTF-8 byte-length framing (em-dashes, emoji, CJK), `Marionette:SetContext("chrome")`, `WebDriver:GetWindowHandles`, PNG screenshot decoding, error propagation, `WebDriver:DeleteSession` teardown, and automatic socket reconnection on dropped connections.
- **`tests/test_sandbox_airgap.py`:** Creates temporary Zotero data and profile fixtures to verify:
  - Cloning `zotero.sqlite` while a live connection holds `PRAGMA locking_mode = EXCLUSIVE` + `BEGIN EXCLUSIVE` (matching a running Zotero Desktop instance).
  - Scrubbing `account` and `sync` rows from the cloned `zotero.sqlite` `settings` table while leaving the source database untouched.
  - Physical exclusion of Mozilla NSS credential stores (`key4.db`, `logins.json`, `cert9.db`, `cookies.sqlite`, `localAPIKeys.json`).
  - Stripping sync, WebDAV, proxy, server port, and API-key lines from `prefs.js`.
  - Generation of enforced `user.js` rules (`sync.autoSync = false`, isolated HTTP port, `sideloadScopes = 15`) and the schema-valid (`name <= 45` chars, HTTPS `update_url`) `zotero-devtools-bridge@aporia-atelier.xpi`.
  - Multi-monitor `xulstore.json` preservation across `sandbox reset` and refusal to initialize a sandbox inside a production Zotero directory.
- **`tests/test_mcp_server.py`:** End-to-end JSON-RPC 2.0 `initialize`, `tools/list` (`16` tools), and `tools/call` schema/dispatch checks.

## 2. Live Zotero 7–11 Desktop Verification

On a workstation with Zotero 7–11 installed:

```bash
zotero-devtools-mcp sandbox init
zotero-devtools-mcp sandbox launch
zotero-devtools-mcp sandbox status
zotero-devtools-mcp windows
zotero-devtools-mcp addons
zotero-devtools-mcp screenshot ./zotero-dev-smoke.png
zotero-devtools-mcp sandbox stop
```

## 3. Public Beta Scope Notes
- `take_screenshot` captures Gecko-rendered XUL/XHTML window frames (`WebDriver:TakeScreenshot` in `chrome` or `content` context); native OS file-picker dialogs spawned outside Gecko's compositor are not captured.
- Copy-on-Write instant `storage/` attachment cloning requires a CoW-capable filesystem (Linux Btrfs/XFS, macOS APFS). On ext4 or NTFS with very large PDF libraries, pass `--metadata-only` (`metadataOnly: true`) to clone `zotero.sqlite` + `fulltext.sqlite` without duplicating `storage/` files.
