"""传感器注册领域服务：按实际安装桩号关联生效桥段。

登记时可以带 ``安装桥段ID``/段号/安装桩号，也可以带 ``切换回执``：凭切段
切换回执确认归属，服务端按桩号判断该设备属于生效后的哪一段。切段生效
与设备登记可能并发，``安装桥段``只是提交时的旧段名称，最终归属以桩号与
生效桥段快照为准，避免分界桩号上的设备被两段同时认领。
"""
from __future__ import annotations

from typing import Any

from app.chainage import Chainage, describe_locate, locate_segment, parse_chainage
from app.services.base import BaseModuleService
from app import splits
from app.store import store


class SensorService(BaseModuleService):
    MODULE = "sensor"
    ENTITY = "传感器"
    OPERATION_TERM = "注册传感器"
    ACTION_HOLD = None
    LIST_FIELDS = ["传感器编号", "安装桥段", "安装桩号", "测量类型", "采样频率", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["传感器编号", "安装桥段", "测量类型"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"注册传感器": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_entry(self, values: dict[str, Any]):
        missing = self._required_missing(values)
        if missing:
            return None, missing
        with store.edit_many("bridge_seg", "bridge_split", "sensor") as changed:
            rows = changed["sensor"]
            entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
            entry.update({field: values.get(field) for field in self.LIST_FIELDS})
            entry["status"] = self.STATUS_ORDER[0]
            entry["pending"] = True
            entry["abnormal"] = False
            entry, missing = self._bind(
                values, entry, changed["bridge_seg"], changed["bridge_split"]
            )
            if missing:
                return None, missing
            rows.append(entry)
            return entry, []

    @staticmethod
    def _receipt_covers(receipt: dict[str, Any], segment: dict[str, Any]) -> bool:
        return any(
            splits._as_id(item.get("id")) == splits._as_id(segment.get("id"))
            for item in receipt.get("segments", [])
            if item.get("id") is not None
        )

    def _bind(
        self,
        values: dict[str, Any],
        entry: dict[str, Any],
        segments: list[dict],
        split_rows: list[dict],
    ):
        """在切段/桥段事务里确定设备当前归属，并记录归属依据。

        切换回执与桥段在同一 ``BEGIN IMMEDIATE`` 快照里读取：若切段确认刚好
        并发，登记请求要么看到生效前的旧段和待生效回执，要么看到生效后的
        新界线；不会出现回执已生效而桥段仍是旧快照的错位。
        """
        receipt_no = str(values.get("切换回执") or values.get("切换回执编号") or "").strip()
        receipt = splits._find_split(split_rows, receipt_no) if receipt_no else None
        if receipt_no and receipt is None:
            return None, [f"切换回执 {receipt_no} 不存在，无法确认归属"]
        point = parse_chainage(values.get("安装桩号") or entry.get("安装桩号"))
        effective = [row for row in segments if row.get("status") == splits.EFFECTIVE]

        segment, basis = self._resolve(values, entry, effective, point, receipt)
        if basis is not None:
            return None, [basis]

        if point is not None and entry.get("安装桥段"):
            entry["提交时安装桥段"] = entry.get("安装桥段")

        splits._assign_sensor(
            entry,
            segment,
            effective_from=(receipt or {}).get("effective_at") or "",
            basis=(
                f"按实际桩号 {point.text} 经切换回执 {receipt_no} 确认归属"
                if receipt and point
                else f"按实际桩号 {point.text} 关联当前生效桥段"
                if point
                else f"切换回执 {receipt_no} 确认归属"
                if receipt
                else f"按生效桥段名称 {segment.get('段号')} 关联"
            ),
            receipt_no=receipt_no or None,
            source="登记",
        )
        if receipt is not None:
            entry["切换回执"] = receipt_no
            entry["切段申请"] = receipt.get("request_reference")
        return entry, []

    def _resolve(
        self,
        values: dict[str, Any],
        entry: dict[str, Any],
        effective: list[dict],
        point: Chainage | None,
        receipt: dict[str, Any] | None,
    ) -> tuple[dict | None, str | None]:
        segment = None
        explicit_id = values.get("安装桥段ID")
        if explicit_id not in (None, ""):
            segment = splits._find_segment(effective, segment_id=explicit_id)
            if segment is None:
                return None, f"安装桥段ID {explicit_id} 不是当前生效桥段"
        elif point is not None:
            segment = locate_segment(effective, point)
            if segment is None:
                return None, describe_locate(effective, point)
        elif receipt is not None:
            return None, (
                f"切换回执 {receipt.get('receipt_no')} 已确认，但登记缺少可识别的安装桩号；"
                "请按实际桩号改填后重新关联"
            )
        else:
            segment = splits._find_segment(effective, segment_no=entry.get("安装桥段"))
            if segment is None:
                return None, (
                    f"安装桥段「{entry.get('安装桥段')}」不是当前生效桥段，"
                    "请按实际桩号改填后重新关联"
                )
        if receipt is not None:
            if receipt.get("state") != splits.EFFECTIVE:
                return None, f"切换回执 {receipt.get('receipt_no')} 尚未生效，不能据以确认归属"
            if not self._receipt_covers(receipt, segment):
                return None, (
                    f"切换回执 {receipt.get('receipt_no')} 的生效新段与桩号不符，"
                    f"应归入 {segment.get('段号')}"
                )
        return segment, None
