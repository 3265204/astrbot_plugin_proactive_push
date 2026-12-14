"""Serve only device endpoints on AstrBot's loop. Plugin calls stay in process."""

import asyncio
import errno
import logging
import os
import socket
import stat
from contextlib import nullcontext
from functools import cache
from ipaddress import ip_address
from pathlib import Path

logger = logging.getLogger(__name__)

_PUBLIC = {
    ("GET", "/health"),
    ("POST", "/v1/sync"),
    ("POST", "/v1/pair"),
    ("POST", "/v1/browser/visits"),
}


@cache
def _receiver():
    # Plugin archives include receiver/. Only a source checkout uses server/.
    # Never mask an import failure inside the packaged receiver with a fallback.
    plugin = Path(__file__).resolve().parents[1]
    if (plugin / "receiver").is_dir():
        from ..receiver import protocol
        from ..receiver.management import Manager
    elif (plugin.parent / "server" / "management.py").is_file():
        from server import protocol
        from server.management import Manager
    else:
        raise ImportError("缺少内置接收器组件。")

    return Manager, protocol


def _manager(folder):
    manager, _ = _receiver()
    return manager(folder)


def _listener(
    manager, host, port, ready, mail_callback=None, calendar_callback=None, *, runtime=None
):
    import uvicorn
    from starlette.responses import Response
    from uvicorn.protocols.http.h11_impl import H11Protocol

    async def public(scope, receive, send):
        if runtime is not None and runtime.gateway is not None:
            return await runtime.gateway(scope, receive, send)
        if (
            calendar_callback
            and scope["method"] == "GET"
            and scope["path"] == "/v1/calendar/oauth/google"
        ):
            return await calendar_callback(scope, receive, send)
        if (
            mail_callback
            and scope["method"] == "GET"
            and scope["path"].startswith("/v1/mail/oauth/")
        ):
            return await mail_callback(scope, receive, send)
        if scope["path"] == "/mcp":
            from .mcp import serve_mcp

            return await serve_mcp(manager, scope, receive, send)
        if (scope["method"], scope["path"]) not in _PUBLIC:
            return await Response(status_code=404)(scope, receive, send)
        # The manager can replace the app when devices or permissions change.
        await manager.app(scope, receive, send)

    class Config(uvicorn.Config):
        # Even access_log=False normally clears the host's uvicorn.access handlers.
        def configure_logging(self):
            pass

    class HTTP(H11Protocol):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.access_log = False

    class Server(uvicorn.Server):
        def capture_signals(self):
            return nullcontext()

        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            ready.set()

    return Server(
        Config(
            public,
            host=host,
            port=port,
            workers=1,
            http=HTTP,
            ws="none",
            lifespan="off",
            proxy_headers=False,
            server_header=False,
            log_config=None,
            access_log=False,
            timeout_graceful_shutdown=2,
        )
    )


def _unix_path(value):
    path = Path(value)
    if (
        os.name != "posix"
        or not hasattr(socket, "AF_UNIX")
        or not path.is_absolute()
        or not path.name
        or not value.isprintable()
        or value.startswith("//")
        or ".." in path.parts
        or str(path) != value
    ):
        raise ValueError("Unix 套接字须使用绝对路径。")
    return path


def _unix_listener(path):
    parent = path.parent
    directory = parent.lstat()
    if (
        not stat.S_ISDIR(directory.st_mode)
        or parent.resolve(strict=True) != parent
        or directory.st_uid not in (os.geteuid(), 0)
        or directory.st_mode & 0o022
    ):
        raise PermissionError(errno.EACCES, "套接字目录须由可信用户管理且禁止组和其他用户写入。")

    # A second name for this exact socket inode proves ownership across crashes.
    # Never guess from the filename, UID, or a failed connection alone.
    marker = path.with_name(f".{path.name}.psync")

    def cleanup(expected):
        for name in (marker, path):
            try:
                current = name.lstat()
                if stat.S_ISSOCK(current.st_mode) and os.path.samestat(current, expected):
                    name.unlink()
            except FileNotFoundError:
                pass

    if os.path.lexists(path):
        old = path.lstat()
        if (
            not stat.S_ISSOCK(old.st_mode)
            or old.st_uid != os.geteuid()
            or old.st_nlink != 2
            or not os.path.samestat(old, marker.lstat())
        ):
            raise OSError(errno.EADDRINUSE, "套接字路径已占用。")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.setblocking(False)
            if probe.connect_ex(str(path)) != errno.ECONNREFUSED:
                raise OSError(errno.EADDRINUSE, "套接字正在使用。")
        cleanup(old)

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    bound = None
    try:
        sock.bind(str(path))
        bound = path.lstat()
        os.chmod(path, 0o660, follow_symlinks=False)
        sock.listen()
        # link() never overwrites an existing file, including a dangling symlink.
        os.link(path, marker, follow_symlinks=False)
        return sock, lambda: cleanup(bound)
    except BaseException:
        sock.close()
        if bound is not None:
            cleanup(bound)
        raise


