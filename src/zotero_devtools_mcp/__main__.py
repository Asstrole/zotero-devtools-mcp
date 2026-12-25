"""CLI and stdio MCP entry point for `zotero-devtools-mcp`.

Usage:
  zotero-devtools-mcp                        # Run MCP stdio server (default)
  zotero-devtools-mcp sandbox status         # Show sandbox & Marionette status
  zotero-devtools-mcp sandbox init           # Provision/reset air-gapped CoW Dev Sandbox
  zotero-devtools-mcp sandbox launch         # Launch visible Dev Sandbox on :2828 / :23120
  zotero-devtools-mcp sandbox stop           # Gracefully stop Dev Sandbox
  zotero-devtools-mcp eval "<js>"            # Evaluate privileged chrome JS in running Sandbox
  zotero-devtools-mcp screenshot [out.png]   # Capture PNG screenshot of active Zotero window
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .server import ZoteroDevToolsMcpServer
from .tools import ZoteroDevToolsRuntime


def _make_runtime(args: argparse.Namespace) -> ZoteroDevToolsRuntime:
    sandbox_dir = getattr(args, "sandbox_dir", None)
    return ZoteroDevToolsRuntime(
        sandbox_root=Path(sandbox_dir).expanduser().resolve() if sandbox_dir else None,
        marionette_port=int(getattr(args, "marionette_port", 2828)),
        http_port=int(getattr(args, "http_port", 23120)),
    )


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    # Default with no subcommand (or `--stdio`): run MCP stdio server
    if not raw_argv or raw_argv == ["--stdio"]:
        ZoteroDevToolsMcpServer().serve_stdio()
        return 0

    parser = argparse.ArgumentParser(
        prog="zotero-devtools-mcp",
        description="Mozilla Marionette DevTools MCP server & air-gapped CoW Dev Sandbox for Zotero 7-10.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--sandbox-dir", help="Override Dev Sandbox root directory.")
    parser.add_argument("--marionette-port", type=int, default=2828, help="Marionette TCP port (default 2828).")
    parser.add_argument("--http-port", type=int, default=23129, help="Sandbox Zotero Local HTTP port (default 23129).")

    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="Run stdio MCP JSON-RPC server.")

    sb = sub.add_parser("sandbox", help="Manage the air-gapped Zotero Dev Sandbox.")
    sb_sub = sb.add_subparsers(dest="sandbox_action", required=True)
    sb_sub.add_parser("status", help="Show sandbox and Marionette status.")

    sb_init = sb_sub.add_parser("init", help="Create or reset the air-gapped Dev Sandbox from production Zotero.")
    sb_init.add_parser if False else None
    sb_init.add_argument("--metadata-only", action="store_true", help="Skip cloning storage/ PDF attachments.")
    sb_init.add_argument("--no-extensions", action="store_true", help="Start without copying installed .xpi add-ons.")
    sb_init.add_argument("--relaunch", action="store_true", help="Launch Dev Sandbox immediately after reset.")

    sb_reset = sb_sub.add_parser("reset", help="Alias for `sandbox init` — reset Dev Sandbox back to clean snapshot.")
    sb_reset.add_argument("--metadata-only", action="store_true", help="Skip cloning storage/ PDF attachments.")
    sb_reset.add_argument("--no-extensions", action="store_true", help="Start without copying installed .xpi add-ons.")
    sb_reset.add_argument("--relaunch", action="store_true", help="Launch Dev Sandbox immediately after reset.")

    sb_launch = sb_sub.add_parser("launch", help="Launch the Zotero Dev Sandbox with Marionette enabled.")
    sb_launch.add_argument("--headless", action="store_true", help="Run headless without GUI window.")
    sb_launch.add_argument("--wait", type=float, default=30.0, help="Seconds to wait for Marionette port.")

    sb_sub.add_parser("stop", help="Gracefully stop the running Zotero Dev Sandbox.")

    ev = sub.add_parser("eval", help="Evaluate privileged chrome JavaScript inside the running Dev Sandbox.")
    ev.add_argument("script", help="JavaScript body (supports `await` and `return`).")
    ev.add_argument("--context", choices=["chrome", "content"], default="chrome")

    sh = sub.add_parser("screenshot", help="Capture a PNG screenshot of the active Zotero window.")
    sh.add_argument("output", nargs="?", default="", help="Optional output PNG file path.")
    sh.add_argument("--selector", default="", help="Optional CSS selector.")

    sub.add_parser("windows", help="List open Zotero chrome windows and tabs.")
    sub.add_parser("addons", help="List installed Zotero add-ons in the Dev Sandbox.")

    ix = sub.add_parser("install-xpi", help="Hot-install or reload a built .xpi in the running Dev Sandbox.")
    ix.add_argument("xpi_path", help="Path to .xpi file.")

    ns = parser.parse_args(raw_argv)

    if ns.cmd in (None, "serve"):
        ZoteroDevToolsMcpServer(_make_runtime(ns)).serve_stdio()
        return 0

    rt = _make_runtime(ns)
    try:
        if ns.cmd == "sandbox":
            act = ns.sandbox_action
            if act == "status":
                out = rt.tool_status({})
            elif act in ("init", "reset"):
                out = rt.tool_init_or_reset_sandbox(
                    {
                        "metadataOnly": ns.metadata_only,
                        "includeExtensions": not ns.no_extensions,
                        "relaunch": ns.relaunch,
                    }
                )
            elif act == "launch":
                out = rt.tool_launch_sandbox({"headless": ns.headless, "waitSeconds": ns.wait})
            elif act == "stop":
                out = rt.tool_stop_sandbox({})
            else:
                parser.error(f"Unknown sandbox action {act}")
                return 2
        elif ns.cmd == "eval":
            out = rt.tool_evaluate_script({"script": ns.script, "context": ns.context})
        elif ns.cmd == "screenshot":
            out = rt.tool_take_screenshot(
                {"filePath": ns.output, "selector": ns.selector, "inlineImage": False}
            )
        elif ns.cmd == "windows":
            out = rt.tool_list_windows({})
        elif ns.cmd == "addons":
            out = rt.tool_list_addons({})
        elif ns.cmd == "install-xpi":
            out = rt.tool_install_xpi({"xpiPath": ns.xpi_path})
        else:
            parser.error(f"Unknown command {ns.cmd}")
            return 2
    finally:
        rt.client.close()

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
