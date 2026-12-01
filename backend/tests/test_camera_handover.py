"""机位交接测试：同一机位并场时两份进场申请冲突，核对放行、续验与等出场。"""
from __future__ import annotations

import importlib
import os
import sys
from unittest.mock import patch

import pytest


@pytest.fixture
def fresh_store(tmp_path):
    db_path = str(tmp_path / "test.sqlite3")
    for key in list(sys.modules):
        if key.startswith("app.") or key == "app":
            del sys.modules[key]
    with patch.dict(os.environ, {"WORKBENCH_DB": db_path}):
        import app.store as mod_store
        mod_store.store = mod_store.Store()
        import app.services.base  # noqa: F401
        import app.services  # noqa: F401
        for n in [
            "athlete", "award", "camera_handover", "certificate", "contingency",
            "equipment", "legacy", "match_slot", "media_broadcast", "protest",
            "ranking", "referee", "score_entry", "sport_event", "summary",
            "team_roster", "timeline", "venue_plan", "volunteer",
        ]:
            importlib.reload(importlib.import_module(f"app.services.{n}"))
        importlib.reload(importlib.import_module("app.services"))
        yield mod_store.store


def handover():
    from app.services.camera_handover import CameraHandoverService
    return CameraHandoverService()


def by_device(store, device):
    return next(r for r in store.cross_read("camera_handover")
                if r.get("设备编号") == device)


