"""Unit tests verifying Dev Sandbox credential air-gapping and read-only SQLite cloning."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from zotero_devtools_mcp.discovery import ZoteroBinary, ZoteroInstallation
from zotero_devtools_mcp.sandbox import (
    SandboxConfig,
    filter_prefs_js,
    init_or_reset_sandbox,
)


class SandboxAirGapTests(unittest.TestCase):
    def test_filter_prefs_strips_sync_webdav_proxy_and_secrets(self) -> None:
        sample = "\n".join(
            [
                'user_pref("extensions.zotero.sync.server.username", "alice_researcher");',
                'user_pref("extensions.zotero.sync.storage.url", "https://webdav.example.org:8443/zotero");',
                'user_pref("extensions.zotero.httpServer.port", 23119);',
                'user_pref("extensions.zotero.dataDir", "/Users/alice/Zotero");',
                'user_pref("extensions.someaddon.openaiApiKey", "sk-test-secret-value");',
                'user_pref("extensions.better-bibtex.citekeyFormat", "auth.lower + year");',
                'user_pref("intl.accept_languages", "en-US, en");',
            ]
        )
        cleaned, stripped = filter_prefs_js(sample)
        self.assertEqual(stripped, 5)
        self.assertNotIn("alice_researcher", cleaned)
        self.assertNotIn("webdav.example.org", cleaned)
        self.assertNotIn("sk-test-secret-value", cleaned)
        self.assertNotIn("23119", cleaned)
        self.assertIn("extensions.better-bibtex.citekeyFormat", cleaned)
        self.assertIn("intl.accept_languages", cleaned)

    def test_init_sandbox_clones_sqlite_scrubs_accounts_and_excludes_nss_vault(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prod_data = root / "ProdZotero"
            prod_prof = root / "ProdProfile"
            sandbox_root = root / "Zotero-Dev"
            prod_data.mkdir()
            (prod_data / "storage" / "ABCD1234").mkdir(parents=True)
            (prod_data / "storage" / "ABCD1234" / "paper.pdf").write_bytes(b"%PDF-1.4 fake")
            prod_prof.mkdir()
            (prod_prof / "extensions").mkdir()
            (prod_prof / "extensions" / "demo@example.org.xpi").write_bytes(b"PK\x03\x04fake")

            # Sensitive files that MUST NEVER be copied into sandbox/profile
            for secret_file in ("key4.db", "logins.json", "cert9.db", "cookies.sqlite", "localAPIKeys.json"):
                (prod_prof / secret_file).write_text("TOP_SECRET", encoding="utf-8")

            (prod_prof / "prefs.js").write_text(
                'user_pref("extensions.zotero.sync.server.username", "alice");\n'
                'user_pref("extensions.zotero.annotations.noteTemplates.title", "<h1>Note</h1>");\n',
                encoding="utf-8",
            )

            # Build realistic zotero.sqlite with items + sensitive account rows
            db_path = prod_data / "zotero.sqlite"
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE items (itemID INT PRIMARY KEY, key TEXT)")
            conn.execute("INSERT INTO items VALUES (1, 'ABCD1234')")
            conn.execute("CREATE TABLE settings (setting TEXT, key TEXT, value TEXT)")
            conn.execute("INSERT INTO settings VALUES ('account', 'username', 'alice')")
            conn.execute("INSERT INTO settings VALUES ('sync', 'key', 'zotero-secret-key')")
            conn.execute("INSERT INTO settings VALUES ('globalSchema', 'version', '39')")
            conn.commit()
            conn.close()

            inst = ZoteroInstallation(
                binary=ZoteroBinary("native", ("/usr/bin/zotero",), "/usr/bin/zotero"),
                profiles_root=root,
                default_profile_dir=prod_prof,
                data_dir=prod_data,
            )
            # Use closed high ports so test never touches any running instance
            cfg = SandboxConfig(sandbox_root=sandbox_root, marionette_port=39828, http_port=39120)
            res = init_or_reset_sandbox(cfg, install=inst)

            self.assertEqual(res["scrubbedSqliteAccountRows"], 2)
            self.assertIn("demo@example.org.xpi", res["copiedAddons"])
            self.assertTrue((cfg.data_dir / "storage" / "ABCD1234" / "paper.pdf").is_file())

            # Verify NSS secrets excluded
            for secret_file in ("key4.db", "logins.json", "cert9.db", "cookies.sqlite", "localAPIKeys.json"):
                self.assertFalse((cfg.profile_dir / secret_file).exists(), f"{secret_file} leaked!")

            # Verify cloned DB kept items + schema setting, scrubbed sync/account, AND prod DB untouched!
            c_clone = sqlite3.connect(str(cfg.data_dir / "zotero.sqlite"))
            self.assertEqual(c_clone.execute("SELECT COUNT(*) FROM items").fetchone()[0], 1)
            self.assertEqual(
                c_clone.execute("SELECT COUNT(*) FROM settings WHERE setting IN ('account','sync')").fetchone()[0],
                0,
            )
            c_clone.close()

            c_prod = sqlite3.connect(str(db_path))
            self.assertEqual(
                c_prod.execute("SELECT COUNT(*) FROM settings WHERE setting IN ('account','sync')").fetchone()[0],
                2,
            )
            c_prod.close()

            # Verify enforced user.js air-gap rules
            user_js = (cfg.profile_dir / "user.js").read_text(encoding="utf-8")
            self.assertIn('user_pref("extensions.zotero.sync.autoSync", false);', user_js)
            self.assertIn('user_pref("extensions.zotero.httpServer.port", 39120);', user_js)
            self.assertIn('user_pref("marionette.port", 39828);', user_js)
            self.assertIn('user_pref("extensions.sideloadScopes", 15);', user_js)
            self.assertIn('user_pref("extensions.startupScanScopes", 15);', user_js)

            # Verify Marionette bridge .xpi generated, manifest name <= 45 chars (Gecko EXT_NAME_MAX_LEN),
            # and custom xulstore.json preserved across resets
            bridge_xpi = cfg.profile_dir / "extensions" / "zotero-devtools-bridge@aporia-atelier.xpi"
            self.assertTrue(bridge_xpi.is_file())
            with zipfile.ZipFile(bridge_xpi, "r") as zf:
                m = json.loads(zf.read("manifest.json").decode("utf-8"))
                self.assertLessEqual(len(m["name"]), 45)
                self.assertIn("browser-idle-startup-tasks-finished", zf.read("bootstrap.js").decode("utf-8"))
            (cfg.profile_dir / "xulstore.json").write_text('{"monitor":2}', encoding="utf-8")
            init_or_reset_sandbox(cfg, install=inst, metadata_only=True)
            self.assertEqual((cfg.profile_dir / "xulstore.json").read_text(encoding="utf-8"), '{"monitor":2}')

    def test_refuses_sandbox_inside_production_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prod_data = Path(tmp) / "Zotero"
            prod_data.mkdir()
            sqlite3.connect(str(prod_data / "zotero.sqlite")).close()
            inst = ZoteroInstallation(None, None, None, prod_data)
            bad_cfg = SandboxConfig(sandbox_root=prod_data / "nested", marionette_port=39829)
            with self.assertRaises(ValueError):
                init_or_reset_sandbox(bad_cfg, install=inst)

    def test_clones_cleanly_while_source_sqlite_holds_exclusive_lock(self) -> None:
        """Simulate running Zotero Desktop holding PRAGMA locking_mode=EXCLUSIVE + BEGIN EXCLUSIVE."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prod_data = root / "Zotero"
            prod_data.mkdir()
            db_path = prod_data / "zotero.sqlite"
            live_conn = sqlite3.connect(str(db_path))
            live_conn.execute("PRAGMA locking_mode = EXCLUSIVE")
            live_conn.execute("CREATE TABLE items (itemID INT PRIMARY KEY, key TEXT)")
            live_conn.execute("INSERT INTO items VALUES (42, 'LIVEKEY1')")
            live_conn.commit()
            live_conn.execute("BEGIN EXCLUSIVE")
            try:
                inst = ZoteroInstallation(None, None, None, prod_data)
                cfg = SandboxConfig(sandbox_root=root / "Zotero-Dev", marionette_port=39831, http_port=39122)
                res = init_or_reset_sandbox(cfg, install=inst, metadata_only=True)
                self.assertIn("zotero.sqlite", res["clonedDatabases"])
                self.assertLess(res["elapsedMs"], 3000)

                cloned = sqlite3.connect(str(cfg.data_dir / "zotero.sqlite"))
                self.assertEqual(cloned.execute("SELECT key FROM items WHERE itemID=42").fetchone()[0], "LIVEKEY1")
                cloned.close()
            finally:
                live_conn.rollback()
                live_conn.close()


if __name__ == "__main__":
    unittest.main()
