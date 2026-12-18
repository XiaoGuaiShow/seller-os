"""Skill Tools router — auto-generated visual panels from Skill SKILL.md.

Endpoints:
  GET  /api/skill-tools/list   → all executable skills with parsed inputs schema
  POST /api/skill-tools/run    → execute a skill with user-provided params
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import threading
import time
from typing import Any, AsyncGenerator
from pydantic import BaseModel, Field

from app.core.errors import ServiceError
from app.services import agent_skills, skill_repo

logger = logging.getLogger("seller_os.services.skill_tools")


# ── Models ────────────────────────────────────────────────────────────────

class SkillToolMeta(BaseModel):
    """A skill exposed as an executable tool."""
    name: str
    category: str | None
    description: str | None
    description_zh: str | None = None
    icon: str = "⊞"
    inputs: list[dict[str, Any]] = Field(default_factory=list)
    has_execution: bool = False  # whether the skill has a clear execution flow
    pinned: bool = False         # pinned skills get their own sidebar entry
    # --- Tool Spec (from the frontmatter `tool:` block, when present) -------
    # These let the visual layer faithfully render the skill instead of
    # guessing. Absent on legacy skills → sensible defaults.
    kind: str | None = None          # report | transform | lookup | workflow
    runtime: str | None = None       # llm-only | mcp
    output_format: str = "markdown"  # markdown | text | table
    exportable: bool = False
    sample_params: dict[str, Any] = Field(default_factory=dict)


class SkillToolListResponse(BaseModel):
    tools: list[SkillToolMeta]
    categories: dict[str, int]  # category → count


class RunToolBody(BaseModel):
    skill_name: str = Field(..., description="skill name")
    params: dict[str, Any] = Field(default_factory=dict, description="user-provided parameters")


# ── Input schema parsing ─────────────────────────────────────────────────

def _parse_inputs_from_body(body: str) -> list[dict[str, Any]]:
    """Extract input definitions from SKILL.md body.

    Looks for patterns like:
      - `{{asin}}` or `{{asin:placeholder}}` template variables
      - Explicit `inputs:` YAML block in frontmatter (preferred)

    Returns list of {name, type, label, required, placeholder, default, options}.
    """
    inputs = []
    seen = set()

    # Pattern 1: {{var}} or {{var:default}} template variables
    for m in re.finditer(r'\{\{(\w+)(?::([^}]*))?\}\}', body):
        name = m.group(1)
        default = m.group(2) or ""
        if name in seen or name in ("end", "else", "endif"):
            continue
        seen.add(name)
        inputs.append({
            "name": name,
            "type": "text",
            "label": name.replace("_", " ").title(),
            "required": not bool(default),
            "placeholder": default or f"Enter {name}",
            "default": default,
        })

    return inputs


def _normalize_input_list(raw: Any) -> list[dict[str, Any]]:
    """Normalize a raw inputs list into the shape the frontend form expects."""
    if not isinstance(raw, list):
        return []
    inputs = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        inputs.append({
            "name": item.get("name", ""),
            "type": item.get("type", "text"),
            "label": item.get("label", item.get("name", "")),
            "required": bool(item.get("required", False)),
            "placeholder": item.get("placeholder", ""),
            "default": item.get("default", ""),
            "options": item.get("options", []),
        })
    return inputs


def _parse_inputs_from_frontmatter(fm: dict) -> list[dict[str, Any]]:
    """Parse inputs from the top-level frontmatter 'inputs' key if present."""
    return _normalize_input_list(fm.get("inputs"))


def _tool_block(fm: dict) -> dict:
    """Return the explicit `tool:` spec block, or {} if absent/malformed."""
    t = fm.get("tool")
    return t if isinstance(t, dict) else {}


def _resolve_inputs(fm: dict, body: str) -> list[dict[str, Any]]:
    """Authoritative input schema, in precedence order:
    explicit tool.inputs → top-level inputs → {{var}} scraped from the body.
    Reading the explicit spec first is what kills the old "form silently
    degrades to no-params" failure mode."""
    tool = _tool_block(fm)
    from_spec = _normalize_input_list(tool.get("inputs"))
    if from_spec:
        return from_spec
    from_fm = _parse_inputs_from_frontmatter(fm)
    if from_fm:
        return from_fm
    return _parse_inputs_from_body(body)


