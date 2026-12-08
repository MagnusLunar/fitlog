"""一次性 AI 补钠 / 补饮品脚本的核心逻辑（由 scripts/ai_fill_sodium_drinks.py 调用）。

三步流程：
1. preview：分批把启用中且缺少钠或饮品属性的食物名称发给已配置的 LLM，把建议写到
   DATA_DIR/ai_fill_preview.json，并汇总分类中位数、饮品清单、可疑项。不写数据库。
2. apply：不再调 AI，读 DATA_DIR/ai_fill_preview.json，先将要改行的原值写入
   DATA_DIR/ai_fill_backup.json，再只补空值（食物钠/饮品比例 + 历史记录空钠）。
3. rollback：按 DATA_DIR/ai_fill_backup.json 逐行恢复食物两列与记录的钠，并在写入后删除 backup。
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.llm import prompts, tasks as llm_tasks
from app.llm.client import LLMError, complete_json, friendly_error
from app.llm.schemas import SodiumDrinkItem, SodiumDrinkList
from app.models import Food, MealEntry
from app.services import foods as food_service
from app.services.foods import CATEGORIES
from app.timeutil import now_local

BATCH_SIZE = 80
PREVIEW_FILENAME = "ai_fill_preview.json"
BACKUP_FILENAME = "ai_fill_backup.json"
SUSPICIOUS_SODIUM_HIGH = 1500.0
MAX_VALID_SODIUM = 40000.0


class FillError(RuntimeError):
    """可直接显示给用户的脚本错误。"""


@dataclass
class PreviewReport:
    preview_path: Path
    model: str
    items: list[dict] = field(default_factory=list)
    category_medians: list[tuple[str, int, float]] = field(default_factory=list)
    drinks: list[tuple[str, float]] = field(default_factory=list)
    suspicious: list[tuple[str, str]] = field(default_factory=list)
    batches: int = 0


@dataclass
class ApplyReport:
    preview_path: Path
    backup_path: Path
    foods_changed: int = 0
    foods_sodium_filled: int = 0
    foods_drink_filled: int = 0
    foods_skipped: int = 0
    entries_changed: int = 0


@dataclass
class RollbackReport:
    backup_path: Path
    applied: bool
    foods_restored: int = 0
    entries_restored: int = 0


def _call_llm(db: Session, names: list[str]) -> tuple[str, int, dict[str, SodiumDrinkItem]]:
    settings = llm_tasks.load_llm(db)
    if not settings.configured:
        raise FillError("尚未配置 AI 模型，请先在设置页配置 Base URL 和模型名。")
    unique_names = list(dict.fromkeys(names))
    returned: dict[str, SodiumDrinkItem] = {}
    batches = 0
    for start in range(0, len(unique_names), BATCH_SIZE):
        batch = unique_names[start : start + BATCH_SIZE]
        batches += 1
        try:
            result = complete_json(
                settings,
                purpose="fill_sodium_drinks",
                system=prompts.FILL_SODIUM_DRINKS_SYSTEM,
                user=json.dumps(batch, ensure_ascii=False),
                schema=SodiumDrinkList,
                on_mode_resolved=llm_tasks._remember_mode(db, settings),
            )
        except LLMError as exc:
            raise FillError(f"AI 调用失败（第 {batches} 批）：{exc}") from exc
        except Exception as exc:  # noqa: BLE001
            raise FillError(f"AI 调用失败（第 {batches} 批）：{friendly_error(exc)}") from exc
        for item in result.items:
            key = item.name.strip()
            if key and key not in returned:
                returned[key] = item
    return settings.model, batches, returned


def _summarize(items: list[dict]) -> tuple[list[tuple[str, int, float]], list[tuple[str, float]], list[tuple[str, str]]]:
    by_cat: dict[str, list[float]] = {}
    drinks: list[tuple[str, float]] = []
    suspicious: list[tuple[str, str]] = []

    for it in items:
        cat = it.get("category") or "未分类"
        sod = it.get("suggested_sodium_mg")
        pct = it.get("suggested_drink_water_pct")
        if isinstance(sod, (int, float)):
            if sod < 0 or sod > SUSPICIOUS_SODIUM_HIGH:
                suspicious.append((it["name"], f"钠 {sod:g} mg/100g"))
            if sod >= 0:
                by_cat.setdefault(cat, []).append(float(sod))
        if isinstance(pct, (int, float)):
            drinks.append((it["name"], float(pct)))
            if pct < 1 or pct > 100:
                suspicious.append((it["name"], f"饮品含水比例 {pct:g}%（超出 1～100）"))

    cat_order = list(CATEGORIES) + ["未分类"]
    extra_cats = [c for c in by_cat if c not in cat_order]
    medians: list[tuple[str, int, float]] = []
    for cat in cat_order + extra_cats:
        vals = by_cat.get(cat)
        if vals:
            medians.append((cat, len(vals), float(statistics.median(vals))))
    return medians, drinks, suspicious


def preview(db: Session, data_dir: Path) -> PreviewReport:
    """查询待补全食物，调 LLM 获取建议并写入 ai_fill_preview.json。绝不修改数据库。"""
    preview_path = data_dir / PREVIEW_FILENAME
    u = food_service._usage_subquery()
    foods = list(
        db.scalars(
            select(Food)
            .outerjoin(u, Food.id == u.c.food_id)
            .where(Food.active.is_(True), or_(Food.sodium_mg.is_(None), Food.drink_water_pct.is_(None)))
            .order_by(func.coalesce(u.c.use_count, 0).desc(), Food.id.asc())
        )
    )
    if not foods:
        return PreviewReport(preview_path=preview_path, model="", items=[])

    model, batches, by_name = _call_llm(db, [f.name for f in foods])

    items: list[dict] = []
    for f in foods:
        sug = by_name.get(f.name) or by_name.get(f.name.strip())
        items.append({
            "food_id": f.id,
            "name": f.name,
            "category": f.category,
            "current_sodium_mg": f.sodium_mg,
            "current_drink_water_pct": f.drink_water_pct,
            "suggested_sodium_mg": sug.sodium_mg if sug is not None else None,
            "suggested_drink_water_pct": sug.drink_water_pct if sug is not None else None,
        })

    payload = {
        "created_at": now_local().isoformat(timespec="seconds"),
        "model": model,
        "items": items,
    }
    data_dir.mkdir(parents=True, exist_ok=True)
    preview_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    medians, drinks, suspicious = _summarize(items)
    return PreviewReport(
        preview_path=preview_path,
        model=model,
        items=items,
        category_medians=medians,
        drinks=drinks,
        suspicious=suspicious,
        batches=batches,
    )


def _valid_sodium(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if (v == v and 0.0 <= v <= MAX_VALID_SODIUM) else None


def _valid_drink_pct(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if (v == v and 1.0 <= v <= 100.0) else None


def apply_preview(db: Session, data_dir: Path) -> ApplyReport:
    """读取 ai_fill_preview.json 写入数据库（不再调 AI），写前把原值备份到 ai_fill_backup.json。"""
    preview_path = data_dir / PREVIEW_FILENAME
    backup_path = data_dir / BACKUP_FILENAME

    if not preview_path.exists():
        raise FillError(f"找不到预览文件：{preview_path}。请先运行预览命令生成建议。")
    if backup_path.exists():
        raise FillError(
            f"已存在备份文件：{backup_path}。为避免覆盖原备份，请先确认是否已执行过 --apply，"
            "或先运行 --rollback --apply 恢复。"
        )
    try:
        raw = json.loads(preview_path.read_text(encoding="utf-8"))
        items = raw["items"] if isinstance(raw, dict) and isinstance(raw.get("items"), list) else None
    except (OSError, ValueError) as exc:
        raise FillError(f"无法读取预览文件 {preview_path}：{exc}") from exc
    if items is None:
        raise FillError(f"预览文件格式无效（缺少 items 列表）：{preview_path}")

    report = ApplyReport(preview_path=preview_path, backup_path=backup_path)
    skipped_food_ids: set[int] = set()
    food_updates: list[tuple[Food, float | None, float | None]] = []
    food_backup: list[dict] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        fid = item.get("food_id")
        if not isinstance(fid, int):
            continue
        if item.get("skip"):
            report.foods_skipped += 1
            skipped_food_ids.add(fid)
            continue
        food = db.get(Food, fid)
        if food is None or not food.active:
            continue

        new_sodium = food.sodium_mg
        new_drink = food.drink_water_pct
        changed_sodium = False
        changed_drink = False

        if food.sodium_mg is None:
            cand = _valid_sodium(item.get("suggested_sodium_mg"))
            if cand is not None:
                new_sodium = cand
                changed_sodium = True

        if food.drink_water_pct is None:
            cand_pct = _valid_drink_pct(item.get("suggested_drink_water_pct"))
            if cand_pct is not None:
                new_drink = cand_pct
                changed_drink = True

        if changed_sodium or changed_drink:
            food_backup.append({
                "id": food.id,
                "sodium_mg": food.sodium_mg,
                "drink_water_pct": food.drink_water_pct,
            })
            food_updates.append((food, new_sodium, new_drink))
            report.foods_changed += 1
            if changed_sodium:
                report.foods_sodium_filled += 1
            if changed_drink:
                report.foods_drink_filled += 1

    # 计算写入后每个食物的钠含量，用来补全历史上 sodium_mg 为空的饮食记录
    effective_sodium: dict[int, float] = {}
    for f in db.scalars(select(Food)):
        if f.sodium_mg is not None:
            effective_sodium[f.id] = f.sodium_mg
    for food, new_sodium, _ in food_updates:
        if new_sodium is not None:
            effective_sodium[food.id] = new_sodium

    entry_updates: list[tuple[MealEntry, float]] = []
    entry_backup: list[dict] = []
    null_entries = list(
        db.scalars(
            select(MealEntry)
            .where(MealEntry.sodium_mg.is_(None), MealEntry.food_id.is_not(None))
            .order_by(MealEntry.id.asc())
        )
    )
    for entry in null_entries:
        if entry.food_id in skipped_food_ids:
            continue
        sod = effective_sodium.get(entry.food_id)
        if sod is None:
            continue
        entry_backup.append({"id": entry.id, "sodium_mg": entry.sodium_mg})
        entry_updates.append((entry, sod))
        report.entries_changed += 1

    if not food_updates and not entry_updates:
        return report

    backup_payload = {
        "created_at": now_local().isoformat(timespec="seconds"),
        "foods": food_backup,
        "meal_entries": entry_backup,
    }
    data_dir.mkdir(parents=True, exist_ok=True)
    backup_path.write_text(json.dumps(backup_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        for food, new_sodium, new_drink in food_updates:
            food.sodium_mg = new_sodium
            food.drink_water_pct = new_drink
        for entry, sod in entry_updates:
            entry.sodium_mg = sod
        db.commit()
    except Exception:
        db.rollback()
        backup_path.unlink(missing_ok=True)
        raise

    return report


def rollback(db: Session, data_dir: Path, *, apply: bool) -> RollbackReport:
    """按 ai_fill_backup.json 恢复食物两列和饮食记录的钠；apply=True 时写入并删掉 backup。"""
    backup_path = data_dir / BACKUP_FILENAME
    if not backup_path.exists():
        raise FillError(f"找不到备份文件：{backup_path}，没有可恢复的记录。")
    try:
        raw = json.loads(backup_path.read_text(encoding="utf-8"))
        foods_data = raw.get("foods")
        entries_data = raw.get("meal_entries")
        if not isinstance(foods_data, list) or not isinstance(entries_data, list):
            raise ValueError("缺少 foods 或 meal_entries")
    except (OSError, ValueError) as exc:
        raise FillError(f"无法读取备份文件 {backup_path}：{exc}") from exc

    foods_restored = 0
    entries_restored = 0

    for row in foods_data:
        food = db.get(Food, row["id"])
        if food is None:
            continue
        foods_restored += 1
        if apply:
            food.sodium_mg = row["sodium_mg"]
            food.drink_water_pct = row["drink_water_pct"]

    for row in entries_data:
        entry = db.get(MealEntry, row["id"])
        if entry is None:
            continue
        entries_restored += 1
        if apply:
            entry.sodium_mg = row["sodium_mg"]

    if apply:
        db.commit()
        backup_path.unlink(missing_ok=True)

    return RollbackReport(
        backup_path=backup_path,
        applied=apply,
        foods_restored=foods_restored,
        entries_restored=entries_restored,
    )
