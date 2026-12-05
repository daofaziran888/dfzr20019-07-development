"""采集时刻与生效时刻的比较辅助。

库内统一保存为不带时区的 UTC ISO 文本；外部输入尽量兼容常见的日期时间
写法。无法解析时返回 ``None``，由调用方给出“需核对采集时刻”的依据，而
不是静默猜测归属。
"""

from __future__ import annotations

from datetime import date, datetime, timezone


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat(sep=" ")


def parse_moment(raw: object) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        value = raw
    elif isinstance(raw, date):
        value = datetime(raw.year, raw.month, raw.day)
    else:
        text = str(raw).strip()
        if not text:
            return None
        text = text.replace("Z", "+00:00")
        if "T" in text:
            text = text.replace("T", " ", 1)
        for fmt in (
            "%Y-%m-%d %H:%M:%S.%f",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d",
            "%Y/%m/%d %H:%M:%S",
            "%Y/%m/%d %H:%M",
            "%Y/%m/%d",
        ):
            try:
                value = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            try:
                value = datetime.fromisoformat(text)
            except ValueError:
                return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def parse_iso(raw: object) -> datetime | None:
    return parse_moment(raw)


def moment_text(value: datetime | None) -> str | None:
    return value.isoformat(sep=" ") if value else None
