"""Fail-closed AF_UNIX framed hook daemon and native C shim compiler for Eutectic."""
from __future__ import annotations

import json
import os
import shutil
import socket
import socketserver
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from importlib import import_module, util
from pathlib import Path
from typing import TYPE_CHECKING, Any

MAX_FRAME_BYTES: int = 65536
HandlerFn = Callable[[Mapping[str, Any]], Mapping[str, Any]]
_FAIL_CLOSED: dict[str, Any] = {"decision": "deny", "continue": False, "reason": "eutectic transport fail-closed"}
_DAEMONS: dict[Path, FramedSuiteDaemon] = {}


def _unix_address_family() -> int | None:
    if os.name != "posix" or not hasattr(socketserver, "UnixStreamServer"):
        return None
    af_unix = getattr(socket, "AF_UNIX", None)
    return af_unix if isinstance(af_unix, int) else None


def _supports_unix_daemon() -> bool:
    return _unix_address_family() is not None


class _UnavailableUnixStreamServer(socketserver.TCPServer):
    """Import-time placeholder when socketserver.UnixStreamServer is unavailable."""

    def __init__(
        self,
        server_address: Any,
        RequestHandlerClass: Any,
        bind_and_activate: bool = True,
    ) -> None:
        raise OSError("AF_UNIX daemon sockets are unavailable on this platform")


if TYPE_CHECKING:
    if sys.platform != "win32":
        from socketserver import UnixStreamServer as _UnixStreamServerBase
    else:
        _UnixStreamServerBase = _UnavailableUnixStreamServer
else:
    _UnixStreamServerBase = getattr(socketserver, "UnixStreamServer", _UnavailableUnixStreamServer)


def _validate_socket_paths(socket_path: Path, *, require_socket: bool, ensure_dir: bool = False, unlink_if_exists: bool = False) -> None:
    getuid = getattr(os, "getuid", None)
    if os.name != "posix" or not callable(getuid):
        raise OSError("AF_UNIX socket paths require POSIX ownership semantics")
    parent, uid = socket_path.parent, int(getuid())
    if ensure_dir and not os.path.lexists(parent):
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    dst = os.lstat(parent)
    if not stat.S_ISDIR(dst.st_mode) or getattr(dst, "st_uid", None) != uid or (not ensure_dir and stat.S_IMODE(dst.st_mode) != 0o700):
        raise PermissionError(f"insecure socket directory: {parent}")
    if ensure_dir:
        os.chmod(parent, 0o700)
    if require_socket or (unlink_if_exists and os.path.lexists(socket_path)):
        sst = os.lstat(socket_path)
        s_issock = getattr(stat, "S_ISSOCK", None)
        if not callable(s_issock) or not s_issock(sst.st_mode) or getattr(sst, "st_uid", None) != uid:
            raise PermissionError(f"insecure socket path: {socket_path}")
        if unlink_if_exists:
            socket_path.unlink(missing_ok=True)


def compile_shim(dest: Path | None = None) -> Path | None:
    if not _supports_unix_daemon():
        return None
    if not (src := Path(__file__).resolve().with_name("eutectic_shim.c")).is_file() or (cc := shutil.which("cc")) is None:
        return None
    out = (dest or (Path.home() / ".local/share/eutectic/bin/eutectic-shim")).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    with suppress(OSError, subprocess.SubprocessError):
        if subprocess.run([cc, "-O3", "-Wall", "-o", str(tmp), str(src)], check=False, capture_output=True, timeout=30).returncode == 0:
            os.chmod(tmp, 0o700)
            return tmp.replace(out)
    tmp.unlink(missing_ok=True)
    return None
def encode_frame(payload: bytes) -> bytes:
    if len(payload) > MAX_FRAME_BYTES:
        raise ValueError(f"frame exceeds {MAX_FRAME_BYTES} bytes: {len(payload)}")
    return len(payload).to_bytes(4, "big") + payload
