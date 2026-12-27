"""README 下载表格的生成与更新（CI 发版后自动同步）回归测试。

表格按目标架构分两张（x64 + x86 / x64 + arm64），各自保留最近 3 个版本，
不足时补空行占位；这里验证分表、排序、去重、死链剔除与幂等性。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.core.readme import (
    ReadmeTableError,
    build_badge_json,
    build_row,
    empty_row,
    format_size,
    format_targets,
    prune_known_tags,
    row_tag,
    table_combo,
    table_markers,
    table_tags,
    tag_version,
    update_download_table,
    vs_display_name,
)

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "update_readme_releases", ROOT / "scripts" / "update_readme_releases.py"
)
if _spec is None or _spec.loader is None:  # pragma: no cover - 仓库结构固定
    raise RuntimeError("无法加载 update_readme_releases.py")
update_readme_releases = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(update_readme_releases)

HEADER_ZH = "| VC | Windows SDK | Visual Studio | 架构 | 体积 | 发布日期 | 下载 |"
DIVIDER_ZH = "|---|---|---|---|---|---|---|"
HEADER_EN = "| VC | Windows SDK | Visual Studio | Targets | Size | Published | Download |"

SAMPLE = f"""# 便携版 MSVC 工具链

| 无关表格 | 说明 |
|---|---|
| a | b |

<!-- releases-table:x64_x86:start -->
**x64 + x86**

{HEADER_ZH}
{DIVIDER_ZH}
| v14.50.35717 | v10.0.26100.0 | Visual Studio 2026 | x64 + x86 | 142 MB | 2026/01/17 | [.7z](../../releases/tag/msvc-14.50.35717-x64_x86) |
{empty_row(7)}
{empty_row(7)}
<!-- releases-table:x64_x86:end -->

<!-- releases-table:x64_arm64:start -->
**x64 + arm64**

{HEADER_ZH}
{DIVIDER_ZH}
| v14.50.35717 | v10.0.26100.0 | Visual Studio 2026 | x64 + arm64 | 142 MB | 2026/01/17 | [.7z](../../releases/tag/msvc-14.50.35717-x64_arm64) |
{empty_row(7)}
{empty_row(7)}
<!-- releases-table:x64_arm64:end -->