def _build_meta(detail, pinned: bool) -> "SkillToolMeta":
    """Build a SkillToolMeta from a SkillDetail, reading the Tool Spec block."""
    fm = detail.frontmatter
    tool = _tool_block(fm)
    inputs = _resolve_inputs(fm, detail.content_body)

    kind = tool.get("kind") or None
    runtime = tool.get("runtime") or None
    output = tool.get("output") if isinstance(tool.get("output"), dict) else {}
    output_format = str(output.get("format") or "markdown")
    exportable = bool(output.get("exportable", False))
    sample = tool.get("sample_params") if isinstance(tool.get("sample_params"), dict) else {}

    has_execution = bool(
        kind
        or fm.get("inputs")
        or re.search(r'\{\{\w+', detail.content_body)
        or "step" in detail.content_body.lower()[:500]
    )

    return SkillToolMeta(
        name=detail.name,
        category=detail.category,
        description=detail.description,
        description_zh=detail.description_zh,
        icon=_detect_icon(fm, detail.category),
        inputs=inputs,
        has_execution=has_execution,
        pinned=pinned,
        kind=kind,
        runtime=runtime,
        output_format=output_format,
        exportable=exportable,
        sample_params=sample,
    )


def _detect_icon(fm: dict, category: str | None) -> str:
    """Pick an icon based on category or frontmatter."""
    if fm.get("icon"):
        return str(fm["icon"])
    cat = (category or "").lower()
    if "amazon" in cat:
        return "◈"
    if "research" in cat:
        return "◎"
    if "creative" in cat:
        return "◇"
    if "devops" in cat or "software" in cat:
        return "⚙"
    if "data" in cat:
        return "▦"
    if "media" in cat:
        return "◉"
    if "mlops" in cat or "inference" in cat:
        return "▣"
    return "⊞"


class PinBody(BaseModel):
    skill_name: str
    pinned: bool


_ANSI_RE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")


def _skill_prompt(skill_name: str, params: dict) -> str:
    """把「技能 + 用户填的参数」组织成一次任务指令。"""
    # `task` is the universal free-form input the store shows for skills without
    # a declared input schema — surface it as the task itself, not a mere param.
    task = str((params or {}).get("task") or "").strip()
    rest = {k: v for k, v in (params or {}).items() if k != "task" and v}
    params_section = "\n".join(f"- {k}: {v}" for k, v in rest.items())
    return (
        f"请执行 skill「{skill_name}」。\n\n"
        + (f"## 任务要求\n{task}\n\n" if task else "")
        + f"## 用户提供的参数\n{params_section or '（无额外参数）'}\n\n"
        + "按该 skill 定义的步骤执行并输出结果。"
    )


_MARKETING = "company/amazon-marketing"
_KEYWORDS = f"{_MARKETING}/skills/keyword-research"
_COPY_AUDIT = f"{_MARKETING}/skills/listing-audit"
_OPTIMIZE = f"{_MARKETING}/skills/listing-optimizer"
_ONBOARD = f"{_MARKETING}/skills/product-onboarding"
_COMPETITORS = f"{_MARKETING}/skills/competitor-analysis"
_APLUS = f"{_MARKETING}/skills/a-plus-content"
_MARKETING_SKILLS = {_KEYWORDS, _COPY_AUDIT, _OPTIMIZE, _ONBOARD, _COMPETITORS, _APLUS}


