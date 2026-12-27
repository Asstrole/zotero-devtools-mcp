"""Chrome-DevTools-equivalent MCP tools for live Zotero 7-11 UI inspection & automation.

Every tool runs over Mozilla Marionette (`127.0.0.1:2828` by default) against the
air-gapped Zotero Dev Sandbox so AI coding agents and developers can watch and interact
with live Zotero XUL/XHTML windows, Item-Panes, PDF Reader tabs, context menus, and CSS
themes in real time.
"""

from __future__ import annotations

import base64
import json
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from .marionette import MarionetteClient, MarionetteError
from .sandbox import (
    SandboxConfig,
    default_sandbox_root,
    init_or_reset_sandbox,
    launch_sandbox,
    sandbox_status,
    stop_sandbox,
)

# Injected non-destructively into the main Zotero Dev Sandbox window so the human user
# can always visually distinguish the Dev Sandbox from Production Zotero at a glance.
_STAMP_SANDBOX_BADGE_JS = r"""
const httpPort = arguments[0];
try {
  const prefix = `[DEV SANDBOX · :${httpPort}] `;
  if (document.title && !document.title.startsWith("[DEV SANDBOX")) {
    document.title = prefix + document.title;
  }
  if (!document.getElementById("zdt-sandbox-pill")) {
    const host =
      document.getElementById("zotero-tb-search")?.parentElement ||
      document.getElementById("zotero-items-toolbar") ||
      document.querySelector("toolbar") ||
      document.documentElement;
    if (host) {
      const ns = "http://www.w3.org/1999/xhtml";
      const badge = document.createElementNS
        ? document.createElementNS(ns, "span")
        : document.createElement("span");
      badge.id = "zdt-sandbox-pill";
      badge.textContent = `DEV SANDBOX · :${httpPort} · SYNC OFF`;
      badge.setAttribute(
        "style",
        "display:inline-flex;align-items:center;padding:2px 8px;margin:0 6px;" +
        "border-radius:999px;font:700 10px/1.3 monospace;letter-spacing:0.04em;" +
        "background:#065f46;color:#ecfdf5;border:1px solid #34d399;flex-shrink:0;" +
        "pointer-events:none;user-select:none;"
      );
      host.appendChild(badge);
    }
  }
} catch (e) {}
return document.title || "";
"""


