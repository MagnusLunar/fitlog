"""动作库页面：表格（搜索、筛选、排序、批量操作）、新建 / AI 新建、编辑、停用、删除。"""

from __future__ import annotations

from urllib.parse import quote, urlencode

from app.web import APIRouter, Depends, HTTPException, RedirectResponse, Request
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core.progress import MUSCLES, parse_muscles
from app.db import get_db
from app.forms import FormError, form_data, parse_float, text_field
from app.llm import tasks as llm_tasks
from app.llm.client import LLMError
from app.models import Movement
from app.services import movements as mv
from app.services.movements import Created, MovementData, MovementError, MovementQuery
from app.templating import render

router = APIRouter()

FORM_KEYS = ("name", "name_en", "aliases", "body_part", "equipment", "log_type", "intensity", "met", "note")


def _get(db: Session, movement_id: int) -> Movement:
    movement = db.get(Movement, movement_id)
    if movement is None:
        raise HTTPException(status_code=404, detail="动作不存在")
    return movement


def _choices() -> dict:
    return {"muscles": MUSCLES, "body_parts": mv.BODY_PARTS, "equipment_list": mv.EQUIPMENT, "log_types": mv.LOG_TYPES,
            "log_type_hints": mv.LOG_TYPE_HINTS, "intensities": mv.INTENSITIES, "movement_sources": mv.SOURCE_LABELS}


# ---------- 表格 ----------

def _query(request: Request) -> MovementQuery:
    p = request.query_params
    sort = p.get("sort", "use")
    sort = sort if sort in mv.SORTS else "use"
    page = p.get("page", "1")
    return MovementQuery(
        q=p.get("q", "").strip()[:60],
        body_part=p.get("body_part", "") if p.get("body_part", "") in mv.BODY_PARTS else "",
        equipment=p.get("equipment", "") if p.get("equipment", "") in mv.EQUIPMENT else "",
        log_type=p.get("log_type", "") if p.get("log_type", "") in mv.LOG_TYPES else "",
        source=p.get("source", "") if p.get("source", "") in mv.SOURCE_LABELS else "",
        favorite=p.get("favorite") == "1",
        inactive=p.get("inactive") == "1",
        sort=sort,
        desc=(p.get("dir") or ("asc" if sort in ("name", "part") else "desc")) == "desc",
        page=int(page) if page.isdigit() else 1,
    )


def _table_ctx(db: Session, mq: MovementQuery, **extra) -> dict:
    return {
        "mq": mq,
        "result": mv.list_movements(db, mq),
        "sorts": mv.SORTS,
        "bulk_actions": mv.BULK_ACTIONS,
        "qs": lambda **kw: urlencode(mq.params(**kw)),
        **_choices(),
        **extra,
    }


@router.get("/movements")
def movements_page(request: Request, db: Session = Depends(get_db)):
    mq = _query(request)
    return render(request, "movements.html", total=mv.count_movements(db),
                  inactive_total=mv.count_movements(db, active=False),
                  notice=request.query_params.get("notice"), **_table_ctx(db, mq))


@router.get("/movements/table")
def movements_table(request: Request, db: Session = Depends(get_db)):
    mq = _query(request)
    response = render(request, "partials/movement_table.html", oob=True, **_table_ctx(db, mq))
    params = urlencode(mq.params())
    response.headers["HX-Push-Url"] = "/movements" + (f"?{params}" if params else "")
    return response