def _marketing_context(name: str, task: str) -> tuple[list[str], list[tuple[str, ...]]]:
    """按任务选包内的固定资料及检索主题。输入只能决定是否加载，不能指定文件路径。"""
    files = ["references/product-evidence.md"]
    topics = []
    if name == _KEYWORDS:
        files.append("templates/keyword-map.md")
        topics.append(("搜索词", "相关性"))
    elif name == _COMPETITORS:
        topics.append(("竞品", "可比性"))
        if re.search(r"差评|客诉|质量问题|投诉", task):
            topics.append(("客诉", "质量问题"))
    elif name == _APLUS:
        if re.search(r"模块|版位|尺寸|布局|品牌故事|module|brand story|premium\s*full\s*image", task, re.I):
            files.append("skills/a-plus-content/references/module-catalog.md")
        if re.search(r"换图|批量上传|续办|断点", task):
            topics.append(("换图", "批量上传", "断点续办"))
        if re.search(r"版位|尺寸|布局|像素|分辨率|展示要求", task):
            topics.append(("主图", "版位", "展示要求"))
    elif name in (_ONBOARD, _OPTIMIZE, _COPY_AUDIT):
        topics.append(("型号", "规格证据"))
        if name == _ONBOARD:
            files.append("templates/product-context.template.md")
            topics.append(("产品版本", "资料分工"))
        if name == _COPY_AUDIT and re.search(r"图文|主图|副图|图片|整页|整批", task):
            topics.append(("图文事实", "审核"))
        if name == _OPTIMIZE:
            full = re.search(r"完整.{0,5}listing|全套文案|整套文案|full listing", task, re.I)
            sections = {
                "title": r"标题|title", "bullets": r"五点|卖点|bullet",
                "description": r"描述|description", "backend-search-terms": r"后台词|后台搜索词|search terms",
                "variation-children": r"父体|子体|变体|variation", "full-listing-output": r"完整文案",
            }
            for key, pattern in sections.items():
                if full or re.search(pattern, task, re.I):
                    files.append(f"skills/listing-optimizer/references/{key}.md")
        if re.search(r"父体|子体|变体|variation", task, re.I):
            topics.append(("变体", "父体"))
    if name != _COMPETITORS and re.search(r"认证|证书|\b(?:UL|ETL|CSA)\b", task, re.I):
        topics.append(("认证范围", "市场准入"))
    if name in (_KEYWORDS, _COPY_AUDIT, _OPTIMIZE) and re.search(r"后台词|后台搜索词|search terms", task, re.I):
        files.append("references/backend-keywords-guide.md")
        topics.append(("后台搜索词", "长度"))
    return files, topics


def _prepare_marketing_task(payload: dict, name: str, body: str, task: str) -> None:
    """公司营销包按本轮任务取证。纯文本技能保持禁用工具，其他技能保留原只读计划。"""
    from app.services import company_evidence

    if name not in _MARKETING_SKILLS:
        return
    text_only = name in (_KEYWORDS, _COPY_AUDIT)
    files, topics = _marketing_context(name, task)
    material = [body.strip() if text_only else payload.get("system") or body.strip()]
    for rel in files:
        try:
            path = skill_repo._safe_path(_MARKETING, rel)
            if path.stat().st_size > 64 * 1024:
                raise ValueError("oversized")
            text = path.read_text(encoding="utf-8").strip()
            if not text:
                raise ValueError("empty")
        except (OSError, ValueError, ServiceError):
            raise ServiceError(409, f"技能包缺少可用的 {rel}，请检查完整技能包后再运行。") from None
        material.append(f"[{rel}]\n{text}")

    if text_only:
        payload["use_tools"] = False
        material.append("本次仅处理用户提供的文字和本轮资料。按用户要求的范围直接交付，不做完整评分。")
    else:
        material.append("本轮只读，只交付分析或草稿。不得建档、覆盖原件、上传或发布。")
    material.append("仅使用已核对的商品事实。未提供的字段、原件和实测指标注明未核实，不补造数据。"
                    "模板示例不代表商品事实或平台规定。未取得企业正文时说明缺口，不声称已核对公司依据。")
    if name == _APLUS:
        material.append("批量换图流程不能证明图片规范、尺寸或发布资格。缺少适用的图片规则或官方依据时，列明待核项。")
    if name == _COPY_AUDIT:
        material.append("图文审核 SOP 仅用于说明核对步骤。当前只审核文字，不能声称已看图、已逐页取证或已完成整批审核。")
    if name == _COMPETITORS:
        material.append("竞品标识和页面声明只用于竞品观察，不据此匹配自有型号或证明自有商品参数。")
    payload.update(system="\n\n".join(material), approval="none")
    company_evidence.attach(payload, task, topics=topics, product_lookup=name != _COMPETITORS)


