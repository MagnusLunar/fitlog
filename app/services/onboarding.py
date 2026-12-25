"""首次使用状态与隐私说明版本。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import settings_store
from app.models import BmrSetting, BodyFat, Exercise, MealEntry, Weight, WorkoutEntry
from app.settings_store import Onboarding, Profile
from app.timeutil import now_local

PRIVACY_VERSION = 1


def pending_page(db: Session) -> str | None:
    """普通请求只读取一次设置，始终优先确认隐私版本。"""
    state = settings_store.load(db, Onboarding)
    if state.privacy_version < PRIVACY_VERSION:
        return "/welcome"
    if not state.guide_done:
        return "/welcome/setup"
    return None


def needs_consent(db: Session) -> bool:
    return pending_page(db) == "/welcome"


def is_existing_user(db: Session) -> bool:
    if settings_store.load(db, Profile).complete:
        return True
    return any(db.scalar(select(select(model).exists()))
               for model in (MealEntry, Weight, Exercise, WorkoutEntry, BodyFat, BmrSetting))


def accept(db: Session) -> None:
    state = settings_store.load(db, Onboarding)
    if state.privacy_version >= PRIVACY_VERSION:
        return
    state.privacy_version = PRIVACY_VERSION
    state.privacy_at = now_local().isoformat()
    state.guide_done = state.guide_done or is_existing_user(db)
    settings_store.save(db, state)


def needs_guide(db: Session) -> bool:
    return pending_page(db) == "/welcome/setup"


def finish_guide(db: Session) -> None:
    state = settings_store.load(db, Onboarding)
    state.guide_done = True
    settings_store.save(db, state)