尾部说明。
"""

NEW_ROW = build_row(
    "msvc-14.51.36231-x64_x86", "10.0.28000.0", 152043520, "2026/12/10", targets="x64,x86"
)
NEW_ARM = build_row(
    "msvc-14.51.36231-x64_arm64", "10.0.28000.0", 152043520, "2026/12/10", targets="x64,arm64"
)


def block_of(text: str, combo: str) -> str:
    start, end = table_markers(combo)
    return text.split(start)[1].split(end)[0]


def data_rows(text: str, combo: str) -> list[str]:
    """表格中真实数据行（有链接的行），不含占位空行。"""
    return [ln for ln in block_of(text, combo).splitlines() if ln.startswith("| v")]


class BadgeTest(unittest.TestCase):
    """shields.io endpoint 徽章：只展示纯版本号，不带 tag 前缀/架构后缀。"""

    def test_default_payload(self):
        payload = json.loads(build_badge_json("14.52.37025"))
        self.assertEqual(
            payload,
            {"schemaVersion": 1, "label": "release", "message": "14.52.37025", "color": "2ea043"},
        )

    def test_custom_label_and_color(self):
        payload = json.loads(build_badge_json("1.2.3", label="ver", color="blue"))
        self.assertEqual(payload["label"], "ver")
        self.assertEqual(payload["message"], "1.2.3")
        self.assertEqual(payload["color"], "blue")

    def test_output_is_stable_line(self):
        """输出须可复现（CI 靠内容比较判断是否需要提交）。"""
        self.assertEqual(build_badge_json("14.52.37025"), build_badge_json("14.52.37025"))
        self.assertTrue(build_badge_json("14.52.37025").endswith("\n"))


class BuildRowTest(unittest.TestCase):
    def test_columns(self):
        row = build_row("msvc-14.51.36231", "10.0.28000.0", 152043520, "2026/12/10")
        self.assertEqual(
            row,
            "| v14.51.36231 | v10.0.28000.0 | Visual Studio 2026 | x64 + x86 | 145 MB "
            "| 2026/12/10 | [.7z](../../releases/tag/msvc-14.51.36231) |",
        )

    def test_archive_extension_in_download_cell(self):
        """无 7-Zip 回退 .zip 时，下载列链接文字应跟随实际归档扩展名。"""
        row = build_row(
            "msvc-14.51.36231-x64_x86", "10.0.28000.0", 152043520, "2026/12/10", archive_ext="zip"
        )
        self.assertIn("[.zip](../../releases/tag/msvc-14.51.36231-x64_x86)", row)
        row2 = build_row(
            "msvc-14.51.36231-x64_x86", "10.0.28000.0", 152043520, "2026/12/10", archive_ext=".zip"
        )
        self.assertEqual(row, row2)
        row3 = build_row(
            "msvc-14.51.36231-x64_x86", "10.0.28000.0", 152043520, "2026/12/10", archive_ext=" "
        )
        self.assertIn("[.7z]", row3)

    def test_row_column_count_matches_header(self):
        row = build_row("msvc-14.51.36231", "10.0.28000.0", 152043520, "2026/12/10")
        self.assertEqual(row.count("|"), HEADER_ZH.count("|"))

    def test_targets_column(self):
        row = build_row(
            "msvc-14.51.36231", "10.0.28000.0", 152043520, "2026/12/10", targets="x64,x86,arm64"
        )
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        self.assertEqual(cells[3], "x64 + x86 + arm64")

    def test_format_targets(self):
        self.assertEqual(format_targets("x64,x86"), "x64 + x86")
        self.assertEqual(format_targets("x64"), "x64")
        self.assertEqual(format_targets("x64, x86, arm64"), "x64 + x86 + arm64")
        self.assertEqual(format_targets(""), "x64 + x86")  # 空值回退到默认组合

    def test_three_part_sdk_normalized_to_four_parts(self):
        """三段 SDK 版本输入规范化为四段（未来 11/12 主版本同样适用）。"""
        row = build_row("msvc-14.51.36231", "11.0.30000", 152043520, "2026/12/10")
        self.assertIn("| v11.0.30000.0 |", row)

    def test_invalid_sdk_version_raises(self):
        with self.assertRaises(ValueError):
            build_row("msvc-14.51.36231", "28000", 152043520, "2026/12/10")

    def test_size_format(self):
        self.assertEqual(format_size(0), "0 MB")
        self.assertEqual(format_size(152043520), "145 MB")
        self.assertEqual(format_size(1024 * 1024), "1 MB")

    def test_vs_name_by_version(self):
        self.assertEqual(vs_display_name("14.51.36231"), "Visual Studio 2026")
        self.assertEqual(vs_display_name("14.50.35717"), "Visual Studio 2026")
        self.assertEqual(vs_display_name("14.40.33807"), "Visual Studio 2022")
        self.assertEqual(vs_display_name("14.29.30133"), "Visual Studio 2019")

    def test_vs_name_fallback_to_channel(self):
        self.assertEqual(vs_display_name("unknown", "2022"), "Visual Studio 2022")
        self.assertEqual(vs_display_name("unknown", "latest"), "Visual Studio")

    def test_vs_name_future_major_fallback(self):
        """未配置映射的未来主版本（15/16）回退通用名称或通道名，不误标为旧版 VS。"""
        self.assertEqual(vs_display_name("15.0.12345"), "Visual Studio")
        self.assertEqual(vs_display_name("16.1.20000"), "Visual Studio")
        self.assertEqual(vs_display_name("15.0.12345", "2027"), "Visual Studio 2027")

    def test_row_tag_extracted(self):
        self.assertEqual(row_tag(NEW_ROW), "msvc-14.51.36231-x64_x86")
        self.assertEqual(row_tag("| a | b |"), "")

    def test_suffixed_tag_version_cell(self):
        """tag 带架构后缀时，VC 列只展示版本号，链接仍指向完整 tag。"""
        cells = [c.strip() for c in NEW_ARM.strip().strip("|").split("|")]
        self.assertEqual(cells[0], "v14.51.36231")
        self.assertEqual(cells[3], "x64 + arm64")
        self.assertIn("/tag/msvc-14.51.36231-x64_arm64)", NEW_ARM)

    def test_tag_version(self):
        self.assertEqual(tag_version("msvc-14.52.37025-x64_x86"), "14.52.37025")
        self.assertEqual(tag_version("msvc-14.29.30133"), "14.29.30133")


class TableSelectionTest(unittest.TestCase):
    def test_standard_combos(self):
        self.assertEqual(table_combo("x64,x86"), "x64,x86")
        self.assertEqual(table_combo("x64,arm64"), "x64,arm64")

    def test_arm64_family_goes_to_arm64_table(self):
        """手动构建的单/三组合也按是否含 arm64 归表，避免无处安放。"""
        self.assertEqual(table_combo("arm64"), "x64,arm64")
        self.assertEqual(table_combo("x64,x86,arm64"), "x64,arm64")
        self.assertEqual(table_combo("x64"), "x64,x86")
        self.assertEqual(table_combo(""), "x64,x86")

    def test_markers(self):
        self.assertEqual(
            table_markers("x64,x86"),
            ("<!-- releases-table:x64_x86:start -->", "<!-- releases-table:x64_x86:end -->"),
        )


class UpdateTableTest(unittest.TestCase):
    def test_new_row_only_touches_its_own_table(self):
        updated = update_download_table(SAMPLE, NEW_ROW, targets="x64,x86")
        self.assertIn("14.51.36231", data_rows(updated, "x64,x86")[0])
        self.assertEqual(data_rows(updated, "x64,arm64"), data_rows(SAMPLE, "x64,arm64"))

    def test_empty_rows_padded_when_versions_insufficient(self):
        """只有 2 个真实版本时，第三行必须留空而不是用别的版本填充。"""
        updated = update_download_table(SAMPLE, NEW_ROW, targets="x64,x86")
        rows = data_rows(updated, "x64,x86")
        self.assertEqual(len(rows), 2)
        self.assertIn(empty_row(7), block_of(updated, "x64,x86"))
        # 表内总行数（数据 + 占位）恒为 3（跳过表头与分隔行）
        table_lines = [
            ln for ln in block_of(updated, "x64,x86").splitlines() if ln.strip().startswith("|")
        ]
        self.assertEqual(len(table_lines[2:]), 3, table_lines)

    def test_rows_sorted_by_version_desc(self):
        updated = update_download_table(SAMPLE, NEW_ROW, targets="x64,x86")
        self.assertIn("14.51.36231", data_rows(updated, "x64,x86")[0])
        self.assertIn("14.50.35717", data_rows(updated, "x64,x86")[1])

    def test_keep_limits_rows(self):
        rows = [
            build_row(
                f"msvc-14.6{i}.1-x64_x86", "10.0.28000.0", 1024, "2026/12/10", targets="x64,x86"
            )
            for i in range(4)
        ]
        text = SAMPLE
        for r in rows:
            text = update_download_table(text, r, targets="x64,x86")
        data = data_rows(text, "x64,x86")
        self.assertEqual(len(data), 3)
        self.assertIn("14.63.1", data[0])
        self.assertNotIn("14.60.1", text)

    def test_known_tags_prunes_dead_links(self):
        """链接指向已删除 Release 的行必须被剔除（两张表同时清理），避免用户点开 404。"""
        ghost = build_row(
            "msvc-14.60.1-x64_x86", "10.0.28000.0", 1024, "2026/12/10", targets="x64,x86"
        )
        text = update_download_table(SAMPLE, ghost, targets="x64,x86")
        pruned = update_download_table(
            text, NEW_ROW, targets="x64,x86", known_tags={row_tag(NEW_ROW)}
        )
        tags = {row_tag(r) for r in data_rows(pruned, "x64,x86")}
        self.assertEqual(tags, {row_tag(NEW_ROW)})
        self.assertEqual(data_rows(pruned, "x64,arm64"), [], "未更新的另一张表也必须清理死链")

    def test_other_content_untouched(self):
        updated = update_download_table(SAMPLE, NEW_ROW)
        self.assertIn("| 无关表格 | 说明 |", updated)
        self.assertIn("尾部说明。", updated)
        self.assertTrue(updated.startswith("# 便携版 MSVC 工具链"))

    def test_idempotent(self):
        once = update_download_table(SAMPLE, NEW_ROW, targets="x64,x86")
        twice = update_download_table(once, NEW_ROW, targets="x64,x86")
        self.assertEqual(once, twice, "重复执行结果必须一致（CI 靠 diff 判断是否提交）")

    def test_same_tag_replaced_not_duplicated(self):
        row = build_row(
            "msvc-14.50.35717-x64_x86", "10.0.26100.0", 160000000, "2026/12/11", targets="x64,x86"
        )
        updated = update_download_table(SAMPLE, row, targets="x64,x86")
        self.assertEqual(updated.count("msvc-14.50.35717-x64_x86"), 1)
        self.assertIn("153 MB", updated, "同 tag 应被新数据替换")

    def test_title_and_header_restored(self):
        updated = update_download_table(SAMPLE, NEW_ROW)
        self.assertIn("**x64 + x86**", updated)
        self.assertIn(HEADER_ZH, updated)
        self.assertIn(DIVIDER_ZH, updated)

    def test_english_header_preserved(self):
        """英文版 README 的表格应保留英文表头，不被中文表头覆盖。"""
        english = SAMPLE.replace(HEADER_ZH, HEADER_EN)
        updated = update_download_table(english, NEW_ROW, targets="x64,x86")
        self.assertIn(HEADER_EN, block_of(updated, "x64,x86"))
        self.assertNotIn(HEADER_ZH, block_of(updated, "x64,x86"))
        self.assertEqual(len(data_rows(updated, "x64,x86")), 2)

    def test_old_format_rows_dropped(self):
        """表头加列后，旧格式（少一列）的行被丢弃，避免渲染出错位表格。"""
        legacy = SAMPLE.replace("| x64 + x86 | ", "")
        updated = update_download_table(legacy, NEW_ROW, targets="x64,x86")
        self.assertEqual(data_rows(updated, "x64,x86"), [NEW_ROW])

    def test_missing_markers_raise(self):
        with self.assertRaises(ReadmeTableError):
            update_download_table("# 没有表格\n", NEW_ROW)

    def test_missing_one_arch_marker_raises(self):
        only_x86 = SAMPLE.split("<!-- releases-table:x64_arm64:start -->")[0]
        with self.assertRaises(ReadmeTableError):
            update_download_table(only_x86, NEW_ARM, targets="x64,arm64")


class TableTagsTest(unittest.TestCase):
    """table_tags：按顺序提取表格中所有数据行的 Release tag（忽略占位空行）。"""

    def test_extracts_tags_in_table_order(self):
        self.assertEqual(
            table_tags(SAMPLE),
            ["msvc-14.50.35717-x64_x86", "msvc-14.50.35717-x64_arm64"],
        )

    def test_ignores_rows_without_release_link(self):
        text = SAMPLE.replace(
            "| [.7z](../../releases/tag/msvc-14.50.35717-x64_x86) |", "| 无链接 |"
        )
        self.assertEqual(table_tags(text), ["msvc-14.50.35717-x64_arm64"])

    def test_no_tables_returns_empty(self):
        self.assertEqual(table_tags("# 没有表格\n"), [])


class PruneKnownTagsTest(unittest.TestCase):
    """prune_known_tags：不新增行，仅按现存 Release 清理所有表格的死链。"""

    def test_prune_removes_dead_links_in_both_tables(self):
        pruned = prune_known_tags(SAMPLE, {row_tag(NEW_ROW)})
        self.assertEqual(data_rows(pruned, "x64,x86"), [])
        self.assertEqual(data_rows(pruned, "x64,arm64"), [])
        for combo in ("x64,x86", "x64,arm64"):
            block = block_of(pruned, combo)
            lines = [ln for ln in block.splitlines() if ln.strip().startswith("|")]
            self.assertEqual(len(lines[2:]), 3, f"{combo} 应保持 3 行槽位: {lines}")
            self.assertIn(HEADER_ZH, block)
            self.assertIn(DIVIDER_ZH, block)
        self.assertIn("| 无关表格 | 说明 |", pruned)
        self.assertEqual(prune_known_tags(pruned, {row_tag(NEW_ROW)}), pruned, "清理应幂等")

    def test_prune_keeps_rows_with_known_tags(self):
        keep = "msvc-14.50.35717-x64_arm64"
        pruned = prune_known_tags(SAMPLE, {row_tag(NEW_ROW), keep})
        self.assertEqual(data_rows(pruned, "x64,x86"), [])
        arm_rows = data_rows(pruned, "x64,arm64")
        self.assertEqual(len(arm_rows), 1)
        self.assertIn(keep, arm_rows[0])

    def test_prune_empty_known_tags_clears_all_rows(self):
        pruned = prune_known_tags(SAMPLE, set())
        self.assertEqual(data_rows(pruned, "x64,x86"), [])
        self.assertEqual(data_rows(pruned, "x64,arm64"), [])


class VerifyKnownTagsCliTest(unittest.TestCase):
    """update_readme_releases.py --verify-known-tags：提交前死链断言。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.readme = Path(self.tmp.name) / "README.md"
        self.readme.write_text(SAMPLE, encoding="utf-8")

    def _run(self, *args: str) -> tuple[int, str]:
        argv = ["update_readme_releases.py", "--readme", str(self.readme), *args]
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = update_readme_releases.main()
        return rc, out.getvalue() + err.getvalue()

    def test_all_tags_known_passes(self):
        rc, output = self._run(
            "--verify-known-tags",
            "--known-tags",
            "msvc-14.50.35717-x64_x86,msvc-14.50.35717-x64_arm64",
        )
        self.assertEqual(rc, 0)
        self.assertIn("全部指向现存 Release", output)

    def test_dead_link_fails(self):
        rc, output = self._run("--verify-known-tags", "--known-tags", "msvc-14.50.35717-x64_x86")
        self.assertEqual(rc, 1)
        self.assertIn("msvc-14.50.35717-x64_arm64", output)

    def test_requires_known_tags(self):
        rc, output = self._run("--verify-known-tags")
        self.assertEqual(rc, 1)
        self.assertIn("需要提供 --known-tags", output)


if __name__ == "__main__":
    unittest.main()