async def _run_skill_agent(skill_name: str, params: dict, skill_body: str,
                           skill_dir: str = ""):
    """用 ivyea-agent 执行一个技能，边跑边把正文流出去。

    两处和老实现（`hermes -z --skills <name> --yolo`）不一样，都是有意的：

    1. **说明书用 system 上下文注入，而不是 `--skills <name>`。**
       Skill 中心的技能库（data_dir/skills，SKILL.md + frontmatter）和 agent 自己的
       技能库（~/.ivyea/skills，skill.json + SKILL.md）不是一套东西，按 id 去
       agent 那边查是查不到的。所以直接把 SKILL.md 正文当说明书交给它。

       但**目录是真实存在的**（就在 Skill 中心的技能库里），所以要把绝对路径告诉它。
       原先那句无条件的"不要去文件系统里找"是个错误的创可贴：技能正文里写着
       "运行 scripts/xxx.py"，材料就在盘上，却既不给路径又禁止它去找。

    2. **默认只读，不复刻 `--yolo`。**
       `--yolo` 等于网页上点一个按钮，就让 agent 在无人值守的情况下随意写文件、
       执行命令。这条路上线以来没有任何真实运行记录（历史里只有测试产物），
       没有兼容包袱，所以直接按现在的安全标准来：分析、给方案、产出文本可以，
       要落地写入时它会把计划摆出来，由人去对应板块执行。
    """
    from app.services import ivyea_agent_service as agent_svc

    status = agent_svc.ensure_available()
    if not status.get("available"):
        yield ("error", f"SellerAgent 不可用：{status.get('error') or '服务未连接'}")
        return

    payload = {
        "message": _skill_prompt(skill_name.rsplit("/", 1)[-1], params),
        "system": (
            "[必须遵循的技能说明书]\n" + (skill_body or "").strip()
            + "\n\n要求：\n"
            + (f"1. 这个 skill 的文件目录是 `{skill_dir}`，说明书里提到的 scripts/、references/ "
               "等相对路径都在它下面，需要时按绝对路径读取（**只读，不要往里写**）。\n"
               if skill_dir else
               "1. 说明书全文已在上面，**不要去文件系统里找这个 skill 的目录**——它不在你的技能库里，找不到是正常的，白费步数。\n")
            + "2. 严格按上面的步骤执行；需要事实依据时调用工具取真实数据，不要凭空编造。\n"
            "3. 当前为只读模式：需要写文件或改线上数据时，把要做什么写清楚交给用户，不要尝试直接执行。"
        ),
        "plan_mode": True,          # 只读：写操作只出计划，不落地
        "persist": False,           # 技能执行有自己的历史存储，不占会话库
        "inject_retrieval": True,
    }

    if skill_name in _MARKETING_SKILLS:
        # 产品资料可能要读取远端卡片和 PDF，不阻塞事件循环。
        await asyncio.to_thread(_prepare_marketing_task, payload, skill_name, skill_body, str(params.get("task") or ""))

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
    stopped = threading.Event()

    def send(kind: str, text: str) -> None:
        if not stopped.is_set():
            loop.call_soon_threadsafe(queue.put_nowait, (kind, text))

    def _pump() -> None:
        """在线程里消费阻塞式 SSE，把事件搬进 asyncio 队列。"""
        try:
            for event, data in agent_svc.chat_stream_events(payload):
                if stopped.is_set():
                    return
                data = data or {}
                if event == "token":
                    text = str(data.get("text") or "")
                    if text:
                        send("ivyea-agent", text)
                elif event == "cancelled" or (event == "final" and data.get("cancelled")):
                    send("error", "技能执行已取消，未生成完整结果")
                    return
                elif event == "error" or (event == "final" and data.get("ok", True) is not True):
                    send("error", str(data.get("detail") or data.get("error") or "执行失败"))
                    return
                elif event == "final":
                    # token 可能跨多轮工具调用。最终正文含收尾时补齐的知识引用。
                    text = data.get("text")
                    if isinstance(text, str) and text.strip():
                        send("__final__", text)
                    else:
                        send("error", "技能未返回有效的最终答案")
                    return
            send("error", "技能执行中断，未收到最终答案")
        except Exception as exc:  # noqa: BLE001
            send("error", f"SellerAgent 执行失败：{exc}")

    task = loop.run_in_executor(None, _pump)
    try:
        while True:
            item = await queue.get()
            yield item
            if item[0] in ("__final__", "error"):
                return
    finally:
        stopped.set()
        task.cancel()


def _fill_params(body: str, params: dict) -> str:
    """Substitute {{name}} placeholders in the body with provided param values."""
    out = body
    for k, v in (params or {}).items():
        out = out.replace("{{" + str(k) + "}}", str(v))
    return out


