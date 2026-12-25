"""设置页。每个区块是一个独立表单，用 HTMX 提交后只刷新该区块。"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import date, timedelta
from urllib.parse import quote

from app.web import APIRouter, Depends, FileResponse, Form, HTTPException, JSONResponse, RedirectResponse, Request
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from sqlalchemy.orm import Session

from app import settings_store
from app.config import APP_DIR
from app.core.energy import ACTIVITY_FACTORS, macro_kcal, recommend_goals
from app.core.label import LabelScanError, convert_label_to_per100
from app.db import get_db
from app.forms import FormError, form_data, parse_choice, parse_float, parse_int, text_field
from app.llm import client as llm_client
from app.llm import tasks as llm_tasks
from app.security import MIN_PASSWORD_LENGTH, hash_password, is_app_mode, log_in, mask_secret, verify_password
from app.services import backup as backup_service
from app.services import metabolism
from app.services import goal_plan as goal_plan_service
from app.services import update_check
from app.services import weight as weight_service
from app.services import workouts as workout_service
from app.settings_store import (
    ACTIVITY_LABELS,
    SEX_LABELS,
    AuthSettings,
    ExerciseSettings,
    Goals,
    LLMSettings,
    Onboarding,
    DaySettings,
    Profile,
    QuickSettings,
    TrainingEvalSettings,
)
from app.templating import render
from app.timeutil import today_local

router = APIRouter(prefix="/settings")
log = logging.getLogger(__name__)


# ---------- 各区块的模板上下文 ----------

def _llm_ctx(db: Session, **extra) -> dict:
    llm = settings_store.load(db, LLMSettings)
    return {"llm": llm, "llm_key_masked": mask_secret(llm.api_key), **extra}


def _profile_ctx(db: Session, **extra) -> dict:
    profile = settings_store.load(db, Profile)
    today = today_local()
    inputs = metabolism.history(db, profile).on(today)
    active = metabolism.current(db, today)
    has_weight = weight_service.latest(db) is not None
    return {
        "profile": profile,
        "bmr_inputs": inputs,
        "bmr_mode": "manual" if inputs.manual is not None else profile.bmr_formula,
        "manual_bmr": inputs.manual,
        "last_fat": metabolism.latest_fat(db, today),
        "link_fat": active and active.link_fat,
        "can_mifflin": profile.complete and has_weight,
        "has_weight": has_weight,
        "sex_labels": SEX_LABELS,
        "activity_options": [(k, ACTIVITY_LABELS[k], ACTIVITY_FACTORS[k]) for k in ACTIVITY_LABELS],
        "this_year": today_local().year,
        **extra,
    }


def _goals_ctx(db: Session, **extra) -> dict:
    goals = extra.pop("goals", None) or settings_store.load(db, Goals)
    if "current_weight_kg" not in extra:
        # 每次打开都默认填最新一次称重并注明日期；手动改的值只用于这次提交，不会被保存下来覆盖它
        current = goal_plan_service.latest_weigh_in(db)
        extra["current_weight_kg"] = f"{current.kg:g}" if current else ""
        extra["current_weight_label"] = current.label if current else ""
    total = None
    if goals.protein_g is not None and goals.fat_g is not None and goals.carbs_g is not None:
        total = macro_kcal(goals.protein_g, goals.fat_g, goals.carbs_g)
    if "plan" not in extra:
        extra.update(_plan_ctx(db, goals, extra["current_weight_kg"]))
    return {"goals": goals, "goals_macro_kcal": total, **extra}


def _plan_ctx(db: Session, goals: Goals, current_weight_kg: str, **extra) -> dict:
    """减重计划区块：goals 可以是还没保存的表单值。"""
    try:
        current = parse_float(current_weight_kg, "当前体重", min_value=20, max_value=400)
    except FormError:
        current = None
    maint = goal_plan_service.maintenance(db, current) if current else None
    plan = goal_plan_service.build_plan(db, goals, current, maint=maint) if current else None
    return {
        "goals": goals,
        "plan": plan,
        "maint": maint,
        "source_labels": goal_plan_service.SOURCE_LABELS,
        "plan_current_kg": current,
        "today": today_local(),
        "min_target_date": today_local() + timedelta(days=1),   # 日期弹层里最早能选明天
        **extra,
    }


def _pace_from_form(target_date: str, weekly_loss_kg: str, pace_mode: str) -> dict:
    """目标日期和每周减重。只校验格式和范围；目标日期过去了、速度太快等只提示不拦。"""
    try:
        day = date.fromisoformat(target_date.strip()) if target_date.strip() else None
    except ValueError:
        raise FormError("目标日期格式不对") from None
    mode = pace_mode if pace_mode in ("date", "rate") else "date"
    if day is not None and day <= today_local():
        if mode == "date":
            raise FormError("目标日期必须晚于今天")
        day = None  # 按速度定的计划，日期是换算出来的，过期了就丢掉，下次重新换算
    weekly = parse_float(weekly_loss_kg, "每周减重", min_value=0.01, max_value=5)
    return {"target_date": day, "weekly_loss_kg": weekly, "pace_mode": mode}


def _exercise_ctx(db: Session, **extra) -> dict:
    from app.services.training_ai import THRESHOLDS

    return {"exercise_settings": settings_store.load(db, ExerciseSettings),
            "eval_settings": settings_store.load(db, TrainingEvalSettings), "eval_specs": THRESHOLDS, **extra}


def _password_ctx(**extra) -> dict:
    return {"min_length": MIN_PASSWORD_LENGTH, **extra}


# ---------- 页面 ----------

@router.get("")
def settings_page(
    request: Request,
    data_notice: str = "",
    data_error: str = "",
    db: Session = Depends(get_db),
):
    ctx = {**_llm_ctx(db), **_profile_ctx(db), **_goals_ctx(db), **_exercise_ctx(db),
           **_password_ctx(), "data_notice": data_notice, "data_error": data_error,
           "last_backup_label": backup_service.last_backup_label(),
           "privacy_date": settings_store.load(db, Onboarding).privacy_at[:10],
           "backup_overdue": backup_service.backup_overdue_days(db) if is_app_mode() else None,
           "day_start_value": settings_store.load(db, DaySettings).day_start_hour,
           "day_start_hours": list(range(settings_store.DAY_START_MIN_HOUR, settings_store.DAY_START_MAX_HOUR + 1))}
    return render(request, "settings.html", **ctx)


# ---------- 手机「＋」面板的快捷喝水默认量 ----------

@router.post("/quick-water")
def save_quick_water(form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """保存快捷喝水按钮的默认量（50–2000 ml 整数）。和饮水计划的每次量无关。"""
    try:
        ml = parse_int(text_field(form, "ml"), "饮水量", min_value=settings_store.QUICK_WATER_MIN_ML,
                       max_value=settings_store.QUICK_WATER_MAX_ML, required=True)
    except FormError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    settings_store.save(db, QuickSettings(quick_water_ml=int(ml)))
    return JSONResponse({"ok": True, "ml": int(ml)})


# ---------- 一天从几点开始（设置 → 通用 → 日期） ----------

@router.post("/day-start")
def save_day_start(form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """保存「一天从几点开始」（0–6 的整数，0 = 自然日）。只影响之后的「今天」，已有记录的日期不动。"""
    try:
        hour = parse_int(text_field(form, "hour"), "分界时间", min_value=settings_store.DAY_START_MIN_HOUR,
                         max_value=settings_store.DAY_START_MAX_HOUR, required=True)
    except FormError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    settings_store.save(db, DaySettings(day_start_hour=int(hour)))
    return JSONResponse({"ok": True, "hour": int(hour), "today": today_local().isoformat()})


# ---------- LLM ----------

def _llm_from_form(db: Session, base_url: str, api_key: str, model: str, clear_api_key: str) -> LLMSettings:
    saved = settings_store.load(db, LLMSettings)
    base_url = base_url.strip().rstrip("/")
    model = model.strip()
    if not base_url.startswith(("http://", "https://")):
        raise FormError("Base URL 必须以 http:// 或 https:// 开头")
    if not model:
        raise FormError("请填写模型名")
    # API Key 留空表示沿用已保存的值（页面上从不回显明文）
    key = api_key.strip() or ("" if clear_api_key else saved.api_key)
    # 换了服务或模型后，重新探测它支持哪种结构化输出
    same_target = base_url == saved.base_url and model == saved.model
    mode = saved.structured_mode if same_target else "auto"
    return LLMSettings(base_url=base_url, api_key=key, model=model, structured_mode=mode)


@router.post("/llm")
def save_llm(
    request: Request,
    base_url: str = Form(""),
    api_key: str = Form(""),
    model: str = Form(""),
    clear_api_key: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        llm = _llm_from_form(db, base_url, api_key, model, clear_api_key)
    except FormError as exc:
        ctx = _llm_ctx(db, error=str(exc), llm_form={"base_url": base_url, "model": model})
        return render(request, "partials/settings_llm.html", **ctx)
    settings_store.save(db, llm)
    log.info("已更新 LLM 配置 model=%s", llm.model)
    return render(request, "partials/settings_llm.html", **_llm_ctx(db, notice="已保存"))


@router.post("/llm/models")
def llm_models(
    request: Request,
    base_url: str = Form(""),
    api_key: str = Form(""),
    model: str = Form(""),
    clear_api_key: str = Form(""),
    db: Session = Depends(get_db),
):
    """「连接」：用表单里的地址和密钥（密钥留空沿用已保存的）拉模型列表，把模型名换成下拉菜单。不保存。"""
    saved = settings_store.load(db, LLMSettings)
    key = api_key.strip() or ("" if clear_api_key else saved.api_key)
    current = model.strip()
    try:
        models = llm_client.list_models(base_url, key)
    except llm_client.ModelListUnsupported as exc:
        return render(request, "partials/settings_llm_model.html", llm=saved, model_value=current, models=None,
                      model_note=str(exc))
    except llm_client.LLMError as exc:
        return render(request, "partials/settings_llm_model.html", llm=saved, model_value=current, models=None,
                      model_error=str(exc))
    # 原来用的模型在列表里就选它，否则选第一个
    selected = current if current in models else models[0]
    return render(request, "partials/settings_llm_model.html", llm=saved, model_value=selected, models=models,
                  model_note=f"已连接，共 {len(models)} 个模型")


@router.post("/llm/test")
def test_llm(
    request: Request,
    base_url: str = Form(""),
    api_key: str = Form(""),
    model: str = Form(""),
    clear_api_key: str = Form(""),
    db: Session = Depends(get_db),
):
    """用表单里当前的值测试（不保存）。"""
    try:
        llm = _llm_from_form(db, base_url, api_key, model, clear_api_key)
        message = llm_client.test_connection(llm)
    except (FormError, llm_client.LLMError) as exc:
        return render(request, "partials/inline_notice.html", ok=False, message=str(exc))
    return render(request, "partials/inline_notice.html", ok=True, message=message)


@router.post("/llm/test-vision")
def test_llm_vision(
    request: Request,
    base_url: str = Form(""),
    api_key: str = Form(""),
    model: str = Form(""),
    clear_api_key: str = Form(""),
    db: Session = Depends(get_db),
):
    """用内置营养成分表小图测试当前配置的模型是否支持识图（不保存配置）。"""
    try:
        llm = _llm_from_form(db, base_url, api_key, model, clear_api_key)
        img_path = APP_DIR / "static" / "img" / "label-test.png"
        img_bytes = img_path.read_bytes()
        started = time.monotonic()
        scan = llm_tasks.scan_nutrition_label(db, img_bytes, settings=llm)
        convert_label_to_per100(scan)
        elapsed = time.monotonic() - started
    except (FormError, llm_client.LLMError, LabelScanError, OSError) as exc:
        return render(request, "partials/inline_notice.html", ok=False, message=str(exc))
    return render(
        request,
        "partials/inline_notice.html",
        ok=True,
        message=f"✓ 当前模型支持识图（耗时 {elapsed:.1f} 秒）",
    )


# ---------- 个人资料 ----------

@router.post("/profile")
def save_profile(
    request: Request,
    sex: str | None = Form(None),
    birth_year: str | None = Form(None),
    height_cm: str | None = Form(None),
    activity: str | None = Form(None),
    bmr_formula: str = Form(""),
    manual_bmr: str = Form(""),
    link_fat: str = Form(""),
    db: Session = Depends(get_db),
):
    today = today_local()
    saved = settings_store.load(db, Profile)
    # 请求只提交代谢选项时保留其它资料。表单显式留空仍然可以清空。
    if sex is None:
        sex = saved.sex or ""
    if birth_year is None:
        birth_year = str(saved.birth_year or "")
    if height_cm is None:
        height_cm = str(saved.height_cm or "")
    if activity is None:
        activity = saved.activity
    previous = saved.bmr_formula
    active = metabolism.current(db, today)
    if not bmr_formula:
        bmr_formula = previous
        if active:
            link_fat = "1" if active.link_fat else ""
            if active.manual_kcal is not None:
                bmr_formula, manual_bmr = "manual", str(active.manual_kcal)
    raw = {"sex": sex, "birth_year": birth_year, "height_cm": height_cm, "activity": activity,
           "bmr_formula": bmr_formula}
    try:
        year = today.year
        manual = metabolism.parse_bmr(manual_bmr) if bmr_formula == "manual" else None
        profile = Profile(
            sex=parse_choice(sex, "性别", SEX_LABELS),
            birth_year=parse_int(birth_year, "出生年份", min_value=year - 110, max_value=year - 5),
            height_cm=parse_float(height_cm, "身高", min_value=80, max_value=250),
            activity=parse_choice(activity, "活动水平", ACTIVITY_LABELS, required=True),
            bmr_formula=previous if manual is not None else parse_choice(
                bmr_formula, "基础代谢公式", ("auto", "mifflin"), required=True),
        )
    except FormError as exc:
        return render(request, "partials/settings_profile.html", **_profile_ctx(
            db, error=str(exc), profile=raw, manual_bmr=manual_bmr, bmr_mode=bmr_formula, link_fat=link_fat == "1"))
    metabolism.configure(db, today, previous, profile.bmr_formula, manual, link_fat == "1")
    settings_store.save(db, profile)
    response = render(request, "partials/settings_profile.html", **_profile_ctx(db, notice="已保存"))
    if active or manual is not None or link_fat == "1":
        response.headers["HX-Trigger-After-Swap"] = "metabolismUpdated"
    return response


# ---------- 目标 ----------

def _goals_from_form(target_weight_kg, kcal, protein_g, fat_g, carbs_g, protein_per_kg,
                     water_ml="", sodium_mg="",
                     target_date="", weekly_loss_kg="", pace_mode="date") -> Goals:
    return Goals(
        **_pace_from_form(target_date, weekly_loss_kg, pace_mode),
        water_ml=parse_float(water_ml, "每日饮水目标", min_value=200, max_value=10000) or 2000.0,
        sodium_mg=parse_float(sodium_mg, "每日钠上限", min_value=200, max_value=10000) or 2000.0,
        target_weight_kg=parse_float(target_weight_kg, "目标体重", min_value=20, max_value=400),
        kcal=parse_float(kcal, "每日热量目标", min_value=500, max_value=10000),
        protein_g=parse_float(protein_g, "蛋白质目标", min_value=0, max_value=1000),
        fat_g=parse_float(fat_g, "脂肪目标", min_value=0, max_value=1000),
        carbs_g=parse_float(carbs_g, "碳水目标", min_value=0, max_value=2000),
        protein_per_kg=parse_float(protein_per_kg, "蛋白质系数", min_value=0.8, max_value=3.0) or 1.8,
    )


@router.post("/goals")
def save_goals(
    request: Request,
    target_weight_kg: str = Form(""),
    kcal: str = Form(""),
    protein_g: str = Form(""),
    fat_g: str = Form(""),
    carbs_g: str = Form(""),
    protein_per_kg: str = Form(""),
    water_ml: str = Form(""),
    sodium_mg: str = Form(""),
    target_date: str = Form(""),
    weekly_loss_kg: str = Form(""),
    pace_mode: str = Form("date"),
    current_weight_kg: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        goals = _goals_from_form(target_weight_kg, kcal, protein_g, fat_g, carbs_g, protein_per_kg,
                                 water_ml, sodium_mg,
                                 target_date, weekly_loss_kg, pace_mode)
    except FormError as exc:
        raw = {
            "target_weight_kg": target_weight_kg, "kcal": kcal, "protein_g": protein_g,
            "fat_g": fat_g, "carbs_g": carbs_g, "protein_per_kg": protein_per_kg,
            "water_ml": water_ml, "sodium_mg": sodium_mg,
            "target_date": target_date, "weekly_loss_kg": weekly_loss_kg, "pace_mode": pace_mode,
        }
        return render(
            request, "partials/settings_goals.html",
            goals=raw, goals_macro_kcal=None, error=str(exc), current_weight_kg=current_weight_kg,
            plan=None, today=today_local(), min_target_date=today_local() + timedelta(days=1),
        )
    settings_store.save(db, goals)
    ctx = _goals_ctx(db, notice="已保存", current_weight_kg=current_weight_kg)
    return render(request, "partials/settings_goals.html", **ctx)


@router.post("/goals/recommend")
def recommend(
    request: Request,
    target_weight_kg: str = Form(""),
    protein_per_kg: str = Form(""),
    current_weight_kg: str = Form(""),
    kcal: str = Form(""),
    carbs_g: str = Form(""),
    target_date: str = Form(""),
    weekly_loss_kg: str = Form(""),
    pace_mode: str = Form("date"),
    db: Session = Depends(get_db),
):
    """按体重算出推荐值填进表单，**不保存**——用户确认后再点保存。"""
    saved = settings_store.load(db, Goals)
    try:
        weight = parse_float(current_weight_kg, "当前体重", min_value=20, max_value=400, required=True)
        target = parse_float(target_weight_kg, "目标体重", min_value=20, max_value=400)
        per_kg = parse_float(protein_per_kg, "蛋白质系数", min_value=0.8, max_value=3.0) or saved.protein_per_kg
        # 没推荐出来的项保留表单里已有的值
        kept_kcal = parse_float(kcal, "每日热量目标")
        kept_carbs = parse_float(carbs_g, "碳水目标")
        pace = _pace_from_form(target_date, weekly_loss_kg, pace_mode)
    except FormError as exc:
        ctx = _goals_ctx(db, error=str(exc), current_weight_kg=current_weight_kg)
        return render(request, "partials/settings_goals.html", **ctx)

    profile = settings_store.load(db, Profile)
    inputs = metabolism.history(db, profile).on(today_local())
    rec = recommend_goals(
        weight,
        target,
        sex=profile.sex,
        age=(today_local().year - profile.birth_year) if profile.birth_year else None,
        height_cm=profile.height_cm,
        activity=profile.activity,
        body_fat_pct=inputs.pct, manual_bmr=inputs.manual,
        protein_per_kg=per_kg,
    )
    goals = Goals(
        target_weight_kg=target,
        kcal=rec.kcal if rec.kcal is not None else kept_kcal,
        protein_g=rec.protein_g,
        fat_g=rec.fat_g,
        carbs_g=rec.carbs_g if rec.carbs_g is not None else kept_carbs,
        protein_per_kg=per_kg,
        water_ml=saved.water_ml,
        sodium_mg=saved.sodium_mg,
        **pace,
    )
    note = rec.note
    # 设了减重计划时，热量按计划的建议摄入推荐，免得同一页上出现两个不同的建议值
    plan = goal_plan_service.build_plan(db, goals, weight)
    if plan and not plan.error and plan.suggested_kcal is not None:
        goals.kcal = plan.suggested_kcal
        goals.carbs_g = max(0.0, round((plan.suggested_kcal - rec.protein_g * 4 - rec.fat_g * 9) / 4))
        note = (f"按减重计划推荐：每日热量取计划的建议摄入 {plan.suggested_kcal:.0f} kcal"
                f"（{goal_plan_service.SOURCE_LABELS[plan.maintenance_source]}的维持热量 − 每日缺口）。")
    ctx = _goals_ctx(
        db,
        goals=goals,
        notice=note + " 推荐值已填入，尚未保存——确认或修改后请点「保存目标」。",
        current_weight_kg=current_weight_kg,
        unsaved=True,
    )
    return render(request, "partials/settings_goals.html", **ctx)


@router.post("/goals/plan")
def goal_plan(
    request: Request,
    target_weight_kg: str = Form(""),
    current_weight_kg: str = Form(""),
    kcal: str = Form(""),
    target_date: str = Form(""),
    weekly_loss_kg: str = Form(""),
    pace_mode: str = Form("date"),
    db: Session = Depends(get_db),
):
    """减重计划区块：改了目标日期、每周减重、目标体重或每日热量时重算，**不保存**。

    pace_mode 由改动的那个输入框带上（改日期 → date，改速度 → rate），另一个随之换算。
    """
    saved = settings_store.load(db, Goals)
    raw = {"target_date": target_date, "weekly_loss_kg": weekly_loss_kg, "pace_mode": pace_mode}
    try:
        goals = saved.model_copy(update={
            "target_weight_kg": parse_float(target_weight_kg, "目标体重", min_value=20, max_value=400),
            "kcal": parse_float(kcal, "每日热量目标", min_value=500, max_value=10000),
            **_pace_from_form(target_date, weekly_loss_kg, pace_mode),
        })
    except FormError as exc:
        return render(request, "partials/settings_goal_plan.html", goals=raw, plan=None, maint=None,
                      plan_error=str(exc), today=today_local(), min_target_date=today_local() + timedelta(days=1))
    return render(request, "partials/settings_goal_plan.html", **_plan_ctx(db, goals, current_weight_kg))


# ---------- 运动参数 ----------

@router.post("/exercise")
def save_exercise(
    request: Request,
    adjust_strength: str = Form(""),
    show_set_details: str = Form(""),
    rep_seconds: str = Form(""),
    rest_major: str = Form(""),
    rest_compound: str = Form(""),
    rest_other: str = Form(""),
    form: FormData = Depends(form_data),
    db: Session = Depends(get_db),
):
    from app.services.training_ai import THRESHOLDS

    settings = settings_store.load(db, ExerciseSettings)
    evaluation = settings_store.load(db, TrainingEvalSettings)
    try:
        value = parse_float(rep_seconds, "每次动作的秒数", min_value=1, max_value=10)
        settings.rep_seconds = settings.rep_seconds if value is None else value
        value = parse_float(rest_major, "大复合的组间休息", min_value=0, max_value=600)
        settings.rest_major = settings.rest_major if value is None else value
        value = parse_float(rest_compound, "一般复合的组间休息", min_value=0, max_value=600)
        settings.rest_compound = settings.rest_compound if value is None else value
        value = parse_float(rest_other, "其他动作的组间休息", min_value=0, max_value=600)
        settings.rest_other = settings.rest_other if value is None else value
        for key, spec in THRESHOLDS.items():
            raw = form.get(f"eval_{key}")
            if raw is None:
                continue
            value = parse_float(str(raw), spec.label, min_value=spec.lo, max_value=spec.hi)
            if value is not None:
                setattr(evaluation, key, int(round(value)) if spec.integer else value)
        if evaluation.sets_low >= evaluation.sets_high:
            raise FormError("每周组数下限必须小于上限")
    except FormError as exc:
        return render(request, "partials/settings_exercise.html", **_exercise_ctx(db, error=str(exc)))
    settings.adjust_strength = bool(adjust_strength)
    settings.show_set_details = bool(show_set_details)
    settings_store.save(db, settings)
    settings_store.save(db, evaluation)
    count = workout_service.recalc_all(db)
    notice = "已保存" + (f"，并按新参数重新计算了 {count} 次训练" if count else "")
    return render(request, "partials/settings_exercise.html", **_exercise_ctx(db, notice=notice))


@router.get("/guide")
def settings_guide(request: Request):
    return render(request, "settings_guide.html")


@router.get("/exercise/calibrate")
def calibrate_exercise(request: Request, db: Session = Depends(get_db)):
    """按历史校准：用填了实际总时长的训练，给出组间休息的建议值（不保存）。"""
    return render(request, "partials/settings_calibration.html", cal=workout_service.calibrate(db))


@router.post("/exercise/calibrate")
def apply_calibration(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """采用校准的建议值：保存三档组间休息，并重算按组记录的训练。"""
    settings = settings_store.load(db, ExerciseSettings)
    try:
        values = {key: parse_float(text_field(form, f"cal_{key}"), label + "的组间休息", min_value=0, max_value=600,
                                   required=True)
                  for key, label in workout_service.REST_KEYS}
    except FormError as exc:
        return render(request, "partials/settings_exercise.html", **_exercise_ctx(db, error=str(exc)))
    for key, value in values.items():
        setattr(settings, key, value)
    settings_store.save(db, settings)
    count = workout_service.recalc_all(db)
    notice = ("已采用校准的组间休息：" + "、".join(f"{label} {values[key]:g} 秒" for key, label in workout_service.REST_KEYS)
              + (f"，并重新计算了 {count} 次训练" if count else ""))
    return render(request, "partials/settings_exercise.html", **_exercise_ctx(db, notice=notice))


# ---------- 登录密码 ----------

@router.post("/password")
def change_password(
    request: Request,
    current_password: str = Form(""),
    new_password: str = Form(""),
    new_password2: str = Form(""),
    db: Session = Depends(get_db),
):
    if is_app_mode():
        raise HTTPException(status_code=404, detail="APP 模式不使用登录密码")
    auth = settings_store.load(db, AuthSettings)
    error = None
    if not verify_password(auth.password_hash, current_password):
        error = "当前密码不正确"
    elif len(new_password) < MIN_PASSWORD_LENGTH:
        error = f"新密码至少 {MIN_PASSWORD_LENGTH} 位"
    elif new_password != new_password2:
        error = "两次输入的新密码不一致"
    if error:
        return render(request, "partials/settings_password.html", **_password_ctx(error=error))
    auth.password_hash = hash_password(new_password)
    auth.session_version += 1  # 其他设备上的会话失效
    settings_store.save(db, auth)
    log_in(request, auth)  # 当前设备保持登录
    log.info("已修改登录密码")
    return render(
        request, "partials/settings_password.html",
        **_password_ctx(notice="密码已修改，其他设备需要重新登录"),
    )


# ---------- 备份与恢复 ----------

def _data_redirect(*, notice: str = "", error: str = "") -> RedirectResponse:
    parts: list[str] = []
    if notice:
        parts.append("data_notice=" + quote(notice))
    if error:
        parts.append("data_error=" + quote(error))
    qs = ("?" + "&".join(parts)) if parts else ""
    return RedirectResponse(f"/settings{qs}#settings-data", status_code=303)


def _attachment_disposition(filename: str) -> str:
    encoded = quote(filename, safe="")
    ascii_fallback = filename.encode("ascii", "ignore").decode("ascii").replace('"', "").strip() or "download"
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


@router.get("/update")
def update_status(force: str = ""):
    """检查更新（任务 062）。force=1 = 用户点了「检查更新」，总是联网；否则 24 小时内用缓存。"""
    result = update_check.check(force=force == "1")
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/backup/status")
def backup_status(db: Session = Depends(get_db)):
    """安卓壳问：现在该不该自动备份（任务 059 B5）。"""
    return JSONResponse(
        {
            "due": bool(is_app_mode() and backup_service.auto_backup_due(db)),
            "keep": backup_service.AUTO_BACKUP_KEEP,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.post("/backup/auto-done")
def backup_auto_done():
    """安卓壳把自动备份写进手机后调用，记下这次（自动）备份的时间。"""
    if not is_app_mode():
        raise HTTPException(status_code=404)
    at = backup_service.record_last_backup(auto=True)
    return JSONResponse({"ok": True, "at": at.isoformat()})


@router.get("/backup")
def download_backup(auto: str = ""):
    tmp_path, filename = backup_service.create_download_snapshot()
    if auto == "1":
        # 自动备份：文件由安卓壳写进「下载/热量账本」，写成功后再 POST /settings/backup/auto-done 记时间
        filename = backup_service.auto_backup_filename()
    else:
        backup_service.record_last_backup()
    return FileResponse(
        path=str(tmp_path),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": _attachment_disposition(filename),
            "Cache-Control": "no-store",
        },
        background=BackgroundTask(backup_service.safe_unlink, tmp_path),
    )


@router.post("/restore")
async def restore_backup(
    request: Request,  # noqa: ARG001
    form: FormData = Depends(form_data),
    db: Session = Depends(get_db),
):
    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        return _data_redirect(error="请先选择要恢复的备份文件")

    tmp_path = backup_service.restore_tmp_dir() / f"upload-{uuid.uuid4().hex}.db"
    try:
        total = 0
        with tmp_path.open("wb") as out:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > backup_service.MAX_BACKUP_BYTES:
                    raise backup_service.BackupError("备份文件过大（最大支持 200 MB）")
                out.write(chunk)
        if total == 0:
            raise backup_service.BackupError("上传的备份文件为空")

        counts = await run_in_threadpool(
            backup_service.restore_from_file,
            tmp_path,
            before_replace=db.close,
        )
    except backup_service.BackupError as exc:
        return _data_redirect(error=str(exc))
    finally:
        await upload.close()
        backup_service.safe_unlink(tmp_path)

    summary = (
        f"已恢复：饮食记录 {counts['meal_entries']} 条、食物 {counts['foods']} 种、"
        f"体重 {counts['weights']} 条、运动 {counts['exercises']} 条。"
    )
    if not is_app_mode():
        summary += "如备份中的登录密码或会话不同，可能需要重新登录。"
    return _data_redirect(notice=summary)
