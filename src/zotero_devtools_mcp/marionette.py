"""Pure-Python Mozilla Marionette Protocol v3 client for Zotero 7-10 (Gecko).

Implements length-prefixed UTF-8 byte framing (`<byte_len>:<json_utf8>`) over
loopback TCP (`127.0.0.1:2828` by default) with automatic session establishment,
`chrome` vs `content` context switching, window/tab targeting, screenshot capture,
and async/sync privileged JavaScript execution.
"""

from __future__ import annotations

import base64
import json
import socket
import threading
from dataclasses import dataclass
from typing import Any, Optional


class MarionetteError(RuntimeError):
    """Raised on Marionette wire, transport, or script execution errors."""

    def __init__(self, message: str, error_code: str = "marionette_error", stacktrace: str = ""):
        super().__init__(message)
        self.error_code = error_code
        self.stacktrace = stacktrace


@dataclass
class MarionetteGreeting:
    application_type: str
    protocol: int


class MarionetteClient:
    """Thread-safe Mozilla Marionette Protocol v3 client."""

    def __init__(self, host: str = "127.0.0.1", port: int = 2828, timeout: float = 20.0):
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self._sock: Optional[socket.socket] = None
        self._rx_buf = bytearray()
        self._msg_id = 0
        self._session_id: Optional[str] = None
        self._capabilities: dict[str, Any] = {}
        self._greeting: Optional[MarionetteGreeting] = None
        self._lock = threading.RLock()

    @property
    def connected(self) -> bool:
        return self._sock is not None and self._session_id is not None

    def close(self) -> None:
        with self._lock:
            sock = self._sock
            had_session = self._session_id is not None
            self._sock = None
            self._session_id = None
            self._rx_buf.clear()
            if sock is not None:
                if had_session:
                    try:
                        sock.settimeout(1.5)
                        self._msg_id += 1
                        payload = json.dumps(
                            [0, self._msg_id, "WebDriver:DeleteSession", {}],
                            separators=(",", ":"),
                        ).encode("utf-8")
                        sock.sendall(f"{len(payload)}:".encode("ascii") + payload)
                        sock.recv(4096)
                    except OSError:
                        pass
                try:
                    sock.close()
                except OSError:
                    pass

    def _read_exact(self, n: int) -> bytes:
        assert self._sock is not None
        while len(self._rx_buf) < n:
            chunk = self._sock.recv(max(65536, n - len(self._rx_buf)))
            if not chunk:
                self.close()
                raise MarionetteError(
                    f"Marionette connection closed unexpectedly by {self.host}:{self.port}",
                    "connection_closed",
                )
            self._rx_buf.extend(chunk)
        out = bytes(self._rx_buf[:n])
        del self._rx_buf[:n]
        return out

    def _read_frame(self) -> Any:
        assert self._sock is not None
        # Read ASCII digits up to ':'
        while True:
            colon_idx = self._rx_buf.find(b":")
            if colon_idx != -1:
                break
            if len(self._rx_buf) > 32:
                self.close()
                raise MarionetteError("Malformed Marionette length prefix", "protocol_error")
            chunk = self._sock.recv(4096)
            if not chunk:
                self.close()
                raise MarionetteError(
                    f"Marionette socket EOF from {self.host}:{self.port}",
                    "connection_closed",
                )
            self._rx_buf.extend(chunk)

        raw_len = bytes(self._rx_buf[:colon_idx]).decode("ascii")
        del self._rx_buf[: colon_idx + 1]
        try:
            byte_len = int(raw_len)
        except ValueError as exc:
            self.close()
            raise MarionetteError(f"Invalid Marionette frame length: {raw_len!r}", "protocol_error") from exc

        payload_bytes = self._read_exact(byte_len)
        try:
            return json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MarionetteError(f"Invalid Marionette JSON payload: {exc}", "protocol_error") from exc

    def _write_frame(self, obj: Any) -> None:
        assert self._sock is not None
        encoded = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        header = f"{len(encoded)}:".encode("ascii")
        self._sock.sendall(header + encoded)

    def connect(self) -> dict[str, Any]:
        """Connect TCP socket, read Gecko greeting, and start a Marionette session."""
        with self._lock:
            self.close()
            try:
                sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(self.timeout)
            except OSError as exc:
                raise MarionetteError(
                    f"Cannot connect to Zotero Marionette at {self.host}:{self.port} ({exc}). "
                    "Launch the air-gapped Dev Sandbox first via `launch_sandbox` or "
                    "`zotero-devtools-mcp sandbox launch`.",
                    "connection_refused",
                ) from exc

            self._sock = sock
            greeting = self._read_frame()
            if not isinstance(greeting, dict) or "marionetteProtocol" not in greeting:
                self.close()
                raise MarionetteError(
                    f"Unexpected Marionette greeting: {greeting!r}", "protocol_error"
                )
            self._greeting = MarionetteGreeting(
                application_type=str(greeting.get("applicationType", "gecko")),
                protocol=int(greeting.get("marionetteProtocol", 3)),
            )

            res = self._raw_command("WebDriver:NewSession", {"capabilities": {}})
            if isinstance(res, dict):
                self._session_id = str(res.get("sessionId") or "marionette-session")
                self._capabilities = dict(res.get("capabilities") or {})
            else:
                self._session_id = "marionette-session"
                self._capabilities = {}

            # Default to privileged chrome context for Zotero desktop inspection
            try:
                self._raw_command("Marionette:SetContext", {"value": "chrome"})
            except Exception:
                self.close()
                raise
            return {
                "sessionId": self._session_id,
                "host": self.host,
                "port": self.port,
                "protocol": self._greeting.protocol,
                "capabilities": self._capabilities,
            }

    def ensure_connected(self) -> None:
        with self._lock:
            if not self.connected:
                self.connect()

    def _raw_command(self, name: str, params: Optional[dict[str, Any]] = None) -> Any:
        if self._sock is None:
            raise MarionetteError("Marionette socket is not connected", "not_connected")
        self._msg_id += 1
        req_id = self._msg_id
        self._write_frame([0, req_id, name, params or {}])

        while True:
            frame = self._read_frame()
            if not isinstance(frame, list) or len(frame) != 4:
                raise MarionetteError(f"Unexpected Marionette packet: {frame!r}", "protocol_error")
            msg_type, resp_id, err, result = frame
            if msg_type != 1:
                continue
            if resp_id != req_id:
                continue
            if err is not None:
                if isinstance(err, dict):
                    code = str(err.get("error", "marionette_error"))
                    msg = str(err.get("message") or code)
                    stack = str(err.get("stacktrace") or "")
                    raise MarionetteError(f"{code}: {msg}", code, stack)
                raise MarionetteError(str(err))
            return result

    def command(self, name: str, params: Optional[dict[str, Any]] = None) -> Any:
        """Send a Marionette command, transparently reconnecting once if the socket dropped."""
        with self._lock:
            self.ensure_connected()
            try:
                return self._raw_command(name, params)
            except OSError:
                self.connect()
                return self._raw_command(name, params)
            except MarionetteError as exc:
                if exc.error_code in ("connection_closed", "not_connected", "invalid session id"):
                    self.connect()
                    return self._raw_command(name, params)
                raise

    # ----------------------------------------------------------------- Context & Windows
    def get_context(self) -> str:
        res = self.command("Marionette:GetContext")
        return str(res.get("value", res) if isinstance(res, dict) else res)

    def set_context(self, context: str) -> str:
        if context not in ("chrome", "content"):
            raise ValueError("context must be 'chrome' or 'content'")
        self.command("Marionette:SetContext", {"value": context})
        return context

    def get_chrome_window_handles(self) -> list[str]:
        with self._lock:
            self.set_context("chrome")
            try:
                res = self.command("WebDriver:GetWindowHandles")
            except MarionetteError:
                res = self.command("WebDriver:GetChromeWindowHandles")
            if isinstance(res, list):
                return [str(h) for h in res]
            return []

    def get_window_handles(self) -> list[str]:
        res = self.command("WebDriver:GetWindowHandles")
        if isinstance(res, list):
            return [str(h) for h in res]
        return []

    def switch_to_chrome_window(self, handle: str) -> None:
        with self._lock:
            self.set_context("chrome")
            self.command("WebDriver:SwitchToWindow", {"handle": str(handle), "name": str(handle)})

    def switch_to_window(self, handle: str) -> None:
        self.command("WebDriver:SwitchToWindow", {"handle": str(handle), "name": str(handle)})

    # ----------------------------------------------------------------- Script & Screenshots
    def execute_script(
        self,
        script: str,
        args: Optional[list[Any]] = None,
        context: str = "chrome",
        async_mode: bool = False,
        script_timeout_ms: int = 15000,
    ) -> Any:
        """Execute JS inside Zotero's privileged `chrome` or `content` context."""
        with self._lock:
            self.set_context(context)
            if async_mode:
                self.command("WebDriver:SetTimeouts", {"script": int(script_timeout_ms)})
                res = self.command(
                    "WebDriver:ExecuteAsyncScript",
                    {"script": script, "args": args or []},
                )
            else:
                res = self.command(
                    "WebDriver:ExecuteScript",
                    {"script": script, "args": args or []},
                )
            if isinstance(res, dict) and "value" in res and len(res) == 1:
                return res["value"]
            return res

    def take_screenshot_bytes(
        self,
        element_id: Optional[str] = None,
        full: bool = True,
        context: str = "chrome",
    ) -> bytes:
        """Capture PNG screenshot of the active Zotero window or a specific WebElement."""
        with self._lock:
            self.set_context(context)
            params: dict[str, Any] = {"full": bool(full), "hash": False}
            if element_id:
                params["id"] = element_id
            res = self.command("WebDriver:TakeScreenshot", params)
            b64 = res.get("value", "") if isinstance(res, dict) else str(res or "")
            if not b64:
                raise MarionetteError("Marionette returned an empty screenshot payload")
            return base64.b64decode(b64)

    def find_element(self, selector: str, strategy: str = "css selector", context: str = "chrome") -> str:
        with self._lock:
            self.set_context(context)
            res = self.command("WebDriver:FindElement", {"using": strategy, "value": selector})
            val = res.get("value", res) if isinstance(res, dict) else res
            if isinstance(val, dict):
                for v in val.values():
                    return str(v)
            return str(val)
