"""桩号解析、格式化和区间归属判定。

桩号统一写成 ``K12+350``（可省略 ``K``），内部换算为米参与比较。
分界桩号归属规则：两段共享的桩号归**起点等于该桩号**的新段，即区间
``[起点, 终点)``；只有最末一段的终点按闭区间处理。这样同一桩号上的
设备永远不会同时落进两个桥段。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

_CHAINAGE = re.compile(
    r"^\s*(?:K|k)?\s*([0-9]+)\s*\+\s*([0-9]+(?:\.[0-9]+)?)\s*(?:m|M)?\s*$"
)


@dataclass(frozen=True)
class Chainage:
    meters: Decimal
    text: str

    def __ge__(self, other: "Chainage") -> bool:
        return self.meters >= other.meters

    def __lt__(self, other: "Chainage") -> bool:
        return self.meters < other.meters


def format_meters(meters: Decimal | int | float | str) -> str:
    value = Decimal(str(meters)).quantize(Decimal("0.001"))
    kilometre = int(value // 1000)
    remainder = value - kilometre * 1000
    if remainder == remainder.to_integral_value():
        rest = f"{int(remainder):03d}"
    else:
        rest = f"{int(remainder):03d}." + str(remainder).split(".")[1]
    return f"K{kilometre}+{rest}"


def parse_chainage(raw: object) -> Chainage | None:
    """解析 ``K12+350`` 形式的桩号；无法识别时返回 ``None``。"""
    if raw is None:
        return None
    match = _CHAINAGE.match(str(raw))
    if not match:
        return None
    kilometre, metres = match.group(1), match.group(2)
    try:
        total = Decimal(kilometre) * 1000 + Decimal(metres)
    except InvalidOperation:  # pragma: no cover - regex already restricts digits
        return None
    return Chainage(total, format_meters(total))


def parse_interval(start: object, end: object) -> tuple[Chainage, Chainage] | None:
    start_at, end_at = parse_chainage(start), parse_chainage(end)
    if start_at is None or end_at is None or start_at.meters >= end_at.meters:
        return None
    return start_at, end_at


def contains(start: Chainage, end: Chainage, point: Chainage, *, close_end: bool = False) -> bool:
    return start.meters <= point.meters and (
        point.meters <= end.meters if close_end else point.meters < end.meters
    )


def locate_segment(rows: list[dict], point: Chainage) -> dict | None:
    """在有起讫桩号的桥段中定位桩号所属段。

    共享分界点优先归起点为该点的一段；若所有段均不包含（例如桩号在桥段
    范围之外），返回 ``None``。
    """
    candidates = []
    for row in rows:
        interval = parse_interval(row.get("起点桩号"), row.get("终点桩号"))
        if interval is None:
            continue
        start, end = interval
        if not contains(start, end, point, close_end=True):
            continue
        # 起点命中的优先，其次按起点排序；这样分界点归右侧新段。
        candidates.append((point.meters != start.meters, start.meters, row))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def interval_basis(row: dict) -> str:
    return f"{row.get('起点桩号')}（含）至{row.get('终点桩号')}"


def describe_locate(rows: list[dict], point: Chainage) -> str:
    matches = [row for row in rows if locate_segment([row], point) is not None]
    if not matches:
        known = "、".join(
            interval_basis(row) for row in rows if parse_interval(row.get("起点桩号"), row.get("终点桩号"))
        )
        return f"桩号 {point.text} 不在当前生效桥段范围内" + (f"（现有范围：{known}）" if known else "")
    chosen = locate_segment(rows, point)
    return f"桩号 {point.text} 位于 {chosen.get('段号')}（{interval_basis(chosen)}）"
