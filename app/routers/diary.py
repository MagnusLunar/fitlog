"""每日饮食记录页面。所有修改操作都返回整个"当天"区块，由 HTMX 替换。"""

from __future__ import annotations

from datetime import date, timedelta

from app.web import APIRouter, Depends, HTTPException, JSONResponse, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from app import settings_store
from app.core import undo as undo_store
from app.core.label import LabelScanError
from app.core.nutrition import for_grams
from app.db import get_db
from app.forms import FormError, form_data, parse_float, text_field
from app.llm import tasks as llm_tasks
from app.llm.client import LLMError
from app.models import Food, MealEntry
from app.routers.foods import label_payload, label_redirect, read_scan_image
from app.services import dashboard as dashboard_service
from app.services import diary as diary_service
from app.services import quick_entry as quick_service
from app.services.diary import MAX_GRAMS, MEAL_LABELS, MEALS, DiaryError
from app.services.foods import display_name
from app.settings_store import Goals, LLMSettings
from app.templating import fmt_num, render
from app.timeutil import parse_date, today_local

router = APIRouter()

_CATEGORY_EMOJI: dict[str, str] = {
    "主食": "🍚",
    "菜肴": "🍲",
    "肉蛋": "🥩",
    "蔬果": "🥦",
    "奶豆": "🥛",
    "油脂": "🫒",
    "零食饮料": "🥤",
    "调味": "🧂",
    "其他": "🍽️",
}
_MEAL_SHORT_LABELS: dict[str, str] = {
    "breakfast": "早餐",
    "snack_am": "上午",
    "lunch": "午餐",
    "snack": "下午",
    "dinner": "晚餐",
    "night": "夜宵",
}


def _default_meal() -> str:
    """快速录入默认的餐次：按当前时间猜。"""
    return diary_service.default_meal()


def _mobile_meal_groups(meals: list[diary_service.MealView]) -> list[dict]:
    """把餐次分组给手机端渲染：六餐始终按固定顺序各占一行（任务 057）。
    有记录的做成卡片，空的只是行矮一点（图标、名称和 ＋），不再把几个空餐拼成一行两格或三格，免得按钮位置跳来跳去。"""
    return [
        {"kind": "filled", "meal": meal} if meal.entries else {"kind": "empty_single", "meals": [meal]}
        for meal in meals
    ]


def _day_context(db: Session, day: date, **extra) -> dict:
    goals = settings_store.load(db, Goals)
    today = today_local()
    prev_week, next_week = dashboard_service.week_nav_dates(day, today)
    quick_meal_auto = "quick_meal" not in extra
    extra.setdefault("quick_meal", _default_meal())
    view = diary_service.day_view(db, day, goals)
    return {
        "meals": MEALS,
        "llm_ready": settings_store.load(db, LLMSettings).configured,
        "view": view,
        "mobile_meal_groups": _mobile_meal_groups(view.meals),
        "water": dashboard_service.water_today(db, day, goals),
        "sodium": dashboard_service.sodium_today(db, day, goals),
        "week_strip": dashboard_service.week_strip(db, day, today, target_kcal=goals.kcal),
        "prev_week": prev_week,
        "next_week": next_week,
        "prev_day": day - timedelta(days=1),
        "next_day": day + timedelta(days=1),
        "day": day,
        "today": today,
        "is_today": day == today,
        "is_future": day > today,
        "max_grams": MAX_GRAMS,
        "quick_meal_auto": quick_meal_auto,
        **extra,
    }


def _render_day(request: Request, db: Session, day: date, **extra):
    return render(request, "partials/diary_day.html", **_day_context(db, day, **extra))


def _form_day(form: FormData) -> date:
    day = parse_date(text_field(form, "date"))
    if day is None:
        raise HTTPException(status_code=400, detail="日期无效")
    return day


def _get_entry(db: Session, entry_id: int) -> MealEntry:
    entry = db.get(MealEntry, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="记录不存在")
    return entry


def _form_food(db: Session, form: FormData) -> Food:
    food_id = text_field(form, "food_id")
    if not food_id.isdigit():
        raise FormError("请先从搜索结果里选择食物")
    food = db.get(Food, int(food_id))
    if food is None:
        raise FormError("选择的食物不存在，可能已被删除")
    return food


@router.get("/diary")
def diary_page(
    request: Request,
    date: str = "",
    add: str = "",
    tab: str = "",
    notice: str = "",
    db: Session = Depends(get_db),
):
    day = parse_date(date, default=today_local())
    extra: dict = {}
    if add in MEAL_LABELS:
        extra["quick_meal"] = add
    if tab in ("quick", "one"):
        extra["add_tab"] = tab
    if notice:
        extra["notice"] = notice
    return render(request, "diary.html", **_day_context(db, day, **extra))


