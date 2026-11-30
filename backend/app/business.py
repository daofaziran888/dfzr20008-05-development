"""社区居家养老管理平台 — 跨模块业务逻辑。

将 18 个独立模块通过真实业务数据流串联起来，包含：
- 13 条跨模块数据链路
- 真实业务规则（照护等级升级、药品冲突检测、志愿者容量控制等）
- 3 种业务角色（社区管家、护理员、健康管理师）
"""
from __future__ import annotations

from typing import Any

from app.store import store

# ============================================================================
# 工具函数
# ============================================================================

def _find_module_rows(module: str) -> list[dict[str, Any]]:
    return store.rows(module)


def _find_by_id(module: str, entry_id: int) -> dict[str, Any] | None:
    return store.find(module, entry_id)


def _find_by_field(module: str, field: str, value: str) -> list[dict[str, Any]]:
    return [
        row for row in store.rows(module)
        if str(row.get(field, "")).casefold() == value.casefold()
    ]


def _find_by_contains(module: str, field: str, value: str) -> list[dict[str, Any]]:
    v = value.casefold()
    return [
        row for row in store.rows(module)
        if v in str(row.get(field, "")).casefold()
    ]


# ============================================================================
# 链 1：老人档案 → 健康档案 → 照护计划
# ============================================================================

def link_health_file_to_elder(elder_id: int, health_file_id: int) -> dict[str, Any]:
    """将健康档案关联到老人，并在照护计划中引用健康数据判断照护等级。"""
    elder = _find_by_id("elder", elder_id)
    hf = _find_by_id("health_file", health_file_id)
    if not elder or not hf:
        return {"ok": False, "message": "老人或健康档案不存在"}

    # 健康档案关联老人
    elder_name = elder.get("姓名", "")
    elder_addr = elder.get("居住地址", "")
    hf["关联老人ID"] = elder_id
    hf["关联老人姓名"] = elder_name

    # 根据健康档案评估照护等级
    disease = str(hf.get("基础疾病", ""))
    allergy = str(hf.get("过敏史", ""))
    medication = str(hf.get("用药情况", ""))

    disease_count = len(disease.replace("无", "").replace("、", ",").replace("，", ",").split(","))
    med_count = len(medication.replace("无", "").replace("、", ",").replace("，", ",").split(","))
    has_allergy = allergy and "无" not in allergy

    critical_keywords = ["冠心病", "心力衰竭", "心功能不全", "癌症", "肾功能不全",
                        "脑卒中", "脑中风"]
    is_critical = any(kw in disease for kw in critical_keywords)

    if disease_count <= 1 and med_count <= 1 and not has_allergy and not is_critical:
        care_level = "一级（基本照护）"
    elif disease_count <= 2 and med_count <= 2 and not is_critical:
        care_level = "二级（中度照护）"
    elif disease_count <= 3 and not is_critical:
        care_level = "三级（重点照护）"
    else:
        care_level = "四级（特级照护）"

    return {
        "ok": True,
        "message": f"已关联老人「{elder_name}」，推荐照护等级：{care_level}",
        "care_level": care_level,
        "elder_id": elder_id,
        "health_file_id": health_file_id,
    }


def determine_care_level(auto: bool = False, elder_id: int | None = None,
                         health_file_id: int | None = None) -> dict[str, Any]:
    """基于老人档案和健康数据，自动判定照护等级。"""
    if not elder_id or not health_file_id:
        return {"ok": False, "message": "需提供老人ID和健康档案ID"}

    elder = _find_by_id("elder", elder_id)
    hf = _find_by_id("health_file", health_file_id)
    if not elder or not hf:
        return {"ok": False, "message": "数据不完整"}

    return link_health_file_to_elder(elder_id, health_file_id)


# ============================================================================
# 链 2：照护计划 → 上门探访 → 健康档案
# ============================================================================

def schedule_home_visit_from_care_plan(care_plan_id: int,
                                       visit_date: str,
                                       visitor: str) -> dict[str, Any]:
    """从照护计划生成上门探访任务。"""
    cp = _find_by_id("care_plan", care_plan_id)
    if not cp:
        return {"ok": False, "message": "照护计划不存在"}

    rows = store.rows("home_visit")
    new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    visit = {
        "id": new_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "探访日期": visit_date,
        "精神状态": "",
        "生活自理": "",
        "异常体征": "",
        "登记编号": f"HOME-{new_id:04d}",
        "负责人": visitor,
        "生效版本": "v1",
        "备注说明": f"来自照护计划 {care_plan_id}",
        "关联照护计划ID": care_plan_id,
        "关联照护等级": cp.get("照护等级", ""),
    }
    rows.append(visit)
    return {"ok": True, "message": f"已从照护计划安排探访", "visit_id": new_id, "entry": visit}


def visit_feedback_to_health(visit_id: int, health_file_id: int,
                             mental_state: str, self_care: str,
                             abnormal_signs: str) -> dict[str, Any]:
    """上门探访结果回写健康档案。"""
    visit = _find_by_id("home_visit", visit_id)
    hf = _find_by_id("health_file", health_file_id)
    if not visit or not hf:
        return {"ok": False, "message": "探访记录或健康档案不存在"}

    visit["精神状态"] = mental_state
    visit["生活自理"] = self_care
    visit["异常体征"] = abnormal_signs
    visit["pending"] = False

    # 更新健康档案
    old_bp = str(hf.get("血压记录", ""))
    hf["血压记录"] = f"{old_bp} | 探访{visit_date_short(visit)}: BP{abnormal_signs}"

    # 趋势判断：连续 3 次探访异常则触发升级
    elder_visits = [
        v for v in store.rows("home_visit")
        if v.get("关联照护计划ID") == visit.get("关联照护计划ID") and v.get("异常体征")
    ]
    trend = "稳定"
    if len(elder_visits) >= 2 and all(v.get("abnormal") for v in elder_visits):
        trend = "恶化趋势（建议升级照护等级）"
    elif len(elder_visits) >= 2:
        trend = "波动（需持续观察）"

    return {
        "ok": True,
        "message": "探访结果已回写健康档案",
        "trend": trend,
        "visit_id": visit_id,
    }


def visit_date_short(visit: dict) -> str:
    d = str(visit.get("探访日期", ""))
    return d.replace("-", "")[-4:] if "-" in d else d


# ============================================================================
# 链 3：照护计划 → 助餐配送
# ============================================================================

def plan_meal_from_care(care_plan_id: int, meal_type: str,
                        delivery_addr: str, delivery_time: str,
                        elder_id: int | None = None) -> dict[str, Any]:
    """从照护计划触发助餐配送，检查老人饮食禁忌。"""
    cp = _find_by_id("care_plan", care_plan_id)
    if not cp:
        return {"ok": False, "message": "照护计划不存在"}

    # 检查关联的健康档案中的饮食禁忌
    dietary_warnings: list[str] = []
    if elder_id:
        all_hf = store.rows("health_file")
        elder_hf = [h for h in all_hf if h.get("关联老人ID") == elder_id]
        for hf in elder_hf:
            allergy = str(hf.get("过敏史", ""))
            if allergy and "无" not in allergy:
                dietary_warnings.append(f"过敏警告：{allergy}")
            disease = str(hf.get("基础疾病", ""))
            if "糖尿病" in disease and "低糖" not in meal_type:
                dietary_warnings.append(f"糖尿病饮食警告：建议低糖餐食")
            if "高血压" in disease:
                dietary_warnings.append(f"高血压饮食警告：建议低盐餐食")

    rows = store.rows("meal_deliver")
    new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    meal = {
        "id": new_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "餐食类型": meal_type,
        "禁忌备注": "、".join(dietary_warnings) if dietary_warnings else "无禁忌",
        "配送地址": delivery_addr,
        "送达时间": delivery_time,
        "登记编号": f"MEAL-{new_id:04d}",
        "负责人": cp.get("责任人", ""),
        "生效版本": "v1",
        "备注说明": f"来自照护计划 {care_plan_id}",
        "关联照护计划ID": care_plan_id,
        "关联老人ID": elder_id,
    }
    rows.append(meal)
    return {
        "ok": True,
        "message": "已从照护计划创建助餐配送单",
        "meal_id": new_id,
        "warnings": dietary_warnings,
        "entry": meal,
    }