class ZoteroDevToolsRuntime:
    """Stateful controller holding the Marionette client and Sandbox configuration."""

    def __init__(
        self,
        sandbox_root: Optional[Path] = None,
        marionette_host: str = "127.0.0.1",
        marionette_port: int = 2828,
        http_port: int = 23129,
    ):
        self.cfg = SandboxConfig(
            sandbox_root=sandbox_root or default_sandbox_root(),
            marionette_port=int(marionette_port),
            http_port=int(http_port),
        )
        self.client = MarionetteClient(host=marionette_host, port=self.cfg.marionette_port)

    def _stamp_badge(self) -> None:
        try:
            self.client.execute_script(
                _STAMP_SANDBOX_BADGE_JS, [self.cfg.http_port], context="chrome"
            )
        except Exception:
            pass

    # ------------------------------------------------------------------ Sandbox Tools
    def tool_status(self, _args: dict[str, Any]) -> dict[str, Any]:
        st = sandbox_status(self.cfg)
        if st["marionetteListening"]:
            try:
                self._stamp_badge()
                info = self.client.execute_script(
                    r"""
                    const Z = typeof Zotero !== "undefined" ? Zotero : null;
                    return {
                      zoteroVersion: Z ? Z.version : null,
                      platform: Z ? Z.platform : navigator.platform,
                      dataDir: Z && Z.DataDirectory ? Z.DataDirectory.dir : null,
                      syncEnabled: Services.prefs.getBoolPref("extensions.zotero.sync.autoSync", false),
                      syncUser: Services.prefs.getCharPref("extensions.zotero.sync.server.username", ""),
                      httpPort: Services.prefs.getIntPref("extensions.zotero.httpServer.port", 0),
                      activeWindowTitle: document.title,
                      activeWindowUrl: location.href,
                    };
                    """,
                    context="chrome",
                )
                st["liveZotero"] = info
            except Exception as exc:
                st["liveZoteroError"] = str(exc)
        return st

    def tool_init_or_reset_sandbox(self, args: dict[str, Any]) -> dict[str, Any]:
        self.client.close()
        metadata_only = bool(args.get("metadataOnly", False))
        include_extensions = bool(args.get("includeExtensions", True))
        relaunch = bool(args.get("relaunch", False))
        res = init_or_reset_sandbox(
            self.cfg,
            metadata_only=metadata_only,
            include_extensions=include_extensions,
        )
        if relaunch:
            res["launch"] = self.tool_launch_sandbox(
                {"headless": bool(args.get("headless", False))}
            )
        return res

    def tool_launch_sandbox(self, args: dict[str, Any]) -> dict[str, Any]:
        headless = bool(args.get("headless", False))
        wait_seconds = float(args.get("waitSeconds", 30.0))
        remote_port = args.get("remoteDebuggingPort")
        res = launch_sandbox(
            self.cfg,
            headless=headless,
            wait_seconds=wait_seconds,
            remote_debugging_port=int(remote_port) if remote_port else None,
        )
        # Wait until Zotero's schema/UI finishes booting
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            try:
                ready = self.client.execute_script(
                    r"""
                    if (typeof Zotero !== "undefined" && Zotero.uiReadyPromise) {
                      return true;
                    }
                    return document.readyState === "complete";
                    """,
                    context="chrome",
                )
                if ready:
                    break
            except Exception:
                pass
            time.sleep(0.35)
        self._stamp_badge()
        return res

    def tool_stop_sandbox(self, _args: dict[str, Any]) -> dict[str, Any]:
        def _quit() -> None:
            quick = MarionetteClient(
                host=self.client.host, port=self.cfg.marionette_port, timeout=1.5
            )
            try:
                quick.execute_script(
                    "Services.startup.quit(Ci.nsIAppStartup.eAttemptQuit);",
                    context="chrome",
                )
            finally:
                quick.close()

        res = stop_sandbox(self.cfg, marionette_quit_fn=_quit)
        self.client.close()
        return res

    # ------------------------------------------------------------------ Window & Tab Tools
    def tool_list_windows(self, _args: dict[str, Any]) -> dict[str, Any]:
        """List all open Gecko chrome windows (main Zotero pane + .xhtml plugin dialogs) & Reader tabs."""
        handles = self.client.get_chrome_window_handles()
        current_info = self.client.execute_script(
            "return { href: location.href, title: document.title };",
            context="chrome",
        )
        windows = self.client.execute_script(
            r"""
            const out = [];
            const activeWin = Services.wm.getMostRecentWindow(null);
            const en = Services.wm.getEnumerator(null);
            let idx = 0;
            while (en.hasMoreElements()) {
              const w = en.getNext();
              const doc = w.document;
              const tabs = [];
              if (w.Zotero_Tabs && Array.isArray(w.Zotero_Tabs._tabs)) {
                for (const t of w.Zotero_Tabs._tabs) {
                  tabs.push({
                    id: t.id,
                    type: t.type,
                    title: t.title,
                    selected: w.Zotero_Tabs.selectedID === t.id,
                  });
                }
              }
              out.push({
                index: idx++,
                windowType: doc.documentElement ? doc.documentElement.getAttribute("windowtype") : null,
                title: doc.title || "",
                url: w.location ? w.location.href : "",
                width: w.innerWidth,
                height: w.innerHeight,
                focused: w === activeWin,
                tabs,
              });
            }
            return out;
            """,
            context="chrome",
        )
        # Pair Marionette chrome window handles with enumerated windows
        for i, h in enumerate(handles):
            if isinstance(windows, list) and i < len(windows):
                windows[i]["handle"] = h
        return {
            "chromeWindowHandles": handles,
            "currentTarget": current_info,
            "windows": windows,
        }

    def tool_select_window(self, args: dict[str, Any]) -> dict[str, Any]:
        """Switch Marionette's active chrome window by handle, index, URL substring, or title substring."""
        handle = args.get("handle")
        index = args.get("index")
        url_match = str(args.get("urlContains") or "").strip().lower()
        title_match = str(args.get("titleContains") or "").strip().lower()
        tab_id = str(args.get("tabId") or "").strip()

        handles = self.client.get_chrome_window_handles()
        if not handles:
            raise MarionetteError("No open Zotero chrome windows found")

        chosen_handle: Optional[str] = None
        if handle:
            chosen_handle = str(handle)
        elif index is not None:
            idx = int(index)
            if idx < 0 or idx >= len(handles):
                raise ValueError(f"Window index {idx} out of range (0..{len(handles) - 1})")
            chosen_handle = handles[idx]
        elif url_match or title_match:
            for h in handles:
                self.client.switch_to_chrome_window(h)
                meta = self.client.execute_script(
                    "return { url: location.href || '', title: document.title || '' };",
                    context="chrome",
                )
                u = str(meta.get("url", "")).lower()
                t = str(meta.get("title", "")).lower()
                if (url_match and url_match in u) or (title_match and title_match in t):
                    chosen_handle = h
                    break
            if not chosen_handle:
                raise ValueError(
                    f"No Zotero window matched urlContains={url_match!r} titleContains={title_match!r}"
                )
        else:
            chosen_handle = handles[0]

        self.client.switch_to_chrome_window(chosen_handle)

        if tab_id:
            self.client.execute_script(
                "if (window.Zotero_Tabs) { window.Zotero_Tabs.select(arguments[0]); }",
                [tab_id],
                context="chrome",
            )

        if bool(args.get("focus", False)):
            self.client.execute_script("window.focus();", context="chrome")

        return self.client.execute_script(
            "return { handle: arguments[0], title: document.title, url: location.href, width: innerWidth, height: innerHeight };",
            [chosen_handle],
            context="chrome",
        )

    # ------------------------------------------------------------------ Screenshot & DOM Snapshot
    def tool_take_screenshot(self, args: dict[str, Any]) -> dict[str, Any]:
        """Capture PNG screenshot of active Zotero window or CSS-selected element."""
        selector = str(args.get("selector") or "").strip()
        context = str(args.get("context") or "chrome")
        full = bool(args.get("full", False))
        file_path_arg = str(args.get("filePath") or "").strip()
        return_inline_image = bool(args.get("inlineImage", True))

        elem_id: Optional[str] = None
        if selector:
            elem_id = self.client.find_element(selector, "css selector", context=context)

        png_bytes = self.client.take_screenshot_bytes(
            element_id=elem_id, full=full, context=context
        )

        if file_path_arg:
            out_path = Path(file_path_arg).expanduser().resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            shot_dir = Path(tempfile.gettempdir()) / "zotero-devtools-screenshots"
            shot_dir.mkdir(parents=True, exist_ok=True)
            out_path = shot_dir / f"zotero_{int(time.time() * 1000)}.png"

        out_path.write_bytes(png_bytes)

        # Parse PNG IHDR width/height (bytes 16..24)
        width = height = 0
        if len(png_bytes) >= 24 and png_bytes[:8] == b"\x89PNG\r\n\x1a\n":
            width = int.from_bytes(png_bytes[16:20], "big")
            height = int.from_bytes(png_bytes[20:24], "big")

        payload: dict[str, Any] = {
            "filePath": str(out_path),
            "bytes": len(png_bytes),
            "width": width,
            "height": height,
            "selector": selector or None,
        }
        if return_inline_image:
            payload["_inlinePngBase64"] = base64.b64encode(png_bytes).decode("ascii")
        return payload

    def tool_take_snapshot(self, args: dict[str, Any]) -> dict[str, Any]:
        """Return a structured DOM / accessibility tree snapshot of the active Zotero window."""
        root_selector = str(args.get("rootSelector") or "").strip()
        max_nodes = int(args.get("maxNodes", 250))
        include_hidden = bool(args.get("includeHidden", False))
        context = str(args.get("context") or "chrome")

        return self.client.execute_script(
            r"""
            const [rootSel, maxNodes, includeHidden] = arguments;
            const root = rootSel ? document.querySelector(rootSel) : document.documentElement;
            if (!root) return { error: `Selector not found: ${rootSel}` };

            const INTERACTIVE = new Set([
              "button", "toolbarbutton", "menuitem", "menu", "tab", "checkbox",
              "radio", "textbox", "input", "select", "textarea", "a", "summary",
              "search-textbox", "menulist", "richlistitem", "treecol"
            ]);
            const nodes = [];
            const walk = (el, depth) => {
              if (!el || nodes.length >= maxNodes || el.nodeType !== 1) return;
              const tag = (el.localName || el.tagName || "").toLowerCase();
              const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : { x: 0, y: 0, width: 0, height: 0 };
              const cs = window.getComputedStyle ? window.getComputedStyle(el) : null;
              const visible = !cs || (cs.display !== "none" && cs.visibility !== "hidden" && (rect.width > 0 || rect.height > 0));
              if (!visible && !includeHidden) return;

              const role = el.getAttribute("role") || "";
              const id = el.id || "";
              const cls = typeof el.className === "string" ? el.className.trim().split(/\s+/).slice(0, 4).join(".") : "";
              const label = (
                el.getAttribute("aria-label") ||
                el.getAttribute("label") ||
                el.getAttribute("tooltiptext") ||
                el.getAttribute("title") ||
                el.getAttribute("placeholder") ||
                ""
              ).trim();
              const directText = Array.from(el.childNodes || [])
                .filter((n) => n.nodeType === 3)
                .map((n) => n.nodeValue.trim())
                .filter(Boolean)
                .join(" ")
                .slice(0, 120);

              const interesting =
                INTERACTIVE.has(tag) ||
                Boolean(role) ||
                Boolean(id) ||
                Boolean(label) ||
                Boolean(directText) ||
                tag.startsWith("h");

              if (interesting) {
                nodes.push({
                  depth,
                  tag,
                  id: id || undefined,
                  classes: cls || undefined,
                  role: role || undefined,
                  label: label || undefined,
                  text: directText || undefined,
                  disabled: el.disabled || el.getAttribute("disabled") === "true" || undefined,
                  checked: el.checked || el.getAttribute("checked") === "true" || undefined,
                  ariaPressed: el.getAttribute("aria-pressed") || undefined,
                  ariaExpanded: el.getAttribute("aria-expanded") || undefined,
                  rect: {
                    x: Math.round(rect.x * 10) / 10,
                    y: Math.round(rect.y * 10) / 10,
                    w: Math.round(rect.width * 10) / 10,
                    h: Math.round(rect.height * 10) / 10,
                  },
                });
              }
              for (const child of el.children || []) {
                walk(child, depth + 1);
                if (nodes.length >= maxNodes) break;
              }
            };
            walk(root, 0);
            return {
              windowTitle: document.title,
              url: location.href,
              viewport: { width: innerWidth, height: innerHeight },
              nodeCount: nodes.length,
              truncated: nodes.length >= maxNodes,
              nodes,
            };
            """,
            [root_selector, max_nodes, include_hidden],
            context=context,
        )

    # ------------------------------------------------------------------ Script & UI Actions
    def tool_evaluate_script(self, args: dict[str, Any]) -> Any:
        """Execute JS or async Promise code in Zotero's `chrome` or `content` context."""
        code = str(args.get("script") or args.get("function") or "").strip()
        if not code:
            raise ValueError("Missing 'script' argument")
        context = str(args.get("context") or "chrome")
        script_args = list(args.get("args") or [])
        timeout_ms = int(args.get("timeoutMs", 20000))

        # Wrap inside an async IIFE via ExecuteAsyncScript so `await Zotero.Items.getAsync(...)`
        # AND plain expressions/return statements work seamlessly!
        wrapped = r"""
        const __done = arguments[arguments.length - 1];
        const __userArgs = Array.prototype.slice.call(arguments, 0, arguments.length - 1);
        (async () => {
          try {
            const __fn = new (Object.getPrototypeOf(async function(){}).constructor)("args", arguments[0] && false ? "" : __CODE__);
            const __val = await __fn(__userArgs);
            if (__val === undefined) return __done({ ok: true, value: null });
            try {
              JSON.stringify(__val);
              return __done({ ok: true, value: __val });
            } catch (_) {
              return __done({ ok: true, value: String(__val) });
            }
          } catch (err) {
            return __done({
              ok: false,
              error: String(err && err.message ? err.message : err),
              stack: String(err && err.stack ? err.stack : ""),
            });
          }
        })();
        """.replace("__CODE__", json.dumps(code))

        res = self.client.execute_script(
            wrapped,
            script_args,
            context=context,
            async_mode=True,
            script_timeout_ms=timeout_ms,
        )
        if isinstance(res, dict) and res.get("ok") is False:
            raise MarionetteError(
                f"Script Error: {res.get('error')}\n{res.get('stack', '')}".strip(),
                "javascript_error",
            )
        return res.get("value") if isinstance(res, dict) and "value" in res else res

    def tool_click(self, args: dict[str, Any]) -> dict[str, Any]:
        """Click an element in the active Zotero window by CSS selector (supports XUL & HTML)."""
        selector = str(args.get("selector") or "").strip()
        if not selector:
            raise ValueError("Missing 'selector'")
        button = int(args.get("button", 0))
        double = bool(args.get("doubleClick", False))
        context = str(args.get("context") or "chrome")

        return self.client.execute_script(
            r"""
            const [sel, btn, dbl] = arguments;
            const el = document.querySelector(sel);
            if (!el) throw new Error(`Element not found: ${sel}`);
            if (el.scrollIntoView) el.scrollIntoView({ block: "nearest", inline: "nearest" });
            const r = el.getBoundingClientRect();
            const cx = r.left + r.width / 2;
            const cy = r.top + r.height / 2;
            const opts = { bubbles: true, cancelable: true, view: window, button: btn, clientX: cx, clientY: cy };
            el.dispatchEvent(new MouseEvent("pointerdown", opts));
            el.dispatchEvent(new MouseEvent("mousedown", opts));
            el.dispatchEvent(new MouseEvent("pointerup", opts));
            el.dispatchEvent(new MouseEvent("mouseup", opts));
            if (btn === 2) {
              el.dispatchEvent(new MouseEvent("contextmenu", opts));
            } else if (typeof el.doCommand === "function") {
              el.doCommand();
            } else if (typeof el.click === "function") {
              el.click();
            } else {
              el.dispatchEvent(new MouseEvent("click", opts));
            }
            if (dbl) {
              el.dispatchEvent(new MouseEvent("dblclick", { ...opts, detail: 2 }));
            }
            return {
              clicked: sel,
              tag: el.localName || el.tagName,
              id: el.id || null,
              rect: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) },
            };
            """,
            [selector, button, double],
            context=context,
        )

    def tool_fill(self, args: dict[str, Any]) -> dict[str, Any]:
        """Set value on a Zotero HTML `<input>`/`<textarea>`/`<select>` or XUL `<search-textbox>`."""
        selector = str(args.get("selector") or "").strip()
        value = str(args.get("value") if args.get("value") is not None else "")
        submit = bool(args.get("pressEnter", False))
        context = str(args.get("context") or "chrome")
        if not selector:
            raise ValueError("Missing 'selector'")

        return self.client.execute_script(
            r"""
            const [sel, val, pressEnter] = arguments;
            const el = document.querySelector(sel);
            if (!el) throw new Error(`Input element not found: ${sel}`);
            if (typeof el.focus === "function") el.focus();
            el.value = val;
            el.dispatchEvent(new Event("input", { bubbles: true }));
            el.dispatchEvent(new Event("change", { bubbles: true }));
            if (typeof el.doCommand === "function") {
              try { el.doCommand(); } catch (_) {}
            }
            if (pressEnter) {
              for (const t of ["keydown", "keypress", "keyup"]) {
                el.dispatchEvent(new KeyboardEvent(t, { key: "Enter", code: "Enter", keyCode: 13, bubbles: true }));
              }
            }
            return { filled: sel, value: el.value };
            """,
            [selector, value, submit],
            context=context,
        )

    def tool_press_key(self, args: dict[str, Any]) -> dict[str, Any]:
        """Dispatch a KeyboardEvent (`Escape`, `Enter`, `F4`, `ArrowDown`, etc.) to the focused element or selector."""
        key = str(args.get("key") or "").strip()
        if not key:
            raise ValueError("Missing 'key'")
        selector = str(args.get("selector") or "").strip()
        ctrl = bool(args.get("ctrlKey", False))
        shift = bool(args.get("shiftKey", False))
        alt = bool(args.get("altKey", False))
        meta = bool(args.get("metaKey", False))
        context = str(args.get("context") or "chrome")

        return self.client.execute_script(
            r"""
            const [key, sel, ctrlKey, shiftKey, altKey, metaKey] = arguments;
            const target = (sel ? document.querySelector(sel) : document.activeElement) || document.documentElement;
            const opts = { key, code: key, bubbles: true, cancelable: true, ctrlKey, shiftKey, altKey, metaKey };
            const down = target.dispatchEvent(new KeyboardEvent("keydown", opts));
            target.dispatchEvent(new KeyboardEvent("keyup", opts));
            return { key, targetTag: target.localName || target.tagName, defaultPrevented: !down };
            """,
            [key, selector, ctrl, shift, alt, meta],
            context=context,
        )

    # ------------------------------------------------------------------ Theme, Console & Add-ons
    def tool_emulate_theme(self, args: dict[str, Any]) -> dict[str, Any]:
        """Live-switch Zotero 7-11 between `dark`, `light`, and `system` color schemes."""
        scheme = str(args.get("colorScheme") or "dark").strip().lower()
        if scheme not in ("dark", "light", "system"):
            raise ValueError("colorScheme must be 'dark', 'light', or 'system'")

        return self.client.execute_script(
            r"""
            const scheme = arguments[0];
            if (scheme === "system") {
              try { Services.prefs.clearUserPref("ui.systemUsesDarkTheme"); } catch (_) {}
              try { Services.prefs.setIntPref("extensions.zotero.colorScheme", 0); } catch (_) {}
              try { Services.prefs.clearUserPref("extensions.zotero.darkMode"); } catch (_) {}
            } else {
              const isDark = scheme === "dark";
              Services.prefs.setIntPref("ui.systemUsesDarkTheme", isDark ? 1 : 0);
              try { Services.prefs.setIntPref("extensions.zotero.colorScheme", isDark ? 2 : 1); } catch (_) {}
              try { Services.prefs.setBoolPref("extensions.zotero.darkMode", isDark); } catch (_) {}
            }
            // Update data-theme / data-aa-theme attributes on open standalone plugin dialogs
            const en = Services.wm.getEnumerator(null);
            while (en.hasMoreElements()) {
              const w = en.getNext();
              const root = w.document && w.document.documentElement;
              if (!root) continue;
              const darkNow = w.matchMedia && w.matchMedia("(prefers-color-scheme: dark)").matches;
              if (root.dataset && (root.dataset.theme || root.dataset.aaTheme)) {
                if (root.dataset.theme) root.dataset.theme = darkNow ? "dark" : "light";
                if (root.dataset.aaTheme) root.dataset.aaTheme = darkNow ? "dark" : "light";
              }
            }
            return {
              requested: scheme,
              prefersDark: window.matchMedia("(prefers-color-scheme: dark)").matches,
              prefersLight: window.matchMedia("(prefers-color-scheme: light)").matches,
            };
            """,
            [scheme],
            context="chrome",
        )

    def tool_get_console_messages(self, args: dict[str, Any]) -> dict[str, Any]:
        """Read Gecko `Services.console` messages and `Zotero.getErrors()`."""
        limit = int(args.get("limit", 60))
        only_errors = bool(args.get("onlyErrors", False))
        filter_sub = str(args.get("contains") or "").strip().lower()
        clear = bool(args.get("clear", False))

        return self.client.execute_script(
            r"""
            const [limit, onlyErrors, filterSub, clearAfter] = arguments;
            const raw = Services.console.getMessageArray() || [];
            const items = [];
            for (const m of raw) {
              let isErr = false;
              let detail = { message: String(m.message || "") };
              try {
                const se = m.QueryInterface(Ci.nsIScriptError);
                isErr = !(se.flags & Ci.nsIScriptError.warningFlag);
                detail = {
                  level: isErr ? "error" : "warn",
                  message: se.errorMessage || m.message || "",
                  source: se.sourceName || "",
                  line: se.lineNumber || 0,
                  category: se.category || "",
                };
              } catch (_) {
                detail.level = "info";
              }
              if (onlyErrors && detail.level !== "error") continue;
              if (filterSub && !`${detail.message} ${detail.source}`.toLowerCase().includes(filterSub)) continue;
              items.push(detail);
            }
            const rawZErrs = typeof Zotero !== "undefined" && Zotero.getErrors ? Zotero.getErrors() : [];
            const zoteroErrors = Array.from(rawZErrs || []).slice(-25).map((e) =>
              typeof e === "string" ? e : String((e && (e.errorMessage || e.message)) || e)
            );
            if (clearAfter) {
              try { Services.console.reset(); } catch (_) {}
            }
            return {
              totalCaptured: items.length,
              messages: items.slice(-limit),
              zoteroErrors: zoteroErrors.slice(-25),
            };
            """,
            [limit, only_errors, filter_sub, clear],
            context="chrome",
        )

    def tool_list_addons(self, _args: dict[str, Any]) -> Any:
        """List installed Zotero 7-11 add-ons via Mozilla `AddonManager` + `ResearcherSuiteRegistry`."""
        return self.tool_evaluate_script(
            {
                "script": r"""
                const { AddonManager } = ChromeUtils.importESModule("resource://gre/modules/AddonManager.sys.mjs");
                const addons = await AddonManager.getAllAddons();
                let reg = [];
                if (typeof Zotero !== "undefined" && Zotero.ResearcherSuiteRegistry) {
                  const r = Zotero.ResearcherSuiteRegistry;
                  if (typeof r.list === "function") {
                    reg = r.list().map((p) => p.id || p.name);
                  } else if (r._plugins && typeof r._plugins.keys === "function") {
                    reg = Array.from(r._plugins.keys());
                  } else if (r.plugins) {
                    reg = Object.keys(r.plugins);
                  }
                }
                return {
                  addons: addons
                    .filter((a) => a.type === "extension")
                    .map((a) => ({
                      id: a.id,
                      name: a.name,
                      version: a.version,
                      isActive: a.isActive,
                      userDisabled: a.userDisabled,
                      appDisabled: a.appDisabled,
                    })),
                  researcherSuiteRegistered: reg,
                };
                """
            }
        )

    def tool_install_xpi(self, args: dict[str, Any]) -> Any:
        """Hot-install or reload a `.xpi` add-on inside the Zotero Dev Sandbox via `AddonManager`."""
        xpi_path_raw = str(args.get("xpiPath") or "").strip()
        if not xpi_path_raw:
            raise ValueError("Missing 'xpiPath'")
        src_xpi = Path(xpi_path_raw).expanduser().resolve()
        if not src_xpi.is_file():
            raise FileNotFoundError(f"XPI file not found: {src_xpi}")

        # Copy into sandbox profile staging area so Flatpak/sandboxed Zotero can always read it
        staging_dir = self.cfg.sandbox_root / "staged-xpis"
        staging_dir.mkdir(parents=True, exist_ok=True)
        staged_xpi = staging_dir / src_xpi.name
        shutil.copy2(src_xpi, staged_xpi)

        res = self.tool_evaluate_script(
            {
                "script": r"""
                const [xpiPath] = args;
                const { AddonManager } = ChromeUtils.importESModule("resource://gre/modules/AddonManager.sys.mjs");
                const file = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
                file.initWithPath(xpiPath);
                try { Services.obs.notifyObservers(file, "flush-cache-entry", null); } catch (_) {}
                const install = await AddonManager.getInstallForFile(file, "application/x-xpinstall");
                await install.install();
                const addon = install.addon;
                return {
                  installed: true,
                  id: addon ? addon.id : null,
                  name: addon ? addon.name : null,
                  version: addon ? addon.version : null,
                  isActive: addon ? addon.isActive : null,
                };
                """,
                "args": [str(staged_xpi)],
            }
        )
        # Also mirror into sandbox/profile/extensions/<id>.xpi for persistence across restarts
        if isinstance(res, dict) and res.get("id"):
            ext_dir = self.cfg.profile_dir / "extensions"
            ext_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_xpi, ext_dir / f"{res['id']}.xpi")
        return res