@router.get("/diary/quick-foods")
def quick_foods_partial(request: Request, kind: str = "frequent", db: Session = Depends(get_db)):
    """手机「＋」抽屉里的常用 / 收藏双列卡片（打开或切换分段时懒加载）。"""
    if kind == "favorite":
        items, has_more = diary_service.favorite_foods(db, limit=6)
    else:
        kind = "frequent"
        items = diary_service.frequent_foods(db, days=30, limit=6)
        has_more = False
    return render(request, "partials/plus_quick_foods.html", kind=kind, items=items, has_more=has_more)


def _parse_quick_date(raw: str) -> tuple[date | None, str | None]:
    """解析快捷添加接口的可选日期：不传为今天，格式不对或未来日期返回错误信息。"""
    today = today_local()
    cleaned = (raw or "").strip()
    if not cleaned:
        return today, None
    parsed = parse_date(cleaned)
    if parsed is None:
        return None, "日期格式无效"
    if parsed > today:
        return None, "不能记录未来的日期"
    return parsed, None


@router.get("/diary/quick-sheet")
def quick_sheet_partial(
    request: Request,
    food_id: str = "",
    date: str = "",
    meal: str = "",
    db: Session = Depends(get_db),
):
    """点「常用 / 收藏」卡片或搜索结果后弹出的填克数小抽屉 HTML 片段。"""
    raw_id = food_id.strip()
    if not raw_id.isdigit():
        raise HTTPException(status_code=400, detail="食物无效")
    target_day, date_err = _parse_quick_date(date)
    if date_err or target_day is None:
        return JSONResponse({"ok": False, "detail": date_err or "日期格式无效"}, status_code=400)
    food = db.get(Food, int(raw_id))
    if food is None or not food.active:
        raise HTTPException(status_code=404, detail="食物不存在或已停用")
    last_grams = diary_service.last_grams_for_food(db, food.id)
    default_grams = diary_service.default_grams_for_food(db, food)
    meal_clean = meal.strip()
    default_meal_key = meal_clean if meal_clean in MEAL_LABELS else _default_meal()
    default_meal_label = MEAL_LABELS[default_meal_key]
    meal_choices = [(k, _MEAL_SHORT_LABELS.get(k, label), label) for k, label in MEALS]
    today = today_local()
    return render(
        request,
        "partials/plus_quick_sheet.html",
        food=food,
        food_name=display_name(food.name, food.state),
        emoji=_CATEGORY_EMOJI.get(food.category or "", "🍽️"),
        last_grams=last_grams,
        default_grams=default_grams,
        portions=food.portions[:3],
        preview=for_grams(food.per100, default_grams),
        default_meal_key=default_meal_key,
        default_meal_label=default_meal_label,
        meal_choices=meal_choices,
        target_date=target_day,
        is_today=(target_day == today),
    )


@router.post("/diary/recent-add")
def recent_add(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """快捷添加食物到指定日期（默认今天）：支持传入 grams（1–5000）、meal 和 date。"""
    raw_id = text_field(form, "food_id")
    if not raw_id.isdigit():
        return JSONResponse({"ok": False, "detail": "食物无效"}, status_code=400)
    day, date_err = _parse_quick_date(text_field(form, "date"))
    if date_err or day is None:
        return JSONResponse({"ok": False, "detail": date_err or "日期格式无效"}, status_code=400)
    food = db.get(Food, int(raw_id))
    if food is None or not food.active:
        return JSONResponse({"ok": False, "detail": "食物不存在或已停用"}, status_code=404)
    raw_grams = text_field(form, "grams")
    if raw_grams:
        try:
            grams = parse_float(raw_grams, "克数", min_value=1.0, max_value=MAX_GRAMS, required=True)
        except FormError as exc:
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=400)
    else:
        grams = diary_service.default_grams_for_food(db, food)
    raw_meal = text_field(form, "meal")
    if raw_meal:
        if raw_meal not in MEAL_LABELS:
            return JSONResponse({"ok": False, "detail": "餐次无效"}, status_code=400)
        meal = raw_meal
    else:
        meal = _default_meal()
    try:
        entry = diary_service.add_entry(db, day, meal, food, grams)
    except DiaryError as exc:
        db.rollback()
        return JSONResponse({"ok": False, "detail": str(exc)}, status_code=400)
    today = today_local()
    if day == today:
        msg = f"已添加 {entry.food_name} {fmt_num(grams)} g 到{MEAL_LABELS[meal]}"
    else:
        msg = f"已添加 {entry.food_name} {fmt_num(grams)} g 到 {day.month}/{day.day} {MEAL_LABELS[meal]}"
    return JSONResponse({
        "ok": True,
        "message": msg,
        "entry_id": entry.id,
        "date": day.isoformat(),
        "meal": meal,
        "meal_label": MEAL_LABELS[meal],
        "food_name": entry.food_name,
        "food_id": food.id,
        "grams": grams,
        # 连续添加（任务 058）的汇总条要用：这一条的总热量
        "kcal": round((entry.kcal or 0) * grams / 100.0, 1),
    })


