"""桩号切段：申请、确认、归档、在途登记与历史采集识别。"""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import splits
from app.chainage import format_meters, locate_segment, parse_chainage
from app.services import service_for
from app.store import Store, store
from app.seed import SEED_ROWS


OLD_START, OLD_END, CUT = "K12+000", "K12+800", "K12+350"


class SplitFixture(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(
            patch.dict(os.environ, {"WORKBENCH_DB": str(Path(temp) / "workbench.sqlite3")})
        )
        store.path = Path(temp) / "workbench.sqlite3"
        with store.connect() as db:
            db.execute("DROP TABLE IF EXISTS modules")
        Store.__init__(store)

        self.bridge = service_for("bridge_seg")
        self.sensor = service_for("sensor")
        self.reading = service_for("raw_reading")
        self.old = self._confirmed_segment("OLD-SEG", OLD_START, OLD_END)

    # helpers -----------------------------------------------------------------
    def _confirmed_segment(self, no, start, end):
        entry, missing = self.bridge.create_entry(
            {"段号": no, "起点桩号": start, "终点桩号": end, "结构类型": "连续梁"}
        )
        assert entry is not None
        entry, _ = self.bridge.run_action(entry["id"], "登记桥段")
        return entry

    def _propose(self, ref="SPLIT-001", boundary=CUT, **extra):
        return splits.propose(
            {"request_reference": ref, "segment_id": self.old["id"], "boundary": boundary, **extra}
        )

    def _confirm(self, ref="SPLIT-001", **extra):
        if splits.get(ref) is None:
            self._propose(ref=ref)
        return splits.confirm(
            ref, {"生效时刻": "2026-12-05 10:00:00", **extra}
        )

    def _new_segments(self, receipt):
        return [(row["段号"], row["起点桩号"], row["终点桩号"], row["status"]) for row in receipt["新段"]]

    def _sensor(self, no="S-100", segment="OLD-SEG", **extra):
        entry, missing = self.sensor.create_entry(
            {"传感器编号": no, "安装桥段": segment, "测量类型": "应变", **extra}
        )
        return entry, (missing or None)


class ChainageTests(unittest.TestCase):
    def test_parse_and_boundary_rule(self):
        self.assertEqual(parse_chainage("K12+350").text, "K12+350")
        self.assertEqual(parse_chainage("12+350").text, "K12+350")
        self.assertEqual(format_meters(12350), "K12+350")
        self.assertIsNone(parse_chainage("K12+350~K12+800"))

        left = {"段号": "L", "起点桩号": "K12+000", "终点桩号": "K12+350"}
        right = {"段号": "R", "起点桩号": "K12+350", "终点桩号": "K12+800"}
        self.assertEqual(locate_segment([left, right], parse_chainage("K12+350"))["段号"], "R")
        self.assertEqual(locate_segment([left, right], parse_chainage("K12+349.9"))["段号"], "L")
        self.assertEqual(locate_segment([left, right], parse_chainage("K12+800"))["段号"], "R")
        self.assertIsNone(locate_segment([left, right], parse_chainage("K12+900")))


class SplitTests(SplitFixture):
    def test_proposal_is_idempotent_and_generates_numbers_once(self):
        first = self._propose()
        self.assertFalse(first["replayed"])
        self.assertEqual(len(first["新段"]), 2)
        self.assertEqual(
            {row["status"] for row in first["新段"]}, {"待确认"}
        )
        replay = self._propose()
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["切换回执"], first["切换回执"])
        self.assertEqual(replay["申请编号"], first["申请编号"])
        self.assertEqual(
            [row["id"] for row in replay["新段"]], [row["id"] for row in first["新段"]]
        )

        with self.assertRaises(HTTPException) as error:
            self._propose(boundary="K12+400")
        self.assertEqual(error.exception.status_code, 409)

    def test_confirm_archives_old_and_activates_new_without_duplicates(self):
        receipt = self._propose()
        confirmed = self._confirm()
        self.assertEqual(confirmed["state"], "已确认")
        old = self.bridge.get_entry(self.old["id"])
        self.assertEqual(old["status"], "已归档")
        self.assertEqual(old["起点桩号"], OLD_START)
        self.assertEqual(old["终点桩号"], OLD_END)
        self.assertEqual(confirmed["旧段"]["起点桩号"], OLD_START)
        self.assertEqual(confirmed["旧段"]["终点桩号"], OLD_END)
        statuses = self._new_segments(confirmed)
        self.assertEqual(len(statuses), 2)
        self.assertTrue(all(item[3] == "已确认" for item in statuses))
        self.assertEqual(
            [item[0] for item in statuses], ["OLD-SEG-A", "OLD-SEG-B"]
        )
        self.assertEqual(
            [(a[1], a[2]) for a in statuses],
            [("K12+000", "K12+350"), ("K12+350", "K12+800")],
        )

        again = self._confirm()
        self.assertTrue(again["replayed"])
        self.assertEqual(again["切换回执"], confirmed["切换回执"])
        # 两段生效后不能重复生成编号：桥段模块里不应出现第二组新段。
        segments = store.rows("bridge_seg")
        self.assertEqual(
            len([row for row in segments
                 if row.get("切段申请") == "SPLIT-001" and row.get("status") == "已确认"]), 2
        )
        self.assertEqual(
            len({row["段号"] for row in segments}), len(segments)
        )

    def test_in_flight_sensor_is_reconciled_by_chainage(self):
        # 现场人员已经按旧段填好设备登记（在切段确认前提交，尚未确认）。
        in_flight, missing = self._sensor("S-360", **{"安装桩号": "K12+360"})
        self.assertIsNone(missing)
        self.assertEqual(in_flight["当前归属"]["段号"], "OLD-SEG")

        confirmed = self._confirm()
        rows = {row["传感器编号"]: row for row in confirmed["办理结果"]}
        self.assertEqual(rows["S-360"]["outcome"], "已归入")
        self.assertEqual(rows["S-360"]["segment"], "OLD-SEG-B")
        self.assertIn("OLD-SEG-B", rows["S-360"]["message"])
        sensor = self.sensor.get_entry(in_flight["id"])
        self.assertEqual(sensor["当前归属"]["段号"], "OLD-SEG-B")
        self.assertEqual(sensor["切换回执"], confirmed["切换回执"])

    def test_boundary_sensor_belongs_to_right_segment_only(self):
        # 分界桩号只归一段：K12+350 的设备只能落在右侧新段。
        boundary_sensor, _ = self._sensor("S-350", **{"安装桩号": CUT})
        self._confirm()
        sensor = self.sensor.get_entry(boundary_sensor["id"])
        self.assertEqual(sensor["当前归属"]["段号"], "OLD-SEG-B")
        self.assertEqual(
            [row["段号"] for row in store.rows("bridge_seg")
             if row.get("status") == "已确认" and row["段号"] == "OLD-SEG"],
            [],
        )

    def test_submission_after_activation_uses_new_boundary(self):
        receipt = self._confirm()
        # 提交时仍写旧段名，但桩号 K12+360 与切换回执给出新段归属。
        entry, missing = self._sensor(
            "S-361", **{"安装桩号": "K12+360", "切换回执": receipt["切换回执"]}
        )
        self.assertIsNone(missing)
        self.assertEqual(entry["当前归属"]["段号"], "OLD-SEG-B")
        self.assertEqual(entry["切段申请"], "SPLIT-001")

        # 无桩号且只有切换回执时不能确认归属，应给出改填依据。
        _, missing = self._sensor("S-NOPOINT", **{"切换回执": receipt["切换回执"]})
        self.assertTrue(missing and "桩号" in missing[0])

    def test_in_flight_outside_new_range_gets_refill_basis(self):
        bad, missing = self._sensor("S-900", **{"安装桩号": "K12+900"})
        self.assertIsNotNone(missing)  # 旧段范围外，登记当场被拒并给出依据

        # 构造一个提交时没有桩号、切段后仍无法判定的在途单。
        in_flight, missing = self._sensor("S-BLANK")
        self.assertIsNone(missing)
        confirmed = self._confirm()
        rows = {row["传感器编号"]: row for row in confirmed["办理结果"]}
        self.assertEqual(rows["S-BLANK"]["outcome"], "需改填")
        self.assertIn("请按实际安装桩号改填", rows["S-BLANK"]["message"])
        self.assertIn("K12+350", rows["S-BLANK"]["need_basis"])

        # 未归入的在途单不能凭空带入新界线：生效后的读数被拒，并要求先改填。
        _, missing = self.reading.create_entry(
            {"传感器编号": "S-BLANK", "采集时刻": "2026-12-05 11:00:00", "数值": "1.1"}
        )
        self.assertTrue(missing)
        self.assertIn("尚未确定新界线归属", missing[0])
        self.assertIn("K12+350", missing[0])

    def test_historical_readings_keep_old_segment(self):
        sensor, _ = self._sensor("S-HIST", **{"安装桩号": "K12+360"})
        self.sensor.run_action(sensor["id"], "注册传感器")
        receipt = self._confirm()
        sensor = self.sensor.get_entry(sensor["id"])
        self.assertEqual(sensor["当前归属"]["段号"], "OLD-SEG-B")

        before, missing = self.reading.create_entry(
            {"传感器编号": "S-HIST", "采集时刻": "2026-12-05 09:00:00", "数值": "1.2"}
        )
        self.assertIsNone(missing or None)
        self.assertEqual(before["采集时桥段"], "OLD-SEG")
        self.assertIn("切段生效前", before["识别依据"])

        after, missing = self.reading.create_entry(
            {"传感器编号": "S-HIST", "采集时刻": "2026-12-05 11:00:00", "数值": "1.3"}
        )
        self.assertIsNone(missing or None)
        self.assertEqual(after["采集时桥段"], "OLD-SEG-B")


class ReplayAndConflictTests(SplitFixture):
    def test_unknown_receipt_sensor_rejected(self):
        _, missing = self._sensor("S-X", **{"安装桩号": "K12+360", "切换回执": "SWITCH-9999"})
        self.assertTrue(missing)
        self.assertIn("不存在", missing[0])

    def test_confirm_unknown_reference(self):
        with self.assertRaises(HTTPException) as error:
            splits.confirm("SPLIT-404")
        self.assertEqual(error.exception.status_code, 404)

    def test_only_confirmed_segment_can_split(self):
        draft, _ = self.bridge.create_entry(
            {"段号": "DRAFT", "起点桩号": "K13+000", "终点桩号": "K13+800"}
        )
        with self.assertRaises(HTTPException) as error:
            splits.propose(
                {"request_reference": "SPLIT-X", "segment_id": draft["id"], "boundary": "K13+400"}
            )
        self.assertEqual(error.exception.status_code, 409)
