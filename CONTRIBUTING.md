# Contributing to `zotero-devtools-mcp`

Contributions fixing cross-platform Zotero discovery edge cases (Linux Flatpak/Snap/native, macOS APFS, Windows), Gecko/Marionette protocol updates across Zotero 7–10, and MCP client compatibility are welcome.

## Design Constraints

1. **Zero Third-Party Runtime Dependencies:** Keep `src/zotero_devtools_mcp/` pure Python 3.10+ standard library (`socket`, `sqlite3`, `json`, `subprocess`, `configparser`, `urllib`) so any user or AI agent can run `python3 -m zotero_devtools_mcp` immediately without virtualenv compilation issues.
2. **Production Library Safety First:** Never mutate the user's default Zotero profile, `profiles.ini`, or `~/Zotero` data directory. Always open source SQLite databases with `?mode=ro` and keep all credential air-gap exclusions tested in `tests/test_sandbox_airgap.py`.
3. **Run Tests Locally:**
   ```bash
   PYTHONPATH=src python3 -m unittest discover -s tests -v
   ```
