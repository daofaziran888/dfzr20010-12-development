"""机位交接领域服务：按场次核定机位交接单，门岗凭单决定放行、续验或等出场。

业务约束
--------
1. 交接单只赋予所列平台在指定场次的机位资格；离开该场次即无效。
2. 同一机位、同一场次（同一时段）只能有一家平台取得实际进场权限。
3. 一台设备只对应一张交接单；已登记入场的设备出场时须核对原平台和机位。
4. 并场后由接任平台接手新工作，原记录载明交割手续的权限与归属；原台设备
   何时出场直接影响接任台能否放行。

交接阶段（「交接状态」字段，模块 status 同步用于筛选）
------------------------------------------------------
- 未核定：已开单，尚未由场次编排核对，不具备入场资格。
- 待验件：已核定，设备尚未通过门岗验件。
- 待接续：设备已验件，等待入位确认；或原台设备尚未出场，出场后接续。
- 已入位：该平台设备已取得机位实际进场权限。
- 待出场：并场后原台设备仍在机位内，须先办理原台出场。
- 已出场：原台设备已完成出场登记，机位交割完毕。
- 已注销：并场移交后原申请作废，未取得过进场权限。
- 已撤回：申请被撤回。

动作
----
- 登记并场（调度员）：在原单上登记并场，写明接任平台；原记录载明交割权限与归属。
- 核定交接（场次编排）：核对交接单后核定接任平台，撤下同机位其他申请。
- 验件登记（门岗）：记录设备已通过门岗验件。
- 入位确认（门岗）：核对本轮是延续已验件的设备、放行接任台，还是须等出场。
- 旧台出场（门岗）：核对原平台、机位后登记设备出场，释放机位。
- 撤回记录：撤回尚未入位的申请。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store

UNVERIFIED = "未验件"
VERIFIED = "已验件"

STAGE_DRAFT = "未核定"
STAGE_VERIFY = "待验件"
STAGE_CONTINUE = "待接续"
STAGE_INSIDE = "已入位"
STAGE_EXIT = "待出场"
STAGE_OUT = "已出场"
STAGE_CANCELLED = "已注销"
STAGE_WITHDRAWN = "已撤回"

# 门岗核对结论
READY = "可放行"
NEED_VERIFY = "需验件"
CONTINUE = "待接续"
WAIT_EXIT = "等出场"
NOT_CONFIRMED = "未核定"
FINISHED = "已结束"
ALREADY_INSIDE = "已入位"


class CameraHandoverService(BaseModuleService):
    MODULE = "camera_handover"
    ENTITY = "机位交接单"
    OPERATION_TERM = "核定交接"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "所属场次", "机位编号", "平台名称", "设备编号", "验件状态",
        "入场状态", "交接状态", "原平台", "登记编号", "负责人",
        "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["所属场次", "机位编号", "平台名称", "设备编号"]
    STATUS_ORDER = [
        STAGE_DRAFT, STAGE_VERIFY, STAGE_CONTINUE, STAGE_INSIDE,
        STAGE_EXIT, STAGE_OUT, STAGE_CANCELLED, STAGE_WITHDRAWN,
    ]
    ACTION_RULES = {
        "登记并场": STAGE_DRAFT,
        "核定交接": STAGE_VERIFY,
        "验件登记": STAGE_CONTINUE,
        "入位确认": STAGE_INSIDE,
        "旧台出场": STAGE_OUT,
        "撤回记录": STAGE_WITHDRAWN,
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ------------------------------------------------------------------ 登记

    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        slot = self._resolve_slot(values)
        if slot is None:
            return f"所属场次「{values.get('所属场次')}」不存在"
        if slot.get("status") not in ("待确认", "已确认"):
            return f"场次「{values.get('所属场次')}」尚未编排发布，无法申请机位"

        camera = str(values.get("机位编号") or "").strip()
        if not camera:
            return "机位编号不能为空"

        device = str(values.get("设备编号") or "").strip()
        for row in store.cross_read(self.MODULE):
            if (str(row.get("设备编号") or "").strip() == device
                    and row.get("status") not in (STAGE_WITHDRAWN, STAGE_CANCELLED)):
                return f"设备「{device}」已在交接单 {row['id']} 登记，请在原单上办理续验或出场"

        platform = self._platform(values)
        slot_id = str(slot.get("id"))
        for row in store.cross_read(self.MODULE):
            if (self._slot_id(row) != slot_id
                    or str(row.get("机位编号") or "").strip() != camera
                    or self._platform(row) != platform):
                continue
            if row.get("status") in (STAGE_WITHDRAWN, STAGE_CANCELLED, STAGE_OUT):
                continue
            function = ("请在该单上办理续验、入位或出场"
                        if row.get("核定平台") else "请在该单上核定或撤回")
            return (f"平台「{platform}」在机位「{camera}」已有交接单 "
                    f"{row['id']}，{function}")
        return None

    def _cross_create_post(self, entry: dict[str, Any], values: dict[str, Any]) -> None:
        slot = self._resolve_slot(values)
        entry["场次ID"] = str(slot.get("id")) if slot else ""
        entry["验件状态"] = str(values.get("验件状态") or "").strip() or UNVERIFIED
        entry["入场状态"] = "未入场"
        entry["交接状态"] = STAGE_DRAFT
        entry["交接序号"] = self._next_sequence(entry)
        entry["开单时间"] = str(values.get("开单时间") or "").strip() or "登记"

    # ------------------------------------------------------------------ 动作

    def _run_action(self, entry_id: int, action: str, remark: str | None = None):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        error = self._validate_action(action, entry)
        if error:
            return None, error
        handlers = {
            "登记并场": self._register_merge,
            "核定交接": self._confirm_handover,
            "验件登记": self._verify_device,
            "入位确认": self._check_in,
            "旧台出场": self._check_out,
            "撤回记录": self._withdraw,
        }
        return handlers[action](entry_id, entry, remark)

    def _validate_action(self, action: str, entry: dict[str, Any]) -> str | None:
        status = entry.get("status")
        if action == "登记并场":
            if status in (STAGE_CANCELLED, STAGE_WITHDRAWN, STAGE_OUT):
                return f"交接单当前为「{status}」，无法登记并场"
            if not entry.get("核定平台"):
                return "交接单尚未核定，没有可交割的机位资格"
        elif action == "核定交接":
            if status != STAGE_DRAFT:
                return f"交接单当前为「{status}」，只有未核定单可以核定"
        elif action == "验件登记":
            if status in (STAGE_CANCELLED, STAGE_WITHDRAWN, STAGE_OUT, STAGE_INSIDE):
                return f"交接单当前为「{status}」，不能办理验件"
        elif action == "入位确认":
            if status in (STAGE_CANCELLED, STAGE_WITHDRAWN):
                return f"交接单当前为「{status}」，原核准资格已失效，须重新申请"
        elif action == "旧台出场":
            if entry.get("入场状态") != "已入场":
                return "该交接单没有已登记的入场设备，无需办理出场"
        elif action == "撤回记录":
            if status == STAGE_INSIDE:
                return "设备已入位，请先办理旧台出场后再撤回"
        return None

    # 登记并场 ---------------------------------------------------------

    def _register_merge(self, entry_id: int, entry: dict[str, Any],
                        remark: str | None):
        successor_platform = self._successor_from(entry, remark)
        if not successor_platform:
            return None, "登记并场须写明接任平台：在动作备注中填写接任平台名称"
        if successor_platform == self._platform(entry):
            return None, "接任平台不能与原平台相同"

        entry["并场状态"] = "已并场"
        entry["并场接任平台"] = successor_platform
        entry["接任平台"] = successor_platform
        entry["交割权限"] = (
            f"本平台（{self._platform(entry)}）保留原台出场手续，"
            f"机位资格自并场起移交「{successor_platform}」")
        entry["归属"] = (
            f"原台 {self._platform(entry)}/{entry.get('设备编号')} 负责出场交割")

        successor = self._order_for(entry, successor_platform)
        if successor is not None:
            successor["并场状态"] = "已并场"
            successor["原平台"] = self._platform(entry)
            successor["原设备编号"] = str(entry.get("设备编号") or "")
            successor["并场依据"] = str(entry_id)
            successor["接任平台"] = successor_platform
        message = (
            f"已登记并场：机位「{entry.get('机位编号')}」由「{successor_platform}」接任，"
            f"原平台「{self._platform(entry)}」须办理原台出场")
        if successor is not None:
            message += f"；接任申请为交接单 {successor['id']}，待场次编排核定"
        return entry, message

    # 核定交接 ---------------------------------------------------------

    def _confirm_handover(self, entry_id: int, entry: dict[str, Any],
                          remark: str | None):
        if self._resolve_slot(entry) is None:
            return None, f"所属场次「{entry.get('所属场次')}」不存在"
        platform = self._platform(entry)
        occupant = self._occupant(entry)
        original = None

        if occupant is not None:
            if self._platform(occupant) != platform:
                allowed, reason = self._merge_allows(entry, occupant)
                if not allowed:
                    return None, reason
                self._revoke_original(occupant, successor=entry)
                original = occupant
        else:
            # 没有已入位设备时，同机位其他平台的已核定申请构成冲突。
            other = self._confirmed_peer(entry)
            if other is not None and self._platform(other) != platform:
                allowed, reason = self._merge_allows(entry, other)
                if not allowed:
                    return None, reason
                self._revoke_original(other, successor=entry)
                original = other

        # 同平台在机位上的其他申请（旧设备或重复申请）一律并入本单。
        self._cancel_same_platform_peers(entry, keep=occupant)

        entry["核定平台"] = platform
        entry["核定时间"] = remark or "场次编排核对"
        entry["交接序号"] = self._next_sequence(entry)
        if entry.get("验件状态") == VERIFIED:
            entry["status"] = STAGE_CONTINUE
            entry["交接状态"] = STAGE_CONTINUE
        else:
            entry["status"] = STAGE_VERIFY
            entry["交接状态"] = STAGE_VERIFY
        entry["pending"] = True
        entry["abnormal"] = False

        message = (
            f"交接单已核定：平台「{platform}」取得场次「{entry.get('所属场次')}」"
            f"机位「{entry.get('机位编号')}」的接任资格")
        if original is not None:
            message += (
                f"；原台交接单 {original['id']}（{self._platform(original)}）"
                f"已转入待出场，原台出场后放行")
        elif entry["交接状态"] == STAGE_VERIFY:
            message += "；设备尚未验件，门岗须先验件"
        else:
            message += "；设备已验件，可办理入位确认"
        return entry, message

    # 验件登记 ---------------------------------------------------------

    def _verify_device(self, entry_id: int, entry: dict[str, Any],
                       remark: str | None):
        entry["验件状态"] = VERIFIED
        entry["验件时间"] = remark or "门岗验件"
        if not entry.get("核定平台"):
            return entry, "设备已验件，待场次编排核对交接单"
        conclusion, message = self.evaluate(entry)
        if entry.get("status") in (STAGE_DRAFT, STAGE_VERIFY):
            entry["status"] = STAGE_CONTINUE
            entry["交接状态"] = STAGE_CONTINUE
            entry["pending"] = True
        if conclusion == CONTINUE:
            message = "设备已验件；原台设备尚未出场，出场后可直接接续入位"
        elif conclusion == WAIT_EXIT:
            message = "设备已验件；机位仍由原平台设备占用，须等原台出场"
        elif conclusion == READY:
            message = "设备已验件且机位空闲，可办理入位确认"
        return entry, message

    # 入位确认 ---------------------------------------------------------

    def _check_in(self, entry_id: int, entry: dict[str, Any],
                  remark: str | None):
        conclusion, message = self.evaluate(entry)
        blocking = {
            ALREADY_INSIDE: "该设备已取得入位确认，同一机位同一时段不能重复放行",
            FINISHED: message,
            NEED_VERIFY: message,
            CONTINUE: message,
            WAIT_EXIT: message,
        }
        if conclusion == NOT_CONFIRMED:
            occupant = self._occupant(entry)
            if occupant is not None and occupant["id"] != entry["id"]:
                message += (
                    f"；且机位仍由平台「{self._platform(occupant)}」的设备"
                    f"「{occupant.get('设备编号')}」占用，须先办理原台出场")
            return None, message
        if conclusion in blocking:
            return None, blocking[conclusion]

        entry["入场状态"] = "已入场"
        entry["入场时间"] = remark or "门岗放行"
        entry["status"] = STAGE_INSIDE
        entry["交接状态"] = STAGE_INSIDE
        entry["pending"] = False
        entry["abnormal"] = False
        return entry, f"入位确认通过：平台「{self._platform(entry)}」取得机位实际进场权限"

    # 旧台出场 ---------------------------------------------------------

    def _check_out(self, entry_id: int, entry: dict[str, Any],
                   remark: str | None):
        entry["入场状态"] = "已出场"
        entry["出场时间"] = remark or "门岗登记"
        entry["核验平台"] = self._platform(entry)
        entry["核验机位"] = str(entry.get("机位编号") or "")
        entry["status"] = STAGE_OUT
        entry["交接状态"] = STAGE_OUT
        entry["pending"] = False

        successor = self._successor_order(entry)
        if successor is None:
            return entry, (
                f"原平台「{self._platform(entry)}」/机位「{entry.get('机位编号')}」"
                f"出场已核对，机位已释放")
        successor["原台已出场"] = True
        successor["原台出场时间"] = entry["出场时间"]
        if successor.get("验件状态") == VERIFIED:
            successor["status"] = STAGE_CONTINUE
            successor["交接状态"] = STAGE_CONTINUE
            successor["pending"] = True
            return entry, (
                f"原平台「{self._platform(entry)}」/机位「{entry.get('机位编号')}」"
                f"出场已核对；接任平台「{self._platform(successor)}」"
                f"（交接单 {successor['id']}）已验件，可办理入位确认")
        successor["status"] = STAGE_VERIFY
        successor["交接状态"] = STAGE_VERIFY
        successor["pending"] = True
        return entry, (
            f"原平台「{self._platform(entry)}」/机位「{entry.get('机位编号')}」"
            f"出场已核对；接任平台「{self._platform(successor)}」"
            f"（交接单 {successor['id']}）尚未验件，门岗须先验件")


    # 撤回 -------------------------------------------------------------

    def _withdraw(self, entry_id: int, entry: dict[str, Any], remark: str | None):
        entry["status"] = STAGE_WITHDRAWN
        entry["交接状态"] = STAGE_WITHDRAWN
        entry["pending"] = False
        entry["abnormal"] = True
        if remark:
            entry["备注说明"] = remark
        return entry, f"{self.ENTITY}已撤回"

    # ------------------------------------------------------------- 门岗核对

    def evaluate(self, entry: dict[str, Any]) -> tuple[str, str]:
        """门岗凭交接单核对本次能否放行，返回（结论，说明）。

        结论：可放行 / 需验件 / 待接续 / 等出场 / 未核定 / 已入位 / 已结束。
        """
        status = entry.get("status")
        if not entry.get("核定平台"):
            return NOT_CONFIRMED, "交接单尚未核定，不具备入场资格"
        if status in (STAGE_CANCELLED, STAGE_WITHDRAWN):
            return FINISHED, f"交接单已{status}，原核准资格失效，如需进场须重新申请并核定"
        if status == STAGE_OUT or entry.get("入场状态") == "已出场":
            return FINISHED, "该设备已完成原台出场，交接单已结束"
        if entry.get("入场状态") == "已入场":
            return ALREADY_INSIDE, "该设备已在机位内，办理出场请走旧台出场"

        occupant = self._occupant(entry)
        if occupant is not None:
            if self._platform(occupant) == self._platform(entry):
                return CONTINUE, (
                    f"同平台设备「{occupant.get('设备编号')}」仍在机位内，"
                    f"待其办理旧台出场后本设备接续入位")
            return WAIT_EXIT, (
                f"机位仍由平台「{self._platform(occupant)}」的设备"
                f"「{occupant.get('设备编号')}」占用，须先办理原台出场")

        if status == STAGE_EXIT:
            return WAIT_EXIT, "原台设备尚未办理出场，机位未释放"
        successor = self._designated_successor(entry)
        if successor is not None:
            return CONTINUE, (
                f"机位已由并场指定「{self._platform(successor)}」接任"
                f"（交接单 {successor['id']}），本设备须待其交割后再办")
        if entry.get("验件状态") != VERIFIED:
            return NEED_VERIFY, "设备尚未通过门岗验件，须先验件"
        return READY, "设备已验件且机位空闲，可入位"

    def conclusion_for(self, entry: dict[str, Any]) -> dict[str, Any]:
        """返回门岗结论的完整判定依据，便于调度端追溯。"""
        conclusion, message = self.evaluate(entry)
        occupant = self._occupant(entry)
        return {
            "结论": conclusion,
            "说明": message,
            "可放行": conclusion == READY,
            "占用设备": None if occupant is None else {
                "交接单": occupant["id"],
                "平台名称": occupant.get("平台名称"),
                "设备编号": occupant.get("设备编号"),
            },
            "本单": {
                "交接单": entry["id"],
                "平台名称": entry.get("平台名称"),
                "设备编号": entry.get("设备编号"),
                "验件状态": entry.get("验件状态"),
                "入场状态": entry.get("入场状态"),
                "交接状态": entry.get("交接状态"),
            },
        }

    def gate_check(self, slot_id: int, camera: str,
                   platform: str | None = None,
                   device: str | None = None) -> dict[str, Any]:
        """过门确认接口：核对场次机位下各交接单，指出哪一次可用。"""
        slot = store.find("match_slot", slot_id)
        if slot is None:
            return {"ok": False, "message": f"场次 {slot_id} 不存在"}
        camera = str(camera or "").strip()
        platform = str(platform or "").strip()
        device = str(device or "").strip()
        orders = [
            row for row in store.cross_read(self.MODULE)
            if self._slot_id(row) == str(slot.get("id"))
            and str(row.get("机位编号") or "").strip() == camera
            and row.get("status") not in (STAGE_WITHDRAWN,)
            and (not platform or self._platform(row) == platform)
            and (not device or str(row.get("设备编号") or "") == device)
        ]
        if not orders:
            return {
                "ok": True, "场次": slot.get("所属赛项"), "机位编号": camera,
                "结论": "无交接单", "可用": False,
                "说明": "该平台设备未在本场次机位开单，须先申请并核定交接",
                "交接单": None, "其余申请": [],
            }
        ranked = sorted(
            orders,
            key=lambda row: (row.get("入场状态") == "已入场",
                             bool(row.get("核定平台")),
                             int(row.get("交接序号") or 0)),
            reverse=True,
        )
        results = []
        for row in ranked:
            conclusion, message = self.evaluate(row)
            occupant = self._occupant(row)
            results.append({
                "交接单": row["id"],
                "平台名称": row.get("平台名称"),
                "设备编号": row.get("设备编号"),
                "验件状态": row.get("验件状态"),
                "入场状态": row.get("入场状态"),
                "交接状态": row.get("交接状态"),
                "结论": conclusion,
                "说明": message,
                "可用": conclusion == READY,
                "占用设备": None if occupant is None else {
                    "交接单": occupant["id"],
                    "平台名称": occupant.get("平台名称"),
                    "设备编号": occupant.get("设备编号"),
                },
            })
        # 门岗核对：可放行的单优先；否则挑一份待办申请说明被谁阻断，
        # 仅当机位内设备之外没有待办申请时才回落到「已入位」。
        priority = {READY: 0, WAIT_EXIT: 1, CONTINUE: 2, NEED_VERIFY: 3,
                    NOT_CONFIRMED: 4, ALREADY_INSIDE: 5, FINISHED: 6}
        pending = [item for item in results if item["结论"] != ALREADY_INSIDE]
        pool = [item for item in results if item["可用"]] or pending or results
        primary = min(pool, key=lambda item: priority.get(item["结论"], 9))
        return {
            "ok": True,
            "场次": slot.get("所属赛项"),
            "场次状态": slot.get("status"),
            "机位编号": camera,
            "结论": primary["结论"],
            "可用": primary["可用"],
            "说明": primary["说明"],
            "交接单": primary,
            "其余申请": [item for item in results if item is not primary],
        }

    def lookup_entry(self, camera: str, platform: str,
                     device: str | None = None) -> dict[str, Any]:
        """出场核对：按原平台、机位（可再按设备）定位已登记入场的机器。"""
        camera = str(camera or "").strip()
        platform = str(platform or "").strip()
        device = str(device or "").strip()
        matches = [
            row for row in store.cross_read(self.MODULE)
            if str(row.get("机位编号") or "").strip() == camera
            and self._platform(row) == platform
            and row.get("入场状态") in ("已入场", "已出场")
            and (not device or str(row.get("设备编号") or "").strip() == device)
        ]
        if not matches:
            return {"ok": False, "message": "未找到该平台在该机位已登记入场的设备"}
        current = next((row for row in matches if row.get("入场状态") == "已入场"),
                       matches[-1])
        return {
            "ok": True,
            "机位编号": camera,
            "平台名称": platform,
            "设备编号": current.get("设备编号"),
            "入场状态": current.get("入场状态"),
            "交接状态": current.get("交接状态"),
            "交接单": current["id"],
            "可为原台出场": current.get("入场状态") == "已入场",
            "记录": [
                {"交接单": row["id"], "设备编号": row.get("设备编号"),
                 "入场状态": row.get("入场状态"), "交接状态": row.get("交接状态")}
                for row in matches
            ],
        }

    def handover_record(self, slot_id: int) -> dict[str, Any]:
        """并场之后的接任记录：按场次汇总核定、并场、入位与出场链路。"""
        slot = store.find("match_slot", slot_id)
        if slot is None:
            return {"ok": False, "message": f"场次 {slot_id} 不存在"}
        slot_id_text = str(slot.get("id"))
        orders = sorted(
            [row for row in store.cross_read(self.MODULE)
             if self._slot_id(row) == slot_id_text],
            key=lambda row: int(row.get("交接序号") or 0),
        )
        return {
            "ok": True,
            "场次": slot.get("所属赛项"),
            "场次状态": slot.get("status"),
            "交接单": orders,
            "接任记录": [
                {
                    "交接单": row["id"],
                    "平台名称": row.get("平台名称"),
                    "设备编号": row.get("设备编号"),
                    "核定平台": row.get("核定平台"),
                    "交接状态": row.get("交接状态"),
                    "并场状态": row.get("并场状态"),
                    "原平台": row.get("原平台"),
                    "原设备编号": row.get("原设备编号"),
                    "接任平台": row.get("接任平台"),
                    "交割权限": row.get("交割权限"),
                    "归属": row.get("归属"),
                    "并场依据": row.get("并场依据"),
                    "入场状态": row.get("入场状态"),
                    "出场时间": row.get("出场时间"),
                }
                for row in orders
                if row.get("并场状态") == "已并场" or row.get("原平台")
                or row.get("接任平台")
            ],
        }

    # --------------------------------------------------------------- 内部工具

    @staticmethod
    def _platform(row: dict[str, Any]) -> str:
        return str(row.get("平台名称") or "").strip()

    def _slot_id(self, row: dict[str, Any]) -> str:
        """交接单所属场次的 ID；没有快照字段时按场次名称回查。"""
        if "所属赛项" in row and "所属场次" not in row:
            return str(row.get("id") or "").strip()
        stored = str(row.get("场次ID") or "").strip()
        if stored:
            return stored
        slot = self._resolve_slot(row)
        return str(slot.get("id")) if slot else str(row.get("所属场次") or "").strip()

    def _slot_key(self, row: dict[str, Any]) -> tuple[str, str]:
        return (self._slot_id(row), str(row.get("机位编号") or "").strip())

    def _resolve_slot(self, values: dict[str, Any]) -> dict[str, Any] | None:
        name = str(values.get("所属场次") or "").strip()
        if not name:
            return None
        return next(
            (s for s in store.cross_read("match_slot")
             if str(s.get("id")) == name
             or (s.get("所属赛项") or "").strip() == name
             or (s.get("登记编号") or "").strip() == name),
            None,
        )

    def _peers(self, entry: dict[str, Any]) -> list[dict[str, Any]]:
        """同场次同机位的其他交接单（事务内记录，可直接修改）。"""
        return [
            row for row in store.rows(self.MODULE)
            if row["id"] != entry["id"]
            and self._slot_key(row) == self._slot_key(entry)
            and row.get("status") not in (STAGE_WITHDRAWN, STAGE_CANCELLED)
        ]

    def _occupant(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        """同一机位已实际入场且未出场的设备。"""
        return next(
            (row for row in self._peers(entry) if row.get("入场状态") == "已入场"),
            None,
        )

    def _confirmed_peer(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        candidates = [
            row for row in self._peers(entry)
            if row.get("核定平台") and row.get("status") not in (STAGE_OUT,)
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda row: int(row.get("交接序号") or 0))

    def _merge_allows(self, entry: dict[str, Any],
                      other: dict[str, Any]) -> tuple[bool, str]:
        """不同平台接任时必须有并场登记指向本平台。"""
        platform = self._platform(entry)
        if self._platform(other) == platform:
            return True, ""
        if (str(other.get("并场接任平台") or "").strip() == platform
                or str(entry.get("原平台") or "").strip() == self._platform(other)
                or str(entry.get("并场依据") or "") == str(other["id"])):
            return True, ""
        return False, (
            f"机位「{entry.get('机位编号')}」由平台「{self._platform(other)}」"
            f"持有交接单 {other['id']}，须先由调度员登记并场由本平台接任")

    def _order_for(self, entry: dict[str, Any],
                   platform: str) -> dict[str, Any] | None:
        return next(
            (row for row in self._peers(entry)
             if self._platform(row) == platform
             and row.get("status") not in (STAGE_WITHDRAWN, STAGE_CANCELLED, STAGE_OUT)),
            None,
        )

    def _designated_successor(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        """并场已指定接任本单的平台时，该接任单优先。"""
        platform = self._platform(entry)
        for row in self._peers(entry):
            if (str(row.get("并场接任平台") or "").strip() == platform
                    and row.get("status") not in (STAGE_OUT, STAGE_CANCELLED)):
                return row
        return None

    def _successor_order(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        """出场后仍可能接续的单：优先并场指定的接任平台，其次同平台续场。"""
        candidates = [
            row for row in self._peers(entry)
            if row.get("核定平台")
            and row.get("status") in (STAGE_VERIFY, STAGE_CONTINUE, STAGE_DRAFT)
        ]
        if not candidates:
            return None
        designated = [row for row in candidates
                      if str(row.get("原平台") or "").strip() == self._platform(entry)]
        pool = designated or candidates
        return max(pool, key=lambda row: int(row.get("交接序号") or 0))

    def _revoke_original(self, original: dict[str, Any],
                         successor: dict[str, Any]) -> None:
        original["status"] = STAGE_EXIT
        original["交接状态"] = STAGE_EXIT
        original["pending"] = True
        original["接任平台"] = self._platform(successor)
        original["接任单号"] = successor["id"]
        original["交割权限"] = (
            f"机位资格自交接单 {successor['id']} 核定起移交"
            f"「{self._platform(successor)}」，本单保留原台出场手续")
        original["归属"] = (
            f"原台 {self._platform(original)}/{original.get('设备编号')} "
            f"须出场后交割")
        if str(successor.get("原平台") or "").strip() != self._platform(original):
            successor.setdefault("原平台", self._platform(original))
            successor.setdefault("原设备编号", str(original.get("设备编号") or ""))

    def _cancel_same_platform_peers(self, entry: dict[str, Any],
                                    keep: dict[str, Any] | None) -> None:
        platform = self._platform(entry)
        for row in self._peers(entry):
            if row.get("status") in (STAGE_OUT, STAGE_EXIT):
                continue
            if keep is not None and row["id"] == keep["id"]:
                continue
            if self._platform(row) == platform:
                row["status"] = STAGE_CANCELLED
                row["交接状态"] = STAGE_CANCELLED
                row["pending"] = False
                row["备注说明"] = (
                    f"{row.get('备注说明') or ''}；已由交接单 {entry['id']} 接续，"
                    f"原申请作废".strip("；"))

    def _next_sequence(self, entry: dict[str, Any]) -> int:
        same = [int(row.get("交接序号") or 0)
                for row in store.cross_read(self.MODULE)
                if self._slot_key(row) == self._slot_key(entry)]
        return max(same, default=0) + 1

    def _successor_from(self, entry: dict[str, Any], remark: str | None) -> str:
        text = str(remark or "").strip()
        known = {self._platform(row) for row in self._peers(entry)} - {""}
        if text:
            if text in known:
                return text
            for platform in sorted(known, key=len, reverse=True):
                if platform in text:
                    return platform
            return text
        if len(known) == 1:
            return next(iter(known))
        return ""
