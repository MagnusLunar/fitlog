"""隐私同意与首次设置。"""

from dataclasses import asdict, replace

from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app import settings_store
from app.core.energy import recommend_goals
from app.db import get_db
from app.forms import FormError, form_data, parse_choice, parse_float, parse_int, text_field
from app.security import NotAuthenticated
from app.services import onboarding, weight
from app.settings_store import ACTIVITY_LABELS, SEX_LABELS, Goals, Profile
from app.templating import render
from app.timeutil import today_local
from app.web import APIRouter, Depends, JSONResponse, RedirectResponse, Request

router = APIRouter(prefix="/welcome")


@router.get("")
def welcome(request: Request, db: Session = Depends(get_db)):
    pending = onboarding.pending_page(db)
    if pending != "/welcome":
        return RedirectResponse(pending or "/", 303)
    return render(request, "welcome.html", guide=False)


@router.post("/accept")
def accept(db: Session = Depends(get_db)):
    onboarding.accept(db)
    return RedirectResponse("/welcome/setup" if onboarding.needs_guide(db) else "/", 303)


def require_guide(db: Session = Depends(get_db)) -> None:
    pending = onboarding.pending_page(db)
    if pending != "/welcome/setup":
        raise NotAuthenticated(pending or "/")


@router.get("/setup", dependencies=[Depends(require_guide)])
def setup(request: Request):
    return render(request, "welcome.html", guide=True, sex_labels=SEX_LABELS,
                  activities=ACTIVITY_LABELS, year=today_local().year)


@router.post("/skip", dependencies=[Depends(require_guide)])
def skip(db: Session = Depends(get_db)):
    onboarding.finish_guide(db)
    return RedirectResponse("/", 303)


def _inputs(form: FormData, year: int) -> tuple[Profile, float, float | None]:
    profile = Profile(
        sex=parse_choice(text_field(form, "sex"), "性别", SEX_LABELS, required=True),
        birth_year=parse_int(text_field(form, "birth_year"), "出生年份",
                             min_value=year - 110, max_value=year - 5, required=True),
        height_cm=parse_float(text_field(form, "height_cm"), "身高", min_value=80, max_value=250, required=True),
        activity=parse_choice(text_field(form, "activity"), "活动量", ACTIVITY_LABELS, required=True),
    )
    current = parse_float(text_field(form, "current_weight_kg"), "当前体重",
                          min_value=weight.MIN_KG, max_value=weight.MAX_KG, required=True)
    target = parse_float(text_field(form, "target_weight_kg"), "目标体重", min_value=20, max_value=400)
    return profile, current, target


# 用请求体传递身体资料，避免出现在 URL 和访问日志里。
@router.post("/recommend", dependencies=[Depends(require_guide)])
def recommend(form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    year = today_local().year
    try:
        profile, current, target = _inputs(form, year)
    except FormError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    rec = recommend_goals(current, target, sex=profile.sex, age=year - profile.birth_year,
                          height_cm=profile.height_cm, activity=profile.activity,
                          protein_per_kg=settings_store.load(db, Goals).protein_per_kg)
    return JSONResponse(asdict(rec))


@router.post("/setup", dependencies=[Depends(require_guide)])
def save_setup(form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    today = today_local()
    try:
        profile, current, target = _inputs(form, today.year)
        goals = replace(
            settings_store.load(db, Goals),
            target_weight_kg=target,
            kcal=parse_float(text_field(form, "kcal"), "每日热量目标", min_value=500, max_value=10000, required=True),
            protein_g=parse_float(text_field(form, "protein_g"), "蛋白质目标", min_value=0, max_value=1000, required=True),
            fat_g=parse_float(text_field(form, "fat_g"), "脂肪目标", min_value=0, max_value=1000, required=True),
            carbs_g=parse_float(text_field(form, "carbs_g"), "碳水目标", min_value=0, max_value=2000, required=True),
        )
    except FormError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    # 资料、目标、体重和完成标记在同一事务里提交。
    profile.bmr_formula = settings_store.load(db, Profile).bmr_formula
    settings_store.save(db, profile, commit=False)
    settings_store.save(db, goals, commit=False)
    weight.set_weight(db, today, current, commit=False)
    onboarding.finish_guide(db)
    return RedirectResponse("/", 303)