# ============================================================================
# 链 4：健康档案 → 用药提醒 → 上门探访
# ============================================================================

def schedule_medicine_from_health(health_file_id: int, elder_id: int) -> dict[str, Any]:
    """基于健康档案的用药列表生成用药提醒，并检查用药冲突。"""
    hf = _find_by_id("health_file", health_file_id)
    if not hf:
        return {"ok": False, "message": "健康档案不存在"}

    medication = str(hf.get("用药情况", ""))
    if not medication or medication == "无":
        return {"ok": False, "message": "健康档案中无用药记录"}

    # 解析用药（格式：药名(时间)-用量）
    med_list = medication.replace("、", ",").replace("，", ",").split(",")
    med_list = [m.strip() for m in med_list if m.strip()]

    # 检测冲突：同一时间多药品
    time_groups: dict[str, list[str]] = {}
    created_ids: list[int] = []
    conflicts: list[dict[str, Any]] = []

    for med_item in med_list:
        parts = med_item.split("-")
        med_name = parts[0].strip() if parts else med_item
        dosage = parts[1].strip() if len(parts) > 1 else "按说明书"
        med_time = "08:00"

        if "(" in med_name:
            paren = med_name.index("(")
            if ")" in med_name:
                med_time = med_name[paren + 1:med_name.index(")")]
                med_name = med_name[:paren]

        rows = store.rows("medicine_rem")
        new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
        rem = {
            "id": new_id,
            "status": "草稿",
            "pending": True,
            "abnormal": False,
            "药品名称": med_name,
            "服用时间": med_time,
            "用量": dosage.strip(),
            "提醒方式": "APP推送",
            "登记编号": f"MEDI-{new_id:04d}",
            "负责人": "系统自动",
            "生效版本": "v1",
            "备注说明": f"来自健康档案 {health_file_id}",
            "关联健康档案ID": health_file_id,
            "关联老人ID": elder_id,
        }
        rows.append(rem)
        created_ids.append(new_id)

        if med_time in time_groups:
            time_groups[med_time].append(med_name)
        else:
            time_groups[med_time] = [med_name]

    for t, names in time_groups.items():
        if len(names) > 1:
            conflicts.append({"time": t, "medications": names,
                              "warning": f"同一时间 {t} 服用多种药品：{', '.join(names)}，建议咨询医师"})

    return {
        "ok": True,
        "message": f"已创建 {len(created_ids)} 条用药提醒",
        "reminder_ids": created_ids,
        "conflicts": conflicts,
    }


def verify_medication_adherence(visit_id: int, medicine_rem_ids: list[int],
                                result: str) -> dict[str, Any]:
    """上门探访时核实用药依从性。"""
    visit = _find_by_id("home_visit", visit_id)
    if not visit:
        return {"ok": False, "message": "探访记录不存在"}

    reminders = []
    for rid in medicine_rem_ids:
        rem = _find_by_id("medicine_rem", rid)
        if rem:
            reminders.append(rem)
            rem["依从性核实"] = result
            rem["核实探访ID"] = visit_id

    visit["用药核实"] = f"核实{len(reminders)}条用药提醒，结果：{result}"
    return {
        "ok": True,
        "message": f"已核实 {len(reminders)} 条用药提醒",
        "result": result,
    }


# ============================================================================
# 链 5：照护计划 → 康复训练 → 健康检查
# ============================================================================

def schedule_rehab_from_care(care_plan_id: int, elder_id: int,
                             train_items: str, frequency: str) -> dict[str, Any]:
    """从照护计划生成康复训练计划。"""
    cp = _find_by_id("care_plan", care_plan_id)
    if not cp:
        return {"ok": False, "message": "照护计划不存在"}

    rows = store.rows("rehab_train")
    new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    rehab = {
        "id": new_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "训练项目": train_items,
        "训练频次": frequency,
        "指导人员": cp.get("责任人", ""),
        "进展评估": "待评估",
        "登记编号": f"REHA-{new_id:04d}",
        "负责人": cp.get("责任人", ""),
        "生效版本": "v1",
        "备注说明": f"来自照护计划 {care_plan_id}",
        "关联照护计划ID": care_plan_id,
        "关联老人ID": elder_id,
    }
    rows.append(rehab)
    return {"ok": True, "message": "已创建康复训练计划", "rehab_id": new_id, "entry": rehab}


def evaluate_rehab_progress(rehab_id: int, progress: str) -> dict[str, Any]:
    """评估康复训练进展。"""
    rehab = _find_by_id("rehab_train", rehab_id)
    if not rehab:
        return {"ok": False, "message": "康复训练记录不存在"}

    rehab["进展评估"] = progress
    rehab["pending"] = progress in ["待评估", "进行中"]

    return {"ok": True, "message": f"已更新康复评估：{progress}"}


# ============================================================================
# 链 6：健康档案 → 定期体检
# ============================================================================

def schedule_health_check_from_file(health_file_id: int, elder_id: int,
                                    check_date: str, agency: str) -> dict[str, Any]:
    """基于健康档案基线安排定期体检。"""
    hf = _find_by_id("health_file", health_file_id)
    if not hf:
        return {"ok": False, "message": "健康档案不存在"}

    baseline = f"基线疾病：{hf.get('基础疾病', '')}；基线血压：{hf.get('血压记录', '')}"
    rows = store.rows("health_check")
    new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    check = {
        "id": new_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "体检日期": check_date,
        "体检机构": agency,
        "主要发现": "",
        "复诊建议": "",
        "登记编号": f"HEAL-{new_id:04d}",
        "负责人": "系统自动",
        "生效版本": "v1",
        "备注说明": baseline,
        "关联健康档案ID": health_file_id,
        "关联老人ID": elder_id,
    }
    rows.append(check)
    return {"ok": True, "message": "已安排定期体检", "check_id": new_id, "entry": check}


def update_health_from_check(check_id: int) -> dict[str, Any]:
    """体检结果回写健康档案。"""
    check = _find_by_id("health_check", check_id)
    if not check:
        return {"ok": False, "message": "体检记录不存在"}

    hf_id = check.get("关联健康档案ID")
    if not hf_id:
        return {"ok": False, "message": "体检未关联健康档案"}

    hf = _find_by_id("health_file", hf_id)
    if not hf:
        return {"ok": False, "message": "关联的健康档案不存在"}

    findings = str(check.get("主要发现", ""))
    suggestion = str(check.get("复诊建议", ""))
    old_findings = str(hf.get("备注说明", ""))
    hf["备注说明"] = f"{old_findings} | 体检更新：{findings}，建议：{suggestion}"
    check["pending"] = False

    return {"ok": True, "message": "体检结果已回写健康档案"}


