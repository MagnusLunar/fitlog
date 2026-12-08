#!/usr/bin/env python3
"""把还没有按组记录的 openGym 训练转成按组记录的训练。

openGym 当时推送来的训练（webhook）只存了整次的热量，各动作和各组放在原始数据里，
所以训练评估（肌群组数、力量进步、个人纪录）统计不到它。转换后动作和各组和自己记录的一样，
热量按现在的算法和当时的总时长重新计算。原来的内容会保存下来，可以用
convert_workout_history.py --rollback 撤销。

默认只预览，加 --apply 才写入：

  docker exec fitlog python scripts/convert_webhook_workouts.py
  docker exec fitlog python scripts/convert_webhook_workouts.py --apply
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _sets_text(sets: list[dict]) -> str:
    return "、".join(f"{s.get('weight') or 0:g}kg×{s.get('reps')}" for s in sets)


def main() -> int:
    parser = argparse.ArgumentParser(description="把 openGym 推送来的训练转成按组记录")
    parser.add_argument("--apply", action="store_true", help="真正写入（默认只预览）")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    from app.db import new_session, run_migrations
    from app.services import history_convert as hc

    run_migrations()
    db = new_session()
    try:
        plans = hc.convert_webhooks(db, apply=args.apply)
        unknown = [it.raw_name for p in plans for it in p.items if it.movement is None]
        applied = args.apply and not unknown and plans
        print(f"== openGym 训练转成按组记录：{'已写入' if applied else '预览（没有写入任何数据）'} ==")
        if not plans:
            print("没有需要转换的训练。")
            return 0
        for p in plans:
            after = f" → {p.kcal_after:.0f} kcal" if p.kcal_after is not None else ""
            print(f"\n#{p.exercise_id} {p.day} {p.name} · {p.duration_min or 0:g} 分钟 · 原来 {p.kcal_before:.0f} kcal{after}")
            for it in p.items:
                target = it.movement.name if it.movement else "（动作库里找不到）"
                print(f"  - {it.raw_name} → {target}：{_sets_text(it.sets)}")
        if unknown:
            print("\n有动作匹配不上，没有写入。请把这些名称告诉我：" + "、".join(sorted(set(unknown))))
            return 1
        if not args.apply:
            print("\n以上是预览。确认动作对应无误后加 --apply 执行。")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
