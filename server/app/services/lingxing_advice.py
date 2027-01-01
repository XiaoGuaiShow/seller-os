"""广告建议共用判断。只计算，不读配置、历史工单或调用模型。"""
from __future__ import annotations

import math
import re
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Any, Optional


def number(v: Any) -> float:
    if isinstance(v, bool):
        return 0.0
    try:
        value = float(v)
        return value if math.isfinite(value) else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def targets(cfg: dict) -> dict:
    """只允许已配置的依据。系数本身不是目标，手动目标也不能证明盈亏。"""
    manual = number(cfg.get("lingxing_target_acos_override"))
    margin = number(cfg.get("lingxing_margin_override"))
    factor = number(cfg.get("lingxing_target_acos_factor", 0.7))
    result = dict(margin=None, breakeven_acos=None, target_acos=None, per_campaign={},
                  note="目标待确认，缺少明确的目标 ACOS 或有效手动毛利率")
    if manual > 0:
        result.update(target_acos=manual, note=f"手动目标 ACOS {manual:.2%}")
    elif 0 < margin <= 1 and factor > 0 and math.isfinite(margin * factor):
        estimate = float(Decimal(str(factor)) * Decimal(str(margin)))
        result.update(margin=margin, breakeven_acos=margin, target_acos=estimate,
                      note=f"手动毛利率 {margin:.2%} × {factor:g}，估算目标 ACOS {estimate:.2%}")
    return result


def parent_targets(text: str) -> dict[tuple[int, str], float]:
    """只接受显式的 SID + 父 ASIN + 百分数。格式有误时整组拒绝，避免误用默认目标。"""
    if not isinstance(text, str) or len(text) > 32000:
        raise ValueError("父体目标需为不超过 32000 字的文本")
    out = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        match = re.fullmatch(r"([1-9][0-9]{0,14})\s+([A-Z0-9]{10})\s+([0-9]{1,3}(?:\.[0-9]{1,4})?)", line.strip())
        if not match:
            raise ValueError(f"父体目标第 {n} 行需填写店铺 SID、父 ASIN、目标百分数")
        key = int(match[1]), match[2]
        value = Decimal(match[3]) / 100
        if key in out or value <= 0:
            raise ValueError(f"父体目标第 {n} 行重复或百分数无效")
        out[key] = float(value)
    return out


def target_for(cfg: dict, sid: int, parent: str) -> tuple[Optional[float], str]:
    specific = parent_targets(cfg.get("lingxing_parent_acos", "")).get((sid, parent))
    if specific is not None:
        return specific, "父体"
    default = targets(cfg)["target_acos"]
    return default, ("通用" if default else "待设置")


def wait_days(cfg: dict) -> int:
    value = cfg.get("lingxing_opt_exclude_recent_days")
    return max(0, int(value)) if value is not None else 2


def change_limit(cfg: dict) -> float:
    return min(number(cfg.get("lingxing_bid_step_pct", 15)), number(cfg.get("lingxing_max_change_pct", 20)))


def bounded_price(current: float, desired: float, pct: float) -> Optional[float]:
    """向区间内部取整。币种最小步长内没有合法价格时不调整。"""
    if not (0 < current < 1e24 and 0 <= desired < 1e24 and 0 < pct <= 100):
        return None
    old, goal, delta = (Decimal(str(x)) for x in (current, desired, pct))
    bound = old * delta / 100
    if goal < old:
        price = max(goal, old - bound).quantize(Decimal(".01"), rounding=ROUND_CEILING)
        return float(price) if 0 < price < old else None
    price = min(goal, old + bound).quantize(Decimal(".01"), rounding=ROUND_FLOOR)
    return float(price) if price > old else None


def enabled(row: dict) -> bool:
    return str(row.get("state", "")).lower() == "enabled"


def zero_orders(m: dict, threshold: int) -> bool:
    return m["orders"] == 0 and m["sales"] == 0 and m["spend"] > 0 and m["clicks"] >= threshold
