"""容器内的可选 Mac 执行通道。宿主主动连接，不监听网络，不持久化任务。"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time

from app.core.config import settings

LIMIT = 1024 * 1024
IMAGE_LIMIT = 32 * LIMIT  # 20 MiB 图片转为 base64 后仍需给 JSON 留空间
FRESH = 390  # 覆盖 300 秒单次执行和下一次心跳。实际发送前宿主仍逐次核对身份。


def root() -> Path:
    return Path(settings.data_dir) / "quota"


def endpoint() -> Path:
    return root() / "local-agents.sock"


def snapshot() -> Path:
    return root() / "local-agents.json"


def heartbeat(now: float) -> str:
    """Observe the local worker without triggering a sync or returning its catalog."""
    try:
        if not endpoint().is_socket():
            return "offline" if snapshot().is_file() else "unknown"
        data = json.loads(snapshot().read_bytes())
        if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
            return "unknown"
        age = now - data["at"]
        if age < -5:
            return "unknown"
        return "online" if age < FRESH else "offline"
    except (OSError, KeyError, ValueError, TypeError):
        return "unknown"


def read() -> dict:
    try:
        if endpoint().is_socket():
            value = json.loads(snapshot().read_bytes())
            if -5 <= time.time() - value["at"] < FRESH and isinstance(value["items"], dict):
                return value["items"]
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return {}


def line(obj: dict) -> bytes:
    data = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
    limit = IMAGE_LIMIT if obj.get("action") == "image" or "png" in obj else LIMIT
    if len(data) >= limit:
        raise ValueError("request too large")
    return data + b"\n"


def refresh() -> None:
    if not endpoint().is_socket():
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(12)
            client.connect(str(endpoint()))
            client.sendall(line({"action": "sync"}))
            client.recv(256)
    except OSError:
        pass  # 展示最近一次有效快照，过期后不可选


async def request(payload: dict) -> dict:
    limit = IMAGE_LIMIT if payload.get("action") == "image" else LIMIT
    reader, writer = await asyncio.open_unix_connection(str(endpoint()), limit=limit)
    try:
        writer.write(line(payload))
        await writer.drain()
        return json.loads(await reader.readuntil())
    finally:
        writer.close()


async def serve():
    """管道一次仅允许一个请求。客户端中止时发取消信号并消费对应应答，绝不重发。"""
    import fcntl
    root().mkdir(parents=True, exist_ok=True)
    lock = endpoint().with_suffix(".lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    endpoint().unlink(missing_ok=True)
    stdin = asyncio.StreamReader(limit=IMAGE_LIMIT)
    loop = asyncio.get_running_loop()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(stdin), sys.stdin.buffer)
    busy = asyncio.Lock()
    closed = asyncio.Event()
    synced = asyncio.Event()
    synced.set()

    async def exchange(payload, reader=None):
        sys.stdout.buffer.write(line(payload))
        sys.stdout.buffer.flush()
        reply = asyncio.create_task(stdin.readuntil())
        gone = asyncio.create_task(reader.read(1)) if reader else None
        try:
            if gone:
                done, _ = await asyncio.wait([reply, gone], return_when=asyncio.FIRST_COMPLETED)
                if reply not in done:
                    sys.stdout.buffer.write(line({"action": "cancel", "id": payload["id"]}))
                    sys.stdout.buffer.flush()
            result = json.loads(await reply)
            if result.get("id") != payload.get("id"):
                raise ValueError("out of order")
            if result.get("items"):
                raw = line({"at": time.time(), "items": result.pop("items")})
                with tempfile.NamedTemporaryFile(dir=root(), delete=False) as tmp:
                    tmp.write(raw)
                os.replace(tmp.name, snapshot())
            return result
        except BaseException:
            closed.set()
            raise
        finally:
            if gone:
                gone.cancel()
            reply.cancel()

    async def handle(reader, writer):
        try:
            raw = await asyncio.wait_for(reader.readuntil(), 10)
            data = json.loads(raw)
            action = data.get("action")
            if action != "image" and len(raw) >= LIMIT:
                return
            # 只等待正在进行的目录刷新。并发执行请求仍拒绝排队。
            if action in ("text", "image") and not synced.is_set():
                await asyncio.wait_for(synced.wait(), 11)
            if busy.locked() or closed.is_set():
                answer = {"error": "busy"}
            elif action not in ("sync", "text", "image"):
                return
            else:
                async with busy:
                    data["id"] = os.urandom(12).hex()
                    answer = await asyncio.wait_for(exchange(data, reader if action != "sync" else None), 350)
            writer.write(line(answer))
            await writer.drain()
        except (ValueError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
            pass
        finally:
            writer.close()

    try:
        async with busy:
            await asyncio.wait_for(exchange({"action": "sync"}), 40)
        server = await asyncio.start_unix_server(handle, path=endpoint(), limit=IMAGE_LIMIT)
        endpoint().chmod(0o600)
        async with server:
            while not closed.is_set() and not stdin.at_eof():
                try:
                    await asyncio.wait_for(closed.wait(), 40)
                except TimeoutError:
                    if not busy.locked():
                        async with busy:
                            synced.clear()
                            try:
                                await asyncio.wait_for(exchange({"action": "sync"}), 40)
                            finally:
                                synced.set()
    finally:
        endpoint().unlink(missing_ok=True)
        lock.close()


if __name__ == "__main__":
    os.umask(0o077)
    asyncio.run(serve())