# ============================================================================
# 链 7：紧急救助 → 家属通知 → 健康档案
# ============================================================================

def emergency_rescue_with_notify(elder_id: int, rescue_time: str,
                                 rescue_method: str, response_minutes: int,
                                 result: str) -> dict[str, Any]:
    """紧急救助触发家属通知并更新健康档案。"""
    elder = _find_by_id("elder", elder_id)
    if not elder:
        return {"ok": False, "message": "老人档案不存在"}

    # 创建救助记录
    rescue_rows = store.rows("emer_rescue")
    new_rid = max((int(row.get("id", 0)) for row in rescue_rows), default=0) + 1
    rescue = {
        "id": new_rid,
        "status": "草稿",
        "pending": True,
        "abnormal": response_minutes > 15,
        "求助时间": rescue_time,
        "求助方式": rescue_method,
        "响应时长": f"{response_minutes}分钟",
        "处置结果": result,
        "登记编号": f"EMER-{new_rid:04d}",
        "负责人": "社区管家",
        "生效版本": "v1",
        "备注说明": f"关联老人 {elder.get('姓名', '')}",
        "关联老人ID": elder_id,
    }
    rescue_rows.append(rescue)

    # 创建家属通知
    notify_rows = store.rows("family_notify")
    new_nid = max((int(row.get("id", 0)) for row in notify_rows), default=0) + 1
    notify = {
        "id": new_nid,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "通知事项": f"紧急救助通知：{result}",
        "家属联系": str(elder.get("紧急联系", "")),
        "通知方式": "电话+短信",
        "回复状态": "待回复",
        "登记编号": f"FAMI-{new_nid:04d}",
        "负责人": "社区管家",
        "生效版本": "v1",
        "备注说明": f"紧急救助 {new_rid} 关联通知",
        "关联救助ID": new_rid,
        "关联老人ID": elder_id,
    }
    notify_rows.append(notify)

    # 更新健康档案
    elder_hfs = [
        h for h in store.rows("health_file")
        if h.get("关联老人ID") == elder_id
    ]
    for hf in elder_hfs:
        hf["备注说明"] = str(hf.get("备注说明", "")) + f" | 紧急救助记录（{rescue_time}）：{result}"
        hf["abnormal"] = True

    response_ok = response_minutes <= 15

    return {
        "ok": True,
        "message": "已记录紧急救助、通知家属并更新健康档案",
        "rescue_id": new_rid,
        "notify_id": new_nid,
        "response_time_ok": response_ok,
        "response_warning": "" if response_ok else f"响应时间 {response_minutes} 分钟超出标准（15分钟）",
    }


# ============================================================================
# 链 8：照护计划 → 居家清洁 → 服务评价
# ============================================================================

def schedule_cleaning_from_care(care_plan_id: int, clean_items: str,
                                duration: str, supplies: str) -> dict[str, Any]:
    """从照护计划安排居家清洁。"""
    cp = _find_by_id("care_plan", care_plan_id)
    if not cp:
        return {"ok": False, "message": "照护计划不存在"}

    rows = store.rows("house_clean")
    new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    clean = {
        "id": new_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "清洁项目": clean_items,
        "服务时长": duration,
        "清洁用品": supplies,
        "满意度": "",
        "登记编号": f"HOUS-{new_id:04d}",
        "负责人": cp.get("责任人", ""),
        "生效版本": "v1",
        "备注说明": f"来自照护计划 {care_plan_id}",
        "关联照护计划ID": care_plan_id,
    }
    rows.append(clean)
    return {"ok": True, "message": "已安排居家清洁", "clean_id": new_id, "entry": clean}


def rate_service(evaluator: str, service_type: str, service_id: int,
                 score: int, feedback: str) -> dict[str, Any]:
    """对居家清洁或助餐配送进行服务评价。"""
    if service_type not in ("house_clean", "meal_deliver"):
        return {"ok": False, "message": f"不支持评价 {service_type} 服务"}

    service = _find_by_id(service_type, service_id)
    if not service:
        return {"ok": False, "message": f"{service_type} 服务 {service_id} 不存在"}

    rows = store.rows("service_eval")
    new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    eval_entry = {
        "id": new_id,
        "status": "草稿",
        "pending": True,
        "abnormal": score < 3,
        "评价对象": evaluator,
        "服务项": f"{service_type}({service_id})",
        "评分": str(score),
        "反馈建议": feedback,
        "登记编号": f"SERV-{new_id:04d}",
        "负责人": "社区管家",
        "生效版本": "v1",
        "备注说明": f"评价 {service_type} {service_id}",
        "关联服务ID": service_id,
        "关联服务类型": service_type,
    }
    rows.append(eval_entry)

    # 低分触发服务回访
    follow_up = ""
    if score < 3:
        follow_up = "低分评价，建议48小时内安排回访"

    return {
        "ok": True,
        "message": "已记录服务评价",
        "eval_id": new_id,
        "follow_up_needed": score < 3,
        "follow_up_suggestion": follow_up,
    }


def rate_meal_service(evaluator: str, meal_id: int,
                      score: int, feedback: str) -> dict[str, Any]:
    """对助餐配送进行评价。"""
    return rate_service(evaluator, "meal_deliver", meal_id, score, feedback)


def rate_clean_service(evaluator: str, clean_id: int,
                       score: int, feedback: str) -> dict[str, Any]:
    """对居家清洁进行评价。"""
    return rate_service(evaluator, "house_clean", clean_id, score, feedback)


# ============================================================================
# 链 9：志愿者调配 → 上门探访 / 文娱活动
# ============================================================================

def assign_volunteer(volunteer_id: int, target_type: str,
                     target_id: int, schedule: str) -> dict[str, Any]:
    """将志愿者分派到上门探访或文娱活动。"""
    vol = _find_by_id("volunteer", volunteer_id)
    if not vol:
        return {"ok": False, "message": "志愿者不存在"}

    if target_type not in ("home_visit", "activity_org"):
        return {"ok": False, "message": f"不支持分派到 {target_type}，仅支持 home_visit 或 activity_org"}

    target = _find_by_id(target_type, target_id)
    if not target:
        return {"ok": False, "message": f"{target_type} {target_id} 不存在"}

    # 检查志愿者容量（最大同时承担 3 个任务）
    vol_name = vol.get("志愿者姓名", "")
    all_visits = [v for v in store.rows("home_visit") if v.get("关联志愿者ID") == volunteer_id]
    all_acts = [a for a in store.rows("activity_org") if a.get("关联志愿者ID") == volunteer_id]
    current_tasks = len(all_visits) + len(all_acts)
    max_tasks = 3

    if current_tasks >= max_tasks:
        return {
            "ok": False,
            "message": f"志愿者 {vol_name} 已承担 {current_tasks} 个任务，超过上限 {max_tasks}",
            "current_tasks": current_tasks,
            "max_tasks": max_tasks,
        }

    target["关联志愿者ID"] = volunteer_id
    target["志愿者"] = vol_name
    target["备注说明"] = str(target.get("备注说明", "")) + f" | 志愿者 {vol_name} 已分配"

    # 更新时间
    vol["累计时长"] = f"{vol.get('累计时长', 0)} + {schedule}"

    return {
        "ok": True,
        "message": f"志愿者 {vol_name} 已分派到 {target_type} {target_id}",
        "volunteer_id": volunteer_id,
        "target_id": target_id,
        "remaining_capacity": max_tasks - current_tasks - 1,
    }