@router.get("/diary/day")
def diary_day(request: Request, date: str = "", db: Session = Depends(get_db)):
    """只返回"当天"区块（取消快速录入的草稿时用）。"""
    return _render_day(request, db, parse_date(date, default=today_local()))


# ---------- 快速录入 ----------

@router.post("/diary/photo")
async def diary_photo(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    day = _form_day(form)
    meal = text_field(form, "meal")
    text = text_field(form, "text")[:1000]
    force = text_field(form, "force") or None

    def reject(message: str, status: int = 200):
        if status != 200:
            return JSONResponse({"error": message}, status_code=status)
        return _render_day(request, db, day, error=message, quick_text=text,
                           quick_meal=meal, keep_add_open=True)

    try:
        image_bytes = await read_scan_image(form)
    except ValueError as exc:
        return reject(str(exc), 400)
    if meal not in MEAL_LABELS:
        return reject("餐次无效", 400)
    try:
        scan = await run_in_threadpool(llm_tasks.scan_photo, db, image_bytes, text, force=force)
        if scan.kind == "label" and scan.label:
            return label_redirect(label_payload(scan.label, meal, "diary", day.isoformat()))
    except LabelScanError:
        return reject("没读清营养成分表，换个角度、拍清楚一点再试")
    except LLMError as exc:
        return reject(str(exc))
    if scan.kind != "meal" or not scan.items:
        return reject("照片里没认出食物或营养成分表，换个角度再拍一张")
    draft = quick_service.build_photo_draft(db, scan, text)
    return _render_day(request, db, day, draft=draft, quick_text=text, quick_meal=meal, keep_add_open=True)


@router.post("/diary/quick")
def quick_entry(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """解析一句输入。全部由规则解析且唯一匹配食物库时直接保存；否则显示待确认的草稿。"""
    day = _form_day(form)
    meal = text_field(form, "meal")
    text = text_field(form, "text")[:1000]
    if meal not in MEAL_LABELS:
        return _render_day(request, db, day, error="餐次无效", quick_text=text, keep_add_open=True)
    draft = quick_service.build_draft(db, text)
    if draft.error and not draft.items:
        return _render_day(request, db, day, error=draft.error, quick_text=text, quick_meal=meal, keep_add_open=True)
    if draft.deterministic:
        try:
            saved = quick_service.save_deterministic(db, draft, day, meal)
        except DiaryError as exc:
            db.rollback()
            return _render_day(request, db, day, error=str(exc), quick_text=text, quick_meal=meal, keep_add_open=True)
        return _render_day(request, db, day, notice=f"已添加 {saved} 条到{MEAL_LABELS[meal]}", quick_meal=meal)
    return _render_day(request, db, day, draft=draft, quick_text=text, quick_meal=meal, keep_add_open=True)


@router.post("/diary/quick/confirm")
def quick_confirm(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    day = _form_day(form)
    meal = text_field(form, "meal")
    text = text_field(form, "text")
    if meal not in MEAL_LABELS:
        draft = quick_service.draft_from_form(db, form)
        draft.error = "请选择餐次"
        return _render_day(request, db, day, draft=draft, quick_text=text, keep_add_open=True)
    saved, draft = quick_service.confirm(db, form, day, meal)
    if draft is not None:
        return _render_day(request, db, day, draft=draft, quick_text=text, quick_meal=meal, keep_add_open=True)
    return _render_day(request, db, day, notice=f"已添加 {saved} 条到{MEAL_LABELS[meal]}", quick_meal=meal)


@router.post("/diary/quick/estimate")
def quick_estimate(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """候选都不对时：把这一项改成"新食物"，并取 AI 估算。只返回这一项的卡片。"""
    index_text = text_field(form, "index")
    item = quick_service.item_from_form(db, form, int(index_text)) if index_text.isdigit() else None
    if item is None:
        raise HTTPException(status_code=400, detail="条目无效")
    item.kind, item.candidates, item.chosen_id, item.new = "new", [], "", {}
    quick_service.fill_estimates(db, [item])
    return render(request, "partials/quick_item.html", item=item, max_grams=MAX_GRAMS)


@router.post("/diary/entries")
def add_entry(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    day = _form_day(form)
    meal = text_field(form, "meal")
    try:
        food = _form_food(db, form)
        grams = parse_float(form.get("grams"), "克数", min_value=0.1, max_value=MAX_GRAMS, required=True)
        diary_service.add_entry(db, day, meal, food, grams)
    except (FormError, DiaryError) as exc:
        db.rollback()
        return _render_day(request, db, day, error=f"{MEAL_LABELS.get(meal, '')}：{exc}",
                           add_tab="one", quick_meal=meal if meal in MEAL_LABELS else _default_meal(),
                           keep_add_open=True)
    # 添加成功后停在「逐条添加」、保持选的餐次，并把光标放回搜索框，方便连续录入
    return _render_day(request, db, day, add_tab="one", focus_add=True, quick_meal=meal,
                       added_toast=f"已添加到{MEAL_LABELS[meal]}")


@router.post("/diary/entries/{entry_id}")
def update_entry(request: Request, entry_id: int, form: FormData = Depends(form_data),
                 db: Session = Depends(get_db)):
    """改克数（表单带 grams）或更换食物（表单带 food_id）。"""
    entry = _get_entry(db, entry_id)
    day = entry.local_date
    try:
        grams = None
        if "grams" in form:
            grams = parse_float(form.get("grams"), "克数", min_value=0.1, max_value=MAX_GRAMS, required=True)
        food = _form_food(db, form) if "food_id" in form else None
        diary_service.update_entry(db, entry, grams=grams, food=food)
    except (FormError, DiaryError) as exc:
        db.rollback()
        return _render_day(request, db, day, error=f"「{entry.food_name}」：{exc}")
    return _render_day(request, db, day)


@router.post("/diary/entries/{entry_id}/move")
def move_entry(request: Request, entry_id: int, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """把一条记录移到同一天的另一餐（拖动或「移到…」菜单）。"""
    entry = _get_entry(db, entry_id)
    day = entry.local_date
    meal = text_field(form, "meal")
    try:
        moved = diary_service.move_entry(db, entry, meal)
    except DiaryError as exc:
        db.rollback()
        return _render_day(request, db, day, error=str(exc))
    if not moved:
        return _render_day(request, db, day)
    return _render_day(request, db, day, notice=f"已把「{entry.food_name}」移到{MEAL_LABELS[meal]}")


@router.post("/diary/entries/{entry_id}/delete")
def delete_entry(request: Request, entry_id: int, db: Session = Depends(get_db)):
    entry = _get_entry(db, entry_id)
    day = entry.local_date
    snapshot = {
        "local_date": day.isoformat(),
        "meal": entry.meal,
        "food_id": entry.food_id,
        "food_name": entry.food_name,
        "grams": entry.grams,
        "kcal": entry.kcal,
        "protein": entry.protein,
        "fat": entry.fat,
        "carbs": entry.carbs,
        "fiber": entry.fiber,
        "sugar": entry.sugar,
        "sodium_mg": entry.sodium_mg,
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
        "external_ref": entry.external_ref,
    }
    diary_service.delete_entry(db, entry)
    token = undo_store.put("meal_entry", snapshot)
    resp = _render_day(request, db, day)
    resp.headers["HX-Trigger"] = undo_store.trigger_header(
        f"已删除 {snapshot['food_name']} {fmt_num(snapshot['grams'])} g",
        token,
    )
    return resp


@router.post("/diary/copy")
def copy_meal(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """把昨天的某一餐复制到这一天。"""
    day = _form_day(form)
    meal = text_field(form, "meal")
    try:
        created = diary_service.copy_meal_entries(db, day - timedelta(days=1), day, meal)
    except DiaryError as exc:
        db.rollback()
        return _render_day(request, db, day, error=str(exc))
    label = MEAL_LABELS[meal]
    copied = len(created)
    if copied == 0:
        return _render_day(request, db, day, error=f"昨天的{label}没有记录")
    token = undo_store.put("meal_copy", {"entry_ids": [e.id for e in created], "local_date": day.isoformat()})
    resp = _render_day(request, db, day, notice=f"已复制昨天{label}的 {copied} 条记录")
    resp.headers["HX-Trigger"] = undo_store.trigger_header(f"已复制前一天{label} {copied} 条", token)
    return resp
