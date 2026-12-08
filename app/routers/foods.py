"""食物库与自制菜谱页面。"""

from __future__ import annotations

import secrets
import threading
import time
from urllib.parse import quote, urlencode

from app.web import APIRouter, Depends, HTTPException, JSONResponse, RedirectResponse, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile

from app.core.label import LabelScanError, convert_label_to_per100
from app.core.recipe import raw_weight, recipe_totals
from app.db import get_db
from app.forms import (
    FormError,
    drink_water_pct_from_form,
    form_data,
    kcal_hint,
    parse_choice,
    parse_float,
    per100_from_form,
    text_field,
)
from app.llm import tasks as llm_tasks
from app.llm.client import LLMError, friendly_error
from app.models import Food, Recipe
from app.services import diary as diary_service
from app.services import foods as food_service
from app.services.diary import MAX_GRAMS, MEAL_LABELS, MEALS, DiaryError
from app.services.foods import (
    CATEGORIES,
    SOURCE_LABELS,
    STATE_LABELS,
    Created,
    FoodData,
    FoodQuery,
    FoodError,
    RecipeData,
    RecipeLine,
    display_name,
)
from app.templating import fmt_num, render
from app.timeutil import parse_date, today_local

router = APIRouter()


def _get_food(db: Session, food_id: int) -> Food:
    food = db.get(Food, food_id)
    if food is None:
        raise HTTPException(status_code=404, detail="食物不存在")
    return food


def _get_recipe(db: Session, recipe_id: int) -> Recipe:
    recipe = db.get(Recipe, recipe_id)
    if recipe is None:
        raise HTTPException(status_code=404, detail="菜谱不存在")
    return recipe


def _name_from_form(form: FormData) -> str:
    name = text_field(form, "name")
    if not name:
        raise FormError("请填写名称")
    if len(name) > 100:
        raise FormError("名称不能超过 100 个字")
    return name


# ---------- 食物库表格与搜索 ----------

def _food_query(request: Request) -> FoodQuery:
    p = request.query_params
    sort = p.get("sort", "use")
    sort = sort if sort in food_service.SORTS else "use"
    page = p.get("page", "1")
    return FoodQuery(
        q=p.get("q", "").strip()[:100],
        category=p.get("category", "") if p.get("category", "") in (*CATEGORIES, "none") else "",
        source=p.get("source", "") if p.get("source", "") in SOURCE_LABELS else "",
        favorite=p.get("favorite") == "1",
        inactive=p.get("inactive") == "1",
        sort=sort,
        # 名称默认正序，其余默认倒序（大的、多的、近的在前）
        desc=(p.get("dir") or ("asc" if sort == "name" else "desc")) == "desc",
        page=int(page) if page.isdigit() else 1,
    )


def _table_ctx(db: Session, fq: FoodQuery, **extra) -> dict:
    return {
        "fq": fq,
        "result": food_service.list_foods(db, fq),
        "sorts": food_service.SORTS,
        "bulk_actions": food_service.BULK_ACTIONS,
        "qs": lambda **kw: urlencode(fq.params(**kw)),
        **extra,
    }


@router.get("/foods")
def foods_page(request: Request, db: Session = Depends(get_db)):
    fq = _food_query(request)
    return render(request, "foods.html", total=food_service.count_foods(db),
                  inactive_total=food_service.count_foods(db, active=False),
                  uncategorized_count=food_service.count_uncategorized(db),
                  llm_ready=llm_tasks.load_llm(db).configured,
                  notice=request.query_params.get("notice"), **_table_ctx(db, fq))


@router.get("/foods/table")
def foods_table(request: Request, db: Session = Depends(get_db)):
    """筛选、排序、翻页时只刷新表格（地址栏同步更新，刷新页面不丢条件）。"""
    fq = _food_query(request)
    response = render(request, "partials/food_table.html", oob=True, **_table_ctx(db, fq))
    params = urlencode(fq.params())
    response.headers["HX-Push-Url"] = "/foods" + (f"?{params}" if params else "")
    return response


@router.get("/foods/pick")
def foods_pick(request: Request, q: str = "", exclude: int | None = None, db: Session = Depends(get_db)):
    """食物选择器的搜索结果（只含启用中的食物，收藏的排最前）。q 为空时列出最常用的食物。"""
    foods = [f for f in food_service.search_foods(db, q, limit=13, favorites_first=True) if f.id != exclude][:12]
    return render(request, "partials/food_picker_results.html", q=q.strip(), foods=foods)