# ============================================================================
# 链 10：辅具管理 → 老人档案
# ============================================================================

def assign_device_to_elder(device_id: int, elder_id: int,
                           rental_days: int | None = None) -> dict[str, Any]:
    """将辅具分配给老人，并跟踪租借状态。"""
    device = _find_by_id("device_mgr", device_id)
    elder = _find_by_id("elder", elder_id)
    if not device or not elder:
        return {"ok": False, "message": "辅具或老人档案不存在"}

    # 检查辅具是否已被占用
    current_status = str(device.get("租借状态", ""))
    if "已借出" in current_status or "使用中" in current_status:
        return {"ok": False, "message": f"辅具「{device.get('设备名称', '')}」已被占用"}

    elder_name = elder.get("姓名", "")
    device["使用对象"] = elder_name
    device["关联老人ID"] = elder_id
    device["租借状态"] = f"已借出" + (f"（{rental_days}天）" if rental_days else "")
    device["使用对象"] = elder_name

    return {
        "ok": True,
        "message": f"辅具「{device.get('设备名称', '')}」已分配给老人「{elder_name}」",
        "device_id": device_id,
        "elder_id": elder_id,
        "rental_days": rental_days,
    }


def return_device(device_id: int) -> dict[str, Any]:
    """辅具归还处理。"""
    device = _find_by_id("device_mgr", device_id)
    if not device:
        return {"ok": False, "message": "辅具不存在"}

    device["租借状态"] = "已归还"
    device["使用对象"] = "空置"
    return {"ok": True, "message": f"辅具已归还"}


# ============================================================================
# 链 11：心理关怀 → 健康档案
# ============================================================================

def record_mental_care_with_health(elder_id: int, assessment_tool: str,
                                    mood: str, intervention: str) -> dict[str, Any]:
    """记录心理关怀并将评估结果同步到健康档案。"""
    elder = _find_by_id("elder", elder_id)
    if not elder:
        return {"ok": False, "message": "老人档案不存在"}

    # 创建心理关怀记录
    rows = store.rows("mental_care")
    new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    care = {
        "id": new_id,
        "status": "草稿",
        "pending": True,
        "abnormal": mood in ["焦虑", "抑郁", "孤寂"],
        "对象": elder.get("姓名", ""),
        "评估工具": assessment_tool,
        "主要情绪": mood,
        "干预方式": intervention,
        "登记编号": f"MENT-{new_id:04d}",
        "负责人": "健康管理师",
        "生效版本": "v1",
        "备注说明": f"关联老人 {elder_id}",
        "关联老人ID": elder_id,
    }
    rows.append(care)

    # 同步到健康档案
    elder_hfs = [
        h for h in store.rows("health_file")
        if h.get("关联老人ID") == elder_id
    ]
    for hf in elder_hfs:
        old_note = str(hf.get("备注说明", ""))
        hf["备注说明"] = f"{old_note} | 心理评估({assessment_tool})：{mood}，干预：{intervention}"

    return {
        "ok": True,
        "message": "已记录心理关怀并同步健康档案",
        "mental_care_id": new_id,
        "trigger_follow_up": mood in ["焦虑", "抑郁", "孤寂"],
    }


# ============================================================================
# 链 12：机构对接 → 照护计划
# ============================================================================

def agency_referral_to_care_plan(agency_link_id: int) -> dict[str, Any]:
    """机构对接转介记录生成照护计划。"""
    link = _find_by_id("agency_link", agency_link_id)
    if not link:
        return {"ok": False, "message": "机构对接记录不存在"}

    rows = store.rows("care_plan")
    new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    plan = {
        "id": new_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "照护等级": "待评估（机构转介）",
        "服务项目": f"来自 {link.get('对接机构', '')} 的 {link.get('对接事项', '')}",
        "执行周期": "待定",
        "责任人": link.get("经办人员", ""),
        "登记编号": f"CARE-{new_id:04d}",
        "负责人": link.get("经办人员", ""),
        "生效版本": "v1",
        "备注说明": f"机构转介（{agency_link_id}）",
        "关联机构对接ID": agency_link_id,
    }
    rows.append(plan)
    return {
        "ok": True,
        "message": "已从机构对接生成照护计划",
        "care_plan_id": new_id,
        "entry": plan,
    }


# ============================================================================
# 链 13：经费使用 → 服务评价
# ============================================================================

def record_fund_with_eval(project: str, amount: float, date: str,
                          related_service_type: str | None = None,
                          related_service_id: int | None = None) -> dict[str, Any]:
    """登记经费支出，并关联到服务评价。"""
    rows = store.rows("fund_use")
    new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    fund = {
        "id": new_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "支出项目": project,
        "金额": amount,
        "支出日期": date,
        "审批状态": "待审批",
        "登记编号": f"FUND-{new_id:04d}",
        "负责人": "社区管家",
        "生效版本": "v1",
        "备注说明": f"关联 {related_service_type} {related_service_id}" if related_service_type else "",
        "关联服务类型": related_service_type,
        "关联服务ID": related_service_id,
    }
    rows.append(fund)

    # 查找关联的服务评价
    eval_info = None
    if related_service_type and related_service_id:
        evals = [
            e for e in store.rows("service_eval")
            if e.get("关联服务类型") == related_service_type
            and e.get("关联服务ID") == related_service_id
        ]
        if evals:
            best_eval = max(evals, key=lambda e: int(str(e.get("评分", "0"))))
            eval_info = {
                "score": best_eval.get("评分"),
                "feedback": best_eval.get("反馈建议"),
                "eval_id": best_eval.get("id"),
            }

    return {
        "ok": True,
        "message": f"已登记经费支出 ¥{amount}",
        "fund_id": new_id,
        "evaluation_summary": eval_info,
    }


# ============================================================================
# 链 14：助餐配送 → 出餐确认 → 健康档案（领取前的出餐确认单）
#
# 流程：受理取餐请求（发号）→ 扫描认领（待出餐确认）→ 核对禁忌 → 出餐确认
# （封存回执）→ 拆袋交付。档案更正时在途确认单回退待复核并暂扣扫码响应；
# 窗口可换同一份餐的配菜，也可保留处理凭据把未能处置的餐交下一班；
# 同一取餐请求号全程有效，但领取资格只能兑现一份。
# ============================================================================

MEAL_CONFIRM_TERMINAL = ("已交付", "已取消")
MEAL_CONFIRM_SEALED = ("已确认", "已交付")
HOT_HOLD_HOURS = 2

# 发餐规则 R1：配菜不得含老人过敏物（药物类过敏不涉餐食，只记入依据）
ALLERGEN_MAP = {
    "海鲜": ["海鲜", "鱼", "虾", "蟹", "贝"],
    "花生": ["花生"],
    "鸡蛋": ["鸡蛋", "炒蛋", "蛋"],
    "牛奶": ["牛奶", "酸奶", "奶"],
    "坚果": ["坚果", "核桃", "杏仁", "腰果"],
    "芒果": ["芒果"],
}


def _now_str() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _next_id_and_no(module: str, prefix: str) -> tuple[int, str]:
    rows = store.rows(module)
    new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
    return new_id, f"{prefix}-{new_id:04d}"


