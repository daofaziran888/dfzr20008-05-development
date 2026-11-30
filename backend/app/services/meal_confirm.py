"""出餐确认单领域服务：领取前的出餐确认，状态流转带发餐规则守卫。

确认单生命周期：待核对 → 待确认 → 已确认 → 已交付；档案更正时回到 待复核；
换配菜、保温到期或请求已兑现时进入 已取消。已确认/已交付的回执封存，
后续档案更正不得改写。
"""
from __future__ import annotations

from datetime import datetime

from app.services.base import BaseModuleService
from app.store import store


class MealConfirmService(BaseModuleService):
    MODULE = "meal_confirm"
    ENTITY = "出餐确认单"
    OPERATION_TERM = "出餐确认"
    LIST_FIELDS = ["取餐请求号", "关联配送单", "餐食类型", "核对结果", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["取餐请求号", "关联配送单", "餐食类型"]
    STATUS_ORDER = ["待核对", "待确认", "待复核", "已确认", "已交付", "已取消"]
    ACTION_RULES = {"扫描认领": "待确认", "出餐确认": "已确认", "取消确认": "已取消"}
    NEGATIVE_ACTIONS = ["取消确认"]
    TERMINAL_STATUSES = ("已交付", "已取消")
    SEALED_STATUSES = ("已确认", "已交付")

    def run_action(self, entry_id: int, action: str) -> tuple[dict | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        ok, reason = self.can_transition(entry, action, target)
        if not ok:
            return None, reason
        self.apply_transition(entry, action, target)
        return entry, f"{self.ENTITY}已{action}"

    def can_transition(self, entry: dict, action: str, target: str) -> tuple[bool, str]:
        status = str(entry.get("status", ""))
        if status in self.TERMINAL_STATUSES:
            return False, f"{self.ENTITY}已{status}，回执封存不可改写"
        if action == "扫描认领" and status != "待核对":
            return False, "仅待核对的确认单可扫描认领"
        if action == "出餐确认":
            if status != "待确认":
                return False, "仅待确认状态可出餐确认"
            if entry.get("响应状态") == "暂扣":
                return False, "扫码响应暂扣中：档案复核未完成，不得出餐确认"
            if entry.get("核对结果") != "通过":
                return False, "禁忌核对未通过，不得出餐确认"
        if action == "取消确认" and status in self.SEALED_STATUSES:
            return False, "已确认回执不可取消"
        return True, ""

    def apply_transition(self, entry: dict, action: str, target: str) -> None:
        entry["status"] = target
        entry["pending"] = target not in self.TERMINAL_STATUSES
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        if action == "出餐确认":
            # 封存当次回执：确认人、确认时间与当次禁忌依据一起定格
            entry["确认人"] = entry.get("确认人") or entry.get("负责人", "")
            entry["确认时间"] = datetime.now().strftime("%Y-%m-%d %H:%M")
