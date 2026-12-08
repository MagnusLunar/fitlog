#!/usr/bin/env python3
"""把「食卡卡」导出的 xlsx 导入 fitlog（饮食、运动、体重、围度）。规则见 app/services/shikaka_import.py。

默认只预览，不写入任何数据；确认预览无误后加 --apply 才真正导入。重复运行不会重复导入。

  # 1. 把表格复制进容器
  docker cp "shikaka.xlsx" fitlog:/tmp/shikaka.xlsx

  # 2. 预览（不写入）
  docker exec fitlog python scripts/import_shikaka.py /tmp/shikaka.xlsx

  # 3. 确认后导入
  docker exec fitlog python scripts/import_shikaka.py /tmp/shikaka.xlsx --apply

  # 撤销导入（同样先预览，加 --apply 才执行；体重和围度不会被撤销）
  docker exec fitlog python scripts/import_shikaka.py --rollback
  docker exec fitlog python scripts/import_shikaka.py --rollback --apply

某天已有（历史导入的）openGym 训练时，默认跳过食卡卡当天的「力量训练」，避免同一次训练算两遍；
同样，某天按组记录的训练里已有核心动作时，跳过食卡卡当天的「核心训练」。
想两边都保留就加 --keep-overlapping-strength。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _list(title: str, items: list[str], limit: int = 12) -> None:
    if not items:
        return
    print(f"  {title}（{len(items)}）：")
    for item in items[:limit]:
        print(f"    - {item}")
    if len(items) > limit:
        print(f"    … 另有 {len(items) - limit} 项")


def main() -> int:
    parser = argparse.ArgumentParser(description="导入食卡卡导出的 xlsx")
    parser.add_argument("xlsx", nargs="?", help="导出的 xlsx 文件路径")
    parser.add_argument("--apply", action="store_true", help="真正写入（默认只预览）")
    parser.add_argument("--keep-overlapping-strength", action="store_true",
                        help="已有 openGym 训练 / 训练含核心动作的日子，也导入食卡卡的力量 / 核心训练")
    parser.add_argument("--rollback", action="store_true", help="撤销之前的导入")
    parser.add_argument("--all", action="store_true", help="列表不截断，全部显示")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    from app.db import new_session, run_migrations
    from app.services import shikaka_import as si

    run_migrations()
    db = new_session()
    limit = 10_000 if args.all else 12
    mode = "已执行" if args.apply else "预览（没有写入任何数据）"
    try:
        if args.rollback:
            result = si.rollback(db, apply=args.apply)
            print(f"== 撤销导入：{mode} ==")
            print(f"  饮食记录 {result.entries} 条，运动记录 {result.exercises} 条，导入时新建且不再使用的食物 {result.foods} 个")
            if not args.apply:
                print("确认后加 --apply 执行。")
            return 0
        if not args.xlsx:
            parser.error("请给出 xlsx 文件路径")
        try:
            data = si.parse_xlsx(args.xlsx)
        except si.ShikakaImportError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 1
        r = si.run_import(db, data, apply=args.apply,
                          keep_overlapping_strength=args.keep_overlapping_strength)
    finally:
        db.close()

    print(f"== 食卡卡导入：{mode} ==")
    print(f"表格内容：饮食 {len(data.foods)} 条，运动 {len(data.sports)} 条，体重 {len(data.weights)} 天，"
          f"围度 {len(data.measurements)} 条" + (f"，其他身体数据 {r.other_body_rows} 条（不导入）" if r.other_body_rows else ""))
    print("\n[饮食]")
    print(f"  新导入 {r.entries_new} 条（之前已导入、跳过 {r.entries_existing} 条）")
    if r.entries_new:
        print(f"  覆盖 {r.days} 天：{r.first_day} 至 {r.last_day}，合计 {r.kcal_total:.0f} kcal，"
              f"日均 {r.kcal_total / r.days:.0f} kcal")
    _list("食物库新建", r.foods_new, limit)
    _list("食物库已有同名、不改动（记录仍用食卡卡当时的数值）", r.foods_reused, limit)
    _list("同名但在食卡卡里有多组数值（食物库取最常用的一组，每条记录各用各的）", r.foods_varying, limit)
    if r.days_with_other_entries:
        _list("这些日子 fitlog 里已有其他饮食记录，导入后会并存，请留意是否重复",
              [f"{d.isoformat()}：{n} 条" for d, n in sorted(r.days_with_other_entries.items())], limit)
    print("\n[运动]")
    print(f"  新导入 {r.sports_new} 条（之前已导入、跳过 {r.sports_existing} 条）")
    if r.sports_new:
        print(f"  消耗按 fitlog 的 MET 法重新计算：合计 {r.sports_kcal:.0f} kcal"
              f"（食卡卡对这些记录的估算合计是 {r.sports_their_kcal:.0f} kcal，未采用）")
        for name, (count, minutes, kcal) in r.sports_by_activity.items():
            print(f"    - {name}：{count} 次，{minutes:.0f} 分钟，{kcal:.0f} kcal")
    _list("当天已有 openGym 训练，跳过食卡卡的力量训练", r.sports_skipped_overlap, limit)
    _list("当天的训练记录里已有核心动作，跳过食卡卡的核心训练", r.sports_skipped_core, limit)
    print("\n[体重]")
    print(f"  新增 {len(r.weights_new)} 天" + ("：" + "，".join(r.weights_new) if r.weights_new else ""))
    _list("已有记录、不覆盖", r.weights_kept, limit)
    print("\n[围度]")
    print(f"  新增 {len(r.measurements_new)} 条")
    _list("明细", r.measurements_new, limit)
    _list("已有记录、不覆盖", r.measurements_kept, limit)
    if r.problems:
        print()
        _list("有问题、被跳过的行", r.problems, limit)
    if not args.apply:
        print("\n以上是预览。确认无误后加 --apply 执行导入。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