_FAIL_FRAME: bytes = encode_frame(json.dumps(_FAIL_CLOSED, separators=(",", ":")).encode("utf-8"))
def _recv_exact(sock: socket.socket, count: int) -> bytes:
    buf = bytearray()
    while len(buf) < count:
        if not (chunk := sock.recv(count - len(buf))):
            raise EOFError("unexpected EOF reading frame")
        buf.extend(chunk)
    return bytes(buf)
def decode_frame(sock: socket.socket) -> bytes:
    if (length := int.from_bytes(_recv_exact(sock, 4), "big")) > MAX_FRAME_BYTES:
        raise ValueError(f"frame exceeds {MAX_FRAME_BYTES} bytes: {length}")
    return _recv_exact(sock, length) if length else b""
def _load_default_handler() -> HandlerFn:
    mod: Any = None
    with suppress(ImportError):
        mod = import_module("eutectic.hooks.suite_dispatch")
    if mod is None and (hf := Path(__file__).resolve().parents[2] / "hooks/suite_dispatch.py").is_file() and (spec := util.spec_from_file_location("eutectic_suite_dispatch", hf)) and spec.loader:
        spec.loader.exec_module(mod := import_module("sys").__dict__["modules"].setdefault(spec.name, util.module_from_spec(spec)))
    warm = getattr(mod, "build_warm_dispatcher", None)
    fn = warm() if callable(warm) else getattr(mod, "dispatch_payload", None)
    if not callable(fn):
        raise RuntimeError("unable to load suite_dispatch:dispatch_payload")
    return lambda p: {str(k): v for k, v in r.items()} if isinstance((r := fn(dict(p))), Mapping) else dict(_FAIL_CLOSED)
class _FramedHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        if not isinstance(self.server, FramedSuiteDaemon) or not isinstance(self.request, socket.socket):
            return
        self.server._last_activity, frame, stop = time.monotonic(), _FAIL_FRAME, False
        self.request.settimeout(self.server.request_timeout_s)
        with suppress(Exception):
            if isinstance(obj := json.loads(decode_frame(self.request).decode("utf-8")), dict):
                if len(obj) == 1 and obj.get("__eutectic_control__") == "shutdown":
                    frame, stop = encode_frame(b'{"status":"shutting_down"}'), True
                else:
                    frame = encode_frame(json.dumps(dict(self.server.handler(obj)), separators=(",", ":")).encode("utf-8"))
        with suppress(OSError):
            self.request.sendall(frame)
        if stop:
            threading.Thread(target=self.server.shutdown, daemon=True).start()
class FramedSuiteDaemon(socketserver.ThreadingMixIn, _UnixStreamServerBase):
    daemon_threads, allow_reuse_address, request_queue_size = True, True, 128
    _thread: threading.Thread | None = None
    def __init__(self, socket_path: Path, handler: HandlerFn | None = None, *, idle_timeout_s: float = 300.0, request_timeout_s: float = 2.0) -> None:
        if not _supports_unix_daemon():
            raise OSError("AF_UNIX daemon sockets are unavailable on this platform")
        self.socket_path, self.handler, self.idle_timeout_s, self.request_timeout_s, self._last_activity, self._lock, self._serving, self._closed = Path(socket_path).expanduser(), handler or _load_default_handler(), max(0.0, float(idle_timeout_s)), max(0.1, float(request_timeout_s)), time.monotonic(), threading.Lock(), False, False
        _validate_socket_paths(self.socket_path, require_socket=False, ensure_dir=True, unlink_if_exists=True)
        super().__init__(str(self.socket_path), _FramedHandler)
    def server_bind(self) -> None:
        super().server_bind()
        if os.name == "posix":
            os.chmod(self.socket_path, 0o600)
    def serve_forever(self, poll_interval: float = 0.5) -> None:
        step = min(poll_interval, max(0.02, self.idle_timeout_s / 4.0)) if self.idle_timeout_s > 0 else poll_interval
        self._serving, self._last_activity = True, time.monotonic()
        try:
            if not self._closed:
                super().serve_forever(poll_interval=step)
        finally:
            self._serving = False
            self.server_close()
    def service_actions(self) -> None:
        if self.idle_timeout_s > 0 and (time.monotonic() - self._last_activity) >= self.idle_timeout_s:
            self.idle_timeout_s = 0.0
            threading.Thread(target=self.shutdown, daemon=True).start()
    def shutdown(self) -> None:
        if self._serving:
            super().shutdown()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self.server_close()
    def server_close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        _DAEMONS.pop(self.socket_path, None)
        super().server_close()
        with suppress(OSError):
            _validate_socket_paths(self.socket_path, require_socket=True, unlink_if_exists=True)
