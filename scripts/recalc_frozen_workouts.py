#!/usr/bin/env python3
"""把从训练历史转换来的训练按现在的算法重算热量。

转换来的训练（运动页标着「这是从历史记录转换来的训练」的那些）一直沿用当时的热量，
比现在的算法高（同样的训练每分钟多 2 kcal 左右），新旧记录放在一起比较时不一致。
重算用每次训练填写的总时长、现在的组间休息和训练密度修正；动作和各组都不变。
重算后它们和自己记录的训练一样：以后改运动参数时会跟着重算。

默认只预览，加 --apply 才写入：

  docker exec fitlog python scripts/recalc_frozen_workouts.py
  docker exec fitlog python scripts/recalc_frozen_workouts.py --apply
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    parser = argparse.ArgumentParser(description="按现在的算法重算转换来的历史训练")
    parser.add_argument("--apply", action="store_true", help="真正写入（默认只预览）")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    from app.db import new_session, run_migrations
    from app.services import workouts as ws

    run_migrations()
    db = new_session()
    try:
        rows = ws.recalc_frozen(db, apply=args.apply)
    finally:
        db.close()

    print(f"== 转换来的历史训练按现在的算法重算：{'已写入' if args.apply else '预览（没有写入任何数据）'} ==")
    if not rows:
        print("没有需要重算的训练。")
        return 0
    for r in rows:
        print(f"  - #{r.exercise_id} {r.day} {r.name} {r.minutes or 0:g} 分钟：{r.old_kcal:.0f} → {r.new_kcal:.0f} kcal"
              f"（{r.new_kcal - r.old_kcal:+.0f}）")
    old, new = sum(r.old_kcal for r in rows), sum(r.new_kcal for r in rows)
    print(f"共 {len(rows)} 次，合计 {old:.0f} → {new:.0f} kcal（{new - old:+.0f}），"
          f"平均每次 {(new - old) / len(rows):+.0f} kcal")
    if not args.apply:
        print("\n以上是预览。确认无误后加 --apply 执行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