async def _run_llm_only(detail, params: dict):
    """Execute a runtime=llm-only skill.

    If any param value is a base64 data-URI image, routes to Claude Vision via
    the main brain. Otherwise plain text.
    """
    from app.services import ai_synthesis_service

    # Separate image params from text params.
    images_b64 = [v for v in (params or {}).values()
                  if isinstance(v, str) and v.startswith("data:image/")]
    text_params = {k: v for k, v in (params or {}).items()
                   if not (isinstance(v, str) and v.startswith("data:"))}

    filled = _fill_params(detail.content_body, text_params)
    task = str((params or {}).get("task") or "").strip()
    params_section = "\n".join(
        f"- {k}: {'[图片已附]' if isinstance(v, str) and v.startswith('data:') else v}"
        for k, v in (params or {}).items() if v and k != "task"
    )
    prompt = (
        "你是一个严格按说明书执行任务的助手。请按下面这份 Skill 说明完成任务，"
        "直接输出最终结果（Markdown），不要解释你在做什么。\n\n"
        + (f"## 任务要求\n{task}\n\n" if task else "")
        + f"## 用户提供的参数\n{params_section or '（无额外参数）'}\n\n"
        + f"## Skill 说明\n{filled}\n"
    )

    if images_b64:
        async for prov, chunk in ai_synthesis_service.stream_vision(prompt, images_b64):
            yield prov, chunk
    else:
        async for prov, chunk in ai_synthesis_service.stream_text(prompt):
            yield prov, chunk


# ── One-click 工具化 (propose a Tool Spec for a doc-style skill) ─────────────

class EnrichBody(BaseModel):
    skill_name: str


# ── One-click AI repair (propose, review-first — does NOT auto-write) ────────

class RepairBody(BaseModel):
    skill_name: str
    error: str = Field("", description="execution error to feed the repair model")


# ── 路由用的业务入口（路由函数体原样下沉）──────────────────────────────

def list_tools(category: str | None = None, q: str | None = None) -> SkillToolListResponse:
    """List all skills as executable tools, with parsed input schemas."""
    metas = skill_repo.list_skills()
    tools: list[SkillToolMeta] = []

    for m in metas:
        # Filter
        if category and (m.category or "") != category:
            continue
        if q:
            needle = q.lower()
            if (needle not in m.name.lower()
                and needle not in (m.description or "").lower()
                and needle not in (m.description_zh or "").lower()):
                continue

        # Load full detail to parse the Tool Spec / inputs schema.
        try:
            detail = skill_repo.get_skill(m.name)
        except Exception:
            continue

        tools.append(_build_meta(detail, bool(getattr(m, "pinned", False))))

    # Build category counts
    cats: dict[str, int] = {}
    for t in tools:
        key = t.category or "(uncategorized)"
        cats[key] = cats.get(key, 0) + 1

    return SkillToolListResponse(
        tools=tools,
        categories=dict(sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))),
    )


def list_pinned_tools() -> list[SkillToolMeta]:
    """Pinned skills only — drives the dynamic sidebar entries. Cheap: no body parse."""
    out: list[SkillToolMeta] = []
    for m in skill_repo.list_skills():
        if not getattr(m, "pinned", False):
            continue
        try:
            out.append(_build_meta(skill_repo.get_skill(m.name), True))
        except Exception:
            out.append(SkillToolMeta(
                name=m.name, category=m.category, description=m.description,
                description_zh=m.description_zh, icon="⊞", inputs=[],
                has_execution=True, pinned=True,
            ))
    return out


def pin_tool(body: PinBody) -> SkillToolMeta:
    """Pin/unpin a skill so it shows (or hides) as a dedicated sidebar tool."""
    try:
        skill_repo.set_pinned(body.skill_name, body.pinned)
        detail = skill_repo.get_skill(body.skill_name)
    except Exception as exc:
        raise ServiceError(404, f"Skill not found: {exc}")
    return _build_meta(detail, bool(body.pinned))


def list_runs(skill_name: str, limit: int = 50) -> list[dict]:
    """List recent runs for a skill (newest first). skill_name in query because
    skill names contain forward slashes."""
    from app.services import skill_runs
    return skill_runs.list_runs(skill_name, limit=max(1, min(limit, 200)))


def get_run(run_id: str, skill_name: str) -> dict:
    from app.services import skill_runs
    rec = skill_runs.get_run(skill_name, run_id)
    if rec is None:
        raise ServiceError(404, "run not found")
    return rec


def delete_run(run_id: str, skill_name: str) -> dict:
    from app.services import skill_runs
    return {"ok": skill_runs.delete_run(skill_name, run_id)}


async def enrich_tool(body: EnrichBody) -> dict:
    """Propose a Tool Spec (inputs + tool block) for a doc-style skill so it
    becomes a parameterized visual tool. Review-first: returns a preview, the
    frontend applies it via the skill update endpoint after user confirmation."""
    from app.services import skill_architect

    try:
        detail = skill_repo.get_skill(body.skill_name)
    except Exception as exc:
        raise ServiceError(404, f"Skill not found: {exc}")

    md = skill_repo._serialize_skill_md(dict(detail.frontmatter or {}), detail.content_body)
    try:
        return await skill_architect.enrich_and_validate(detail.name, md)
    except Exception as exc:
        raise ServiceError(502, f"AI 工具化失败: {exc}")