@router.post("/foods/bulk")
def foods_bulk(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    ids = [int(v) for v in form.getlist("ids") if str(v).isdigit()]
    action = text_field(form, "action")
    back = text_field(form, "back")
    back = back if back.startswith("/foods") else "/foods"
    try:
        changed, skipped = food_service.bulk_update(db, ids, action, text_field(form, "category"))
    except FoodError as exc:
        db.rollback()
        notice = str(exc)
    else:
        notice = f"已{food_service.BULK_ACTIONS[action]} {changed} 个食物"
        if skipped:
            notice += f"；{len(skipped)} 个因已有启用中的同名食物没有启用：" + "、".join(skipped[:5])
    sep = "&" if "?" in back else "?"
    return RedirectResponse(back + sep + "notice=" + quote(notice), status_code=303)


# ---------- AI 批量建议分类 ----------

def _categorize_groups(foods: list[Food], suggestions: dict[str, str], fallbacks: dict[str, str]) -> dict:
    """按建议分类分组（CATEGORIES 顺序，最后放未匹配的），方便预览页一眼扫过。"""
    buckets: dict[str, list[dict]] = {cat: [] for cat in CATEGORIES}
    buckets[""] = []
    matched = fallback_count = unmatched = 0
    for food in foods:
        suggested = suggestions.get(food.name, "")
        if suggested not in CATEGORIES:
            suggested = ""
        is_fallback = food.name in fallbacks and suggested == "其他"
        if suggested:
            matched += 1
        else:
            unmatched += 1
        if is_fallback:
            fallback_count += 1
        buckets[suggested].append({
            "food": food,
            "suggested": suggested,
            "fallback": is_fallback,
            "fallback_raw": fallbacks.get(food.name, "") if is_fallback else "",
            "unmatched": not suggested,
        })
    groups = []
    summary = []
    for cat in CATEGORIES:
        if buckets[cat]:
            groups.append({"category": cat, "label": cat, "rows": buckets[cat]})
            summary.append((cat, len(buckets[cat])))
    if buckets[""]:
        groups.append({"category": "", "label": "未匹配（请手动选择）", "rows": buckets[""]})
    return {
        "groups": groups,
        "summary": summary,
        "total": len(foods),
        "matched_count": matched,
        "fallback_count": fallback_count,
        "unmatched_count": unmatched,
        "checked_count": matched,
    }


@router.get("/foods/categorize")
def foods_categorize_page(request: Request, db: Session = Depends(get_db)):
    return render(
        request, "food_categorize.html",
        uncategorized_count=food_service.count_uncategorized(db),
        llm_ready=llm_tasks.load_llm(db).configured,
    )


@router.post("/foods/categorize/suggest")
def foods_categorize_suggest(request: Request, db: Session = Depends(get_db)):
    foods = food_service.list_uncategorized(db)
    if not foods:
        return render(request, "partials/food_categorize_result.html", empty=True)
    if not llm_tasks.load_llm(db).configured:
        return render(
            request, "partials/food_categorize_result.html",
            error="尚未配置 AI 模型，请先在设置里配置 AI 模型。", unconfigured=True, uncategorized_count=len(foods),
        )
    fallbacks: dict[str, str] = {}
    try:
        suggestions = llm_tasks.suggest_categories(db, [f.name for f in foods], fallbacks=fallbacks)
    except Exception as exc:  # noqa: BLE001
        return render(
            request, "partials/food_categorize_result.html",
            error=friendly_error(exc), uncategorized_count=len(foods),
        )
    ctx = _categorize_groups(foods, suggestions, fallbacks)
    return render(request, "partials/food_categorize_result.html", **ctx)


@router.post("/foods/categorize/apply")
def foods_categorize_apply(form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    mapping: dict[int, str] = {}
    for raw_id in form.getlist("ids"):
        if not str(raw_id).isdigit():
            continue
        fid = int(raw_id)
        cat = text_field(form, f"cat_{fid}")
        if cat in CATEGORIES:
            mapping[fid] = cat
    updated = food_service.apply_suggested_categories(db, mapping)
    return RedirectResponse("/foods?notice=" + quote(f"已为 {updated} 个食物设置分类"), status_code=303)


@router.post("/foods/{food_id}/favorite")
def food_favorite(request: Request, food_id: int, db: Session = Depends(get_db)):
    """收藏 / 取消收藏，返回新的星标按钮。"""
    food = _get_food(db, food_id)
    food.favorite = not food.favorite
    db.commit()
    return render(request, "partials/food_star.html", f=food)


# ---------- 新建 / 编辑食物 ----------

FORM_KEYS = ("name", "aliases", "state", "kcal", "protein", "fat", "carbs", "fiber", "sugar", "sodium_mg",
             "note", "category", "is_drink", "drink_water_pct")


def _food_form_values(form: FormData) -> dict:
    values = {k: text_field(form, k) for k in FORM_KEYS}
    values["portions"] = [
        (lbl, g) for lbl, g in zip(form.getlist("portion_label"), form.getlist("portion_grams"))
        if str(lbl).strip() or str(g).strip()
    ]
    return values


def _portions_from_form(form: FormData) -> list[tuple[str, float]]:
    """常用份量：名称和克数都空的行忽略；只填了一半的报错。"""
    result = []
    for label, grams in zip(form.getlist("portion_label"), form.getlist("portion_grams")):
        label, grams = str(label).strip(), str(grams).strip()
        if not label and not grams:
            continue
        if not label:
            raise FormError("常用份量要写名称，如「1 个」")
        if len(label) > 30:
            raise FormError("常用份量的名称不能超过 30 个字")
        value = parse_float(grams, f"「{label}」的克数", min_value=0.1, max_value=5000, required=True)
        result.append((label, value))
    if len(result) > food_service.MAX_PORTIONS:
        raise FormError(f"常用份量最多 {food_service.MAX_PORTIONS} 个")
    return result


def _food_data(form: FormData, *, source: str) -> FoodData:
    name = _name_from_form(form)
    state = parse_choice(form.get("state"), "状态", STATE_LABELS, required=True)
    category = text_field(form, "category")
    return FoodData(
        name=name, state=state, per100=per100_from_form(form),
        aliases=[text_field(form, "aliases")], source=source, note=text_field(form, "note")[:2000],
        category=category if category in CATEGORIES else None,
        drink_water_pct=drink_water_pct_from_form(form),
        portions=_portions_from_form(form),
    )


ALLOWED_LABEL_MIME = frozenset({"image/jpeg", "image/png", "image/webp"})
MAX_LABEL_BYTES = 4 * 1024 * 1024
_SCAN_TTL_SECONDS = 600.0
_SCAN_CACHE_MAX = 20
_SCAN_CACHE: dict[str, tuple[float, dict]] = {}
_SCAN_CACHE_LOCK = threading.Lock()


def _is_fetch_request(request: Request) -> bool:
    if request.headers.get("x-requested-with", "").lower() == "fetch":
        return True
    accept = (request.headers.get("accept") or "").lower()
    return "application/json" in accept and "text/html" not in accept


def _looks_like_allowed_image(data: bytes) -> bool:
    if data.startswith(b"\xff\xd8\xff"):
        return True
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def _store_scan_payload(payload: dict) -> str:
    now = time.monotonic()
    token = secrets.token_urlsafe(16)
    with _SCAN_CACHE_LOCK:
        expired = [k for k, (ts, _) in _SCAN_CACHE.items() if now - ts > _SCAN_TTL_SECONDS]
        for k in expired:
            _SCAN_CACHE.pop(k, None)
        while len(_SCAN_CACHE) >= _SCAN_CACHE_MAX:
            oldest = min(_SCAN_CACHE.items(), key=lambda item: item[1][0])[0]
            _SCAN_CACHE.pop(oldest, None)
        _SCAN_CACHE[token] = (now, payload)
    return token


def _load_scan_payload(token: str) -> dict | None:
    if not token:
        return None
    now = time.monotonic()
    with _SCAN_CACHE_LOCK:
        entry = _SCAN_CACHE.get(token)
        if entry is None:
            return None
        ts, payload = entry
        if now - ts > _SCAN_TTL_SECONDS:
            _SCAN_CACHE.pop(token, None)
            return None
        return dict(payload)


def _clean_label_date(raw: str) -> str:
    parsed = parse_date((raw or "").strip())
    return parsed.isoformat() if parsed is not None else ""


def _label_diary_redirect(log_day, msg: str) -> str:
    params: dict[str, str] = {}
    if log_day != today_local():
        params["date"] = log_day.isoformat()
    params["notice"] = msg
    return "/diary?" + urlencode(params)


def _label_scan_ctx(
    db: Session,
    *,
    v: dict,
    meal: str,
    source_from: str,
    label_date: str = "",
    grams: str = "",
    hints: list[str] | None = None,
    notes: str = "",
    dup_food: Food | None = None,
    notice: str | None = None,
    error: str | None = None,
    ai_estimated: bool = True,
) -> dict:
    chosen_meal = meal if meal in MEAL_LABELS else diary_service.default_meal()
    return {
        "food": None,
        "v": v,
        "ai_estimated": ai_estimated,
        "llm_ready": llm_tasks.load_llm(db).configured,
        "label_scan": True,
        "label_meal": chosen_meal,
        "label_date": _clean_label_date(label_date),
        "label_from": source_from,
        "label_grams": grams,
        "label_hints": list(hints or ()),
        "label_notes": notes,
        "dup_food": dup_food,
        "meals": MEALS,
        "max_grams": MAX_GRAMS,
        "notice": notice,
        "error": error,
    }


def _label_meta_from_form(form: FormData) -> dict:
    meal = text_field(form, "label_meal")
    return {
        "label_scan": bool(form.get("label_scan")),
        "label_meal": meal if meal in MEAL_LABELS else diary_service.default_meal(),
        "label_date": _clean_label_date(text_field(form, "label_date")),
        "label_from": text_field(form, "label_from"),
        "label_grams": text_field(form, "label_grams"),
        "label_hints": [str(x).strip() for x in form.getlist("label_hint") if str(x).strip()],
        "label_notes": text_field(form, "label_notes"),
        "meals": MEALS,
        "max_grams": MAX_GRAMS,
    }


@router.get("/foods/new")
def food_new(request: Request, name: str = "", scan: str = "", db: Session = Depends(get_db)):
    if scan:
        payload = _load_scan_payload(scan)
        if payload is not None:
            v = dict(payload["v"])
            dup = food_service.find_active_by_name(db, v.get("name", ""), v.get("state") or "na")
            return render(
                request,
                "food_form.html",
                **_label_scan_ctx(
                    db,
                    v=v,
                    meal=payload["meal"],
                    source_from=payload["source_from"],
                    label_date=payload.get("label_date", ""),
                    hints=payload["hints"],
                    notes=payload["notes"],
                    dup_food=dup,
                    notice="以下数值由 AI 从标签识别，核对后保存",
                ),
            )
    return render(
        request, "food_form.html",
        food=None,
        v={"name": name.strip(), "state": "na", "portions": []},
        llm_ready=llm_tasks.load_llm(db).configured,
    )


@router.post("/foods/label/scan")
async def food_label_scan(
    request: Request,
    form: FormData = Depends(form_data),
    db: Session = Depends(get_db),
):
    """拍照/上传营养成分表，调多模态 LLM 识别并用代码换算成每 100g 后回填表单，不直接写库、不落盘。"""
    wants_json = _is_fetch_request(request)
    meal_raw = text_field(form, "meal")
    meal = meal_raw if meal_raw in MEAL_LABELS else diary_service.default_meal()
    source_from = text_field(form, "from")
    label_date = _clean_label_date(text_field(form, "date"))

    def reject(msg: str, status_code: int = 400):
        if wants_json:
            return JSONResponse({"ok": False, "error": msg}, status_code=status_code)
        return render(
            request,
            "food_form.html",
            status_code=status_code,
            food=None,
            v={"name": "", "state": "na", "portions": []},
            error=msg,
            llm_ready=llm_tasks.load_llm(db).configured,
        )

    upload = form.get("image")
    if not isinstance(upload, UploadFile):
        return reject("请先选择要识别的标签照片", status_code=400)

    content_type = (upload.content_type or "").split(";", 1)[0].strip().lower()
    if content_type not in ALLOWED_LABEL_MIME:
        await upload.close()
        return reject("只支持 JPG、PNG 或 WebP 格式的图片", status_code=400)

    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = await upload.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_LABEL_BYTES:
                return reject("图片过大（最大支持 4 MB），请压缩或重新拍摄", status_code=400)
            chunks.append(chunk)
    finally:
        await upload.close()

    if total == 0:
        return reject("上传的图片为空", status_code=400)

    image_bytes = b"".join(chunks)
    if not _looks_like_allowed_image(image_bytes):
        return reject("文件内容不是有效的 JPG、PNG 或 WebP 图片", status_code=400)

    try:
        scan_result = await run_in_threadpool(llm_tasks.scan_nutrition_label, db, image_bytes)
        per100 = convert_label_to_per100(scan_result)
    except (LLMError, LabelScanError) as exc:
        return reject(str(exc), status_code=422 if wants_json else 200)
    finally:
        del image_bytes, chunks

    v = {
        "name": per100.name_guess,
        "aliases": "",
        "state": "na",
        "kcal": per100.kcal,
        "protein": per100.protein,
        "fat": per100.fat,
        "carbs": per100.carbs,
        "fiber": per100.fiber,
        "sugar": per100.sugar,
        "sodium_mg": per100.sodium_mg,
        "note": "",
        "category": "",
        "is_drink": "",
        "drink_water_pct": "",
        "portions": [],
    }

    if wants_json:
        token = _store_scan_payload({
            "v": v,
            "meal": meal,
            "source_from": source_from,
            "label_date": label_date,
            "hints": list(per100.hints),
            "notes": per100.notes,
        })
        return JSONResponse({"ok": True, "redirect": f"/foods/new?scan={token}"})

    dup = food_service.find_active_by_name(db, v["name"], "na") if v["name"] else None
    return render(
        request,
        "food_form.html",
        **_label_scan_ctx(
            db,
            v=v,
            meal=meal,
            source_from=source_from,
            label_date=label_date,
            hints=list(per100.hints),
            notes=per100.notes,
            dup_food=dup,
            notice="以下数值由 AI 从标签识别，核对后保存",
        ),
    )


@router.post("/foods/new/estimate")
def food_new_estimate(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """新建食物：按当前填写的名称和状态让 AI 估算每 100g 营养值、钠、饮品比例和分类，回填表单，不保存。"""
    v = _food_form_values(form)
    if v["state"] not in STATE_LABELS:
        v["state"] = "na"
    llm_ready = llm_tasks.load_llm(db).configured
    prev_ai = bool(form.get("ai_estimated"))
    name = v["name"]
    if not name:
        return render(
            request, "food_form.html",
            food=None, v=v, error="请先填写名称", ai_estimated=prev_ai, llm_ready=llm_ready,
        )
    state_hint = v["state"] if v["state"] in ("raw", "cooked") else "unknown"
    try:
        estimates = llm_tasks.estimate_foods(db, [(name, state_hint)])
        estimate = estimates[0] if estimates else None
    except Exception as exc:  # noqa: BLE001
        return render(
            request, "food_form.html",
            food=None, v=v, error=f"AI 估算失败：{friendly_error(exc)}",
            ai_estimated=prev_ai, llm_ready=llm_ready,
        )
    if estimate is None:
        return render(
            request, "food_form.html",
            food=None, v=v, error="AI 没有给出这个食物的估算。",
            ai_estimated=prev_ai, llm_ready=llm_ready,
        )
    v.update({
        "kcal": estimate.kcal,
        "protein": estimate.protein,
        "fat": estimate.fat,
        "carbs": estimate.carbs,
        "fiber": estimate.fiber,
        "sugar": estimate.sugar,
        "sodium_mg": estimate.sodium_mg,
    })
    if estimate.category in CATEGORIES:
        v["category"] = estimate.category
    if estimate.drink_water_pct is not None:
        v["is_drink"] = "1"
        v["drink_water_pct"] = estimate.drink_water_pct
    else:
        v["is_drink"] = ""
        v["drink_water_pct"] = ""
    return render(
        request, "food_form.html",
        food=None, v=v, ai_estimated=True, llm_ready=llm_ready,
        notice="以下数值由 AI 估算，核对后点「添加到食物库」",
    )


@router.post("/foods")
def food_create(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    created = Created()
    ai = bool(form.get("ai_estimated"))
    meta = _label_meta_from_form(form)
    try:
        data = _food_data(form, source="ai" if ai else "manual")
        label_grams: float | None = None
        if meta["label_scan"]:
            label_grams = parse_float(meta["label_grams"], "同时记录的克数", min_value=0.1, max_value=MAX_GRAMS)
            dup = food_service.find_active_by_name(db, data.name, data.state)
            if dup is not None:
                return render(
                    request,
                    "food_form.html",
                    food=None,
                    v=_food_form_values(form),
                    error=f"库里已有「{display_name(dup.name, dup.state)}」，请点击上方「用识别结果更新它」，或换一个名称。",
                    ai_estimated=ai,
                    llm_ready=llm_tasks.load_llm(db).configured,
                    dup_food=dup,
                    **meta,
                )
        food = food_service.create_food(db, data, created=created)
        log_day = parse_date(meta["label_date"]) or today_local()
        if meta["label_scan"] and label_grams is not None:
            diary_service.add_entry(db, log_day, meta["label_meal"], food, label_grams)
    except (FormError, FoodError, DiaryError) as exc:
        db.rollback()
        extra = meta if meta["label_scan"] else {}
        return render(
            request, "food_form.html",
            food=None, v=_food_form_values(form), error=str(exc),
            ai_estimated=ai, llm_ready=llm_tasks.load_llm(db).configured,
            **extra,
        )
    if meta["label_scan"]:
        meal_label = MEAL_LABELS[meta["label_meal"]]
        food_title = display_name(food.name, food.state)
        if meta["label_from"] == "diary":
            if label_grams is not None:
                msg = f"已加到{meal_label}：{food_title} {fmt_num(label_grams)}g"
            else:
                msg = f"已添加到食物库：{food_title}"
            return RedirectResponse(_label_diary_redirect(log_day, msg), status_code=303)
        notice = _created_notice(food, created)
        if label_grams is not None:
            notice += f"；已加到{meal_label}：{food_title} {fmt_num(label_grams)}g"
        return RedirectResponse(f"/foods/{food.id}?notice=" + quote(notice), status_code=303)
    return RedirectResponse(f"/foods/{food.id}?notice=" + quote(_created_notice(food, created)), status_code=303)


def _created_notice(food: Food, created: Created) -> str:
    notice = "已添加到食物库"
    if created.renamed_from:
        notice += f"。食物库里已有「{created.renamed_from}」，这个存为「{food.name}」"
    if created.displaced:
        notice += "。同名的已停用食物已改名：" + "、".join(created.displaced)
    return notice


def _edit_context(db: Session, food: Food, **extra) -> dict:
    return {
        "food": food,
        "v": {
            "name": food.name, "aliases": food.alias_text, "state": food.state,
            "kcal": food.kcal, "protein": food.protein, "fat": food.fat, "carbs": food.carbs,
            "fiber": food.fiber, "sugar": food.sugar, "sodium_mg": food.sodium_mg, "note": food.note,
            "category": food.category or "",
            "is_drink": "1" if food.drink_water_pct is not None else "",
            "drink_water_pct": food.drink_water_pct,
            "portions": [(p.label, f"{p.grams:g}") for p in food.portions],
        },
        "entry_count": food_service.count_entries_using(db, food),
        "hint": kcal_hint(food.per100),
        **extra,
    }


@router.get("/foods/{food_id}")
def food_edit(request: Request, food_id: int, db: Session = Depends(get_db)):
    food = _get_food(db, food_id)
    if food.recipe is not None:
        target = f"/recipes/{food.recipe.id}"
        if request.query_params.get("notice"):
            target += "?notice=" + quote(request.query_params["notice"])
        return RedirectResponse(target, status_code=303)
    return render(request, "food_form.html", **_edit_context(db, food, notice=request.query_params.get("notice")))


def _same_per100(a, b) -> bool:
    """表单显示的数值保留了 2 位小数，按显示精度比较，只改分类或别名时不算改了营养值。"""
    def close(x, y, digits=2):
        if x is None or y is None:
            return x is None and y is None
        return round(x, digits) == round(y, digits)
    return all(close(getattr(a, k), getattr(b, k)) for k in ("kcal", "protein", "fat", "carbs", "fiber", "sugar"))         and close(a.sodium_mg, b.sodium_mg, 1)


def _source_after_edit(food: Food, form: FormData, per100) -> str:
    """保存后的来源标记：
    - 刚用"AI 重新估算"填入的数值 → AI 估算
    - AI 估算的条目：勾选"已核对"后改为手动录入
    - 食卡卡导入的条目：改了营养值（如照配料表填）→ 手动录入；只改分类、别名等 → 仍是食卡卡
    """
    if form.get("ai_estimated"):
        return "ai"
    if food.source == "ai":
        return "manual" if form.get("verified") else "ai"
    if food.source == "shikaka":
        return "shikaka" if _same_per100(per100, food.per100) else "manual"
    return "manual"


@router.post("/foods/{food_id}")
def food_update(request: Request, food_id: int, form: FormData = Depends(form_data),
                db: Session = Depends(get_db)):
    food = _get_food(db, food_id)
    if food.recipe is not None:
        raise HTTPException(status_code=400, detail="自制菜谱请在菜谱页面修改")
    meta = _label_meta_from_form(form)
    try:
        data = _food_data(form, source="manual")
        data.source = _source_after_edit(food, form, data.per100)
        label_grams: float | None = None
        if meta["label_scan"]:
            label_grams = parse_float(meta["label_grams"], "同时记录的克数", min_value=0.1, max_value=MAX_GRAMS)
        updated = food_service.update_food(db, food, data, recalc_history=bool(form.get("recalc_history")))
        log_day = parse_date(meta["label_date"]) or today_local()
        if meta["label_scan"] and label_grams is not None:
            diary_service.add_entry(db, log_day, meta["label_meal"], food, label_grams)
    except (FormError, FoodError, DiaryError) as exc:
        db.rollback()
        ctx = _edit_context(db, food, error=str(exc))
        ctx["v"] = _food_form_values(form)
        ctx["ai_estimated"] = bool(form.get("ai_estimated"))
        if meta["label_scan"]:
            ctx.update(meta)
        return render(request, "food_form.html", **ctx)
    notice = "已保存" + (f"，并更新了 {updated} 条历史记录" if form.get("recalc_history") else "")
    if meta["label_scan"]:
        meal_label = MEAL_LABELS[meta["label_meal"]]
        food_title = display_name(food.name, food.state)
        if meta["label_from"] == "diary":
            if label_grams is not None:
                msg = f"已加到{meal_label}：{food_title} {fmt_num(label_grams)}g"
            else:
                msg = f"已更新「{food_title}」"
            return RedirectResponse(_label_diary_redirect(log_day, msg), status_code=303)
        if label_grams is not None:
            notice += f"；已加到{meal_label}：{food_title} {fmt_num(label_grams)}g"
    return render(request, "food_form.html", **_edit_context(db, food, notice=notice))


@router.post("/foods/{food_id}/label-prefill")
def food_label_prefill(
    request: Request,
    food_id: int,
    form: FormData = Depends(form_data),
    db: Session = Depends(get_db),
):
    """拍标签遇到重名食物，用户点「用识别结果更新它」：进入该食物编辑页并预填识别出的营养值，不直接保存。"""
    food = _get_food(db, food_id)
    if food.recipe is not None:
        return RedirectResponse(
            f"/recipes/{food.recipe.id}?notice=" + quote("这是自制菜谱，数值按原料自动计算，无法直接覆盖。"),
            status_code=303,
        )
    ctx = _edit_context(db, food)
    for key in ("kcal", "protein", "fat", "carbs", "fiber", "sugar", "sodium_mg"):
        raw = text_field(form, key)
        if raw != "":
            ctx["v"][key] = raw
    meta = _label_meta_from_form(form)
    meta["label_scan"] = True
    ctx.update(
        ai_estimated=True,
        estimate_old=food.per100,
        notice="以下数值由 AI 从标签识别，核对后保存",
        **meta,
    )
    return render(request, "food_form.html", **ctx)


@router.post("/foods/{food_id}/estimate")
def food_estimate(request: Request, food_id: int, db: Session = Depends(get_db)):
    """AI 重新估算：把估算结果填进表单，**不保存**——核对后点保存才更新，来源随之改为 AI 估算。"""
    food = _get_food(db, food_id)
    try:
        estimate = llm_tasks.estimate_foods(db, [(food.name, food.state if food.state != "na" else "unknown")])[0]
    except LLMError as exc:
        return render(request, "food_form.html", **_edit_context(db, food, error=f"AI 估算失败：{exc}"))
    if estimate is None:
        return render(request, "food_form.html", **_edit_context(db, food, error="AI 没有给出这个食物的估算。"))
    ctx = _edit_context(db, food)
    ctx["v"].update({
        "state": estimate.state if food.state == "na" else food.state,
        "kcal": estimate.kcal, "protein": estimate.protein, "fat": estimate.fat, "carbs": estimate.carbs,
        "fiber": estimate.fiber, "sugar": estimate.sugar, "sodium_mg": estimate.sodium_mg,
        "note": ("AI 估算：" + estimate.basis.strip())[:500],
        "category": ctx["v"]["category"] or (estimate.category or ""),
    })
    if estimate.drink_water_pct is not None:
        ctx["v"]["is_drink"] = "1"
        ctx["v"]["drink_water_pct"] = estimate.drink_water_pct
    old = food.per100
    ctx.update(
        ai_estimated=True,
        estimate_old=old,
        notice="AI 估算的数值已填入下面的表单，尚未保存。核对、修改后点「保存」才会更新这个食物，来源改为「AI 估算」。",
    )
    return render(request, "food_form.html", **ctx)


@router.post("/foods/{food_id}/active")
def food_set_active(food_id: int, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    food = _get_food(db, food_id)
    active = text_field(form, "active") == "1"
    try:
        food_service.set_active(db, food, active)
        notice = "已重新启用" if active else "已停用：搜索和快速录入里不再出现它，历史记录不变"
    except FoodError as exc:
        db.rollback()
        notice = str(exc)
    return RedirectResponse(f"/foods/{food.id}?notice=" + quote(notice), status_code=303)


@router.post("/foods/{food_id}/delete")
def food_delete(food_id: int, db: Session = Depends(get_db)):
    food = _get_food(db, food_id)
    name = display_name(food.name, food.state)
    try:
        food_service.delete_food(db, food)
    except FoodError as exc:
        db.rollback()
        return RedirectResponse(f"/foods/{food.id}?notice=" + quote(str(exc)), status_code=303)
    return RedirectResponse("/foods?notice=" + quote(f"已删除「{name}」"), status_code=303)


@router.post("/foods/{food_id}/merge")
def food_merge(request: Request, food_id: int, form: FormData = Depends(form_data),
               db: Session = Depends(get_db)):
    source = _get_food(db, food_id)
    target_id = text_field(form, "food_id")
    try:
        if not target_id.isdigit():
            raise FoodError("请先从搜索结果里选择要合并到的食物")
        target = db.get(Food, int(target_id))
        if target is None:
            raise FoodError("要合并到的食物不存在")
        source_name = display_name(source.name, source.state)
        food_service.merge_foods(db, source, target)
    except FoodError as exc:
        db.rollback()
        return render(request, "food_form.html", **_edit_context(db, source, error=str(exc)))
    return RedirectResponse(
        f"/foods/{target.id}?notice=" + quote(f"已把「{source_name}」合并进来"), status_code=303,
    )


# ---------- 自制菜谱 ----------

EMPTY_ROWS = 3


def _blank_rows(count: int = EMPTY_ROWS) -> list[dict]:
    return [{"food_id": "", "snapshot_id": "", "label": "", "grams": ""} for _ in range(count)]


def _rows_from_recipe(db: Session, recipe: Recipe) -> list[dict]:
    rows = []
    for item in recipe.items:
        food = db.get(Food, item.food_id) if item.food_id else None
        rows.append({
            "food_id": str(food.id) if food else "",
            "snapshot_id": str(item.id),
            "label": display_name(food.name, food.state) if food else item.food_name,
            "grams": f"{item.grams:g}",
            "orphan": food is None,
        })
    return rows


def _parse_recipe_form(db: Session, form: FormData, recipe: Recipe | None) -> tuple[list[dict], list[RecipeLine]]:
    """解析原料行。返回 (用于重新显示的行, 解析出的原料)；有问题抛 FormError。"""
    food_ids = form.getlist("item_food_id")
    snapshot_ids = form.getlist("item_snapshot_id")
    grams_list = form.getlist("item_grams")
    labels = form.getlist("q")
    if not (len(food_ids) == len(snapshot_ids) == len(grams_list)):
        raise FormError("表单数据不完整，请刷新页面后重试")

    rows: list[dict] = []
    lines: list[RecipeLine] = []
    errors: list[str] = []
    old_items = {str(item.id): item for item in recipe.items} if recipe else {}

    for index, (fid, sid, grams_raw) in enumerate(zip(food_ids, snapshot_ids, grams_list), start=1):
        typed = labels[index - 1].strip() if index - 1 < len(labels) else ""
        fid, sid, grams_raw = str(fid).strip(), str(sid).strip(), str(grams_raw).strip()
        if not fid and not sid and not grams_raw and not typed:
            continue  # 空行
        row = {"food_id": fid, "snapshot_id": sid, "label": typed, "grams": grams_raw}
        rows.append(row)

        food = db.get(Food, int(fid)) if fid.isdigit() else None
        old = old_items.get(sid)
        if food is not None:
            # 食物还在：用它当前的数值
            name, per100, food_id = display_name(food.name, food.state), food.per100, food.id
            row["label"] = name
        elif old is not None and not fid:
            # 原料食物已从食物库删除：沿用上次保存的快照
            name, per100, food_id = old.food_name, old.per100, None
            row["label"], row["orphan"] = name, True
        else:
            errors.append(f"第 {index} 行：请从搜索结果里选择原料" + (f"（「{typed}」不在食物库里，需要先添加）" if typed else ""))
            continue
        try:
            grams = parse_float(grams_raw, f"第 {index} 行的生重", min_value=0.1, max_value=100000, required=True)
        except FormError as exc:
            errors.append(str(exc))
            continue
        lines.append(RecipeLine(food_id=food_id, food_name=name, grams=grams, per100=per100))

    if errors:
        raise _RowsError("；".join(errors), rows)
    if not lines:
        raise _RowsError("请至少添加一种原料", rows)
    return rows, lines


class _RowsError(FormError):
    def __init__(self, message: str, rows: list[dict]):
        super().__init__(message)
        self.rows = rows


def _recipe_data(db: Session, form: FormData, recipe: Recipe | None) -> tuple[list[dict], RecipeData]:
    rows, lines = _parse_recipe_form(db, form, recipe)
    try:
        name = _name_from_form(form)
        cooked = parse_float(form.get("cooked_weight_g"), "烹饪后总重", min_value=1, max_value=100000, required=True)
    except FormError as exc:
        raise _RowsError(str(exc), rows) from None
    data = RecipeData(name=name, cooked_weight_g=cooked, lines=lines,
                      aliases=[text_field(form, "aliases")], note=text_field(form, "note")[:2000])
    return rows, data


def _recipe_form_values(form: FormData) -> dict:
    return {k: text_field(form, k) for k in ("name", "aliases", "cooked_weight_g", "note")}


def _pad(rows: list[dict]) -> list[dict]:
    return rows + _blank_rows(max(1, EMPTY_ROWS - len(rows)))


@router.get("/recipes/new")
def recipe_new(request: Request):
    return render(request, "recipe_form.html", recipe=None, v={}, rows=_blank_rows())


@router.post("/recipes/preview")
def recipe_preview(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """实时预览：只计算，不保存。"""
    recipe_id = text_field(form, "recipe_id")
    recipe = db.get(Recipe, int(recipe_id)) if recipe_id.isdigit() else None
    try:
        _, lines = _parse_recipe_form(db, form, recipe)
        cooked = parse_float(form.get("cooked_weight_g"), "烹饪后总重", min_value=1, max_value=100000)
    except FormError as exc:
        return render(request, "partials/recipe_preview.html", error=str(exc))
    pairs = [(line.per100, line.grams) for line in lines]
    raw = raw_weight(pairs)
    return render(
        request, "partials/recipe_preview.html",
        lines=lines, raw_weight=raw, cooked=cooked, totals=recipe_totals(pairs),
        per100=food_service.recipe_result(lines, cooked) if cooked else None,
        yield_percent=(cooked / raw * 100.0) if cooked and raw else None,
    )


@router.post("/recipes")
def recipe_create(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    try:
        _, data = _recipe_data(db, form, None)
        created = Created()
        recipe = food_service.create_recipe(db, data, created)
    except (FormError, FoodError) as exc:
        db.rollback()
        rows = exc.rows if isinstance(exc, _RowsError) else _parse_rows_safely(db, form, None)
        return render(request, "recipe_form.html", recipe=None, v=_recipe_form_values(form),
                      rows=_pad(rows), error=str(exc))
    notice = "菜谱已保存到食物库"
    if created.renamed_from:
        notice += f"。食物库里已有「{created.renamed_from}」，这个存为「{recipe.food.name}」"
    return RedirectResponse(f"/recipes/{recipe.id}?notice=" + quote(notice), status_code=303)


def _parse_rows_safely(db: Session, form: FormData, recipe: Recipe | None) -> list[dict]:
    try:
        rows, _ = _parse_recipe_form(db, form, recipe)
        return rows
    except _RowsError as exc:
        return exc.rows
    except FormError:
        return []


def _recipe_edit_context(db: Session, recipe: Recipe, **extra) -> dict:
    food = recipe.food
    return {
        "recipe": recipe,
        "v": {"name": food.name, "aliases": food.alias_text,
              "cooked_weight_g": f"{recipe.cooked_weight_g:g}", "note": food.note},
        "rows": _pad(_rows_from_recipe(db, recipe)),
        "entry_count": food_service.count_entries_using(db, food),
        **extra,
    }


@router.get("/recipes/{recipe_id}")
def recipe_edit(request: Request, recipe_id: int, db: Session = Depends(get_db)):
    recipe = _get_recipe(db, recipe_id)
    return render(request, "recipe_form.html",
                  **_recipe_edit_context(db, recipe, notice=request.query_params.get("notice")))


@router.post("/recipes/{recipe_id}")
def recipe_update(request: Request, recipe_id: int, form: FormData = Depends(form_data),
                  db: Session = Depends(get_db)):
    recipe = _get_recipe(db, recipe_id)
    try:
        _, data = _recipe_data(db, form, recipe)
        updated = food_service.update_recipe(db, recipe, data, recalc_history=bool(form.get("recalc_history")))
    except (FormError, FoodError) as exc:
        db.rollback()
        rows = exc.rows if isinstance(exc, _RowsError) else _parse_rows_safely(db, form, recipe)
        ctx = _recipe_edit_context(db, recipe, error=str(exc))
        ctx.update(v=_recipe_form_values(form), rows=_pad(rows))
        return render(request, "recipe_form.html", **ctx)
    notice = "已保存，并按原料当前数值重新计算" + (f"；更新了 {updated} 条历史记录" if form.get("recalc_history") else "")
    return render(request, "recipe_form.html", **_recipe_edit_context(db, recipe, notice=notice))
