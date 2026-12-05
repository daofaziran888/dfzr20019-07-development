"""桩号切段办理：切段申请、养护员确认新界线、旧段归档与新段启用。

一次切段申请由``申请编号``幂等标识：断线重发会返回原回执，新段的编号在
申请登记时就已生成，重复确认不会再次生成记录。切段确认与在途传感器登记
在同一个写事务中处理，避免“提交”和“界线生效”看到不同的桥段快照。
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from app.chainage import (
    Chainage,
    contains,
    format_meters,
    interval_basis,
    locate_segment,
    parse_chainage,
    parse_interval,
)
from app.store import store
from app.timeline import moment_text, now_iso, parse_moment

SPLIT_MODULE = "bridge_split"
ARCHIVED = "已归档"
PENDING = "待确认"
EFFECTIVE = "已确认"

PROPOSAL_ACTIONS = {
    "申请切段",
    "切段申请",
    "拆段",
    "拆段申请",
    "提交切段",
    "提交拆段",
    "发起切段",
    "登记切段",
}
CONFIRM_ACTIONS = {
    "确认新界线",
    "确认界线",
    "确认切段",
    "启用切段",
    "切段生效",
    "启用新段",
    "拆段生效",
}

_ALIASES = {
    "request_reference": (
        "request_reference",
        "reference",
        "split_reference",
        "申请编号",
        "切段申请编号",
        "切换申请编号",
        "拆段申请编号",
    ),
    "segment_id": ("segment_id", "old_segment_id", "旧段编号", "旧桥段编号", "桥段ID"),
    "segment_no": ("segment_no", "old_segment_no", "旧段号", "旧桥段段号", "段号"),
    "boundary": ("boundary", "boundary_chainage", "分界桩号", "切分桩号", "切段桩号", "界线桩号"),
    "effective_at": ("effective_at", "生效时刻", "生效时间", "启用时刻"),
    "operator": ("operator", "actor", "办理人", "养护员", "负责人"),
    "left_segment_no": ("left_segment_no", "左段号", "左桥段段号"),
    "right_segment_no": ("right_segment_no", "右段号", "右桥段段号"),
    "left_registration_no": ("left_registration_no", "左段登记编号"),
    "right_registration_no": ("right_registration_no", "右段登记编号"),
    "structure_type": ("structure_type", "结构类型"),
    "remark": ("remark", "备注说明", "备注"),
}


def _normalize(values: dict[str, Any] | None) -> dict[str, Any]:
    values = dict(values or {})
    result: dict[str, Any] = {}
    for canonical, aliases in _ALIASES.items():
        for alias in aliases:
            if alias in values and values[alias] not in (None, ""):
                result[canonical] = values[alias]
                break
    return result


def _as_id(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _find_segment(segments: list[dict], *, segment_id=None, segment_no=None) -> dict | None:
    if segment_id is not None:
        wanted = _as_id(segment_id)
        for row in segments:
            if _as_id(row.get("id")) == wanted:
                return row
    if segment_no is not None:
        wanted = str(segment_no).strip().casefold()
        for row in segments:
            if str(row.get("段号", "")).strip().casefold() == wanted:
                return row
    return None


def _find_split(splits: list[dict], reference: Any) -> dict | None:
    wanted = str(reference).strip().casefold()
    numeric = _as_id(reference)
    for row in splits:
        if str(row.get("request_reference", "")).strip().casefold() == wanted:
            return row
        if str(row.get("receipt_no", "")).strip().casefold() == wanted:
            return row
        if numeric is not None and _as_id(row.get("id")) == numeric:
            return row
    return None


def _max_id(rows: list[dict]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0)


def _number_taken(segments: list[dict], number: str) -> bool:
    wanted = number.strip().casefold()
    return any(str(row.get("段号", "")).strip().casefold() == wanted for row in segments)


def _registration_taken(segments: list[dict], number: str) -> bool:
    wanted = number.strip().casefold()
    return any(str(row.get("登记编号", "")).strip().casefold() == wanted for row in segments)


def _segment_snapshot(row: dict | None) -> dict | None:
    if row is None:
        return None
    keys = (
        "id",
        "段号",
        "起点桩号",
        "终点桩号",
        "结构类型",
        "登记编号",
        "负责人",
        "生效版本",
        "生效时刻",
        "status",
        "切段申请",
        "分界桩号",
        "来源桥段",
        "来源起讫",
        "归档时刻",
        "归档原因",
        "归档生效时刻",
        "后继桥段",
    )
    return {key: row.get(key) for key in keys if key in row}


def _conflict(message: str, **extra: Any) -> HTTPException:
    return HTTPException(409, detail={"message": message, **extra})


def _unprocessable(message: str, **extra: Any) -> HTTPException:
    return HTTPException(422, detail={"message": message, **extra})


def _receipt(record: dict, *, replayed: bool = False) -> dict[str, Any]:
    state = record.get("state")
    segments = [dict(item) for item in record.get("segments", [])]
    old = dict(record.get("old_segment") or {})
    reconciled = [dict(item) for item in record.get("reconciled", [])]
    message = (
        f"切段已生效：{old.get('段号')} 于 {record.get('boundary')} 拆分为 "
        + "、".join(str(item.get("段号")) for item in segments)
        if state == EFFECTIVE
        else f"切段申请已登记：{old.get('段号')} 拟于 {record.get('boundary')} 拆分，待确认新界线"
    )
    return {
        "ok": True,
        "message": message,
        "replayed": replayed,
        "request_reference": record.get("request_reference"),
        "申请编号": record.get("request_reference"),
        "receipt_no": record.get("receipt_no"),
        "切换回执": record.get("receipt_no"),
        "state": state,
        "状态": state,
        "boundary": record.get("boundary"),
        "分界桩号": record.get("boundary"),
        "effective_at": record.get("effective_at"),
        "生效时刻": record.get("effective_at"),
        "old_segment": old,
        "旧段": old,
        "segments": segments,
        "新段": segments,
        "reconciled": reconciled,
        "办理结果": reconciled,
        "operator": record.get("operator"),
        "办理人": record.get("operator"),
        "created_at": record.get("created_at"),
        "confirmed_at": record.get("confirmed_at"),
    }


def _planned_row(
    *,
    segment_id: int,
    segment_no: str,
    start: Chainage,
    end: Chainage,
    old: dict,
    reference: str,
    receipt_no: str,
    registration_no: str,
    operator: str | None,
    structure_type: str | None,
) -> dict:
    return {
        "id": segment_id,
        "status": PENDING,
        "pending": True,
        "abnormal": False,
        "段号": segment_no,
        "起点桩号": start.text,
        "终点桩号": end.text,
        "结构类型": structure_type or old.get("结构类型"),
        "登记编号": registration_no,
        "负责人": operator or old.get("负责人"),
        "生效版本": f"待生效-{receipt_no}",
        "备注说明": f"由{old.get('段号')}按{reference}切段生成",
        "切段申请": reference,
        "分界桩号": format_meters(start.meters if start.text < end.text else start.meters),
        "来源桥段": old.get("id"),
        "来源起讫": interval_basis(old),
        "生效时刻": None,
    }


def propose(values: dict[str, Any] | None) -> dict[str, Any]:
    """登记切段申请，生成两个待启用新段的编号；按申请编号幂等。"""
    values = _normalize(values)
    reference = str(values.get("request_reference") or "").strip()
    if not reference:
        raise _unprocessable("缺少申请编号 request_reference，断线重发将无法找回原切换回执")
    boundary_raw = values.get("boundary")
    boundary = parse_chainage(boundary_raw)
    if boundary is None:
        raise _unprocessable(f"分界桩号「{boundary_raw}」无法识别，应写成 K12+350")

    with store.edit_many("bridge_seg", SPLIT_MODULE) as changed:
        segments = changed["bridge_seg"]
        splits = changed[SPLIT_MODULE]
        existing = _find_split(splits, reference)
        fingerprint = {
            "segment_id": _as_id(values.get("segment_id")),
            "segment_no": str(values.get("segment_no") or "").strip(),
            "boundary": boundary.text,
            "left_segment_no": str(values.get("left_segment_no") or "").strip(),
            "right_segment_no": str(values.get("right_segment_no") or "").strip(),
            "structure_type": str(values.get("structure_type") or "").strip(),
        }
        if existing is not None:
            if existing.get("fingerprint") != fingerprint:
                raise _conflict(
                    "该切段申请编号已用于另一次切段，不能改变旧段或分界桩号",
                    request_reference=reference,
                    existing_boundary=existing.get("boundary"),
                )
            return _receipt(existing, replayed=True)

        old = _find_segment(
            segments,
            segment_id=values.get("segment_id"),
            segment_no=values.get("segment_no"),
        )
        if old is None:
            raise _unprocessable(
                "未找到要拆分的旧桥段，请提供已确认桥段的 segment_id 或旧段号"
            )
        if old.get("status") != EFFECTIVE:
            raise _conflict(
                f"旧段 {old.get('段号')} 当前状态为「{old.get('status')}」，只有已确认桥段才能切段",
                segment_id=old.get("id"),
                state=old.get("status"),
            )
        interval = parse_interval(old.get("起点桩号"), old.get("终点桩号"))
        if interval is None:
            raise _unprocessable(
                f"旧段 {old.get('段号')} 的起讫桩号无效，无法切段",
                start=old.get("起点桩号"),
                end=old.get("终点桩号"),
            )
        start, end = interval
        if not contains(start, end, boundary):
            raise _unprocessable(
                f"分界桩号 {boundary.text} 必须落在旧段 {interval_basis(old)} 内部（不含两端）",
                boundary=boundary.text,
                start=start.text,
                end=end.text,
            )

        left_no = str(values.get("left_segment_no") or f"{old.get('段号')}-A").strip()
        right_no = str(values.get("right_segment_no") or f"{old.get('段号')}-B").strip()
        if left_no.casefold() == right_no.casefold():
            raise _unprocessable("左右两个新段的段号不能相同", 段号=left_no)
        for candidate in (left_no, right_no):
            if _number_taken(segments, candidate):
                raise _conflict(
                    f"新段段号 {candidate} 已存在，重复办理会生成重复编号，请指定新的段号",
                    segment_no=candidate,
                )

        next_id = _max_id(segments) + 1
        left_id, right_id = next_id, next_id + 1
        left_reg = str(values.get("left_registration_no") or f"BRID-{left_id:04d}").strip()
        right_reg = str(values.get("right_registration_no") or f"BRID-{right_id:04d}").strip()
        if left_reg.casefold() == right_reg.casefold():
            raise _unprocessable("左右两个新段的登记编号不能相同", 登记编号=left_reg)
        for candidate in (left_reg, right_reg):
            if _registration_taken(segments, candidate):
                raise _conflict(
                    f"登记编号 {candidate} 已存在，不能重复生成编号",
                    登记编号=candidate,
                )

        receipt_no = f"SWITCH-{len(splits) + 1:04d}"
        while any(
            str(row.get("receipt_no", "")).casefold() == receipt_no.casefold()
            for row in splits
        ):
            receipt_no = f"SWITCH-{int(receipt_no.split('-')[1]) + 1:04d}"

        operator = values.get("operator")
        left = _planned_row(
            segment_id=left_id,
            segment_no=left_no,
            start=start,
            end=boundary,
            old=old,
            reference=reference,
            receipt_no=receipt_no,
            registration_no=left_reg,
            operator=operator,
            structure_type=values.get("structure_type"),
        )
        right = _planned_row(
            segment_id=right_id,
            segment_no=right_no,
            start=boundary,
            end=end,
            old=old,
            reference=reference,
            receipt_no=receipt_no,
            registration_no=right_reg,
            operator=operator,
            structure_type=values.get("structure_type"),
        )
        # 左段止于分界（不含），右段自分界起（含）；分界桩号唯一归右段。
        left["分界桩号"] = boundary.text
        right["分界桩号"] = boundary.text
        segments.extend([left, right])

        record = {            "id": _max_id(splits) + 1,
            "request_reference": reference,
            "receipt_no": receipt_no,
            "state": PENDING,
            "fingerprint": fingerprint,
            "old_segment": _segment_snapshot(old),
            "segments": [_segment_snapshot(left), _segment_snapshot(right)],
            "boundary": boundary.text,
            "boundary_meters": str(boundary.meters),
            "effective_at": None,
            "planned_effective_at": moment_text(parse_moment(values.get("effective_at"))),
            "operator": operator,
            "remark": values.get("remark"),
            "created_at": now_iso(),
            "confirmed_at": None,
            "reconciled": [],
        }
        splits.append(record)
        return _receipt(record)


def _chainage_of(row: dict | None, *keys: str) -> Chainage | None:
    if not row:
        return None
    for key in keys:
        value = row.get(key)
        point = parse_chainage(value)
        if point is not None:
            return point
    return None


def _close_history(row: dict, cut: str) -> None:
    history = row.get("桥段归属历史")
    if not isinstance(history, list):
        return
    for item in history:
        if isinstance(item, dict) and not item.get("失效时刻"):
            item["失效时刻"] = cut


def _assign_sensor(
    row: dict,
    segment: dict,
    *,
    effective_from: str,
    basis: str,
    receipt_no: str | None,
    source: str,
    prior: dict | None = None,
) -> dict:
    effective_from = effective_from or now_iso()
    history = row.get("桥段归属历史")
    if not isinstance(history, list):
        history = row["桥段归属历史"] = []
    if prior is not None and not history:
        # 设备在切段前已经存在：补一段覆盖切段生效前的旧段归属，
        # 让历史采集仍可按旧段识别。
        history.append(
            {
                "桥段ID": prior.get("id"),
                "段号": prior.get("段号"),
                "起点桩号": prior.get("起点桩号"),
                "终点桩号": prior.get("终点桩号"),
                "生效时刻": None,
                "失效时刻": effective_from,
                "归属依据": f"切段前的旧段归属（{interval_basis(prior)}）",
                "切换回执": receipt_no,
                "来源": source,
            }
        )
    _close_history(row, effective_from)
    assignment = {
        "桥段ID": segment.get("id"),
        "段号": segment.get("段号"),
        "起点桩号": segment.get("起点桩号"),
        "终点桩号": segment.get("终点桩号"),
        "生效时刻": effective_from,
        "失效时刻": None,
        "归属依据": basis,
        "切换回执": receipt_no,
        "分界桩号": segment.get("分界桩号"),
        "来源": source,
    }
    history = row.setdefault("桥段归属历史", [])
    if not isinstance(history, list):
        history = row["桥段归属历史"] = []
    history.append(assignment)
    row["当前归属"] = assignment
    row["桥段归属"] = segment.get("段号")
    row["归属桥段"] = segment.get("段号")
    row["桥段"] = segment.get("段号")
    row["桥段ID"] = segment.get("id")
    row["安装桥段"] = segment.get("段号")
    row["安装桥段ID"] = segment.get("id")
    return assignment


def _refill_basis(new_segments: list[dict], boundary: Chainage, reason: str) -> str:
    intervals = "；".join(interval_basis(row) for row in new_segments)
    return (
        f"{reason}。生效后桥段范围为：{intervals}；分界桩号 {boundary.text}（含）归"
        f"{new_segments[1].get('段号') if len(new_segments) > 1 else '右段'}。请按实际安装桩号改填。"
    )


def _reconcile_sensors(
    segments: list[dict],
    old: dict,
    left: dict,
    right: dict,
    boundary: Chainage,
    effective_at: str,
    receipt_no: str,
    request_reference: str,
) -> list[dict]:
    sensors = store.rows("sensor")
    old_id = _as_id(old.get("id"))
    old_no = str(old.get("段号"))
    results: list[dict] = []
    for row in sensors:
        references_old = (
            _as_id(row.get("安装桥段ID")) == old_id
            or str(row.get("安装桥段", "")).strip().casefold() == old_no.casefold()
            or (
                isinstance(row.get("当前归属"), dict)
                and _as_id(row["当前归属"].get("桥段ID")) == old_id
            )
            or (
                isinstance(row.get("桥段归属历史"), list)
                and row["桥段归属历史"]
                and _as_id(row["桥段归属历史"][-1].get("桥段ID")) == old_id
            )
        )
        if not references_old:
            continue
        confirmed = row.get("status") == EFFECTIVE
        point = _chainage_of(row, "安装桩号", "桩号")
        target = locate_segment([left, right], point) if point else None
        base = {
            "传感器编号": row.get("传感器编号"),
            "id": row.get("id"),
            "status": row.get("status"),
            "安装桩号": point.text if point else row.get("安装桩号"),
            "旧段": old_no,
        }
        if target is not None:
            _assign_sensor(
                row,
                target,
                effective_from=effective_at,
                basis=(
                    f"已确认设备按实际桩号{point.text}在切段生效时归入新界线"
                    if confirmed
                    else f"在途登记按实际桩号{point.text}经切换回执 {receipt_no} 确认归属"
                ),
                receipt_no=receipt_no,
                source="切段生效" if confirmed else "切段在途办理",
                prior=old,
            )
            outcome = "已归入"
            if confirmed:
                message = (
                    f"已确认设备 {row.get('传感器编号')} 的桩号 {point.text} 归入生效后的"
                    f"{target.get('段号')}（{interval_basis(target)}）；"
                    f"切段生效前的采集仍按旧段 {old_no} 识别。"
                )
                row["需改填依据"] = None
                row["需改填"] = False
            else:
                message = (
                    f"在途单 {row.get('传感器编号')} 的桩号 {point.text} 已归入生效后的"
                    f"{target.get('段号')}（{interval_basis(target)}）。"
                )
                row["需改填依据"] = None
                row["需改填"] = False
            row["切段办理结果"] = message
            row["切换回执"] = receipt_no
            row["切段申请"] = request_reference
            row["归属桥段"] = target.get("段号")
        else:
            reason = (
                "在途单缺少可识别的安装桩号，无法判断分界左右归属"
                if point is None
                else f"桩号 {point.text} 不在切段后的生效范围内"
            )
            basis = _refill_basis([left, right], boundary, reason)
            outcome = "需改填"
            message = f"在途单 {row.get('传感器编号')} 需改填：{basis}"
            # 旧的归属在切段时刻失效，不再默认延续到新界线；生效后的采集
            # 会明确回报“需改填”，避免被静默记到旧段。
            _close_history(row, effective_at)
            row["当前归属"] = None
            row["需改填"] = True
            row["切段办理结果"] = message
            row["需改填依据"] = basis
        results.append({**base, "outcome": outcome, "办理结果": outcome, "message": message,
                        "need_basis": row.get("需改填依据"),
                        "segment": target.get("段号") if target else None})
    return results


def confirm(reference: Any, values: dict[str, Any] | None = None) -> dict[str, Any]:
    """养护员确认新界线：旧段归档，两个新段生效，并处理在途传感器登记。"""
    values = _normalize(values)
    reference_text = str(reference or values.get("request_reference") or "").strip()
    if not reference_text:
        raise _unprocessable("缺少申请编号，无法确认切段")

    with store.edit_many(
        "bridge_seg", SPLIT_MODULE, "sensor", "raw_reading"
    ) as changed:
        segments = changed["bridge_seg"]
        splits = changed[SPLIT_MODULE]
        record = _find_split(splits, reference_text)
        if record is None:
            raise HTTPException(404, detail=f"切段申请 {reference_text} 不存在")
        if record.get("state") == EFFECTIVE:
            return _receipt(record, replayed=True)

        old_id = (record.get("old_segment") or {}).get("id")
        old = _find_segment(segments, segment_id=old_id)
        if old is None:
            raise _conflict(
                f"切段申请 {reference_text} 的旧段不存在，无法启用新界线",
                request_reference=reference_text,
            )
        if old.get("status") != EFFECTIVE:
            raise _conflict(
                f"旧段 {old.get('段号')} 当前状态为「{old.get('status')}」，不能重复启用切段",
                request_reference=reference_text,
                state=old.get("status"),
            )
        planned = record.get("segments") or []
        if len(planned) != 2:
            raise _conflict("切段申请缺少两个新段，无法启用", request_reference=reference_text)
        left = _find_segment(segments, segment_id=planned[0].get("id"))
        right = _find_segment(segments, segment_id=planned[1].get("id"))
        if left is None or right is None:
            raise _conflict("切段申请的新段记录不存在，无法启用", request_reference=reference_text)
        boundary = parse_chainage(record.get("boundary"))
        if boundary is None:
            raise _conflict("切段申请的分界桩号无效", request_reference=reference_text)

        requested_effective = moment_text(parse_moment(values.get("effective_at")))
        effective_at = requested_effective or record.get("planned_effective_at") or now_iso()
        operator = values.get("operator") or record.get("operator")
        receipt_no = record.get("receipt_no")

        # 旧段退出当前状态并归档；起讫桩号原样保留，供后续复查。
        old["status"] = ARCHIVED
        old["pending"] = False
        old["abnormal"] = False
        old["归档时刻"] = now_iso()
        old["归档生效时刻"] = effective_at
        old["归档原因"] = (
            f"按切段申请 {record.get('request_reference')} 于 {boundary.text} 拆分为 "
            f"{left.get('段号')}、{right.get('段号')}"
        )
        old["切段申请"] = record.get("request_reference")
        old["分界桩号"] = boundary.text
        old["后继桥段"] = [left.get("id"), right.get("id")]
        old["后继段号"] = [left.get("段号"), right.get("段号")]

        # 两个新段切换生效；编号在申请阶段已经生成，这里只改状态。
        for row in (left, right):
            row["status"] = EFFECTIVE
            row["pending"] = False
            row["abnormal"] = False
            row["生效时刻"] = effective_at
            row["生效版本"] = receipt_no
            row["负责人"] = operator or row.get("负责人")
            row["分界桩号"] = boundary.text

        reconciled = _reconcile_sensors(
            segments, old, left, right, boundary, effective_at, receipt_no,
            record.get("request_reference"),
        )

        record.update(
            {
                "state": EFFECTIVE,
                "effective_at": effective_at,
                "operator": operator,
                "confirmed_at": now_iso(),
                "old_segment": _segment_snapshot(old),
                "segments": [_segment_snapshot(left), _segment_snapshot(right)],
                "reconciled": reconciled,
            }
        )
        return _receipt(record)


def get(reference: Any) -> dict[str, Any] | None:
    splits = store.rows(SPLIT_MODULE)
    record = _find_split(splits, reference)
    return _receipt(record) if record else None


def archived_segments() -> list[dict[str, Any]]:
    return [row for row in store.rows("bridge_seg") if row.get("status") == ARCHIVED]


def archived_segment(entry_id: int) -> dict[str, Any] | None:
    for row in store.rows("bridge_seg"):
        if _as_id(row.get("id")) == _as_id(entry_id) and row.get("status") == ARCHIVED:
            return row
    return None
