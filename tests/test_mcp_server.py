"""Unit tests for the JSON-RPC 2.0 MCP server interface."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from zotero_devtools_mcp.server import ZoteroDevToolsMcpServer
from zotero_devtools_mcp.tools import ZoteroDevToolsRuntime


class McpServerTests(unittest.TestCase):
    def test_initialize_tools_list_and_status_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = ZoteroDevToolsRuntime(
                sandbox_root=Path(tmp) / "Zotero-Dev",
                marionette_port=39830,
                http_port=39121,
            )
            srv = ZoteroDevToolsMcpServer(rt)

            init_resp = srv.handle_request(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
            )
            assert init_resp is not None
            self.assertEqual(init_resp["result"]["serverInfo"]["name"], "zotero-devtools")

            list_resp = srv.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            assert list_resp is not None
            tool_names = {t["name"] for t in list_resp["result"]["tools"]}
            for expected in (
                "status",
                "init_or_reset_sandbox",
                "launch_sandbox",
                "stop_sandbox",
                "list_windows",
                "select_window",
                "take_screenshot",
                "take_snapshot",
                "evaluate_script",
                "click",
                "fill",
                "press_key",
                "emulate_theme",
                "get_console_messages",
                "list_addons",
                "install_xpi",
            ):
                self.assertIn(expected, tool_names)

            call_resp = srv.handle_request(
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "status", "arguments": {}}}
            )
            assert call_resp is not None
            self.assertFalse(call_resp["result"]["isError"])
            payload = json.loads(call_resp["result"]["content"][0]["text"])
            self.assertFalse(payload["marionetteListening"])
            self.assertEqual(payload["sandboxHttpPort"], 39121)


if __name__ == "__main__":
    unittest.main()