async def repair_tool(body: RepairBody) -> dict:
    """Propose a fixed SKILL.md for a tool that failed to run. Returns a preview
    for the user to review; it does NOT write — the frontend applies it via the
    skill update endpoint after the user confirms (审核制)."""
    from app.services import skill_architect

    try:
        detail = skill_repo.get_skill(body.skill_name)
    except Exception as exc:
        raise ServiceError(404, f"Skill not found: {exc}")

    fm0 = dict(detail.frontmatter or {})
    md = skill_repo._serialize_skill_md(fm0, detail.content_body)
    errors = [body.error] if body.error.strip() else ["执行报错，请修复该 Skill 使其能正常执行"]

    try:
        fixed = await skill_architect._repair(md, errors)
    except Exception as exc:
        raise ServiceError(502, f"AI 修复失败: {exc}")

    fm, bd = skill_repo._parse_skill_md(fixed)
    # Preserve identity: never let repair rename the skill.
    fm["name"] = fm0.get("name") or detail.name.rsplit("/", 1)[-1]
    verrs, vwarn = skill_architect.validate_skill_md(fm, bd)
    preview = skill_repo._serialize_skill_md(fm, bd)
    return {
        "name": detail.name,
        "frontmatter": fm,
        "body": bd,
        "preview": preview,
        "validation": {"ok": not verrs, "errors": verrs, "warnings": vwarn},
    }


def run_events(skill_name: str, params: dict, user: str) -> AsyncGenerator[dict, None]:
    """运行一个技能，返回事件流（phase / token / error / done）。

    技能找不到时**在调用时**就抛 ServiceError(404)，而不是等到开始读流 —— 这样
    路由还能回一个正常的 404，而不是一条 200 的流里夹一个 error 事件。

    Runtime routing (from the Tool Spec `tool.runtime`):
      · llm-only → 主脑纯文本
      · mcp / unset → ivyea-agent 带工具执行（说明书注入 system，默认只读）
    Every run is recorded to the lightweight history store.
    """
    from app.services import skill_runs

    try:
        detail = skill_repo.get_skill(skill_name)
    except Exception as exc:
        raise ServiceError(404, f"Skill not found: {exc}")

    tool = _tool_block(detail.frontmatter)
    runtime = str(tool.get("runtime") or "").lower()

    async def events() -> AsyncGenerator[dict, None]:
        start = time.time()
        chunks: list[str] = []
        final_text: str | None = None
        provider_used = ""
        err: str | None = None
        yield {"type": "phase", "phase": "executing"}
        try:
            if runtime == "llm-only":
                gen = _run_llm_only(detail, params)
            else:
                gen = _run_skill_agent(detail.name, params, detail.content_body,
                                       agent_skills.skill_dir(detail.name))

            async with contextlib.aclosing(gen):
                async for prov, chunk in gen:
                    if prov == "error":
                        err = chunk or "执行失败"
                        break
                    if runtime != "llm-only" and prov == "__final__":
                        final_text = chunk
                        break
                    provider_used = prov
                    if runtime == "llm-only":
                        chunks.append(chunk)
                    yield {"type": "token", "text": chunk, "provider": prov}
        except Exception as exc:
            err = str(exc) or "执行失败"

        # 纯文本技能只有增量。Agent 的增量只用于预览，页面和历史共用同一份最终正文。
        if runtime != "llm-only" and final_text is None and not err:
            err = "技能执行中断，未收到最终答案"
        output = "".join(chunks) if runtime == "llm-only" else (final_text or "")
        elapsed = round(time.time() - start, 1)
        status = "error" if err else ("done" if output.strip() else "empty")
        run_id = None
        try:
            rec = skill_runs.record_run(
                skill_name=detail.name, user=user, params=params,
                output=output, provider=provider_used or (runtime or "ivyea-agent"),
                runtime=runtime or "mcp", status=status,
                started_at=start, elapsed_s=elapsed, error=err,
            )
            run_id = rec["id"]
        except Exception:
            logger.debug("skill_runs.record_run 失败（旁路，已忽略）", exc_info=True)

        if err:
            yield {"type": "error", "detail": err}
            return
        done = {"type": "done", "provider": provider_used or "ivyea-agent", "elapsed_s": elapsed, "run_id": run_id}
        if final_text is not None:
            done["text"] = final_text
        yield done

    return events()
