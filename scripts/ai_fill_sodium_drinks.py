#!/usr/bin/env python3
"""一次性 AI 补钠与饮品属性脚本。核心逻辑见 app/services/ai_fill_sodium_drinks.py。

三步用法：
  docker compose exec fitlog python scripts/ai_fill_sodium_drinks.py                    # 预览：调 AI 生成 data/ai_fill_preview.json（不写库）
  docker compose exec fitlog python scripts/ai_fill_sodium_drinks.py --apply            # 写入：读预览文件补空值，写前存 data/ai_fill_backup.json
  docker compose exec fitlog python scripts/ai_fill_sodium_drinks.py --rollback         # 预览撤销
  docker compose exec fitlog python scripts/ai_fill_sodium_drinks.py --rollback --apply # 撤销并删掉备份文件
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="一次性 AI 补全食物钠含量、饮品属性及历史饮食记录空钠")
    parser.add_argument("--apply", action="store_true", help="写入数据库（默认只预览）")
    parser.add_argument("--rollback", action="store_true", help="按备份恢复食物两列与历史记录的钠")
    args = parser.parse_args(argv)

    from app.config import get_config
    from app.db import new_session, run_migrations
    from app.services import ai_fill_sodium_drinks as svc

    run_migrations()
    cfg = get_config()
    db = new_session()
    try:
        if args.rollback:
            rep = svc.rollback(db, cfg.data_dir, apply=args.apply)
            state = "已恢复" if rep.applied else "预览（没有写入任何数据）"
            print(f"== 撤销 AI 补钠与饮品：{state} ==")
            print(f"  {'已' if rep.applied else '将'}恢复食物：{rep.foods_restored} 个")
            print(f"  {'已' if rep.applied else '将'}恢复历史饮食记录：{rep.entries_restored} 条")
            if rep.applied:
                print(f"  已删除备份文件：{rep.backup_path}")
            else:
                print("（预览，没有写入。加 --rollback --apply 执行恢复）")
            return 0

        if args.apply:
            rep = svc.apply_preview(db, cfg.data_dir)
            print("== 写入 AI 补钠与饮品建议：已写入 ==")
            print(f"  修改食物：{rep.foods_changed} 个（补钠 {rep.foods_sodium_filled} 个、补饮品 {rep.foods_drink_filled} 个）")
            if rep.foods_skipped:
                print(f"  跳过（skip 标记）：{rep.foods_skipped} 个")
            print(f"  补全历史饮食记录空钠：{rep.entries_changed} 条")
            if rep.foods_changed or rep.entries_changed:
                print(f"  原值备份：{rep.backup_path}")
            else:
                print("  没有需要写入的空值，未改动数据库。")
            return 0

        rep = svc.preview(db, cfg.data_dir)
        print("== AI 补钠与饮品：预览（没有写入数据库） ==")
        if not rep.items:
            print("所有启用中的食物都已经填好钠含量和饮品属性，无需补全。")
            return 0
        print(f"模型：{rep.model} · 共 {len(rep.items)} 个食物（分 {rep.batches} 批）")
        print(f"预览文件：{rep.preview_path}")

        print("\n-- 钠建议分布（按分类中位数，mg / 100g）--")
        if rep.category_medians:
            for cat, count, med in rep.category_medians:
                print(f"  {cat:<6} {count:>3} 个 · 中位数 {med:.1f} mg")
        else:
            print("  （无有效钠建议）")

        print(f"\n-- 判为饮品的食物（共 {len(rep.drinks)} 个）--")
        if rep.drinks:
            for name, pct in rep.drinks:
                print(f"  {name}：{pct:g}%")
        else:
            print("  （无）")

        print(f"\n-- 可疑项（钠 > 1500 mg/100g 或 < 0，共 {len(rep.suspicious)} 个）--")
        if rep.suspicious:
            for name, reason in rep.suspicious:
                print(f"  [可疑] {name}：{reason}")
        else:
            print("  （无）")

        print("\n核对无误后（不需要写的条目可在 json 里加 \"skip\": true），执行：")
        print("  python scripts/ai_fill_sodium_drinks.py --apply")
        return 0
    except svc.FillError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
