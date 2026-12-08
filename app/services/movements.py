"""动作库：内置动作 + 自建动作，查重、搜索、筛选、批量操作。

做法与食物库一致：不允许同名（新建时重名自动编号），用过的动作只能停用不能删除。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.core.matching import norm_name, split_aliases
from app.core.progress import MUSCLES
from app.models import Exercise, Movement, MovementAlias, WorkoutEntry
from app.timeutil import utcnow

BODY_PARTS: tuple[str, ...] = ("胸", "背", "肩", "手臂", "腿", "臀", "核心", "全身", "有氧")
EQUIPMENT: tuple[str, ...] = ("杠铃", "哑铃", "绳索", "器械", "史密斯", "自重", "壶铃", "弹力带", "有氧器械", "其他")
LOG_TYPES: dict[str, str] = {
    "weight_reps": "重量 × 次数",
    "bodyweight_reps": "自重 × 次数",
    "time": "计时",
    "cardio": "有氧",
}
LOG_TYPE_HINTS: dict[str, str] = {
    "weight_reps": "每组填重量和次数",
    "bodyweight_reps": "自动带入当天体重，另填额外负重（可为 0）和次数",
    "time": "每组填秒数，可带负重（如平板支撑、农夫行走）",
    "cardio": "填时长，可选距离、速度、坡度",
}
# 强度分档 → (名称, MET)。MET 参考 Compendium of Physical Activities；有氧按动作自己的 MET 或速度计算
INTENSITIES: dict[str, tuple[str, float | None]] = {
    "major": ("大复合", 6.0),
    "compound": ("一般复合 / 器械", 5.0),
    "isolation": ("孤立", 3.5),
    "bodyweight": ("自重徒手", 3.8),
    "power": ("爆发 / 增强式", 8.0),
    "core": ("核心 / 静力", 3.0),
    "cardio": ("有氧", None),
}
SOURCE_LABELS: dict[str, str] = {"builtin": "内置", "custom": "自建", "ai": "AI 建议"}
MAX_NAME = 60


class MovementError(ValueError):
    """可以直接显示给用户的错误。"""


@dataclass
class MovementData:
    name: str
    body_part: str
    equipment: str
    log_type: str
    intensity: str
    name_en: str = ""
    aliases: list[str] = field(default_factory=list)
    per_side: bool = False
    met: float | None = None
    note: str = ""
    source: str = "custom"
    primary_muscles: list[str] = field(default_factory=list)     # 肌群代码，见 core/progress.py
    secondary_muscles: list[str] = field(default_factory=list)

    def validate(self) -> None:
        if not self.name.strip():
            raise MovementError("请填写动作名称")
        if len(self.name) > MAX_NAME:
            raise MovementError(f"名称不能超过 {MAX_NAME} 个字")
        if self.body_part not in BODY_PARTS:
            raise MovementError("请选择部位")
        if self.equipment not in EQUIPMENT:
            raise MovementError("请选择器械")
        if self.log_type not in LOG_TYPES:
            raise MovementError("请选择记录方式")
        if self.intensity not in INTENSITIES:
            raise MovementError("请选择强度分档")
        if self.intensity == "cardio" and self.log_type != "cardio":
            raise MovementError("强度分档选了「有氧」时，记录方式也要选「有氧」")
        if self.log_type == "cardio" and self.met is None and self.intensity == "cardio":
            raise MovementError("有氧动作请填写 MET（如快走 4.3、跑步 9.8），或改选其他强度分档")
        if self.met is not None and not (1.0 <= self.met <= 20.0):
            raise MovementError("MET 必须在 1 到 20 之间")


def met_of(movement: Movement) -> float | None:
    """估算热量用的 MET：动作自己指定的优先，否则按强度分档。"""
    if movement.met is not None:
        return movement.met
    return INTENSITIES.get(movement.intensity, ("", None))[1]


# ---------- 查重与命名 ----------

def find_same(db: Session, name: str, exclude_id: int | None = None, *, active_only: bool = False) -> Movement | None:
    stmt = select(Movement).where(Movement.name_norm == norm_name(name))
    if exclude_id is not None:
        stmt = stmt.where(Movement.id != exclude_id)
    if active_only:
        stmt = stmt.where(Movement.active.is_(True))
    return db.scalars(stmt.order_by(Movement.id)).first()


_NUMBERED = re.compile(r"^(.*\S)\s+(\d+)$")


def _free_name(db: Session, base: str, start: int = 2) -> str:
    n = start
    while find_same(db, f"{base} {n}") is not None:
        n += 1
    return f"{base} {n}"


@dataclass
class Created:
    """create_movement 的附带信息：名称有没有被改、哪些停用的旧条目被改了名。"""

    renamed_from: str | None = None
    displaced: list[str] = field(default_factory=list)


def unique_name_for_new(db: Session, name: str, created: Created | None = None) -> str:
    """新动作不能和已有的同名：

    - 同名的只有停用的旧条目：新动作用这个名字，旧条目改名为"名称（旧）"（再冲突就加序号）
    - 有启用中的同名动作：新动作自动加序号，存成"名称 2""名称 3"……
    """
    same = list(db.scalars(select(Movement).where(Movement.name_norm == norm_name(name))))
    if not same:
        return name
    if all(not m.active for m in same):
        for old in same:
            new_old = f"{old.name}（旧）"
            if find_same(db, new_old) is not None:
                new_old = _free_name(db, new_old)
            if created is not None:
                created.displaced.append(f"{old.name} → {new_old}")
            old.name, old.name_norm = new_old, norm_name(new_old)
            db.flush()
        return name
    match = _NUMBERED.match(name)
    if match and find_same(db, match.group(1)) is not None:
        base, start = find_same(db, match.group(1)).name, int(match.group(2)) + 1
    else:
        base, start = same[0].name, 2
    if created is not None:
        created.renamed_from = name
    return _free_name(db, base, start)


def _set_aliases(movement: Movement, aliases: list[str]) -> None:
    wanted = [a[:MAX_NAME] for a in split_aliases("、".join(aliases), exclude=movement.name)]
    movement.aliases[:] = [MovementAlias(alias=a, alias_norm=norm_name(a)) for a in wanted]


def _apply(movement: Movement, data: MovementData) -> None:
    movement.name_en = data.name_en.strip()[:100]
    movement.body_part, movement.equipment = data.body_part, data.equipment
    movement.log_type, movement.intensity = data.log_type, data.intensity
    movement.per_side = data.per_side
    movement.met = data.met
    movement.note = data.note.strip()[:2000]
    primary = [m for m in dict.fromkeys(data.primary_muscles) if m in MUSCLES]
    movement.primary_muscles = ",".join(primary)
    movement.secondary_muscles = ",".join(m for m in dict.fromkeys(data.secondary_muscles) if m in MUSCLES and m not in primary)
    _set_aliases(movement, data.aliases)


def create_movement(db: Session, data: MovementData, *, created: Created | None = None) -> Movement:
    data.name = data.name.strip()
    data.validate()
    name = unique_name_for_new(db, data.name, created)
    movement = Movement(name=name, name_norm=norm_name(name), source=data.source)
    _apply(movement, data)
    db.add(movement)
    db.commit()
    return movement


def update_movement(db: Session, movement: Movement, data: MovementData) -> None:
    """编辑。改成已有的名称时报错（不自动编号）。内置动作改了内容后仍标为内置。"""
    data.name = data.name.strip()
    data.validate()
    other = find_same(db, data.name, exclude_id=movement.id)
    if other is not None:
        raise MovementError(f"动作库里已有「{other.name}」，换一个名称。")
    movement.name, movement.name_norm = data.name, norm_name(data.name)
    _apply(movement, data)
    db.commit()


def _usage_subquery():
    """按训练记录现算每个动作的使用次数（不同训练数）与最近使用日期（训练日期）。"""
    return (
        select(
            WorkoutEntry.movement_id.label("movement_id"),
            func.count(func.distinct(WorkoutEntry.exercise_id)).label("use_count"),
            func.max(Exercise.local_date).label("last_used_date"),
        )
        .join(Exercise, Exercise.id == WorkoutEntry.exercise_id)
        .where(WorkoutEntry.movement_id.is_not(None))
        .group_by(WorkoutEntry.movement_id)
        .subquery()
    )


def count_workouts_using(db: Session, movement: Movement) -> int:
    """含有这个动作的训练次数（按不同的 exercises.id 计）。"""
    return db.scalar(
        select(func.count(func.distinct(WorkoutEntry.exercise_id)))
        .where(WorkoutEntry.movement_id == movement.id)
    ) or 0


def is_used(db: Session, movement: Movement) -> bool:
    """有没有训练记录用过它（按真实训练记录现算）。"""
    return count_workouts_using(db, movement) > 0


def can_delete(db: Session, movement: Movement) -> bool:
    """内置动作只能停用（避免误删常用动作）；自建的没用过才能删。"""
    return movement.source != "builtin" and not is_used(db, movement)


def delete_movement(db: Session, movement: Movement) -> None:
    if movement.source == "builtin":
        raise MovementError("内置动作不能删除，不需要的话可以停用。")
    if is_used(db, movement):
        raise MovementError("这个动作已经有训练记录，不能删除，可以停用它。")
    db.delete(movement)
    db.commit()


def set_active(db: Session, movement: Movement, active: bool) -> None:
    if active and not movement.active:
        other = find_same(db, movement.name, exclude_id=movement.id, active_only=True)
        if other is not None:
            raise MovementError(f"已有启用中的「{other.name}」，请先给这个动作改个名再启用。")
    movement.active = active
    db.commit()


def mark_used(movement: Movement) -> None:
    movement.use_count += 1
    movement.last_used_at = utcnow()


# ---------- 搜索、表格 ----------

def _search_filter(stmt, query: str):
    key = norm_name(query)
    if key:
        pattern = f"%{key}%"
        alias_match = select(MovementAlias.movement_id).where(MovementAlias.alias_norm.like(pattern))
        stmt = stmt.where(or_(Movement.name_norm.like(pattern), func.lower(Movement.name_en).like(f"%{query.strip().lower()}%"),
                              Movement.id.in_(alias_match)))
    return stmt


def search_movements(db: Session, query: str = "", limit: int = 20) -> list[Movement]:
    """启用中的动作。有搜索词时名称完全一样的在最前，其次是名称以搜索词开头的；然后收藏的在前，再按现算常用。"""
    u = _usage_subquery()
    cnt = func.coalesce(u.c.use_count, 0)
    last = u.c.last_used_date
    never_used_last = case((last.is_(None), 1), else_=0)
    stmt = _search_filter(
        select(Movement).outerjoin(u, Movement.id == u.c.movement_id).where(Movement.active.is_(True)),
        query,
    )
    key = norm_name(query)
    order = []
    if key:
        order.append(case((Movement.name_norm == key, 0), (Movement.name_norm.like(f"{key}%"), 1), else_=2))
    stmt = stmt.order_by(*order, Movement.favorite.desc(), cnt.desc(), never_used_last, last.desc(),
                         Movement.name_norm).limit(limit)
    return list(db.scalars(stmt))


def count_search(db: Session, query: str = "") -> int:
    """search_movements 不限数量时一共有几个。"""
    stmt = _search_filter(select(func.count(Movement.id)).where(Movement.active.is_(True)), query)
    return db.scalar(stmt) or 0


def count_movements(db: Session, *, active: bool = True) -> int:
    return db.scalar(select(func.count(Movement.id)).where(Movement.active.is_(active))) or 0


SORTS: dict[str, str] = {"use": "常用", "name": "名称", "part": "部位", "count": "使用次数", "last": "最近使用"}
PER_PAGE = 50


@dataclass
class MovementQuery:
    q: str = ""
    body_part: str = ""
    equipment: str = ""
    log_type: str = ""
    source: str = ""
    favorite: bool = False
    inactive: bool = False
    sort: str = "use"
    desc: bool = True
    page: int = 1

    def params(self, **override) -> dict:
        values = {**self.__dict__, **override}
        out: dict = {}
        for key, default in (("q", ""), ("body_part", ""), ("equipment", ""), ("log_type", ""), ("source", ""),
                             ("sort", "use"), ("page", 1)):
            if values[key] != default:
                out[key] = values[key]
        for key in ("favorite", "inactive"):
            if values[key]:
                out[key] = 1
        if values["sort"] != "use":
            out["dir"] = "desc" if values["desc"] else "asc"
        return out


@dataclass
class MovementPage:
    movements: list[Movement]
    total: int
    page: int
    pages: int
    usage: dict[int, tuple[int, date | None]] = field(default_factory=dict)


def list_movements(db: Session, mq: MovementQuery, per_page: int = PER_PAGE) -> MovementPage:
    base = _search_filter(select(Movement).where(Movement.active.is_(not mq.inactive)), mq.q)
    if mq.body_part in BODY_PARTS:
        base = base.where(Movement.body_part == mq.body_part)
    if mq.equipment in EQUIPMENT:
        base = base.where(Movement.equipment == mq.equipment)
    if mq.log_type in LOG_TYPES:
        base = base.where(Movement.log_type == mq.log_type)
    if mq.source in SOURCE_LABELS:
        base = base.where(Movement.source == mq.source)
    if mq.favorite:
        base = base.where(Movement.favorite.is_(True))
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0

    def directed(col):
        return col.desc() if mq.desc else col.asc()

    u = _usage_subquery()
    cnt = func.coalesce(u.c.use_count, 0)
    last = u.c.last_used_date
    never_used_last = case((last.is_(None), 1), else_=0)
    part_order = case({p: i for i, p in enumerate(BODY_PARTS)}, value=Movement.body_part, else_=len(BODY_PARTS))
    if mq.sort == "name":
        order = [directed(Movement.name_norm)]
    elif mq.sort == "part":
        order = [directed(part_order), Movement.favorite.desc(), Movement.name_norm]
    elif mq.sort == "count":
        order = [directed(cnt), never_used_last, last.desc(), Movement.name_norm]
    elif mq.sort == "last":
        order = [never_used_last, directed(last), Movement.name_norm]
    else:  # 常用：收藏的在前，再按使用次数、最近使用，最后按部位
        order = [Movement.favorite.desc(), cnt.desc(), never_used_last, last.desc(),
                 part_order, Movement.id]
    pages = max(1, math.ceil(total / per_page))
    page = min(max(1, mq.page), pages)
    stmt = base.add_columns(cnt, last).outerjoin(u, Movement.id == u.c.movement_id)
    rows = db.execute(stmt.order_by(*order).offset((page - 1) * per_page).limit(per_page)).all()
    movements = [row[0] for row in rows]
    usage = {row[0].id: (int(row[1]), row[2]) for row in rows}
    return MovementPage(movements, total, page, pages, usage)


BULK_ACTIONS = {"body_part": "设部位", "favorite": "收藏", "unfavorite": "取消收藏",
                "deactivate": "停用", "activate": "启用"}


def bulk_update(db: Session, ids: list[int], action: str, body_part: str = "") -> tuple[int, list[str]]:
    if action not in BULK_ACTIONS:
        raise MovementError("请选择要做的操作")
    if action == "body_part" and body_part not in BODY_PARTS:
        raise MovementError("请选择部位")
    rows = list(db.scalars(select(Movement).where(Movement.id.in_(ids)))) if ids else []
    if not rows:
        raise MovementError("请先勾选动作")
    changed, skipped = 0, []
    for m in rows:
        if action == "body_part":
            m.body_part = body_part
        elif action in ("favorite", "unfavorite"):
            m.favorite = action == "favorite"
        elif action == "deactivate":
            m.active = False
        else:
            if find_same(db, m.name, exclude_id=m.id, active_only=True) is not None:
                skipped.append(m.name)
                continue
            m.active = True
        changed += 1
    db.commit()
    return changed, skipped
