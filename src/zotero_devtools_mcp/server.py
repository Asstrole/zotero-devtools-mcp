"""Stdio MCP JSON-RPC 2.0 server for `zotero-devtools-mcp` (zero third-party dependencies).

Compatible with Google Antigravity, Claude Code, Claude Desktop, Cursor, Windsurf,
VS Code Copilot MCP, and Gemini CLI.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from . import __version__
from .marionette import MarionetteError
from .tools import ZoteroDevToolsRuntime

STR = {"type": "string"}
INT = {"type": "integer"}
NUM = {"type": "number"}
BOOL = {"type": "boolean"}


def _schema(props: dict[str, Any], required: Optional[list[str]] = None) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        out["required"] = required
    return out


def build_tool_registry(
    rt: ZoteroDevToolsRuntime,
) -> dict[str, tuple[Callable[[dict[str, Any]], Any], str, dict[str, Any], bool]]:
    return {
        "status": (
            rt.tool_status,
            "Check status of the air-gapped Zotero Dev Sandbox, Marionette connection (:2828), "
            "isolated Sandbox Local API (:23120), Production Zotero (:23119), and active window.",
            _schema({}),
            True,
        ),
        "init_or_reset_sandbox": (
            rt.tool_init_or_reset_sandbox,
            "Provision or reset the air-gapped Zotero Dev Sandbox from the user's Zotero library "
            "using atomic read-only SQLite online backup + Copy-on-Write reflinks (Btrfs/XFS/APFS). "
            "Strips all Cloud/WebDAV sync credentials and binds an isolated HTTP port (:23120).",
            _schema(
                {
                    "metadataOnly": {
                        **BOOL,
                        "description": "Skip cloning storage/ PDF attachments (useful on non-CoW filesystems).",
                    },
                    "includeExtensions": {
                        **BOOL,
                        "description": "Copy installed .xpi add-ons into the Dev Sandbox (default true).",
                    },
                    "relaunch": {
                        **BOOL,
                        "description": "Automatically launch the Dev Sandbox after resetting.",
                    },
                    "headless": {
                        **BOOL,
                        "description": "When relaunch=true, run headless instead of a visible desktop window.",
                    },
                }
            ),
            False,
        ),
        "launch_sandbox": (
            rt.tool_launch_sandbox,
            "Launch the visible (or headless) air-gapped Zotero Dev Sandbox alongside Production "
            "Zotero with Mozilla Marionette enabled on 127.0.0.1:2828.",
            _schema(
                {
                    "headless": {
                        **BOOL,
                        "description": "Run without a visible GUI window (default false so the user can watch live).",
                    },
                    "waitSeconds": {
                        **NUM,
                        "description": "Seconds to wait for Marionette handshake (default 30).",
                    },
                    "remoteDebuggingPort": {
                        **INT,
                        "description": "Optional Firefox Remote Agent / BiDi port to enable alongside Marionette.",
                    },
                }
            ),
            False,
        ),
        "stop_sandbox": (
            rt.tool_stop_sandbox,
            "Gracefully quit the running Zotero Dev Sandbox without affecting Production Zotero.",
            _schema({}),
            False,
        ),
        "list_windows": (
            rt.tool_list_windows,
            "List all open Zotero chrome windows (main Zotero window + standalone .xhtml plugin "
            "dialogs + Preferences) and open Zotero Reader tabs.",
            _schema({}),
            True,
        ),
        "select_window": (
            rt.tool_select_window,
            "Target a specific open Zotero chrome window (by index, handle, urlContains, or "
            "titleContains) and optionally select a Zotero tabId.",
            _schema(
                {
                    "index": {**INT, "description": "Zero-based window index from list_windows."},
                    "handle": {**STR, "description": "Chrome window handle from list_windows."},
                    "urlContains": {
                        **STR,
                        "description": "Case-insensitive URL substring (e.g. 'command-center.xhtml').",
                    },
                    "titleContains": {
                        **STR,
                        "description": "Case-insensitive window title substring.",
                    },
                    "tabId": {
                        **STR,
                        "description": "Optional Zotero_Tabs tab ID to activate inside the window.",
                    },
                    "focus": {**BOOL, "description": "Bring window to foreground (default false to avoid stealing focus on multi-monitor setups)."},
                }
            ),
            False,
        ),
        "take_screenshot": (
            rt.tool_take_screenshot,
            "Capture a live PNG screenshot of the active Zotero window or a CSS-selected element "
            "(XUL/XHTML/SVG), saving to disk and returning the rendered image.",
            _schema(
                {
                    "selector": {
                        **STR,
                        "description": "Optional CSS selector to screenshot a single element/card.",
                    },
                    "filePath": {
                        **STR,
                        "description": "Optional output PNG path. Omit to save in temp screenshot dir.",
                    },
                    "full": {**BOOL, "description": "Capture full scrollable document (default false)."},
                    "inlineImage": {
                        **BOOL,
                        "description": "Include base64 MCP image block in tool response (default true).",
                    },
                    "context": {
                        **STR,
                        "enum": ["chrome", "content"],
                        "description": "Gecko context ('chrome' default for Zotero UI; 'content' for browser frames).",
                    },
                }
            ),
            True,
        ),
        "take_snapshot": (
            rt.tool_take_snapshot,
            "Capture a structured DOM, accessibility, and bounding-box snapshot of the active "
            "Zotero window or rootSelector.",
            _schema(
                {
                    "rootSelector": {**STR, "description": "Optional CSS selector to scope snapshot."},
                    "maxNodes": {**INT, "description": "Maximum nodes to return (default 250)."},
                    "includeHidden": {**BOOL, "description": "Include display:none/0x0 nodes (default false)."},
                    "context": {**STR, "enum": ["chrome", "content"]},
                }
            ),
            True,
        ),
        "evaluate_script": (
            rt.tool_evaluate_script,
            "Execute JavaScript (supports top-level `await` and `return`) inside Zotero's privileged "
            "`chrome` context (full access to `Zotero`, `ZoteroPane`, `Services`, `window`, `document`) "
            "or `content` context.",
            _schema(
                {
                    "script": {
                        **STR,
                        "description": "JS function body (e.g. `const items = await ZoteroPane.getSelectedItems(); return items.length;`).",
                    },
                    "args": {
                        "type": "array",
                        "description": "Optional JSON arguments passed as `args` array.",
                    },
                    "context": {**STR, "enum": ["chrome", "content"]},
                    "timeoutMs": {**INT, "description": "Async script timeout in ms (default 20000)."},
                },
                required=["script"],
            ),
            False,
        ),
        "click": (
            rt.tool_click,
            "Click (or right-click / double-click) a XUL or HTML element by CSS selector in the "
            "active Zotero window.",
            _schema(
                {
                    "selector": {**STR, "description": "CSS selector of element to click."},
                    "button": {**INT, "description": "0=left (default), 1=middle, 2=right/contextmenu."},
                    "doubleClick": {**BOOL, "description": "Dispatch dblclick after click."},
                    "context": {**STR, "enum": ["chrome", "content"]},
                },
                required=["selector"],
            ),
            False,
        ),
        "fill": (
            rt.tool_fill,
            "Fill text into an HTML input/textarea/select or XUL search-textbox in Zotero and "
            "fire input/change events.",
            _schema(
                {
                    "selector": {**STR, "description": "CSS selector of input control."},
                    "value": {**STR, "description": "Value to set."},
                    "pressEnter": {**BOOL, "description": "Dispatch Enter key after filling."},
                    "context": {**STR, "enum": ["chrome", "content"]},
                },
                required=["selector", "value"],
            ),
            False,
        ),
        "press_key": (
            rt.tool_press_key,
            "Dispatch a keyboard event (e.g. 'Escape', 'Enter', 'F4', 'ArrowDown') in Zotero.",
            _schema(
                {
                    "key": {**STR, "description": "KeyboardEvent.key name (e.g. 'Escape')."},
                    "selector": {**STR, "description": "Optional CSS selector target (defaults to activeElement)."},
                    "ctrlKey": BOOL,
                    "shiftKey": BOOL,
                    "altKey": BOOL,
                    "metaKey": BOOL,
                    "context": {**STR, "enum": ["chrome", "content"]},
                },
                required=["key"],
            ),
            False,
        ),
        "emulate_theme": (
            rt.tool_emulate_theme,
            "Live-toggle Zotero 7-11 between 'dark', 'light', and 'system' color schemes.",
            _schema(
                {
                    "colorScheme": {
                        **STR,
                        "enum": ["dark", "light", "system"],
                        "description": "Target color scheme.",
                    }
                },
                required=["colorScheme"],
            ),
            False,
        ),
        "get_console_messages": (
            rt.tool_get_console_messages,
            "Read Gecko `Services.console` errors/warnings and `Zotero.getErrors()`.",
            _schema(
                {
                    "limit": {**INT, "description": "Max recent messages (default 60)."},
                    "onlyErrors": {**BOOL, "description": "Exclude warnings/info (default false)."},
                    "contains": {**STR, "description": "Case-insensitive filter substring."},
                    "clear": {**BOOL, "description": "Clear Gecko console buffer after reading."},
                }
            ),
            True,
        ),
        "list_addons": (
            rt.tool_list_addons,
            "List installed Zotero 7-11 bootstrapped add-ons (`AddonManager`) and registered suite plugins.",
            _schema({}),
            True,
        ),
        "install_xpi": (
            rt.tool_install_xpi,
            "Hot-install or reload a built `.xpi` add-on directly inside the running Zotero Dev Sandbox.",
            _schema(
                {"xpiPath": {**STR, "description": "Path to the built .xpi file."}},
                required=["xpiPath"],
            ),
            False,
        ),
    }


class ZoteroDevToolsMcpServer:
    """JSON-RPC 2.0 stdio MCP server supporting newline-delimited JSON-RPC."""

    def __init__(self, runtime: Optional[ZoteroDevToolsRuntime] = None):
        sandbox_env = os.environ.get("ZOTERO_DEVTOOLS_SANDBOX_DIR", "").strip()
        port_env = int(os.environ.get("ZOTERO_DEVTOOLS_MARIONETTE_PORT", "2828"))
        http_env = int(os.environ.get("ZOTERO_DEVTOOLS_HTTP_PORT", "23129"))
        self.runtime = runtime or ZoteroDevToolsRuntime(
            sandbox_root=Path(sandbox_env).expanduser().resolve() if sandbox_env else None,
            marionette_port=port_env,
            http_port=http_env,
        )
        self.tools = build_tool_registry(self.runtime)

    def list_tools_payload(self) -> list[dict[str, Any]]:
        out = []
        for name, (_, desc, schema, ro) in self.tools.items():
            out.append(
                {
                    "name": name,
                    "description": desc,
                    "inputSchema": schema,
                    "annotations": {
                        "readOnlyHint": ro,
                        "destructiveHint": False,
                        "openWorldHint": False,
                    },
                }
            )
        return out

    def handle_request(self, req: dict[str, Any]) -> Optional[dict[str, Any]]:
        method = req.get("method")
        rid = req.get("id")
        if rid is None:
            return None  # JSON-RPC notification

        try:
            if method == "initialize":
                pv = (req.get("params") or {}).get("protocolVersion") or "2025-06-18"
                result: dict[str, Any] = {
                    "protocolVersion": pv,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "zotero-devtools", "version": __version__},
                    "instructions": (
                        "Live Mozilla Marionette DevTools bridge for Zotero 7-11. Always operate "
                        "against the air-gapped Dev Sandbox (`launch_sandbox` / `status`), which "
                        "disables Cloud/WebDAV sync and isolates HTTP Local API on :23120."
                    ),
                }
                return {"jsonrpc": "2.0", "id": rid, "result": result}

            if method == "ping":
                return {"jsonrpc": "2.0", "id": rid, "result": {}}

            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": rid, "result": {"tools": self.list_tools_payload()}}

            if method == "tools/call":
                params = req.get("params") or {}
                tname = params.get("name")
                if tname not in self.tools:
                    return {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "error": {"code": -32602, "message": f"Unknown tool: {tname}"},
                    }
                fn = self.tools[tname][0]
                try:
                    raw_out = fn(params.get("arguments") or {})
                    content: list[dict[str, Any]] = []
                    if isinstance(raw_out, dict) and "_inlinePngBase64" in raw_out:
                        b64 = raw_out.pop("_inlinePngBase64")
                        content.append(
                            {
                                "type": "text",
                                "text": json.dumps(raw_out, ensure_ascii=False, indent=2),
                            }
                        )
                        content.append(
                            {"type": "image", "data": b64, "mimeType": "image/png"}
                        )
                    else:
                        text = (
                            raw_out
                            if isinstance(raw_out, str)
                            else json.dumps(raw_out, ensure_ascii=False, indent=2)
                        )
                        content.append({"type": "text", "text": text})
                    return {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {"content": content, "isError": False},
                    }
                except (MarionetteError, ValueError, FileNotFoundError, RuntimeError, KeyError) as exc:
                    return {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {
                            "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                            "isError": True,
                        },
                    }

            if method in ("resources/list", "prompts/list"):
                key = method.split("/")[0]
                return {"jsonrpc": "2.0", "id": rid, "result": {key: []}}

            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"},
            }

    def serve_stdio(self) -> None:
        for line in sys.stdin:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                sys.stdout.write(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32700, "message": "Parse error"},
                        }
                    )
                    + "\n"
                )
                sys.stdout.flush()
                continue

            batch = parsed if isinstance(parsed, list) else [parsed]
            for item in batch:
                if not isinstance(item, dict):
                    continue
                resp = self.handle_request(item)
                if resp is not None:
                    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