def _split_terms(text: str) -> list[str]:
    return [
        term.strip()
        for term in str(text or "").replace("，", "、").replace(",", "、").split("、")
        if term.strip() and term.strip() not in ("无", "待确认", "待评估")
    ]


def _health_files_for_elder(elder_id: int) -> list[dict[str, Any]]:
    """禁忌记录只从本单登记的那位老人取得：按关联老人ID取档，绝不按姓名。"""
    return [h for h in store.rows("health_file") if h.get("关联老人ID") == elder_id]


def _restriction_basis(elder_id: int) -> dict[str, Any]:
    """汇总本单老人的禁忌依据（健康档案编号@版本），供确认单封存。"""
    files = _health_files_for_elder(elder_id)
    versions = [
        f"{hf.get('登记编号', 'HEAL-?')}@{hf.get('生效版本', 'v1')}" for hf in files
    ]
    allergies: list[str] = []
    diseases: list[str] = []
    for hf in files:
        allergies.extend(_split_terms(hf.get("过敏史", "")))
        diseases.extend(_split_terms(hf.get("基础疾病", "")))
    basis = (
        f"依据 {'、'.join(versions) if versions else '无健康档案'}"
        f"；过敏：{'、'.join(allergies) if allergies else '无'}"
        f"；疾病：{'、'.join(diseases) if diseases else '无'}"
    )
    return {
        "basis": basis,
        "versions": "、".join(versions),
        "allergies": allergies,
        "diseases": diseases,
    }


def _evaluate_meal(meal_type: str, sides: str, allergies: list[str],
                   diseases: list[str]) -> tuple[bool, list[str]]:
    """发餐规则：判定这份餐是否符合领取条件。"""
    failures: list[str] = []
    # R1：配菜/餐食含老人过敏物 → 不符合
    for allergy in allergies:
        for key, tokens in ALLERGEN_MAP.items():
            if key in allergy:
                for token in tokens:
                    if token in sides or token in meal_type:
                        hit = f"配菜含过敏物「{token}」（{allergy}）"
                        if hit not in failures:
                            failures.append(hit)
    # R2：糖尿病老人必须配糖尿病餐/低糖餐
    if any("糖尿病" in d for d in diseases):
        if "糖尿病" not in meal_type and "低糖" not in meal_type:
            failures.append("糖尿病老人须配糖尿病餐/低糖餐")
    return (not failures), failures


def _hot_hold_until(bag_time: str, meal_category: str) -> str:
    """热餐保温截止 = 装袋时间 + 2 小时；冷餐不计保温。"""
    if meal_category != "热餐" or not bag_time:
        return ""
    try:
        from datetime import datetime, timedelta
        start = datetime.strptime(bag_time.strip(), "%Y-%m-%d %H:%M")
        return (start + timedelta(hours=HOT_HOLD_HOURS)).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ""


def _hot_expired(bag: dict[str, Any], now: str) -> bool:
    deadline = str(bag.get("保温截止", ""))
    return bool(deadline and now and now > deadline)


def _find_request(request_no: str) -> dict[str, Any] | None:
    for req in store.rows("_pickup_request"):
        if req.get("请求编号") == request_no:
            return req
    return None


def _bag_for_confirm(confirm_id: int) -> dict[str, Any] | None:
    for bag in store.rows("_meal_bag"):
        if bag.get("关联确认单ID") == confirm_id:
            return bag
    return None


def _confirms_for_request(request_id: int) -> list[dict[str, Any]]:
    bags = [b for b in store.rows("_meal_bag") if b.get("关联请求ID") == request_id]
    confirm_ids = {b.get("关联确认单ID") for b in bags}
    return [c for c in store.rows("meal_confirm") if c.get("id") in confirm_ids]


def _release_bag(bag: dict[str, Any], now: str, reason: str) -> None:
    """未用的合规餐回到其他订单；不合规或保温到期的餐取消发放，不得回收。"""
    if bag.get("合规标记") == "合规" and not _hot_expired(bag, now):
        bag["状态"] = "已回收"
        bag["回收说明"] = f"{reason}，合规未用餐回到其他订单"
    else:
        bag["状态"] = "已取消发放"
        bag["回收说明"] = reason


def _new_confirmation(req: dict[str, Any], meal: dict[str, Any], *,
                      window: str, location: str, sides: str,
                      operator: str, note: str) -> dict[str, Any]:
    conf_id, conf_no = _next_id_and_no("meal_confirm", "CONF")
    elder_id = req["关联老人ID"]
    basis = _restriction_basis(elder_id)
    conf = {
        "id": conf_id,
        "status": "待核对",
        "pending": True,
        "abnormal": False,
        "取餐请求号": req["请求编号"],
        "关联配送单": meal.get("登记编号", ""),
        "关联配送单ID": meal.get("id"),
        "关联老人ID": elder_id,
        "取餐窗口": window,
        "餐食类型": meal.get("餐食类型", ""),
        "配菜内容": sides,
        "核对结果": "未核对",
        "禁忌依据": basis["basis"],
        "禁忌依据版本": basis["versions"],
        "响应状态": "正常",
        "当前位置": location,
        "处理凭据": req["处理凭据"],
        "经手人": "",
        "核对人": "",
        "核对时间": "",
        "确认人": "",
        "确认时间": "",
        "登记编号": conf_no,
        "负责人": operator,
        "生效版本": "v1",
        "备注说明": note,
    }
    store.rows("meal_confirm").append(conf)
    return conf


def _new_bag(req: dict[str, Any], conf: dict[str, Any], *,
             meal_category: str, location: str, sides: str,
             hold_until: str) -> dict[str, Any]:
    bag_id, bag_no = _next_id_and_no("_meal_bag", "BAG")
    bag = {
        "id": bag_id,
        "袋编号": bag_no,
        "关联请求ID": req["id"],
        "关联确认单ID": conf["id"],
        "餐食类别": meal_category,
        "配菜内容": sides,
        "状态": "已装袋",
        "位置": location,
        "保温截止": hold_until,
        "合规标记": "未核对",
    }
    store.rows("_meal_bag").append(bag)
    return bag


def accept_pickup_request(meal_id: int, window: str, operator: str,
                          sides: str, meal_category: str = "热餐",
                          bag_time: str = "") -> dict[str, Any]:
    """受理取餐请求：老人拿到有编号的取餐请求，生成出餐确认单并装袋。"""
    meal = _find_by_id("meal_deliver", meal_id)
    if not meal:
        return {"ok": False, "message": "配送单不存在"}
    elder_id = meal.get("关联老人ID")
    if not elder_id:
        return {"ok": False, "message": "配送单未登记老人，无法受理取餐请求"}
    elder = _find_by_id("elder", int(elder_id))
    if not elder:
        return {"ok": False, "message": "配送单登记的老人档案不存在"}

    # 同一配送单只允许一个未了请求，防止重复取餐
    for req in store.rows("_pickup_request"):
        if req.get("关联配送单ID") == meal_id and req.get("状态") == "已受理":
            return {
                "ok": False,
                "message": f"该配送单已有未了取餐请求 {req['请求编号']}",
                "request_no": req["请求编号"],
            }

    req_id, req_no = _next_id_and_no("_pickup_request", "PICK")
    request = {
        "id": req_id,
        "请求编号": req_no,
        "关联配送单ID": meal_id,
        "关联老人ID": elder_id,
        "老人姓名": elder.get("姓名", ""),
        "状态": "已受理",
        "受理窗口": window,
        "处理凭据": f"CRED-{req_id:04d}",
        "兑现确认单ID": None,
        "创建时间": _now_str(),
    }
    store.rows("_pickup_request").append(request)

    conf = _new_confirmation(request, meal, window=window, location="原窗口",
                             sides=sides, operator=operator,
                             note=f"{window}受理取餐请求")
    bag = _new_bag(request, conf, meal_category=meal_category, location="原窗口",
                   sides=sides, hold_until=_hot_hold_until(bag_time, meal_category))
    return {
        "ok": True,
        "message": f"已受理取餐请求 {req_no}，出餐确认单 {conf['登记编号']} 待核对",
        "request_no": req_no,
        "credential": request["处理凭据"],
        "confirm_id": conf["id"],
        "bag_id": bag["id"],
        "hold_until": bag["保温截止"],
    }


