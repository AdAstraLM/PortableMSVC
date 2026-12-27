"""CI 脚本：把刚发布的 Release 写进 README「下载与安装」章节的表格。

由 .github/workflows/release.yml 在发布成功后调用；按目标架构分表更新，
写标记之间对应架构的表格，同 tag 重复执行结果不变，便于 CI 用 git diff
判断是否需要提交。

用法：
  python scripts/update_readme_releases.py --readme README.md \
      --tag msvc-14.51.36231-x64_x86 --sdk 10.0.28000.0 --size 152043520 \
      --date 2026/12/10 --vs latest --targets x64,x86
  python scripts/update_readme_releases.py --readme README.md \
      --prune-only --known-tags msvc-14.52.37025-x64_x86,msvc-14.52.37025-x64_arm64
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 允许直接以脚本方式运行（与 check_update.py 相同的 sys.path 处理）
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.readme import (  # noqa: E402
    DEFAULT_KEEP,
    DEFAULT_TARGETS,
    build_badge_json,
    build_row,
    prune_known_tags,
    table_tags,
    tag_version,
    update_download_table,
)


def main() -> int:
    ap = argparse.ArgumentParser(description="更新 README 下载表格（保留最近 N 个版本）")
    ap.add_argument("--readme", required=True, help="README 路径")
    ap.add_argument("--tag", help="Release tag，如 msvc-14.51.36231-x64_x86")
    ap.add_argument(
        "--sdk",
        help="Windows SDK 完整版本，如 10.0.28000.0（三段输入会规范化为四段）",
    )
    ap.add_argument("--size", type=int, help="归档字节数")
    ap.add_argument("--date", help="发布日期（Release 创建日期），如 2026/12/10")
    ap.add_argument("--vs", default="", help="VS 通道（latest/2026/2022），仅用于兜底推断")
    ap.add_argument(
        "--targets",
        default=DEFAULT_TARGETS,
        help=f"目标架构组合，如 x64,x86（默认 {DEFAULT_TARGETS}）",
    )
    ap.add_argument(
        "--ext",
        default="7z",
        help="归档扩展名（7z / zip），用于下载列链接文字（默认 7z）",
    )
    ap.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    ap.add_argument(
        "--known-tags",
        default=None,
        help="仓库中实际存在的 Release tag（逗号分隔）；提供后清理所有表格中的死链行",
    )
    ap.add_argument(
        "--prune-only",
        action="store_true",
        help="仅按 --known-tags 清理所有表格中的死链行，不新增/替换行（需配合 --known-tags）",
    )
    ap.add_argument(
        "--verify-known-tags",
        action="store_true",
        help="仅校验表格中所有行链接都指向 --known-tags 中的现存 Release（需配合 --known-tags）",
    )
    ap.add_argument(
        "--badge",
        default="",
        help="徽章 JSON 路径；提供后写入纯版本号，供 shields endpoint 徽章读取",
    )
    args = ap.parse_args()

    known = None
    if args.known_tags is not None:
        known = {t.strip() for t in args.known_tags.split(",") if t.strip()}
    if args.verify_known_tags:
        if known is None:
            print("[readme] --verify-known-tags 需要提供 --known-tags", file=sys.stderr)
            return 1
        path = Path(args.readme)
        dead = sorted(set(table_tags(path.read_text(encoding="utf-8"))) - known)
        if dead:
            print(f"[readme] 表格存在指向不存在 Release 的死链: {', '.join(dead)}", file=sys.stderr)
            return 1
        print(f"[readme] 表格链接全部指向现存 Release: {path}")
        return 0
    if args.prune_only:
        if known is None:
            print("[readme] --prune-only 需要提供 --known-tags", file=sys.stderr)
            return 1
    else:
        missing = [
            flag
            for flag, value in (
                ("--tag", args.tag),
                ("--sdk", args.sdk),
                ("--size", args.size),
                ("--date", args.date),
            )
            if value in (None, "")
        ]
        if missing:
            print("[readme] 缺少必需参数: " + ", ".join(missing), file=sys.stderr)
            return 1

    path = Path(args.readme)
    text = path.read_text(encoding="utf-8")
    row = ""
    if args.prune_only:
        assert known is not None
        updated = prune_known_tags(text, known)
    else:
        assert args.tag is not None and args.sdk is not None
        assert args.size is not None and args.date is not None
        try:
            row = build_row(
                args.tag,
                args.sdk,
                args.size,
                args.date,
                args.vs,
                args.targets,
                archive_ext=args.ext,
            )
            updated = update_download_table(
                text, row, targets=args.targets, keep=args.keep, known_tags=known
            )
        except Exception as exc:  # noqa: BLE001 —— CLI 边界：打印可读错误并返回非 0
            print(f"[readme] 更新失败: {exc}", file=sys.stderr)
            return 1

    if args.badge and not args.prune_only:
        badge = Path(args.badge)
        wanted = build_badge_json(tag_version(args.tag))
        current = badge.read_text(encoding="utf-8") if badge.exists() else ""
        if current != wanted:
            badge.parent.mkdir(parents=True, exist_ok=True)
            badge.write_text(wanted, encoding="utf-8")
            print(f"[readme] 已更新徽章: {badge} → {tag_version(args.tag)}")

    if updated == text:
        print("[readme] 表格已是目标状态，无需修改")
        return 0
    path.write_text(updated, encoding="utf-8")
    if args.prune_only:
        print(f"[readme] 已清理死链行: {path}")
    else:
        print(f"[readme] 已更新下载表格: {row}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
