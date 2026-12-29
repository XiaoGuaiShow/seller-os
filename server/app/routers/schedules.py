"""定时任务 API。

个人账号管理本人的文字和店铺业务计划。部署内的原有任务沿用 agents 授权。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.core.security import current_user, require_user_info, workspace_id
from app.services.personal_reports import ScheduleRequest
from app.services import schedules as sc


def _require_schedules(info: dict[str, Any] = Depends(require_user_info)) -> None:
    principal = str(info.get("email") or "")
    if info.get("personal_workspace") or principal.startswith("tradeos:"):
        uid = info.get("id")
        if (info.get("personal_workspace") and info.get("role") == "user"
                and type(uid) is int and uid > 0 and principal == f"tradeos:{uid}"
                and "schedules" in info.get("permissions", [])
                and current_user.get() == info and workspace_id() == uid):
            return
        raise HTTPException(403, "请使用统一登录进入个人工作区")
    if info.get("role") != "admin":
        raise HTTPException(403, "无该板块访问权限")


router = APIRouter(dependencies=[Depends(_require_schedules)])


class TaskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)
    cron: str = Field(..., min_length=1, max_length=120)
    prompt: str = Field(default="", max_length=8000)
    business: ScheduleRequest | None = None
    skill: str = Field(default="", max_length=200)
    workspace: str = Field(default="", max_length=120)
    enabled: bool = True


class TaskPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)
    cron: str | None = Field(default=None, max_length=120)
    prompt: str | None = Field(default=None, max_length=8000)
    business: ScheduleRequest | None = None
    skill: str | None = Field(default=None, max_length=200)
    workspace: str | None = Field(default=None, max_length=120)
    enabled: bool | None = None


def _who(info: dict[str, Any]) -> tuple[str, bool]:
    return str(info.get("email") or info.get("id") or ""), (info.get("role") == "admin")


def _mine_or_404(task_id: str, info: dict[str, Any]) -> dict[str, Any]:
    principal, is_admin = _who(info)
    task = sc.get_task(task_id)
    if not task or not sc.task_visible(task, principal, is_admin) or not sc.permitted_task(task, info):
        raise HTTPException(status_code=404, detail="定时任务不存在")
    return task


@router.get("/schedules")
def list_schedules(info: dict[str, Any] = Depends(require_user_info)) -> dict[str, Any]:
    principal, is_admin = _who(info)
    tasks = [sc.page_task(t) for t in sc.list_tasks(principal, is_admin) if sc.permitted_task(t, info)]
    for t in tasks:
        t["next_text"] = sc.describe_cron(t["cron"]) if t["enabled"] else "已停用"
    # 时区照实回传，别让前端猜。cron 走的是服务器本地时区，跨时区的人
    # 按自己的钟理解「每天 09:00」就会踩空。
    return {"ok": True, "tasks": tasks, "timezone": sc.timezone_label()}


@router.post("/schedules")
def create_schedule(body: TaskBody,
                    info: dict[str, Any] = Depends(require_user_info)) -> dict[str, Any]:
    principal, is_admin = _who(info)
    if body.business and not is_admin and "store" not in info["permissions"]:
        raise HTTPException(403, "经营任务需要店铺看板权限")
    try:
        task = sc.create_task(
            name=body.name, cron=body.cron, prompt=body.prompt, skill=body.skill,
            workspace=body.workspace, enabled=body.enabled,
            principal=principal, role=("admin" if is_admin else "user"),
            personal_text=bool(info.get("personal_workspace")), business=body.business,
        )
    except (ValueError, sc.CronError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "task": sc.page_task(task) if task else None}


@router.patch("/schedules/{task_id}")
def patch_schedule(task_id: str, body: TaskPatch,
                   info: dict[str, Any] = Depends(require_user_info)) -> dict[str, Any]:
    _mine_or_404(task_id, info)
    try:
        fields = body.model_dump(exclude_none=True, exclude={"business"})
        task = sc.update_task(task_id, business=body.business, **fields)
    except (ValueError, sc.CronError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "task": sc.page_task(task) if task else None}


@router.delete("/schedules/{task_id}")
def delete_schedule(task_id: str,
                    info: dict[str, Any] = Depends(require_user_info)) -> dict[str, Any]:
    _mine_or_404(task_id, info)
    sc.delete_task(task_id)
    return {"ok": True, "deleted": task_id}


@router.get("/schedules/{task_id}/runs")
def schedule_runs(task_id: str, limit: int = Query(20, ge=1, le=100),
                  info: dict[str, Any] = Depends(require_user_info)) -> dict[str, Any]:
    _mine_or_404(task_id, info)
    return {"ok": True, "runs": sc.list_runs(task_id, limit)}


@router.post("/schedules/{task_id}/run")
async def run_schedule(task_id: str,
                       info: dict[str, Any] = Depends(require_user_info)) -> dict[str, Any]:
    """手动触发一次。和到点自动跑走完全同一条路 —— 包括只读那条底线。"""
    import asyncio
    task = _mine_or_404(task_id, info)
    try:
        run = await asyncio.to_thread(sc.run_task_now, task, "manual")
    except sc.AlreadyRunning as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, "run": run}


@router.post("/schedules/preview-cron")
def preview_cron(expr: str = Query(..., min_length=1, max_length=120)) -> dict[str, Any]:
    """校验 cron 并给出接下来几次触发时刻 —— 让人在保存前就看清它到底什么时候跑。"""
    import time as _t
    from datetime import datetime
    try:
        out, cursor = [], _t.time()
        for _ in range(5):
            cursor = sc.next_fire(expr, cursor)
            out.append(datetime.fromtimestamp(cursor).strftime("%Y-%m-%d %H:%M"))
        return {"ok": True, "next": out, "timezone": sc.timezone_label()}
    except sc.CronError as exc:
        return {"ok": False, "error": str(exc)}