def scan_pickup(confirm_id: int, operator: str) -> dict[str, Any]:
    """工作人员扫描认领：确认单进入待出餐确认。"""
    conf = _find_by_id("meal_confirm", confirm_id)
    if not conf:
        return {"ok": False, "message": "出餐确认单不存在"}
    if conf.get("status") != "待核对":
        return {"ok": False, "message": f"当前状态 {conf.get('status')}，仅待核对确认单可扫描认领"}
    conf["status"] = "待确认"
    conf["经手人"] = operator
    return {"ok": True, "message": f"{operator} 已扫描认领，等待出餐确认", "confirm_id": confirm_id}


def verify_dispatch(confirm_id: int, operator: str) -> dict[str, Any]:
    """核对禁忌：按发餐规则判定这份餐是否符合领取条件。"""
    conf = _find_by_id("meal_confirm", confirm_id)
    if not conf:
        return {"ok": False, "message": "出餐确认单不存在"}
    if conf.get("status") in MEAL_CONFIRM_SEALED + ("已取消",):
        return {"ok": False, "message": f"确认单已{conf.get('status')}，回执封存不可改写"}

    basis = _restriction_basis(int(conf["关联老人ID"]))
    passed, failures = _evaluate_meal(
        str(conf.get("餐食类型", "")), str(conf.get("配菜内容", "")),
        basis["allergies"], basis["diseases"])

    conf["禁忌依据"] = basis["basis"]
    conf["禁忌依据版本"] = basis["versions"]
    conf["核对结果"] = "通过" if passed else "不通过"
    conf["核对人"] = operator
    conf["核对时间"] = _now_str()

    bag = _bag_for_confirm(confirm_id)
    if bag:
        bag["合规标记"] = "合规" if passed else "不合规"

    if passed:
        if conf.get("status") == "待复核":
            conf["status"] = "待确认"
        conf["响应状态"] = "正常"
        message = "禁忌核对通过，可出餐确认"
    else:
        # 档案确认不能用已装袋配菜：回退待复核，继续暂扣扫码响应
        conf["status"] = "待复核"
        conf["响应状态"] = "暂扣"
        message = "禁忌核对不通过：" + "；".join(failures)
    return {
        "ok": True,
        "passed": passed,
        "failures": failures,
        "basis": basis["basis"],
        "message": message,
    }


def confirm_dispatch(confirm_id: int, operator: str) -> dict[str, Any]:
    """出餐确认：封存当次禁忌依据回执，餐袋转待交付。"""
    from app.services import service_for
    service = service_for("meal_confirm")
    entry, message = service.run_action(confirm_id, "出餐确认")
    if entry is None:
        return {"ok": False, "message": message}
    if operator:
        entry["确认人"] = operator
    bag = _bag_for_confirm(confirm_id)
    if bag and bag.get("状态") == "已装袋":
        bag["状态"] = "待交付"
    return {"ok": True, "message": message, "receipt": dispatch_receipt(confirm_id)}


def correct_health_restrictions(health_file_id: int, allergy: str,
                                disease: str, operator: str) -> dict[str, Any]:
    """健康档案更正禁忌：依据关联的出餐确认单接收复核。

    在途确认单（待核对/待确认/待复核）回退待复核并暂扣扫码响应；
    已确认/已交付的回执封存，后续更正不得改写。
    """
    hf = _find_by_id("health_file", health_file_id)
    if not hf:
        return {"ok": False, "message": "健康档案不存在"}
    elder_id = hf.get("关联老人ID")
    if not elder_id:
        return {"ok": False, "message": "健康档案未关联老人，无法定位复核范围"}

    if allergy:
        hf["过敏史"] = allergy
    if disease:
        hf["基础疾病"] = disease
    old_version = str(hf.get("生效版本", "v1"))
    try:
        hf["生效版本"] = f"v{int(old_version.lstrip('v')) + 1}"
    except ValueError:
        hf["生效版本"] = f"{old_version}+"
    hf["备注说明"] = f"{hf.get('备注说明', '')} | 禁忌更正（{operator}）".strip(" |")

    affected: list[int] = []
    sealed: list[int] = []
    review_basis = f"{hf.get('登记编号', 'HEAL-?')}@{hf['生效版本']}"
    for conf in store.rows("meal_confirm"):
        if conf.get("关联老人ID") != elder_id:
            continue
        if conf.get("status") in MEAL_CONFIRM_TERMINAL + MEAL_CONFIRM_SEALED:
            sealed.append(conf["id"])
            continue
        conf["status"] = "待复核"
        conf["响应状态"] = "暂扣"
        conf["复核依据"] = review_basis
        conf["备注说明"] = f"{conf.get('备注说明', '')} | 档案更正复核（{review_basis}）"
        affected.append(conf["id"])

    return {
        "ok": True,
        "message": (
            f"健康档案禁忌已更正为 {hf['生效版本']}，"
            f"{len(affected)} 张在途确认单回退待复核并暂扣扫码响应"
        ),
        "health_file_id": health_file_id,
        "生效版本": hf["生效版本"],
        "affected_confirmations": affected,
        "sealed_receipts": sealed,
    }


def swap_side_dishes(confirm_id: int, new_sides: str, operator: str,
                     now: str = "") -> dict[str, Any]:
    """换同一份餐的配菜：原袋取消发放，新确认单沿用原取餐请求号。"""
    conf = _find_by_id("meal_confirm", confirm_id)
    if not conf:
        return {"ok": False, "message": "出餐确认单不存在"}
    if conf.get("status") != "待复核" or conf.get("核对结果") != "不通过":
        return {"ok": False, "message": "仅核对不通过的确认单可换配菜"}
    req = _find_request(str(conf["取餐请求号"]))
    meal = _find_by_id("meal_deliver", int(conf["关联配送单ID"]))
    if not req or not meal:
        return {"ok": False, "message": "取餐请求或配送单缺失"}

    old_bag = _bag_for_confirm(confirm_id)
    old_bag_no = old_bag.get("袋编号") if old_bag else ""
    if old_bag:
        # 原袋取消发放：不合规的餐不得回到其他订单
        old_bag["状态"] = "已取消发放"
        old_bag["回收说明"] = "核对不通过换配菜，原袋取消发放"
    conf["status"] = "已取消"
    conf["pending"] = False
    conf["备注说明"] = f"{conf.get('备注说明', '')} | 已换配菜，原袋取消发放"

    new_conf = _new_confirmation(req, meal, window=str(conf.get("取餐窗口", "")),
                                 location=str(conf.get("当前位置", "原窗口")),
                                 sides=new_sides, operator=operator,
                                 note=f"换配菜接替 {conf['登记编号']}")
    category = str(old_bag.get("餐食类别", "热餐")) if old_bag else "热餐"
    hold_until = _hot_hold_until(now, category) or (old_bag.get("保温截止", "") if old_bag else "")
    new_bag = _new_bag(req, new_conf, meal_category=category,
                       location=str(conf.get("当前位置", "原窗口")),
                       sides=new_sides, hold_until=hold_until)
    return {
        "ok": True,
        "message": (
            f"已换配菜：原袋 {old_bag_no} 取消发放，"
            f"新确认单 {new_conf['登记编号']} 沿用原取餐请求 {req['请求编号']}"
        ),
        "request_no": req["请求编号"],
        "credential": req["处理凭据"],
        "cancelled_confirm_id": confirm_id,
        "cancelled_bag": old_bag_no,
        "new_confirm_id": new_conf["id"],
        "new_bag_id": new_bag["id"],
    }