async def _serve(server, sock, ready, cleanup=None):
    try:
        await server.serve(sockets=[sock])
    except (Exception, SystemExit):  # noqa: BLE001 - contain listener failures at the task boundary
        # SystemExit from an asyncio task would otherwise stop AstrBot's loop.
        logger.warning("内置接收器监听失败，请检查监听地址和端口。")
    finally:
        for listener in getattr(server, "servers", ()):
            listener.close()
        sock.close()
        if cleanup:
            try:
                cleanup()
            except OSError:
                logger.warning("清理接收器套接字失败，请检查目录权限。")
        ready.set()


class ReceiverRuntime:
    def __init__(self, folder: Path, host: str = "127.0.0.1", port: int = 8787):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("监听端口须为 1 至 65535 的整数。")
        host = host if isinstance(host, str) else ""
        self.port = port
        self._unix = None
        if host.startswith("unix:"):
            self._unix = _unix_path(host[5:])
            self.host = host
        else:
            try:
                address = ip_address("127.0.0.1" if host.lower() == "localhost" else host)
            except ValueError:
                raise ValueError("监听地址须为 IP 地址、localhost 或 unix:绝对路径。") from None
            self.host = str(address)
            self._family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
        self.manager = _manager(folder)
        self.mail_callback = None
        self.calendar_callback = None
        self.gateway = None
        self.shared = False
        self._shared_active = False
        self._lock = asyncio.Lock()
        self._server = self._task = None

    @property
    def listening(self) -> bool:
        return self._shared_active or (
            self._task is not None and not self._task.done() and self._server.started
        )

    async def start(self):
        async with self._lock:
            if self.listening:
                return
            snapshot = await asyncio.to_thread(self.manager.snapshot)
            if snapshot["configured"]:
                await self._listen()

    async def setup(self, url: str):
        async with self._lock:
            await asyncio.to_thread(self.manager.setup, url)
            if not self.listening:
                await self._listen()

    async def _listen(self):
        if self.shared:
            self._shared_active = True
            return
        ready = asyncio.Event()
        server = _listener(
            self.manager,
            self.host,
            self.port,
            ready,
            self.mail_callback,
            self.calendar_callback,
            runtime=self,
        )
        # Pre-bind so an occupied port raises a normal, retryable OSError.
        cleanup = None
        try:
            if self._unix:
                sock, cleanup = _unix_listener(self._unix)
            else:
                sock = socket.create_server((self.host, self.port), family=self._family)
        except OSError as exc:
            if self._unix:
                raise OSError(
                    exc.errno, "无法监听内置接收器套接字，请检查路径和目录权限。"
                ) from None
            raise OSError(exc.errno, "无法监听内置接收器端口，请检查地址或端口占用。") from None
        self._server = server
        self._task = asyncio.create_task(
            _serve(server, sock, ready, cleanup), name="personal-sync-receiver"
        )
        try:
            await ready.wait()
        except asyncio.CancelledError:
            await self._shutdown()
            raise
        if not self.listening:
            raise OSError("内置接收器启动失败。")

    async def _shutdown(self):
        self._shared_active = False
        if self._task is not None:
            self._server.should_exit = True
            await asyncio.shield(self._task)
            self._task = self._server = None

    async def stop(self):
        async with self._lock:
            await self._shutdown()