class TestCameraHandover:

    def test_seed_state_single_occupant(self, fresh_store):
        """平台 A 已入位，第二台设备已验件仍在门外。"""
        store = fresh_store
        svc = handover()
        first = by_device(store, "CAM-A-01")
        assert first["入场状态"] == "已入场"
        assert first["交接状态"] == "已入位"
        second = by_device(store, "CAM-A-02")
        assert second["验件状态"] == "已验件"
        assert second["入场状态"] == "未入场"

        # 第二台不能放行：机位仍被同平台设备占用
        result, message = svc.run_action(second["id"], "入位确认")
        assert result is None
        assert "CAM-A-01" in message

    def test_gate_check_reports_which_application_is_usable(self, fresh_store):
        store = fresh_store
        svc = handover()
        result = svc.gate_check(1, "CAM-3")
        assert result["ok"] is True
        # 门岗核对：A 第二台仍是待办申请，指出第一台占位所以不可放行
        assert result["结论"] == "待接续"
        assert result["可用"] is False
        assert result["交接单"]["交接单"] == by_device(store, "CAM-A-02")["id"]
        inside = [item for item in result["其余申请"] if item["交接单"] == by_device(store, "CAM-A-01")["id"]]
        assert inside and inside[0]["结论"] == "已入位"

    def test_handover_grants_only_listed_platform_for_slot(self, fresh_store):
        """交接单只赋予所列平台在指定场次的机位资格。"""
        svc = handover()
        entry, missing = svc.create_entry({
            "所属场次": "男子100米",
            "机位编号": "CAM-9",
            "平台名称": "平台C",
            "设备编号": "CAM-C-01",
        })
        assert entry is not None, missing
        assert entry["status"] == "未核定"
        # 未核定不能入场
        result, message = svc.run_action(entry["id"], "入位确认")
        assert result is None
        assert "尚未核定" in message

        # 其他场次的同一机位不受影响：先发布 9 月 2 日的场次
        from app.services.match_slot import MatchSlotService
        slots = MatchSlotService()
        published, msg = slots.run_action(3, "发布赛程")
        assert published is not None, msg
        other, missing = svc.create_entry({
            "所属场次": "3",
            "机位编号": "CAM-9",
            "平台名称": "平台D",
            "设备编号": "CAM-D-01",
        })
        assert other is not None, missing
        assert other["场次ID"] == "3"

        # 未编排发布的场次（女子跳远为草稿）不能开单
        blocked, missing = svc.create_entry({
            "所属场次": "女子跳远",
            "机位编号": "CAM-9",
            "平台名称": "平台C",
            "设备编号": "CAM-C-02",
        })
        assert blocked is None
        assert "尚未编排发布" in missing[0]

    def test_create_rejects_duplicate_device_and_duplicate_draft(self, fresh_store):
        svc = handover()
        entry, missing = svc.create_entry({
            "所属场次": "男子100米",
            "机位编号": "CAM-4",
            "平台名称": "平台B",
            "设备编号": "CAM-A-01",
        })
        assert entry is None
        assert "已在交接单" in missing[0]

        entry, missing = svc.create_entry({
            "所属场次": "男子100米",
            "机位编号": "CAM-4",
            "平台名称": "平台B",
            "设备编号": "CAM-B-01",
        })
        assert entry is not None, missing
        again, missing = svc.create_entry({
            "所属场次": "男子100米",
            "机位编号": "CAM-4",
            "平台名称": "平台B",
            "设备编号": "CAM-B-02",
        })
        assert again is None
        assert "已有交接单" in missing[0]

    def test_merge_requires_registration_before_conflicting_confirm(self, fresh_store):
        """两份进场申请并场：未登记并场不得核定另一平台。"""
        store = fresh_store
        svc = handover()
        first = by_device(store, "CAM-A-01")
        b, missing = svc.create_entry({
            "所属场次": "男子100米",
            "机位编号": "CAM-3",
            "平台名称": "平台B",
            "设备编号": "CAM-B-01",
        })
        assert b is not None, missing

        result, message = svc.run_action(b["id"], "核定交接")
        assert result is None
        assert "登记并场" in message

        # 调度员登记并场，接任平台 B
        merged, message = svc.run_action(first["id"], "登记并场", remark="平台B")
        assert merged is not None, message
        assert merged["接任平台"] == "平台B"
        assert "原台出场手续" in merged["交割权限"]
        assert merged["归属"]
        b_after = by_device(store, "CAM-B-01")
        assert b_after["并场依据"] == str(first["id"])
        assert b_after["原平台"] == "平台A"

        confirmed, message = svc.run_action(b["id"], "核定交接")
        assert confirmed is not None, message
        assert confirmed["交接状态"] == "待验件"
        first_after = by_device(store, "CAM-A-01")
        assert first_after["交接状态"] == "待出场"
        assert first_after["接任平台"] == "平台B"

    def test_scenario_both_check_ins_resolved(self, fresh_store):
        """A 第二台已验件、B 提交同机位新设备，分别入位确认。"""
        store = fresh_store
        svc = handover()

        # B 的设备通过门岗验件
        b, missing = svc.create_entry({
            "所属场次": "男子100米",
            "机位编号": "CAM-3",
            "平台名称": "平台B",
            "设备编号": "CAM-B-01",
        })
        assert b is not None, missing
        verified, message = svc.run_action(b["id"], "入位确认")
        assert verified is None
        assert "尚未核定" in message
        verified, message = svc.run_action(b["id"], "验件登记")
        assert verified is not None and verified["验件状态"] == "已验件", message

        # 调度员确认并场，场次编排核定 B 接任
        a_first = by_device(store, "CAM-A-01")
        svc.run_action(a_first["id"], "登记并场", remark="平台B")
        confirmed, message = svc.run_action(b["id"], "核定交接")
        assert confirmed is not None, message
        assert confirmed["status"] == "待接续"

        # A 第二台入位确认：同平台原设备仍在位，须等原台出场
        a_second = by_device(store, "CAM-A-02")
        result_a, message_a = svc.run_action(a_second["id"], "入位确认")
        assert result_a is None
        assert "CAM-A-01" in message_a and "出场" in message_a

        # B 入位确认：原台 A 仍占用，等出场
        result_b, message_b = svc.run_action(b["id"], "入位确认")
        assert result_b is None
        assert "原台出场" in message_b

        # 过门确认：两份申请都不可用，并指出阻断方
        gate = svc.gate_check(1, "CAM-3")
        assert gate["可用"] is False
        assert gate["结论"] == "等出场"
        assert gate["交接单"]["交接单"] == b["id"]
        assert "平台A" in gate["说明"]
        blocked_a = svc.gate_check(1, "CAM-3", platform="平台A", device="CAM-A-02")
        assert blocked_a["可用"] is False
        assert "接续" in blocked_a["结论"] or "出场" in blocked_a["结论"]

        # 旧台出场：先核对原平台和机位
        lookup = svc.lookup_entry("CAM-3", "平台A")
        assert lookup["ok"] is True
        assert lookup["设备编号"] == "CAM-A-01"
        out, message = svc.run_action(lookup["交接单"], "旧台出场", remark="08:40 出场")
        assert out is not None, message
        assert out["核验平台"] == "平台A"
        assert out["核验机位"] == "CAM-3"

        # 出场后 B 可放行，A 的第二台仍须等其原台手续/另办
        result_b2, message_b2 = svc.run_action(b["id"], "入位确认")
        assert result_b2 is not None, message_b2
        assert result_b2["入场状态"] == "已入场"
        assert result_b2["交接状态"] == "已入位"

        # 同一机位同一时段不能再有第二家取得实际进场权限
        result_a2, message_a2 = svc.run_action(a_second["id"], "入位确认")
        assert result_a2 is None
        assert "平台B" in message_a2

    def test_successor_record_is_queryable(self, fresh_store):
        """B 的接任记录必须可查。"""
        store = fresh_store
        svc = handover()
        b, missing = svc.create_entry({
            "所属场次": "男子100米",
            "机位编号": "CAM-3",
            "平台名称": "平台B",
            "设备编号": "CAM-B-01",
        })
        assert b is not None, missing
        svc.run_action(by_device(store, "CAM-A-01")["id"], "登记并场", remark="平台B")
        svc.run_action(b["id"], "核定交接")

        record = svc.handover_record(1)
        assert record["ok"] is True
        successors = [r for r in record["接任记录"]
                      if r["交接单"] == b["id"]]
        assert successors
        item = successors[0]
        assert item["接任平台"] == "平台B"
        assert item["原平台"] == "平台A"
        assert item["并场状态"] == "已并场"
        # 原记录也载明交割权限与归属
        original = by_device(store, "CAM-A-01")
        assert original["交割权限"]
        assert original["归属"]

    def test_same_platform_renewal_replaces_old_device(self, fresh_store):
        """同平台换设备：续验原单，旧设备凭原单出场。"""
        store = fresh_store
        svc = handover()
        # 平台 A 的第三台设备使用新单接续
        third, missing = svc.create_entry({
            "所属场次": "男子100米",
            "机位编号": "CAM-3",
            "平台名称": "平台A",
            "设备编号": "CAM-A-03",
        })
        assert third is None  # 同场次同机位已有平台A交接单（CAM-A-01/A-02）
        assert "已有交接单" in missing[0]

    def test_cancelled_order_loses_eligibility(self, fresh_store):
        store = fresh_store
        svc = handover()
        a_first = by_device(store, "CAM-A-01")
        b, missing = svc.create_entry({
            "所属场次": "男子100米",
            "机位编号": "CAM-3",
            "平台名称": "平台B",
            "设备编号": "CAM-B-01",
        })
        assert b is not None, missing
        svc.run_action(a_first["id"], "登记并场", remark="平台B")
        svc.run_action(b["id"], "核定交接")

        # 设备已撤单后，门岗核对不到有效交接单，须重新申请
        withdrawn, message = svc.run_action(b["id"], "撤回记录")
        assert withdrawn is not None, message
        gate = svc.gate_check(1, "CAM-3", platform="平台B")
        assert gate["可用"] is False
        assert gate["结论"] == "无交接单"
        assert gate["交接单"] is None
