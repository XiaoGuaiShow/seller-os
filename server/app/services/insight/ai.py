"""AI 解读以程序事实为准，企业知识只解释方法。主脑不在线 / 超时时报告照样成立。"""
from __future__ import annotations

import asyncio
import contextvars
import json
import re
from typing import Any, Dict, Optional, Tuple

from app.core import json_lenient

AI_TIMEOUT_S = 300.0

RULES = (
    "规则：只引用下面给出的数字，没有的数不要编；不要承诺销量或利润；"
    "结论必须与给定的程序结论一致，不许改判；不要写「好的」「我先」之类的过程话，直接写正文；"
    "列表用 1. 2. 3. 或 -，不要用 [ ] 勾选框。"
)


# 这份报告用户选的智能体（jobs._run 在任务协程里设一次）。各报告里的 AI 调用不用逐个传 agent，
# 显式传了 agent 的以显式的为准。"" = 跟随全局。
job_agent: contextvars.ContextVar[str] = contextvars.ContextVar("insight_job_agent", default="")
job_kind: contextvars.ContextVar[str] = contextvars.ContextVar("insight_job_kind", default="")

# 只按服务端注册的报告类型选方法。用户输入、竞品 ASIN 和报告数据不参与企业检索。
_COMPETITION = ("竞品", "可比性")
_KEYWORD = ("搜索词", "相关性")
_METHODS = {
    "market_keyword": [_COMPETITION, _KEYWORD],
    "market_asin": [_COMPETITION, ("客诉", "质量问题")],
    "keyword_strategy": [_KEYWORD, ("搜索词", "广告组")],
    "playbook": [("单品贡献利润", "保本价"), ("广告指标", "归因窗口")],
    "deep_keyword": [_KEYWORD, _COMPETITION],
    "deep_competitor": [_COMPETITION, _KEYWORD],
    "deep_traffic": [("销量下降", "流量", "转化"), ("广告变化", "可比条件")],
    "deep_reviews": [("客诉", "质量问题")],
}


async def _generate(prompt: str, agent: str) -> Tuple[str, str]:
    """agent 为空 = 跟随全局智能体；给了 = 指定那一家（用不了就报错，不换别家顶替 —— 用户选它是有理由的）。"""
    from app.services import ai_synthesis_service as ai
    agent = agent or job_agent.get()
    if agent:
        return agent, await ai.generate_text_provider(agent, prompt)
    return await ai.run_text_chain(prompt, agent_retrieval=False)


generate = _generate     # 报告引擎以外（选品）也走这一个入口：同样的「跟随全局 / 指定一家」语义


async def _interpret_text(prompt: str, agent: str) -> Tuple[str, str]:
    from app.services import ai_synthesis_service as ai, company_evidence
    from app.services.agent_backends import registry

    from app.core.security import workspace_id
    if workspace_id() is not None:
        return await _generate(prompt, agent)
    topics = _METHODS.get(job_kind.get())
    if not topics:
        return await _generate(prompt, agent)
    # 在检索前锁定本轮选择，避免查完知识后全局切换，把正文交给别的智能体。
    selected = agent or job_agent.get() or ai.preferred_agent.get() or registry.current_id()
    if not ai.text_backend(selected).capabilities().native_knowledge:
        return await _generate(prompt, agent)
    token = ai.preferred_agent.set(selected)
    try:
        payload: dict = {}
        await asyncio.to_thread(company_evidence.attach, payload, "", topics=topics, product_lookup=False)
        if context := payload.get("system"):
            prompt = (context + "\n\n以上只说明方法和适用条件。示例数字不能当作本次事实，不能据此改写程序计算或结论。"
                      "仅在正文实际支持且范围相符时引用，缺少依据不影响下方数据解读。\n\n" + prompt)
        return await _generate(prompt, agent)
    finally:
        ai.preferred_agent.reset(token)


async def interpret(task: str, structure: str, facts: Dict[str, Any], *, limit: int = 900,
                    agent: str = "") -> Dict[str, Any]:
    """task：你是谁、要写给谁；structure：固定的小标题结构。返回 {text, provider, error}。"""
    prompt = (f"{task}\n请用中文 Markdown 写，结构固定为：\n{structure}\n{RULES}总长不超过 {limit} 字。\n\n"
              f"事实（JSON，数字由程序从数据源取得并计算）：\n{json.dumps(facts, ensure_ascii=False, indent=1, default=str)}")
    try:
        provider, text = await asyncio.wait_for(_interpret_text(prompt, agent), AI_TIMEOUT_S)
        return {"text": _clean(text), "provider": provider, "error": None}
    except asyncio.TimeoutError:
        return {"text": "", "provider": None, "error": f"AI 超过 {int(AI_TIMEOUT_S)} 秒没写完，数据部分不受影响"}
    except Exception as exc:  # noqa: BLE001 — 主脑不在线时报告照样成立
        return {"text": "", "provider": None, "error": str(exc)[:300] or type(exc).__name__}


async def structured(task: str, schema_hint: str, payload: Dict[str, Any], *, agent: str = "",
                     timeout: float = AI_TIMEOUT_S) -> Dict[str, Any]:
    """要 AI 回一段 JSON（评论打标签、Listing 改写、产品画像）。返回 {data, provider, error}；解析不了算失败。"""
    prompt = (f"{task}\n只输出一个 JSON，不要任何解释、不要代码块标记。格式：\n{schema_hint}\n\n"
              f"输入：\n{json.dumps(payload, ensure_ascii=False, default=str)}")
    try:
        provider, text = await asyncio.wait_for(_generate(prompt, agent), timeout)
    except asyncio.TimeoutError:
        return {"data": None, "provider": None, "error": f"AI 超过 {int(timeout)} 秒没回"}
    except Exception as exc:  # noqa: BLE001
        return {"data": None, "provider": None, "error": str(exc)[:300] or type(exc).__name__}
    data = parse_json(text)
    if data is None:
        return {"data": None, "provider": provider, "error": "AI 回的不是可解析的 JSON：" + text.strip()[:120]}
    return {"data": data, "provider": provider, "error": None}


def parse_json(text: str) -> Optional[Any]:
    """从 AI 回答里抠出 JSON：容忍 ```json 代码块和前后多余的字。"""
    if not text:
        return None
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.+?)```", s, re.S)
    if m:
        s = m.group(1).strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        a, b = s.find(opener), s.rfind(closer)
        if a != -1 and b > a:
            got = json_lenient.loads(s[a:b + 1])      # 修一次常见毛病（中文里的 ASCII 引号、末尾逗号）
            if got is not None:
                return got
    return None


_PREAMBLE = re.compile(r"^\s*(好的|好|明白|收到|我(先|来|会|将))[^\n]{0,60}\n+", re.S)


def _clean(text: str) -> str:
    """去掉开头的过程话（「好的，我先…」），去掉包在外面的 ```markdown 代码块。"""
    s = (text or "").strip()
    m = re.fullmatch(r"```(?:markdown|md)?\s*(.+?)```", s, re.S)
    if m:
        s = m.group(1).strip()
    for _ in range(2):
        s = _PREAMBLE.sub("", s, count=1)
    return s.strip()
