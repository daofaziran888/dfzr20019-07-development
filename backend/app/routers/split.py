"""桩号切段的对外接口。

- ``POST /api/bridge_seg/{id}/split``：登记切段申请，生成两个待启用新段的
  编号并返回切换回执；同一申请编号重发返回原回执。
- ``POST /api/bridge_seg/{id}/split/confirm``：养护员确认新界线，旧段归档、
  新段生效，并输出在途传感器登记的办理结果；重复确认返回原回执。
- ``GET /api/bridge_seg/{id}/split``：按桥段 id 或申请编号查询切段回执。
- ``POST /api/bridge_split/{id}/actions``：让既有资源路由的“确认完成”动作
  也能驱动确认；``GET /api/bridge_split`` 可列出切段记录。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException

from app import splits
from app.chainage import format_meters
from app.schemas import ActionResult

router = APIRouter(tags=["桥段切段"])


def _resolve_segment(reference: Any):
    """按桥段 id 或切段申请编号定位旧段；申请编号用于重发时找回原申请。"""
    numeric = splits._as_id(reference)
    segments = [row for row in splits.store.rows("bridge_seg")]
    if numeric is not None:
        found = splits._find_segment(segments, segment_id=numeric)
        if found is not None:
            return found, None
    record = splits._find_split(splits.store.rows(splits.SPLIT_MODULE), reference)
    return None, record


@router.post("/api/bridge_seg/{reference}/split", response_model=ActionResult)
def request_split(
    reference: str,
    payload: dict[str, Any] | None = Body(default=None),
) -> ActionResult:
    values = dict(payload or {})
    segment, record = _resolve_segment(reference)
    if segment is None and record is None:
        raise HTTPException(404, f"桥段或切段申请 {reference} 不存在")
    if values.get("request_reference") in (None, "") and values.get("申请编号") in (None, ""):
        if record is not None:
            values["request_reference"] = record.get("request_reference")
        elif splits._as_id(reference) is None:
            values["request_reference"] = reference
    if segment is not None and values.get("segment_id") is None and values.get("旧段编号") is None:
        values["segment_id"] = segment.get("id")
    if segment is not None and values.get("segment_no") is None and values.get("旧段号") is None:
        values["segment_no"] = segment.get("段号")
    if values.get("boundary") in (None, "") and values.get("分界桩号") in (None, ""):
        if record is not None:
            values["boundary"] = record.get("boundary")
    receipt = splits.propose(values)
    return ActionResult(
        ok=True,
        message=receipt["message"],
        entry=receipt,
    )


@router.post("/api/bridge_seg/{reference}/split/confirm", response_model=ActionResult)
def confirm_split(
    reference: str,
    payload: dict[str, Any] | None = Body(default=None),
) -> ActionResult:
    values = dict(payload or {})
    segment, record = _resolve_segment(reference)
    if record is not None:
        reference_text = record.get("request_reference")
    elif segment is not None:
        reference_text = values.get("申请编号") or values.get("request_reference")
        if not reference_text:
            raise HTTPException(422, "确认新界线需要切段申请编号")
    else:
        raise HTTPException(404, f"桥段或切段申请 {reference} 不存在")
    receipt = splits.confirm(reference_text, values)
    return ActionResult(ok=True, message=receipt["message"], entry=receipt)


@router.get("/api/bridge_seg/{reference}/split", response_model=dict)
def get_split(reference: str) -> dict:
    segment, record = _resolve_segment(reference)
    if record is not None:
        return splits._receipt(record)
    if segment is not None:
        own = splits._find_split(
            splits.store.rows(splits.SPLIT_MODULE), segment.get("切段申请")
        ) if segment.get("切段申请") else None
        if own is not None:
            return splits._receipt(own)
    raise HTTPException(404, f"桥段或切段申请 {reference} 没有切段记录")


@router.get("/api/bridge_split", response_model=dict)
def list_splits() -> dict:
    rows = splits.store.rows(splits.SPLIT_MODULE)
    return {"items": [splits._receipt(row) for row in rows], "total": len(rows)}


@router.get("/api/bridge_split/{entry_id}", response_model=dict)
def get_split_record(entry_id: int) -> dict:
    rows = splits.store.rows(splits.SPLIT_MODULE)
    record = next((row for row in rows if splits._as_id(row.get("id")) == entry_id), None)
    if record is None:
        raise HTTPException(404, f"切段记录 {entry_id} 不存在")
    return splits._receipt(record)


@router.post("/api/bridge_split/{entry_id}/actions", response_model=ActionResult)
def split_action(entry_id: int, payload: dict[str, Any] | None = Body(default=None)) -> ActionResult:
    values = dict(payload or {})
    action = str(values.get("action") or values.get("动作") or "").strip()
    if not action:
        raise HTTPException(422, "缺少动作 action")
    rows = splits.store.rows(splits.SPLIT_MODULE)
    record = next((row for row in rows if splits._as_id(row.get("id")) == entry_id), None)
    if record is None:
        raise HTTPException(404, f"切段记录 {entry_id} 不存在")
    if action in splits.CONFIRM_ACTIONS:
        receipt = splits.confirm(record.get("request_reference"), values)
        return ActionResult(ok=True, message=receipt["message"], entry=receipt)
    if action in splits.PROPOSAL_ACTIONS:
        receipt = splits.propose(values | {"request_reference": record.get("request_reference")})
        return ActionResult(ok=True, message=receipt["message"], entry=receipt)
    raise HTTPException(422, f"动作「{action}」不属于切段记录可执行范围")
