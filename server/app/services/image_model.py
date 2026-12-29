"""任务台、图片翻译和 Listing 共用选定的生图来源，不自动切换。"""
from __future__ import annotations

import asyncio
import base64
import ipaddress
import re
import secrets
from io import BytesIO
from pathlib import Path
from typing import Any, Dict

import httpx
from PIL import Image

from app.core.errors import ServiceError
from app.core import hub_settings as _hs
from app.core import security
from app.core.config import settings
from app.services.agent_backends import host

_MAX_BYTES = 20 * 1024 * 1024
_SYNC = re.compile(r"^sync-[0-9a-f]{24}$")


def cfg() -> Dict[str, str]:
    c = _hs.load()
    if c.get("image_source", "api") != "api":
        return {"source": c["image_source"]}
    return {"model": str(c.get("image_model") or "").strip() or "gpt-image-2",
            "api_key": str(c.get("image_api_key") or "").strip(),
            "base_url": str(c.get("image_base_url") or "").strip().rstrip("/")}


_PERSONAL_BASE = "https://api.apimart.ai/v1"


def personal_status() -> dict:
    if security.workspace_id() is None:
        raise ServiceError(403, "仅个人账号可以操作")
    target = cfg()
    return {"image_ready": bool(target.get("api_key") and target.get("base_url")),
            "image_model": target["model"] if target.get("base_url") == _PERSONAL_BASE else "",
            "image_endpoint": _PERSONAL_BASE}


def set_personal_connection(key: str, model: str, *, disconnect: bool = False) -> dict:
    if security.workspace_id() is None:
        raise ServiceError(403, "仅个人账号可以操作")
    if not disconnect:
        if not re.fullmatch(r"[!-~]{1,512}", key):
            raise ServiceError(400, "请填写有效的生图密钥")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,119}", model):
            raise ServiceError(400, "请核对模型名称")
    _hs.save({"image_source": "api", "image_base_url": "" if disconnect else _PERSONAL_BASE,
              "image_api_key": "" if disconnect else key, "image_model": "" if disconnect else model})
    return personal_status()


def is_local(target: dict) -> bool:
    return target.get("source") == "local"


def require() -> Dict[str, str]:
    c = cfg()
    if is_local(c):
        return {**c, **host.image_target()}
    if "source" in c:
        raise ServiceError(400, "请选择有效的生图来源")
    if not c["base_url"] or not c["api_key"]:
        if security.workspace_id() is not None:
            raise ServiceError(400, "当前账号尚未配置生图接口")
        raise ServiceError(400, "请到系统配置 → 生图模型选择本机 Codex 或填写接口地址和密钥")
    return c


def status() -> dict:
    try:
        target = require()
    except ServiceError as exc:
        return {"ok": False, "detail": exc.detail}
    return {"ok": True, "detail": "本机 Codex 已连接，未试生成" if is_local(target) else "已配置"}


def ready() -> bool:
    return status()["ok"]


async def _reference(url: str) -> bytes:
    if url.startswith("data:image/"):
        return base64.b64decode(url.partition(",")[2], validate=True)
    # 不向 Mac 传 URL、路径或下载凭据。只连已校验的公网 IP，不跟随重定向。
    link = httpx.URL(url)
    if link.scheme not in ("https", "http") or not link.host or link.userinfo:
        raise ServiceError(400, "请上传参考图或使用公网图片链接")
    addresses = await asyncio.get_running_loop().getaddrinfo(link.host, link.port or 443)
    ips = [a[4][0] for a in addresses if ipaddress.ip_address(a[4][0]).is_global]
    if not ips:
        raise ServiceError(400, "请上传参考图或使用公网图片链接")
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        async with client.stream("GET", link.copy_with(host=ips[0]), headers={"Host": link.netloc},
                                 extensions={"sni_hostname": link.host}) as response:
            response.raise_for_status()
            buf = bytearray()
            async for chunk in response.aiter_bytes():
                buf.extend(chunk)
                if len(buf) > _MAX_BYTES:
                    raise ServiceError(413, "参考图超过 20 MB")
            return bytes(buf)


async def local_png(target: dict, prompt: str, size: str, urls: list[str | bytes]) -> bytes:
    if len(urls) > 4:
        raise ServiceError(400, "本机生图最多支持 4 张参考图")
    encoded = []
    total = 0
    try:
        for url in urls:
            raw = url if isinstance(url, bytes) else await _reference(url)
            total += len(raw)
            if total > _MAX_BYTES:
                raise ServiceError(413, "参考图合计超过 20 MB")
            with Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as im:
                im.verify()
            encoded.append(base64.b64encode(raw).decode("ascii"))
    except (OSError, ValueError, SyntaxError, httpx.HTTPError, httpx.InvalidURL, Image.DecompressionBombError) as exc:
        raise ServiceError(400, "无法读取参考图，请使用有效的 PNG、JPEG 或 WebP 图片") from exc
    if not is_local(cfg()):
        raise ServiceError(409, "生图来源已切换，已停止本机任务")
    session = {k: target[k] for k in ("agent", "key", "model")}
    return await host.generate_png(session, f"目标画布 {size}，请匹配宽高比。\n{prompt}", encoded)


def headers(c: Dict[str, str]) -> Dict[str, str]:
    return {"Authorization": f"Bearer {c['api_key']}", "Content-Type": "application/json"}


def _dir() -> Path:
    return security.business_path(settings.data_dir / "image_sync", directory=True)


def task_of(payload: Any) -> str:
    """提交成功后的任务号。同步返回图片的平台没有任务号，就地存下来，给一个本地的号。

    这样上层只有一种流程：提交 → 等 → 取图，不用为两种平台各写一遍。
    """
    data = payload.get("data") if isinstance(payload, dict) else None
    first = data[0] if isinstance(data, list) and data else data if isinstance(data, dict) else {}
    first = first if isinstance(first, dict) else {}
    tid = first.get("task_id") or first.get("id") or (payload.get("task_id") if isinstance(payload, dict) else "")
    if tid:
        return str(tid)
    b64, url = first.get("b64_json"), first.get("url")
    if isinstance(url, list):
        url = url[0] if url else ""
    if not b64 and not url:
        return ""
    sid = "sync-" + secrets.token_hex(12)
    if b64:
        (_dir() / f"{sid}.bin").write_bytes(base64.b64decode(str(b64).split(",")[-1]))
    else:
        (_dir() / f"{sid}.url").write_text(str(url), encoding="utf-8")
    for old in sorted(_dir().iterdir(), key=lambda f: f.stat().st_mtime)[:-80]:
        old.unlink(missing_ok=True)
    return sid


def sync_result(task_id: str) -> tuple[bytes, str] | None:
    """本地任务号 → (图片字节, 图片地址)，二者有一个。不是本地的返回 None。"""
    if not _SYNC.match(task_id or ""):
        return None
    b, u = _dir() / f"{task_id}.bin", _dir() / f"{task_id}.url"
    if b.exists():
        return b.read_bytes(), ""
    if u.exists():
        return b"", u.read_text("utf-8")
    raise ServiceError(404, "这次生成的图片已经清理了，重新生成一次")
