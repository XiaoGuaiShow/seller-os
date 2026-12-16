"""AI 深度分析：全量图片视觉洞察 + 技能增强的结构化产品分析（后台 job）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from app.core.security import require_user


from app.services.listing import analyze as _svc
from app.services.listing import review

router = APIRouter()


@router.post("/projects/{project_id}/ai-analyze")
async def ai_analyze_endpoint(project_id: str, _user: str = Depends(require_user)):
    """启动 AI 分析后台任务，立即返回 job。"""
    return await _svc.start_ai_analyze(project_id=project_id)


@router.post("/projects/{project_id}/reviews")
async def review_listing(project_id: str, body: review.ReviewRequest, _user: str = Depends(require_user)):
    return await review.start(project_id, body)


@router.get("/projects/{project_id}/reviews")
def review_history(project_id: str, offset: int = 0, _user: str = Depends(require_user)):
    return review.history(project_id, max(0, offset))
