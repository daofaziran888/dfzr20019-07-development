"""桥梁分段领域服务：登记与确认；桩号切段的办理见 ``app.splits``。

已确认桥段经切段接口登记申请并生成两个待启用新段；养护员确认后旧段归档、
新段生效。归档段仍可通过 ``get_entry`` 复查，起讫桩号原样保留。
"""
from __future__ import annotations

from app.chainage import parse_interval
from app.services.base import BaseModuleService
from app import splits


class BridgeSegService(BaseModuleService):
    MODULE = "bridge_seg"
    ENTITY = "桥段"
    OPERATION_TERM = "登记桥段"
    ACTION_HOLD = None
    LIST_FIELDS = ["段号", "起点桩号", "终点桩号", "结构类型", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["段号", "起点桩号", "终点桩号"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已归档", "已撤回"]
    ACTION_RULES = {"登记桥段": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values):
        if parse_interval(values.get("起点桩号"), values.get("终点桩号")) is None:
            if not values.get("起点桩号") or not values.get("终点桩号"):
                return super()._create_entry(values)
            return None, ["起讫桩号（起点须小于终点，例如 K12+000 至 K12+800）"]
        return super()._create_entry(values)

    def _run_action(self, entry_id: int, action: str):
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") == "已归档":
            return None, (
                f"桥段 {entry.get('段号')} 已归档，起讫桩号仅供复查；"
                "切段的状态与回执请在切段记录中查询"
            )
        if action in splits.PROPOSAL_ACTIONS:
            return None, f"切段申请请向 /api/bridge_seg/{entry_id}/split 提交分界桩号与申请编号"
        if action in splits.CONFIRM_ACTIONS:
            return None, f"确认新界线请向 /api/bridge_seg/{entry_id}/split/confirm 提交申请编号"
        return super()._run_action(entry_id, action)
