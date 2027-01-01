"""两项内置只读任务共用的部署归属。未配置沿用本地模式，配置异常一律停读。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from contextlib import asynccontextmanager

from app.core import hub_settings, security, tradeos, users
from app.core.config import settings
from app.services import lingxing_service as gateway
from app.services import store_accounts
from app.services.bi import connection, scope

OWNER_ENV = "SELLER_OS_SYNC_OWNER"
_RECHECK_SECONDS = 60


class Stopped(RuntimeError):
    """归属无法核验时不走常规重试、错误回写或旧账号兜底。"""


def next_delay(start: float, interval: int) -> float:
    """接管后按轮首计时。耗时超出一个周期时跳过错过的时点，不连跑补偿。"""
    if OWNER_ENV not in os.environ:
        return interval
    return interval - (time.monotonic() - start) % interval


def _digest(values: list) -> str:
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _sync_subject(uid: int) -> str:
    from app.core import account_access

    issuer = settings.tradeos_issuer
    subject = users.linked_subject(uid, issuer)
    user = subject and users.session_user(uid, issuer, subject)
    if not user:
        raise Stopped
    grants = account_access.effective(user)
    if not {"bi", "store"}.issubset(grants):
        raise Stopped
    return subject


def _identity(uid: int) -> tuple[str, str]:
    if not settings.tradeos_enabled or security.workspace_id() != uid:
        raise Stopped
    subject = _sync_subject(uid)
    accounts = store_accounts.active()
    if (not subject or len(accounts) != 1 or not accounts[0].primary
            or accounts[0].host != store_accounts.DEFAULT_HOST or not gateway.is_master_enabled()):
        raise Stopped
    return subject, _digest([uid, settings.tradeos_issuer, subject, accounts[0].host,
                             accounts[0].appid, hub_settings.get("bi_currency")])


def _directory(stores: dict) -> str:
    # 不绑定目录刷新时间、店名和当地日期。相同目录刷新、跨日均不应使另一个任务失效。
    return _digest([[*connection.store_identity(s), s["tz"], s["currency"], s["has_ads"]]
                    for _, s in sorted(stores.items())])


def binding() -> str:
    """供部署人员在已核实的个人上下文中生成，禁止从网页接受任务归属。"""
    uid = security.workspace_id()
    if uid is None:
        raise Stopped
    _, identity = _identity(uid)
    stores = scope.catalog(complete=True)["stores"]
    return f"tradeos:{uid}:{identity}:{_directory(stores)}"


class Owner:
    def __init__(self, uid: int, identity: str, directory: str, flag: str):
        self.uid = uid
        self.directory = directory
        self.stores: dict = {}
        self.valid_until = 0.0
        self.active = True
        self.version = self._version()
        self.subject, current = _identity(uid)
        if current != identity or hub_settings.get(flag) is not True:
            raise Stopped

    def _version(self) -> tuple:
        # 预先确认已有工作区，配错编号不能触发 user_data_dir() 自动创建目录。
        directory = settings.data_dir / "users" / str(self.uid)
        if not directory.is_dir() or directory.is_symlink() or directory.parent.is_symlink():
            raise Stopped
        path = hub_settings._path()
        if not path.is_file() or path.is_symlink():
            raise Stopped
        stat = path.stat()
        return stat.st_ino, stat.st_mtime_ns, stat.st_size

    def check(self) -> None:
        try:
            if (not self.active or security.workspace_id() != self.uid or self._version() != self.version
                    or _sync_subject(self.uid) != self.subject):
                raise Stopped
            if self.stores and _directory(scope.catalog(complete=True)["stores"]) != self.directory:
                raise Stopped
        except Exception:
            self.active = False
            raise Stopped from None

    async def verify(self) -> None:
        self.check()
        if time.monotonic() >= self.valid_until:
            try:
                if not await asyncio.to_thread(tradeos.task_account_active, self.subject):
                    raise Stopped
            except Exception:
                self.active = False
                raise Stopped from None
            self.valid_until = time.monotonic() + _RECHECK_SECONDS
            self.check()

    async def prepare(self) -> None:
        await self.verify()
        try:
            # 预热周期与目录时效都可能为半小时，不能拿即将到期的目录开始整批读取。
            catalog = scope.catalog(complete=True, fresh_for=600)
        except ValueError:
            # 不使用过期缓存，不从个人仓反推授权。
            await connection.verify_catalog()
            catalog = scope.catalog(complete=True)
        self.stores = catalog["stores"]
        if not self.stores or _directory(self.stores) != self.directory:
            raise Stopped
        self.check()


@asynccontextmanager
async def owner(flag: str):
    """只在原有后台循环使用。None 仅代表从未配置接管的本地部署。"""
    if security.current_user.get() is not None:
        raise Stopped
    value = os.environ.get(OWNER_ENV)
    if value is None:
        yield None
        return
    async with _assigned(value, flag) as job:
        yield job


@asynccontextmanager
async def trial_warehouse(stores: dict):
    """仅限同一主机管理员、同一主连接与已核验的店铺，仅读取经营分析窗口。"""
    from app.core import host_access

    value = os.environ.get(OWNER_ENV)
    if value is None:
        yield None
        return
    actor = security.current_user.get()
    accounts = store_accounts.active()
    if (security.workspace_id() is not None or hub_settings.get("lingxing_profit_trial") is not True
            or len(accounts) != 1 or not accounts[0].primary or not accounts[0].configured):
        raise Stopped
    original = (accounts[0].host, accounts[0].appid, hub_settings.get("bi_currency"))
    async with _assigned(value, "bi_sync_enabled", for_trial=True) as job:
        if not host_access.authorized(job.uid, settings.tradeos_issuer, job.subject):
            raise Stopped
        if actor is not None and (actor.get("role") != "admin" or actor.get("host_actor") != f"tradeos:{job.uid}"):
            raise Stopped
        personal = store_accounts.active()
        if len(personal) != 1 or original != (personal[0].host, personal[0].appid, hub_settings.get("bi_currency")):
            raise Stopped
        await job.prepare()
        if not stores or not set(stores).issubset(job.stores):
            raise Stopped
        if _directory(stores) != _directory({sid: job.stores[sid] for sid in stores}):
            raise Stopped
        yield job
        await job.verify()


@asynccontextmanager
async def _assigned(value: str, flag: str, *, for_trial: bool = False):
    match = re.fullmatch(r"tradeos:([1-9][0-9]{0,17}):([0-9a-f]{64}):([0-9a-f]{64})", value)
    if not match:
        raise Stopped
    uid = int(match[1])
    token = security.current_user.set({"id": uid, "email": f"tradeos:{uid}", "role": "user",
                                       "personal_workspace": True, "permissions": []})
    try:
        job = Owner(uid, match[2], match[3], flag)
        guard = gateway.scheduled_read_check.set(job.verify)
        try:
            if not for_trial:
                await job.prepare()
            yield job
        finally:
            job.active = False
            gateway.scheduled_read_check.reset(guard)
    finally:
        security.current_user.reset(token)
