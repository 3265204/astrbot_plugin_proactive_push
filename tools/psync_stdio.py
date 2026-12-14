#!/usr/bin/env python3
"""Personal Sync MCP bridge for Python 3.11+. File credentials require POSIX."""

import argparse
import getpass
import http.client
import json
import os
import re
import stat
import sys
import warnings
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

CONFIG = Path("~/.config/personal-sync/mcp.json")
MAX_REQUEST = 32768
MAX_RESULT = 1024 * 1024


def private_file(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError
        return f.read(4097)


def read_config(source):
    if source != "-":
        raw = private_file(Path(source).expanduser())
    elif sys.stdin.isatty():
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            raw = getpass.getpass("请粘贴 MCP 配置 JSON 并回车（输入隐藏）：").encode()
    else:
        raw = sys.stdin.buffer.read(4097)
    if len(raw) > 4096:
        raise ValueError
    return validate_config(json.loads(raw.decode("utf-8")))


def validate_config(data):
    if not isinstance(data, dict) or set(data) != {"url", "token"}:
        raise ValueError
    url, token = data["url"], data["token"]
    if not isinstance(token, str) or not re.fullmatch(r"psync_[A-Za-z0-9_-]{43}", token):
        raise ValueError
    if not isinstance(url, str) or not re.fullmatch(
        r"https?://(?:[A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?/mcp", url
    ):
        raise ValueError
    target = urlsplit(url)
    if target.port == 0 or (target.scheme != "https" and target.hostname != "127.0.0.1"):
        raise ValueError
    return data


def save_config(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(json.dumps(data).encode() + b"\n")
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def post(target, token, version, message, line, client_id=None):
    # Direct connections do not consult proxy variables or follow redirects.
    connection = (
        http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
    )
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if client_id is not None:
        headers["X-PSync-Client"] = client_id
    if version and message["method"] != "initialize":
        headers["MCP-Protocol-Version"] = version
    with closing(connection(target.hostname, target.port, timeout=30)) as client:
        client.request("POST", "/mcp", line, headers)
        response = client.getresponse()
        if "id" not in message:
            return None
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError
        raw = response.read(MAX_RESULT + 1)
        if len(raw) > MAX_RESULT:
            raise ValueError
        result = json.loads(raw.decode())
        if (
            not isinstance(result, dict)
            or result.get("jsonrpc") != "2.0"
            or type(result.get("id")) is not type(message["id"])
            or result["id"] != message["id"]
            or ("result" in result) == ("error" in result)
            or token in json.dumps(result, allow_nan=False)
        ):
            raise ValueError
        return result


def emit(message):
    print(json.dumps(message, separators=(",", ":"), allow_nan=False), flush=True)


def error(code, message, request_id=None):
    emit({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})


def bridge(config, client_id=None):
    target, token = urlsplit(config["url"]), config["token"]
    version = None
    stream = sys.stdin.buffer
    while line := stream.readline(MAX_REQUEST + 1):
        try:
            if len(line) > MAX_REQUEST:
                while line and not line.endswith(b"\n"):
                    line = stream.readline(MAX_REQUEST + 1)
                raise ValueError
            message = json.loads(line.decode())
        except (ValueError, RecursionError):
            error(-32700, "无法解析 MCP 请求。")
            continue
        if (
            not isinstance(message, dict)
            or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
            or ("id" in message and type(message["id"]) not in (int, str))
        ):
            error(-32600, "无效的 MCP 请求。")
            continue
        # DSH probes the 2026 protocol in a disposable child before falling
        # back to initialize. This bridge only supports the older JSON transport.
        if message["method"] == "server/discover":
            if "id" in message:
                error(-32601, "Method not found", message["id"])
            continue
        try:
            result = post(target, token, version, message, line, client_id)
            if result is None:
                continue
            if message["method"] == "initialize" and "result" in result:
                negotiated = result["result"]["protocolVersion"]
                if not isinstance(negotiated, str) or not re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}", negotiated
                ):
                    raise ValueError
                version = negotiated
            emit(result)
        except (
            OSError,
            http.client.HTTPException,
            ValueError,
            KeyError,
            TypeError,
            RecursionError,
        ):
            if "id" in message:
                error(-32000, "接收器请求失败，请检查地址、令牌和服务状态。", message["id"])


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--config", type=Path, help="私有配置文件")
    parser.add_argument("--url", help="MCP 地址，令牌仅从 PSYNC_TOKEN 环境变量读取")
    parser.add_argument("--client-id", help="客户端标识（8 至 64 位字母、数字、下划线或短横线）")
    parser.add_argument(
        "--configure",
        nargs="?",
        const="-",
        metavar="FILE",
        help="从私有文件、标准输入或隐藏输入导入配置",
    )
    args, unknown = parser.parse_known_args()
    if unknown:
        # The default parser repeats unrecognized arguments, including pasted secrets.
        parser.error("参数无效。请勿在命令行传入令牌。")
    if args.client_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", args.client_id):
        parser.error("客户端标识无效。")
    if args.url is not None:
        if args.config is not None or args.configure is not None:
            parser.error("--url 不能与 --config 或 --configure 同时使用。")
        try:
            settings = validate_config(
                {"url": args.url, "token": os.environ.pop("PSYNC_TOKEN", None)}
            )
        except ValueError:
            parser.error("请检查 MCP 地址和 PSYNC_TOKEN 令牌。")
        bridge(settings, args.client_id)
        return 0
    if os.name != "posix":
        parser.error("需要支持 POSIX 文件权限的系统。")
    try:
        config = (args.config or CONFIG).expanduser()
        if args.configure is not None:
            save_config(config, read_config(args.configure))
            print("已保存 MCP 配置。", file=sys.stderr)
            return 0
        settings = read_config(config)
    except (OSError, ValueError, EOFError, RuntimeError, getpass.GetPassWarning):
        print("无法读取或保存 MCP 配置。请检查地址、令牌及文件权限（600）。", file=sys.stderr)
        return 2
    bridge(settings, args.client_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