@router.post("/movements/bulk")
def movements_bulk(form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    ids = [int(v) for v in form.getlist("ids") if str(v).isdigit()]
    action = text_field(form, "action")
    back = text_field(form, "back")
    back = back if back.startswith("/movements") else "/movements"
    try:
        changed, skipped = mv.bulk_update(db, ids, action, text_field(form, "body_part"))
    except MovementError as exc:
        db.rollback()
        notice = str(exc)
    else:
        notice = f"已{mv.BULK_ACTIONS[action]} {changed} 个动作"
        if skipped:
            notice += f"；{len(skipped)} 个因已有启用中的同名动作没有启用：" + "、".join(skipped[:5])
    sep = "&" if "?" in back else "?"
    return RedirectResponse(back + sep + "notice=" + quote(notice), status_code=303)


@router.post("/movements/{movement_id}/favorite")
def movement_favorite(request: Request, movement_id: int, db: Session = Depends(get_db)):
    movement = _get(db, movement_id)
    movement.favorite = not movement.favorite
    db.commit()
    return render(request, "partials/movement_star.html", m=movement)


# ---------- 新建 / AI 新建 / 编辑 ----------

def _form_values(form: FormData) -> dict:
    values = {k: text_field(form, k) for k in FORM_KEYS}
    values["per_side"] = bool(form.get("per_side"))
    values["primary_muscles"] = [str(m) for m in form.getlist("primary_muscles")]
    values["secondary_muscles"] = [str(m) for m in form.getlist("secondary_muscles")]
    return values


def _data_from_form(form: FormData, *, source: str) -> MovementData:
    met = parse_float(text_field(form, "met"), "MET", min_value=1, max_value=20)
    return MovementData(
        name=text_field(form, "name"), name_en=text_field(form, "name_en"),
        aliases=[text_field(form, "aliases")],
        body_part=text_field(form, "body_part"), equipment=text_field(form, "equipment"),
        log_type=text_field(form, "log_type"), intensity=text_field(form, "intensity"),
        per_side=bool(form.get("per_side")), met=met, note=text_field(form, "note"), source=source,
        primary_muscles=[str(m) for m in form.getlist("primary_muscles")],
        secondary_muscles=[str(m) for m in form.getlist("secondary_muscles")],
    )


def _new_values(name: str = "") -> dict:
    return {"name": name.strip()[:mv.MAX_NAME], "name_en": "", "aliases": "", "body_part": "", "equipment": "",
            "log_type": "weight_reps", "intensity": "", "per_side": False, "met": "", "note": "",
            "primary_muscles": [], "secondary_muscles": []}


@router.get("/movements/new")
def movement_new(request: Request, name: str = ""):
    return render(request, "movement_form.html", movement=None, v=_new_values(name), **_choices())


@router.post("/movements/ai")
def movement_ai(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """AI 新建：按名称让 AI 填好分类，**不保存**——核对后点"添加到动作库"才保存。"""
    name = text_field(form, "name")[:mv.MAX_NAME]
    v = _new_values(name)
    if not name:
        return render(request, "movement_form.html", movement=None, v=v, error="请先填写动作名称", **_choices())
    existing = mv.find_same(db, name, active_only=True)
    try:
        s = llm_tasks.suggest_movement(db, name)
    except LLMError as exc:
        return render(request, "movement_form.html", movement=None, v=v, error=f"AI 填写失败：{exc}。可以手动填写。",
                      **_choices())
    v.update({
        "name": (s.name.strip() or name)[:mv.MAX_NAME], "name_en": s.name_en.strip()[:100],
        "aliases": "、".join(a.strip() for a in s.aliases if a.strip()),
        "body_part": s.body_part, "equipment": s.equipment, "log_type": s.log_type, "intensity": s.intensity,
        "per_side": s.per_side,
        "met": f"{s.met:g}" if s.met is not None and s.intensity == "cardio" else "",
        "note": ("AI 建议：" + s.basis.strip())[:500],
        "primary_muscles": list(s.primary_muscles), "secondary_muscles": list(s.secondary_muscles),
    })
    # 原名放进别名，保证用原来的叫法也能搜到
    if v["name"] != name and name not in v["aliases"]:
        v["aliases"] = "、".join(filter(None, [name, v["aliases"]]))
    notice = "AI 已填好下面的表单，尚未保存。核对、修改后点「添加到动作库」。"
    if s.confidence == "low":
        notice += " AI 不太确定这个动作，请特别留意部位和记录方式。"
    if existing is not None:
        notice += f" 动作库里已有「{existing.name}」，保存的话会存成带序号的新动作。"
    return render(request, "movement_form.html", movement=None, v=v, ai_suggested=True, notice=notice, **_choices())


def _created_notice(movement: Movement, created: Created) -> str:
    notice = "已添加到动作库"
    if created.renamed_from:
        notice += f"。动作库里已有「{created.renamed_from}」，这个存为「{movement.name}」"
    if created.displaced:
        notice += "。同名的已停用动作已改名：" + "、".join(created.displaced)
    return notice


@router.post("/movements")
def movement_create(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    ai = bool(form.get("ai_suggested"))
    created = Created()
    try:
        movement = mv.create_movement(db, _data_from_form(form, source="ai" if ai else "custom"), created=created)
    except (FormError, MovementError) as exc:
        db.rollback()
        return render(request, "movement_form.html", movement=None, v=_form_values(form), ai_suggested=ai,
                      error=str(exc), **_choices())
    return RedirectResponse(f"/movements/{movement.id}?notice=" + quote(_created_notice(movement, created)),
                            status_code=303)


def _edit_ctx(db: Session, movement: Movement, **extra) -> dict:
    return {
        "movement": movement,
        "v": {"name": movement.name, "name_en": movement.name_en, "aliases": movement.alias_text,
              "body_part": movement.body_part, "equipment": movement.equipment, "log_type": movement.log_type,
              "intensity": movement.intensity, "per_side": movement.per_side,
              "met": f"{movement.met:g}" if movement.met is not None else "", "note": movement.note,
              "primary_muscles": list(parse_muscles(movement.primary_muscles)),
              "secondary_muscles": list(parse_muscles(movement.secondary_muscles))},
        "can_delete": mv.can_delete(db, movement),
        **_choices(),
        **extra,
    }


@router.get("/movements/{movement_id}")
def movement_edit(request: Request, movement_id: int, db: Session = Depends(get_db)):
    movement = _get(db, movement_id)
    return render(request, "movement_form.html", **_edit_ctx(db, movement, notice=request.query_params.get("notice")))


@router.post("/movements/{movement_id}")
def movement_update(request: Request, movement_id: int, form: FormData = Depends(form_data),
                    db: Session = Depends(get_db)):
    movement = _get(db, movement_id)
    try:
        mv.update_movement(db, movement, _data_from_form(form, source=movement.source))
    except (FormError, MovementError) as exc:
        db.rollback()
        ctx = _edit_ctx(db, movement, error=str(exc))
        ctx["v"] = _form_values(form)
        return render(request, "movement_form.html", **ctx)
    return render(request, "movement_form.html", **_edit_ctx(db, movement, notice="已保存"))


@router.post("/movements/{movement_id}/active")
def movement_set_active(movement_id: int, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    movement = _get(db, movement_id)
    active = text_field(form, "active") == "1"
    try:
        mv.set_active(db, movement, active)
        notice = "已重新启用" if active else "已停用：选择动作时不再出现它，历史记录不变"
    except MovementError as exc:
        db.rollback()
        notice = str(exc)
    return RedirectResponse(f"/movements/{movement.id}?notice=" + quote(notice), status_code=303)


@router.post("/movements/{movement_id}/delete")
def movement_delete(movement_id: int, db: Session = Depends(get_db)):
    movement = _get(db, movement_id)
    name = movement.name
    try:
        mv.delete_movement(db, movement)
    except MovementError as exc:
        db.rollback()
        return RedirectResponse(f"/movements/{movement_id}?notice=" + quote(str(exc)), status_code=303)
    return RedirectResponse("/movements?notice=" + quote(f"已删除「{name}」"), status_code=303)