def handover_to_next_shift(confirm_id: int, operator: str, sides: str = "",
                           now: str = "") -> dict[str, Any]:
    """交班：保留处理凭据，把未能处置的餐以冷餐送到下班交接点。

    原窗口的确认单继续履行，交接点同样凭原取餐请求号取餐。
    """
    conf = _find_by_id("meal_confirm", confirm_id)
    if not conf:
        return {"ok": False, "message": "出餐确认单不存在"}
    if conf.get("status") in MEAL_CONFIRM_TERMINAL:
        return {"ok": False, "message": f"确认单已{conf.get('status')}，无需交班"}
    req = _find_request(str(conf["取餐请求号"]))
    meal = _find_by_id("meal_deliver", int(conf["关联配送单ID"]))
    if not req or not meal:
        return {"ok": False, "message": "取餐请求或配送单缺失"}
    if req.get("状态") != "已受理":
        return {"ok": False, "message": f"取餐请求已{req.get('状态')}，不能交班"}

    handover_sides = sides or str(conf.get("配菜内容", ""))
    new_conf = _new_confirmation(req, meal, window="下班交接点", location="交接点",
                                 sides=handover_sides, operator=operator,
                                 note=f"交班接续 {conf['登记编号']}，保留处理凭据")
    new_bag = _new_bag(req, new_conf, meal_category="冷餐", location="交接点",
                       sides=handover_sides, hold_until="")
    return {
        "ok": True,
        "message": (
            f"已交班：冷餐 {new_bag['袋编号']} 送到下班交接点，"
            f"下一班凭原取餐请求 {req['请求编号']} 与处理凭据 {req['处理凭据']} 接手"
        ),
        "request_no": req["请求编号"],
        "credential": req["处理凭据"],
        "handover_confirm_id": new_conf["id"],
        "handover_bag_id": new_bag["id"],
    }


def deliver_meal(confirm_id: int, operator: str, location: str,
                 now: str = "") -> dict[str, Any]:
    """拆袋交付：只有完成出餐确认且核对通过的餐才能交付，一请求只兑现一份。"""
    conf = _find_by_id("meal_confirm", confirm_id)
    if not conf:
        return {"ok": False, "message": "出餐确认单不存在"}
    req = _find_request(str(conf["取餐请求号"]))
    if not req:
        return {"ok": False, "message": "取餐请求缺失"}
    if req.get("状态") == "已兑现":
        return {"ok": False, "message": f"取餐请求 {req['请求编号']} 已兑现，领取资格只能兑现一份"}
    if conf.get("status") in MEAL_CONFIRM_TERMINAL:
        return {"ok": False, "message": f"确认单{conf.get('status')}，不能交付"}
    if conf.get("响应状态") == "暂扣" or conf.get("status") == "待复核":
        return {"ok": False, "message": "扫码响应暂扣中：档案复核未完成，餐品不得交付"}
    if conf.get("禁忌依据") and conf.get("核对结果") != "通过":
        return {"ok": False, "message": "该餐带已确认禁忌且未完成核对，不得交付"}
    if conf.get("status") != "已确认":
        return {"ok": False, "message": f"确认单当前 {conf.get('status')}，出餐确认未完成不得交付"}

    bag = _bag_for_confirm(confirm_id)
    if not bag or bag.get("状态") != "待交付":
        return {"ok": False, "message": "餐袋不在待交付状态"}
    if bag.get("位置") != location:
        return {"ok": False, "message": f"该餐在{bag.get('位置')}，{operator} 不能在{location}拆袋交付"}
    if _hot_expired(bag, now):
        return {"ok": False, "message": "热餐保温已到期，不得交付"}

    now_stamp = now or _now_str()
    conf["status"] = "已交付"
    conf["pending"] = False
    conf["交付人"] = operator
    conf["交付时间"] = now_stamp
    bag["状态"] = "已交付"
    req["状态"] = "已兑现"
    req["兑现确认单ID"] = confirm_id

    # 同一请求的其余确认单全部取消，未用的合规餐回到其他订单
    released: list[dict[str, Any]] = []
    for other in _confirms_for_request(req["id"]):
        if other["id"] == confirm_id or other.get("status") in MEAL_CONFIRM_TERMINAL:
            continue
        other["status"] = "已取消"
        other["pending"] = False
        other["备注说明"] = f"{other.get('备注说明', '')} | 请求已兑现，取消发放"
        other_bag = _bag_for_confirm(other["id"])
        if other_bag and other_bag.get("状态") not in ("已交付",):
            _release_bag(other_bag, now_stamp, "请求已兑现")
            released.append({"袋编号": other_bag["袋编号"], "状态": other_bag["状态"]})

    return {
        "ok": True,
        "message": f"{operator} 已在{location}凭 {req['请求编号']} 拆袋交付",
        "request_no": req["请求编号"],
        "confirm_id": confirm_id,
        "released_bags": released,
    }


def sweep_expired_meals(now: str) -> dict[str, Any]:
    """热餐保留到待交付为止：保温到期未交付即取消发放，不回到其他订单。"""
    expired: list[str] = []
    for bag in store.rows("_meal_bag"):
        if bag.get("餐食类别") != "热餐":
            continue
        if bag.get("状态") not in ("已装袋", "待交付"):
            continue
        if not _hot_expired(bag, now):
            continue
        bag["状态"] = "已取消发放"
        bag["回收说明"] = "热餐保温到期，取消发放"
        conf = _find_by_id("meal_confirm", int(bag["关联确认单ID"]))
        if conf and conf.get("status") not in MEAL_CONFIRM_TERMINAL:
            conf["status"] = "已取消"
            conf["pending"] = False
            conf["备注说明"] = f"{conf.get('备注说明', '')} | 热餐保温到期，取消发放"
        expired.append(bag["袋编号"])
    return {"ok": True, "expired_bags": expired,
            "message": f"{len(expired)} 个热餐袋保温到期取消发放"}


def _claimable(conf: dict[str, Any], now: str) -> tuple[bool, str]:
    if conf.get("status") in MEAL_CONFIRM_TERMINAL:
        return False, f"确认单{conf.get('status')}"
    if conf.get("status") == "待复核" or conf.get("响应状态") == "暂扣":
        return False, "档案复核中，扫码响应暂扣"
    if conf.get("核对结果") != "通过":
        return False, "禁忌核对未完成"
    if conf.get("status") != "已确认":
        return False, "出餐确认未完成"
    bag = _bag_for_confirm(int(conf["id"]))
    if bag and _hot_expired(bag, now):
        return False, "热餐保温已到期"
    return True, "可领取"


