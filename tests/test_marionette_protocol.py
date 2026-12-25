"""Unit tests for the pure-Python Mozilla Marionette Protocol v3 client."""

from __future__ import annotations

import base64
import json
import socket
import threading
import unittest
from typing import Any

from zotero_devtools_mcp.marionette import MarionetteClient, MarionetteError


class FakeMarionetteServer:
    """Loopback TCP mock implementing Mozilla Marionette Protocol v3 byte-length framing."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(4)
        self.context = "content"
        self._stop = False
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass

    @staticmethod
    def _send_frame(conn: socket.socket, obj: Any) -> None:
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        conn.sendall(f"{len(raw)}:".encode("ascii") + raw)

    @staticmethod
    def _recv_frame(conn: socket.socket, buf: bytearray) -> Any:
        while True:
            idx = buf.find(b":")
            if idx != -1:
                break
            chunk = conn.recv(4096)
            if not chunk:
                return None
            buf.extend(chunk)
        n = int(bytes(buf[:idx]).decode("ascii"))
        del buf[: idx + 1]
        while len(buf) < n:
            chunk = conn.recv(max(4096, n - len(buf)))
            if not chunk:
                return None
            buf.extend(chunk)
        payload = bytes(buf[:n])
        del buf[:n]
        return json.loads(payload.decode("utf-8"))

    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _handle_client(self, conn: socket.socket) -> None:
        buf = bytearray()
        try:
            self._send_frame(conn, {"applicationType": "gecko", "marionetteProtocol": 3})
            while not self._stop:
                req = self._recv_frame(conn, buf)
                if req is None:
                    break
                _, msg_id, cmd, params = req
                if cmd == "WebDriver:NewSession":
                    self._send_frame(
                        conn,
                        [
                            1,
                            msg_id,
                            None,
                            {"sessionId": "sess-1", "capabilities": {"browserName": "zotero"}},
                        ],
                    )
                elif cmd == "Marionette:SetContext":
                    self.context = params["value"]
                    self._send_frame(conn, [1, msg_id, None, {"value": None}])
                elif cmd == "Marionette:GetContext":
                    self._send_frame(conn, [1, msg_id, None, {"value": self.context}])
                elif cmd in ("WebDriver:GetWindowHandles", "WebDriver:GetChromeWindowHandles"):
                    self._send_frame(conn, [1, msg_id, None, ["win-main", "win-dialog"]])
                elif cmd == "WebDriver:ExecuteScript":
                    # Echo multi-byte UTF-8 to verify byte-length (not char-length) framing
                    self._send_frame(
                        conn,
                        [
                            1,
                            msg_id,
                            None,
                            {
                                "value": {
                                    "unicode": "Aporia — 🔍 漢字",
                                    "context": self.context,
                                    "args": params.get("args", []),
                                }
                            },
                        ],
                    )
                elif cmd == "WebDriver:TakeScreenshot":
                    # Minimal 1x1 PNG header bytes
                    fake_png = (
                        b"\x89PNG\r\n\x1a\n"
                        + b"\x00\x00\x00\rIHDR"
                        + (320).to_bytes(4, "big")
                        + (200).to_bytes(4, "big")
                        + b"\x08\x02\x00\x00\x00"
                    )
                    self._send_frame(
                        conn,
                        [1, msg_id, None, {"value": base64.b64encode(fake_png).decode("ascii")}],
                    )
                elif cmd == "TriggerError":
                    self._send_frame(
                        conn,
                        [
                            1,
                            msg_id,
                            {"error": "no such element", "message": "Missing #foo", "stacktrace": ""},
                            None,
                        ],
                    )
                else:
                    self._send_frame(conn, [1, msg_id, None, {"value": None}])
        finally:
            conn.close()


class MarionetteProtocolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = FakeMarionetteServer()

    def tearDown(self) -> None:
        self.server.close()

    def test_handshake_utf8_byte_framing_and_chrome_default(self) -> None:
        client = MarionetteClient(port=self.server.port, timeout=5.0)
        try:
            info = client.connect()
            self.assertEqual(info["sessionId"], "sess-1")
            self.assertEqual(client.get_context(), "chrome")
            self.assertEqual(client.get_chrome_window_handles(), ["win-main", "win-dialog"])

            res = client.execute_script("return 1;", args=["αβγ"])
            self.assertEqual(res["unicode"], "Aporia — 🔍 漢字")
            self.assertEqual(res["context"], "chrome")
            self.assertEqual(res["args"], ["αβγ"])

            png = client.take_screenshot_bytes()
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        finally:
            client.close()

    def test_error_propagation_and_auto_reconnect(self) -> None:
        client = MarionetteClient(port=self.server.port, timeout=5.0)
        try:
            client.connect()
            with self.assertRaises(MarionetteError) as ctx:
                client.command("TriggerError")
            self.assertEqual(ctx.exception.error_code, "no such element")

            # Simulate unexpected socket drop and verify transparent reconnect
            assert client._sock is not None
            client._sock.close()
            handles = client.get_chrome_window_handles()
            self.assertEqual(handles, ["win-main", "win-dialog"])
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()
