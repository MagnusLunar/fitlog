#!/usr/bin/env python3
"""删除某一天「录入」的饮食记录（按录入时间算，不是按记录所属的日期），用来清掉测试时录的内容。

同时删除那一天新建、并且删完后不再被任何记录或菜谱使用的食物。
从其他 App 导入的记录（带来源标识）不受影响；体重、运动、AI 报告不受影响。

默认只预览，加 --apply 才真正删除：

  docker exec fitlog python scripts/delete_entered_on.py 2026-11-16
  docker exec fitlog python scripts/delete_entered_on.py 2026-11-16 --apply
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    parser = argparse.ArgumentParser(description="删除某一天录入的饮食记录和当天新建且不再使用的食物")
    parser.add_argument("date", help="录入日期 YYYY-MM-DD（按应用的时区）")
    parser.add_argument("--apply", action="store_true", help="真正删除（默认只预览）")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    from app.db import new_session, run_migrations
    from app.services import cleanup
    from app.services.diary import MEAL_LABELS
    from app.timeutil import parse_date

    day = parse_date(args.date)
    if day is None:
        parser.error("日期格式应为 YYYY-MM-DD")
    run_migrations()
    db = new_session()
    try:
        result = cleanup.delete_entered_on(db, day, apply=args.apply)
    finally:
        db.close()

    print(f"== 删除 {day} 录入的饮食记录：{'已执行' if args.apply else '预览（没有删除任何数据）'} ==")
    print(f"饮食记录 {len(result.entries)} 条：")
    for local_date, meal, name, grams, kcal in result.entries:
        print(f"  - {local_date} {MEAL_LABELS.get(meal, meal)}  {name} {grams:g} g  {kcal:.0f} kcal")
    print(f"当天新建且不再使用的食物 {len(result.foods)} 个：")
    for name in result.foods:
        print(f"  - {name}")
    if result.foods_kept:
        print(f"当天新建但仍在使用、保留的食物 {len(result.foods_kept)} 个：" + "、".join(result.foods_kept))
    if not args.apply:
        print("\n以上是预览。确认无误后加 --apply 执行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
