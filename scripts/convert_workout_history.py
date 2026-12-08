#!/usr/bin/env python
"""把早先导入 openGym 用的训练历史 CSV 转成按组记录的训练。规则见 app/services/history_convert.py。

默认只预览，加 --apply 才写入；重复运行不会重复转换。转换前先备份 data 目录。

  docker cp "训练历史.csv" fitlog:/tmp/history.csv
  docker exec fitlog python scripts/convert_workout_history.py /tmp/history.csv            # 预览
  docker exec fitlog python scripts/convert_workout_history.py /tmp/history.csv --apply    # 写入
  docker exec fitlog python scripts/convert_workout_history.py --rollback --apply          # 撤销
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="把训练历史 CSV 转成按组记录的训练")
    parser.add_argument("csv", nargs="?", help="CSV 文件（日期, 训练类型, 动作, 重量_kg, 每组次数, 组数, 备注）")
    parser.add_argument("--apply", action="store_true", help="写入数据库（默认只预览）")
    parser.add_argument("--rollback", action="store_true", help="撤销之前的转换")
    args = parser.parse_args()

    from app.db import new_session, run_migrations
    from app.services import history_convert as hc

    run_migrations()
    db = new_session()
    if args.rollback:
        restored, deleted = hc.rollback(db, apply=args.apply)
        print(f"{'已' if args.apply else '将'}恢复 {restored} 次历史训练，删除 {deleted} 次新建的训练")
        if not args.apply:
            print("（预览，没有写入。加 --apply 执行）")
        return 0
    if not args.csv:
        parser.error("请给出 CSV 文件")
    try:
        rows = hc.parse_csv(Path(args.csv))
    except (hc.ConvertError, OSError) as exc:
        print(f"读取失败：{exc}")
        return 1
    report = hc.run(db, rows, apply=args.apply)
    if report.unknown:
        print("动作库里找不到这些动作，没有写入任何数据。请在动作库里新建，或给已有动作加上这个别名后再运行：")
        for name in report.unknown:
            print(f"  - {name}")
        return 1
    for p in report.days:
        sets = sum(r.sets for r in p.rows)
        head = f"{p.day.isoformat()} {p.kind or '训练'}：{len(p.rows)} 个动作、{sets} 组"
        if p.skipped:
            print(f"{head} —— 跳过（{p.skipped}）")
        elif p.target_id:
            after = f"，转换后 {p.kcal_after:.0f} kcal" if p.kcal_after is not None else ""
            print(f"{head} —— 转换历史训练 #{p.target_id}（保持 {p.kcal_before:.0f} kcal{after}）")
        else:
            after = f"：{p.kcal_after:.0f} kcal" if p.kcal_after is not None else ""
            print(f"{head} —— 这天没有历史训练，新建（热量按新算法计算{after}）")
    todo = [p for p in report.days if not p.skipped]
    print(f"\n共 {len(report.days)} 天，{'已处理' if report.applied else '将处理'} {len(todo)} 天")
    if not report.applied:
        print("（预览，没有写入。加 --apply 执行）")
        return 0
    # 还没有训练日时，按刚转换的历史预建（如 胸部日 / 背部日 / 腿部日）
    from app.services import training_days as td

    for day in td.seed_from_history(db):
        print(f"已按训练历史建立训练日「{day.name}」：{len(day.items)} 个动作")
    return 0


if __name__ == "__main__":
    sys.exit(main())
