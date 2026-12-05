"""采集读数领域服务：按采集时刻识别桥段。

切段生效后的登记使用新界线；切段之前已经确认的设备，其历史采集仍按
采集时刻的旧段归属识别，不会被改写成新段。每条读数都留下识别依据与
采集时桥段，便于事后复查。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.chainage import interval_basis, locate_segment, parse_chainage
from app.services.base import BaseModuleService
from app.timeline import parse_moment
from app.store import store

_EPOCH = datetime.min


def _moment_or(raw: object, default: datetime) -> datetime:
    value = parse_moment(raw)
    return value if value is not None else default


class RawReadingService(BaseModuleService):
    MODULE = "raw_reading"
    ENTITY = "采集读数"
    OPERATION_TERM = "持久化读数"
    ACTION_HOLD = None
    LIST_FIELDS = ["传感器编号", "采集时刻", "数值", "单位", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["传感器编号", "采集时刻", "数值"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"持久化读数": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_entry(self, values: dict[str, Any]):
        missing = self._required_missing(values)
        if missing:
            return None, missing
        with store.edit_many("sensor", "bridge_seg", "raw_reading") as changed:
            rows = changed["raw_reading"]
            entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
            entry.update({field: values.get(field) for field in self.LIST_FIELDS})
            entry["status"] = self.STATUS_ORDER[0]
            entry["pending"] = True
            entry["abnormal"] = False
            entry, missing = self._attribute(
                entry, changed["sensor"], changed["bridge_seg"]
            )
            if missing:
                return None, missing
            rows.append(entry)
            return entry, []

    def _attribute(self, entry: dict[str, Any], sensors: list[dict], segments: list[dict]):
        sensor_no = str(entry.get("传感器编号", "")).strip().casefold()
        sensor = next(
            (row for row in sensors
             if str(row.get("传感器编号", "")).strip().casefold() == sensor_no),
            None,
        )
        if sensor is None:
            return None, [f"传感器编号 {entry.get('传感器编号')} 未登记，无法识别桥段"]
        collected = parse_moment(entry.get("采集时刻"))
        if collected is None:
            return None, [
                f"采集时刻「{entry.get('采集时刻')}」无法识别，无法确定当时所在桥段"
            ]

        span, basis = self._span_at(sensor, collected)
        if span is not None:
            entry["采集时桥段"] = span.get("段号")
            entry["采集时桥段ID"] = span.get("桥段ID")
            entry["归属桥段"] = span.get("段号")
            entry["识别依据"] = basis
            history = sensor.get("桥段归属历史") or []
            if (
                isinstance(history, list)
                and len(history) > 1
                and _moment_or(span.get("失效时刻"), _EPOCH) != _EPOCH
            ):
                new_start = _moment_or(history[-1].get("生效时刻"), _EPOCH)
                if collected < new_start:
                    entry["识别依据"] = basis + "（切段生效前，仍按旧段识别）"
            return entry, []

        point = parse_chainage(sensor.get("安装桩号"))
        if point is None:
            # 无桩号的在途单在切段确认后可能已被标为“需改填”，此时不能
            # 静默按旧段或新段记一次读数。
            if sensor.get("需改填"):
                return None, [
                    f"传感器 {sensor.get('传感器编号')} 的在途登记尚未确定新界线归属，"
                    f"无法识别采集桥段；{sensor.get('需改填依据')}"
                ]
            return None, [
                f"传感器 {sensor.get('传感器编号')} 既无采集时归属也无安装桩号，无法识别桥段"
            ]
        found = self._segment_for_point(sensor, segments, point, collected)
        if found is None:
            archived = [
                row for row in segments
                if row.get("status") == "已归档"
                and locate_segment([row], point) is not None
            ]
            if archived:
                return None, [
                    f"桩号 {point.text} 所属的旧段 {archived[0].get('段号')} 已切段归档，"
                    f"但该设备的在途登记尚未归入新界线，无法确定采集时桥段；"
                    "请先按实际桩号改填后重新关联"
                ]
            return None, [f"桩号 {point.text} 不在任何已登记桥段范围内"]
        entry["采集时桥段"] = found.get("段号")
        entry["采集时桥段ID"] = found.get("id")
        entry["归属桥段"] = found.get("段号")
        entry["识别依据"] = (
            f"按安装桩号 {point.text} 归属 {interval_basis(found)}"
        )
        return entry, []

    def _segment_for_point(
        self,
        sensor: dict[str, Any],
        segments: list[dict],
        point,
        collected: datetime,
    ) -> dict | None:
        effective = [row for row in segments if row.get("status") == self.EFFECTIVE_STATUS]
        archived = [row for row in segments if row.get("status") == "已归档"]
        if effective:
            found = locate_segment(effective, point)
            if found is not None:
                return found
        # 生效桥段不含该桩号时，才回退到归档旧段；归档段仍带原始起讫桩号。
        found = locate_segment(archived, point)
        if found is not None:
            return found
        return None

    @staticmethod
    def _span_at(sensor: dict[str, Any], collected: datetime):
        history = sensor.get("桥段归属历史")
        if isinstance(history, list):
            for item in history:
                if not isinstance(item, dict):
                    continue
                start = _moment_or(item.get("生效时刻"), _EPOCH)
                end = parse_moment(item.get("失效时刻"))
                if start <= collected and (end is None or collected < end):
                    return item, (
                        f"按采集时刻 {collected.isoformat(sep=' ')} 归属其时的"
                        f"{item.get('段号')}（{interval_basis(item)}）"
                    )
        current = sensor.get("当前归属")
        if isinstance(current, dict):
            start = _moment_or(current.get("生效时刻"), _EPOCH)
            if start <= collected:
                return current, (
                    f"按采集时刻 {collected.isoformat(sep=' ')} 归属当前"
                    f"{current.get('段号')}（{interval_basis(current)}）"
                )
        return None, None
