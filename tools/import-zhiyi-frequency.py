#!/usr/bin/env python3
"""把 zhiyi-ime 的用户词频合并进青简（qingjian）的用户词频表。

两边的用户词频都是纯文本 TSV：

  zhiyi   ~/.local/share/zhiyi/user.tsv                 词<TAB>次数
  qingjian ~/.local/share/qingjian/learning/user.tsv     词<TAB>选择次数
            ~/.local/share/qingjian/learning/user-days.tsv 词<TAB>unix 天

zhiyi 只记录「词 + 次数」，不含输入码，所以只能影响青简词库中已有词的排序；
青简独有、zhiyi 没有的词保持原样。被导入的词按青简的规则把「最近使用日」
刷成今天（等同于青简自己记一次学习），因此导入部分不会因为衰减而打折。

用法：
    python3 tools/import-zhiyi-frequency.py --dry-run
    python3 tools/import-zhiyi-frequency.py
    python3 tools/import-zhiyi-frequency.py --strategy new-only --no-backup

操作前请先完全退出青简（含 qingjian-server），否则定时落盘可能覆盖导入结果。
"""

from __future__ import annotations

import argparse
import math
import os
import sys
import time
from pathlib import Path

HALF_LIFE_DAYS = 90.0
HEADER_USER = "# 青简用户词频：词\\t选择次数"
HEADER_DAYS = "# 青简用户词频最近使用日：词\\t天数（unix 天）"


def now_day() -> int:
    """与 qingjian-learning::decay::today() 一致：unix 纪元起第几天。"""
    return int(time.time()) // 86_400


def effective(count: int, last_used: int, today: int) -> int:
    """复刻 qingjian-learning::Decay::effective()，仅用于让落盘顺序与青简自身一致。"""
    days = max(0, today - last_used)
    return math.floor(count * 2.0 ** (-days / HALF_LIFE_DAYS) + 0.5)


def read_table(path: Path, label: str) -> tuple[list[str], dict[str, int]]:
    """读 `词<TAB>数字` 表，返回 (注释行, 词->数字)。重复词累加，坏行跳过。"""
    headers: list[str] = []
    values: dict[str, int] = {}
    if not path.exists():
        print(f"  {label}: 不存在，按空表处理：{path}")
        return headers, values
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    skipped = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            headers.append(line)
            continue
        word, sep, raw = stripped.partition("\t")
        if not sep or not word:
            skipped += 1
            continue
        try:
            value = int(raw.strip())
        except ValueError:
            skipped += 1
            continue
        if value <= 0:
            skipped += 1
            continue
        values[word] = values.get(word, 0) + value
    print(f"  {label}: {len(values)} 条" + (f"（跳过 {skipped} 行坏数据）" if skipped else ""))
    return headers, values


def format_rows(headers: list[str], values: dict[str, int]) -> str:
    lines = list(headers) or [HEADER_USER]
    lines.extend(f"{word}\t{count}" for word, count in values.items())
    return "\n".join(lines) + "\n"


def backup(path: Path, stamp: str) -> Path | None:
    if not path.exists():
        return None
    target_dir = path.parent / "backup"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{path.name}.{stamp}"
    target.write_bytes(path.read_bytes())
    return target


def atomic_write(path: Path, content: str) -> None:
    tmp = path.with_name(f".{path.name}.import-tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    os.replace(tmp, path)


def main() -> int:
    home = Path.home()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, default=home / ".local/share/zhiyi/user.tsv", help="zhiyi 用户词频 user.tsv")
    parser.add_argument("--user-dir", type=Path, default=home / ".local/share/qingjian", help="青简用户数据根目录")
    parser.add_argument("--user-tsv", type=Path, help="显式指定目标 user.tsv（覆盖 --user-dir）")
    parser.add_argument("--days-tsv", type=Path, help="显式指定目标 user-days.tsv（覆盖 --user-dir）")
    parser.add_argument("--strategy", choices=("add", "source-wins", "new-only"), default="add",
                        help="同名词的处理：累加 / 以 zhiyi 为准 / 只导入新词（默认 add）")
    parser.add_argument("--dry-run", action="store_true", help="只预览，不写文件")
    parser.add_argument("--no-backup", action="store_true", help="不备份原文件（不推荐）")
    args = parser.parse_args()

    user_tsv = args.user_tsv or args.user_dir / "learning/user.tsv"
    days_tsv = args.days_tsv or args.user_dir / "learning/user-days.tsv"
    today = now_day()

    print(f"源：{args.source}")
    print(f"目标：{user_tsv}")
    print(f"合并策略：{args.strategy}，今天 = {today}\n")

    _, source = read_table(args.source, "zhiyi 词频")
    headers, target = read_table(user_tsv, "青简词频")
    day_headers, days = read_table(days_tsv, "青简最近使用日")

    added: dict[str, tuple[int, int]] = {}
    changed: dict[str, tuple[int, int]] = {}
    for word, count in source.items():
        old = target.get(word)
        if old is None:
            target[word] = count
            added[word] = (0, count)
        elif args.strategy == "add":
            target[word] = old + count
            changed[word] = (old, old + count)
        elif args.strategy == "source-wins":
            target[word] = count
            changed[word] = (old, count)
        # new-only: 已有词什么都不做
        if word not in added and word not in changed:
            continue
        # 导入等价于青简自己记了一次学习：刷新最近使用日为今天
        days[word] = today

    print(f"\n新增 {len(added)} 词，更新 {len(changed)} 词，合计目标 {len(target)} 词")
    for word, (old, new) in list(added.items())[:8]:
        print(f"  + {word}\t{new}")
    if len(added) > 8:
        print(f"  ... 另有 {len(added) - 8} 个新词")
    for word, (old, new) in list(changed.items())[:8]:
        print(f"  ~ {word}\t{old} -> {new}")
    if len(changed) > 8:
        print(f"  ... 另有 {len(changed) - 8} 个更新词")

    if args.dry_run:
        print("\n[dry-run] 未写入任何文件。")
        return 0

    # user.tsv 按青简自己的规则排序：有效次数降序、词升序
    ordered = dict(sorted(target.items(), key=lambda kv: (-effective(kv[1], days.get(kv[0], today), today), kv[0])))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    user_content = format_rows(headers, ordered)
    days_content = format_rows(day_headers or [HEADER_DAYS], days)

    if not args.no_backup:
        for path in (user_tsv, days_tsv):
            saved = backup(path, stamp)
            if saved:
                print(f"备份：{saved}")

    atomic_write(user_tsv, user_content)
    atomic_write(days_tsv, days_content)
    print(f"已写入：{user_tsv}、{days_tsv}")

    # 回读校验：一行不丢，计数与内存一致
    _, check = read_table(user_tsv, "回读校验")
    if check != ordered:
        print("校验失败：回读内容与预期不一致！", file=sys.stderr)
        return 1
    print("校验通过：所有词条与计数一致。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