def send_framed_request(socket_path: Path, payload: Mapping[str, Any], timeout_s: float = 2.0) -> dict[str, Any]:
    af_unix = _unix_address_family()
    if af_unix is None:
        return dict(_FAIL_CLOSED)
    with suppress(OSError, ValueError, EOFError):
        _validate_socket_paths(path := Path(socket_path).expanduser(), require_socket=True)
        with socket.socket(af_unix, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout_s)
            sock.connect(str(path))
            sock.sendall(encode_frame(json.dumps(dict(payload), separators=(",", ":")).encode("utf-8")))
            if isinstance(parsed := json.loads(decode_frame(sock).decode("utf-8")), dict):
                return {str(k): v for k, v in parsed.items()}
    return dict(_FAIL_CLOSED)
def default_socket_path(socket_path: Path | None = None) -> Path:
    return (socket_path or Path(os.environ.get("EUTECTIC_SOCKET_PATH") or (Path.home() / ".local/share/eutectic/run/suite.sock"))).expanduser()
def is_daemon_running(socket_path: Path | None = None) -> bool:
    af_unix = _unix_address_family()
    if af_unix is None:
        return False
    path = default_socket_path(socket_path)
    if (cur := _DAEMONS.get(path)) is not None and not cur._closed:
        return True
    with suppress(OSError):
        _validate_socket_paths(path, require_socket=True)
        with socket.socket(af_unix, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            probe.connect(str(path))
        return True
    return False
def shutdown_daemon(socket_path: Path | None = None) -> bool:
    if not _supports_unix_daemon():
        return False
    path = default_socket_path(socket_path)
    if (cur := _DAEMONS.get(path)) is not None and not cur._closed:
        cur.shutdown()
        return True
    if not is_daemon_running(path):
        return False
    res = send_framed_request(path, {"__eutectic_control__": "shutdown"}, timeout_s=1.0)
    for _ in range(25):
        if not is_daemon_running(path):
            break
        time.sleep(0.02)
    return res.get("status") == "shutting_down" or not is_daemon_running(path)
def ensure_daemon(socket_path: Path | None = None, handler: HandlerFn | None = None, *, idle_timeout_s: float = 300.0, request_timeout_s: float = 2.0) -> FramedSuiteDaemon | None:
    if not _supports_unix_daemon():
        return None
    path = default_socket_path(socket_path)
    if (cur := _DAEMONS.get(path)) is not None and not cur._closed:
        return cur
    if is_daemon_running(path):
        return None
    daemon = FramedSuiteDaemon(path, handler=handler, idle_timeout_s=idle_timeout_s, request_timeout_s=request_timeout_s)
    _DAEMONS[path], daemon._thread = daemon, threading.Thread(target=daemon.serve_forever, daemon=True, name="eutectic-daemon")
    daemon._thread.start()
    return daemon
if __name__ == "__main__":
    if not _supports_unix_daemon():
        sys.stderr.write("eutectic.daemon: AF_UNIX sockets are unavailable on this platform\n")
        sys.exit(1)
    FramedSuiteDaemon(default_socket_path(Path(sys.argv[1]) if len(sys.argv) > 1 else None)).serve_forever()