def pickup_request_status(request_no: str, now: str = "") -> dict[str, Any]:
    """按取餐请求号查询：原袋是否取消发放、哪张餐单还能领、为何有的请求不必等。"""
    req = _find_request(request_no)
    if not req:
        return {"ok": False, "message": f"取餐请求 {request_no} 不存在"}
    confs = _confirms_for_request(req["id"])
    bags = [b for b in store.rows("_meal_bag") if b.get("关联请求ID") == req["id"]]

    confirm_view = []
    claimable_ids: list[int] = []
    for conf in confs:
        ok, reason = _claimable(conf, now)
        if ok:
            claimable_ids.append(conf["id"])
        confirm_view.append({
            "id": conf["id"],
            "登记编号": conf["登记编号"],
            "status": conf["status"],
            "当前位置": conf.get("当前位置", ""),
            "核对结果": conf.get("核对结果", ""),
            "响应状态": conf.get("响应状态", ""),
            "可领取": ok,
            "说明": reason,
        })
    bag_view = [
        {
            "袋编号": bag["袋编号"],
            "状态": bag["状态"],
            "位置": bag["位置"],
            "餐食类别": bag["餐食类别"],
            "保温截止": bag.get("保温截止", ""),
            "合规标记": bag.get("合规标记", ""),
        }
        for bag in bags
    ]
    held = any(
        c.get("响应状态") == "暂扣"
        for c in confs
        if c.get("status") not in MEAL_CONFIRM_TERMINAL
    )
    return {
        "ok": True,
        "request": {
            "请求编号": req["请求编号"],
            "状态": req["状态"],
            "老人姓名": req["老人姓名"],
            "处理凭据": req["处理凭据"],
            "兑现确认单ID": req.get("兑现确认单ID"),
        },
        "原袋状态": bags[0]["状态"] if bags else "",
        "可领取确认单": claimable_ids,
        "confirmations": confirm_view,
        "bags": bag_view,
        "说明": "档案复核中，扫码响应暂扣，需等待复核" if held else "无在途复核，无需等待",
    }


def dispatch_receipt(confirm_id: int) -> dict[str, Any]:
    """出餐确认回执：当次使用的禁忌依据随回执封存，后续更正不改写。"""
    conf = _find_by_id("meal_confirm", confirm_id)
    if not conf:
        return {"ok": False, "message": "出餐确认单不存在"}
    return {
        "ok": True,
        "登记编号": conf.get("登记编号", ""),
        "取餐请求号": conf.get("取餐请求号", ""),
        "status": conf.get("status", ""),
        "禁忌依据": conf.get("禁忌依据", ""),
        "禁忌依据版本": conf.get("禁忌依据版本", ""),
        "核对人": conf.get("核对人", ""),
        "核对时间": conf.get("核对时间", ""),
        "确认人": conf.get("确认人", ""),
        "确认时间": conf.get("确认时间", ""),
        "回执说明": "已确认回执封存当次禁忌依据，后续档案更正不改写",
    }


# ============================================================================
# 照护等级升级检测
# ============================================================================

def check_care_level_escalation(elder_id: int) -> dict[str, Any]:
    """综合健康档案和探访趋势，判断是否需要升级照护等级。"""
    # 获取关联的健康档案
    hfs = [
        h for h in store.rows("health_file")
        if h.get("关联老人ID") == elder_id
    ]

    # 获取该老人的探访记录
    visits = [
        v for v in store.rows("home_visit")
        if v.get("abnormal") and v.get("关联老人ID") == elder_id
    ]

    # 获取照护计划
    plans = [
        p for p in store.rows("care_plan")
        if str(p.get("备注说明", "")).find(str(elder_id)) >= 0
    ]

    reasons: list[str] = []
    escalate = False

    # 规则 1：健康档案中疾病超过 3 种
    for hf in hfs:
        disease = str(hf.get("基础疾病", ""))
        dc = len([d for d in disease.replace("、", ",").split(",") if d.strip() and "无" not in d])
        if dc > 3:
            reasons.append(f"基础疾病 {dc} 种超过阈值")
            escalate = True

    # 规则 2：最近 2 次探访均为异常
    if len(visits) >= 2:
        reasons.append("连续探访发现异常体征")
        escalate = True

    # 规则 3：紧急救助记录
    rescues = [
        r for r in store.rows("emer_rescue")
        if r.get("关联老人ID") == elder_id
    ]
    if rescues:
        reasons.append(f"近期有 {len(rescues)} 次紧急救助记录")
        escalate = True

    # 规则 4：心理状况异常
    mcs = [
        m for m in store.rows("mental_care")
        if m.get("关联老人ID") == elder_id and m.get("abnormal")
    ]
    if mcs:
        reasons.append("心理评估发现异常情绪")
        escalate = True

    return {
        "ok": True,
        "elder_id": elder_id,
        "needs_escalation": escalate,
        "reasons": reasons,
        "current_levels": [p.get("照护等级") for p in plans],
        "recommendation": "建议升级照护等级" if escalate else "当前照护等级合适",
    }


# ============================================================================
# 角色级业务入口
# ============================================================================

def community_manager_dashboard() -> dict[str, Any]:
    """社区管家看板：汇总分管模块概览。"""
    modules = ["elder", "care_plan", "emer_rescue", "volunteer",
               "activity_org", "family_notify", "service_eval",
               "agency_link", "fund_use"]
    summary = {}
    for m in modules:
        rows = store.rows(m)
        summary[m] = {
            "total": len(rows),
            "pending": sum(1 for r in rows if r.get("pending")),
            "abnormal": sum(1 for r in rows if r.get("abnormal")),
        }
    return {
        "role": "社区管家",
        "modules": modules,
        "summary": summary,
        "alerts": _build_alerts(modules),
    }


def nurse_dashboard() -> dict[str, Any]:
    """护理员看板：汇总护理执行模块。"""
    modules = ["home_visit", "meal_deliver", "house_clean", "device_mgr"]
    summary = {}
    for m in modules:
        rows = store.rows(m)
        summary[m] = {
            "total": len(rows),
            "pending": sum(1 for r in rows if r.get("pending")),
            "abnormal": sum(1 for r in rows if r.get("abnormal")),
        }
    return {
        "role": "护理员",
        "modules": modules,
        "summary": summary,
        "alerts": _build_alerts(modules),
    }


def health_manager_dashboard() -> dict[str, Any]:
    """健康管理师看板：汇总健康管理模块。"""
    modules = ["health_file", "medicine_rem", "rehab_train",
               "health_check", "mental_care"]
    summary = {}
    for m in modules:
        rows = store.rows(m)
        summary[m] = {
            "total": len(rows),
            "pending": sum(1 for r in rows if r.get("pending")),
            "abnormal": sum(1 for r in rows if r.get("abnormal")),
        }
    return {
        "role": "健康管理师",
        "modules": modules,
        "summary": summary,
        "alerts": _build_alerts(modules),
    }


def _build_alerts(modules: list[str]) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    for m in modules:
        rows = store.rows(m)
        for r in rows:
            if r.get("abnormal"):
                alerts.append({
                    "module": m,
                    "id": r.get("id"),
                    "status": r.get("status"),
                    "pending": r.get("pending"),
                })
    return alerts[:10]