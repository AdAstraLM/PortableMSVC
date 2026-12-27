"""README「下载与安装」章节表格的生成与更新（供 CI 在发版后自动同步）。

按目标架构拆成两张表（x64 + x86 / x64 + arm64），每张表只保留最近 keep 行（通常对应
最近 keep 个版本）；行数不足时对应行留空，绝不用别的版本或架构填充。表格用 HTML 注释标记定位，
只替换标记之间的内容，README 其余部分保持不动：

    <!-- releases-table:x64_x86:start -->
    **x64 + x86**

    | VC | Windows SDK | ... |
    <!-- releases-table:x64_x86:end -->

同一 tag 的行会被新行替换而不是追加，因此重复执行是幂等的。
提供 known_tags 时，所有表格中指向已删除 Release 的死链行都会被剔除（两张表同时清理）。
"""

from __future__ import annotations

import json
import re

from .common import normalize_sdk_version, version_key

DEFAULT_KEEP = 3  # 每张表保留的版本数
DEFAULT_TARGETS = "x64,x86"
TABLE_HEADER = "| VC | Windows SDK | Visual Studio | 架构 | 体积 | 发布日期 | 下载 |"
TABLE_DIVIDER = "|---|---|---|---|---|---|---|"

_TAG_RE = re.compile(r"/releases/tag/([^)\s]+)")
_TABLE_BLOCK_RE = re.compile(
    r"(<!-- releases-table:([a-z0-9_]+):start -->)(.*?)(<!-- releases-table:\2:end -->)",
    re.DOTALL,
)


def _split_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def table_combo(targets: str) -> str:
    """把任意目标组合归到两张标准表之一（含 arm64 的归 arm64 表，其余归 x86 表）。"""
    items = [t.strip() for t in targets.replace(" ", ",").split(",") if t.strip()]
    return "x64,arm64" if "arm64" in items else "x64,x86"


def table_markers(combo: str) -> tuple[str, str]:
    """组合 → 该表格的起止标记（x64,x86 → releases-table:x64_x86）。"""
    slug = combo.replace(",", "_")
    return f"<!-- releases-table:{slug}:start -->", f"<!-- releases-table:{slug}:end -->"


class ReadmeTableError(Exception):
    """README 中缺少表格标记，无法定位替换范围。"""


def format_size(num_bytes: int) -> str:
    """字节数 → 表格中的体积（按 1024 进制换算为 MiB 后取整，表格中显示为 MB）。"""
    return f"{max(int(num_bytes), 0) / (1024 * 1024):.0f} MB"


def format_targets(targets: str) -> str:
    """目标架构组合 → 表格中的展示形式（"x64,x86" → "x64 + x86"）。"""
    items = [t.strip() for t in targets.replace(" ", ",").split(",") if t.strip()]
    return " + ".join(items) if items else format_targets(DEFAULT_TARGETS)


# MSVC 主版本 → ((最低次版本, Visual Studio 名称), ...)，按次版本降序匹配。
# 未来新增主版本（如 15/16）时只需在此补充映射；未配置的主版本回退到通道名/通用名称。
_VS_NAMES_BY_MAJOR: dict[str, tuple[tuple[int, str], ...]] = {
    "14": ((50, "Visual Studio 2026"), (30, "Visual Studio 2022"), (0, "Visual Studio 2019")),
}


def vs_display_name(msvc_version: str, channel: str = "") -> str:
    """按 MSVC 主次版本推断对应的 Visual Studio 名称。

    14.x 按次版本映射：x >= 50 → VS2026，30 <= x < 50 → VS2022，其余 → VS2019；
    未配置映射的主版本（如未来 15/16）回退到通道名（通道为空或 latest 时返回通用
    名称 "Visual Studio"），避免误标为旧版 VS。用版本号而非通道名判断，是因为自动
    发布通常走 latest 通道，拿不到 "2026" / "2022" 这样的具体名称。
    """
    parts = msvc_version.split(".")
    if len(parts) >= 2 and parts[1].isdigit():
        for min_minor, name in _VS_NAMES_BY_MAJOR.get(parts[0], ()):
            if int(parts[1]) >= min_minor:
                return name
    if channel and channel != "latest":
        return f"Visual Studio {channel}"
    return "Visual Studio"


def build_row(
    tag: str,
    sdk_version: str,
    size_bytes: int,
    date: str,
    channel: str = "",
    targets: str = DEFAULT_TARGETS,
    archive_ext: str = "7z",
) -> str:
    """生成一行表格（列顺序与 TABLE_HEADER 一致）。

    tag 可能带架构后缀（msvc-14.51.36231-x64_arm64），VC 列只展示版本号部分。
    Windows SDK 列展示完整版本（如 v10.0.28000.0，三段输入会规范化为四段）；
    archive_ext 为实际归档扩展名（无 7-Zip 回退打包时为 zip），用于下载列链接文字。
    """
    version = tag.removeprefix("msvc-").split("-")[0]
    ext = archive_ext.strip().lstrip(".") or "7z"
    sdk = normalize_sdk_version(sdk_version)
    return (
        f"| v{version} | v{sdk} | {vs_display_name(version, channel)}"
        f" | {format_targets(targets)} | {format_size(size_bytes)} | {date}"
        f" | [.{ext}](../../releases/tag/{tag}) |"
    )


def row_tag(line: str) -> str:
    """取表格行末列链接中的 Release tag（无链接时为空串）。"""
    cells = _split_cells(line)
    match = _TAG_RE.search(cells[-1]) if cells else None
    return match.group(1) if match else ""


def tag_version(tag: str) -> str:
    """Release tag → 版本号（msvc-14.52.37025-x64_x86 → 14.52.37025）。"""
    return tag.removeprefix("msvc-").split("-")[0]


def build_badge_json(version: str, label: str = "release", color: str = "2ea043") -> str:
    """生成 shields.io endpoint 徽章 JSON（纯版本号，不带 tag 前缀与架构后缀）。

    直接使用 github/v/release 徽章只能显示最新 Release 的 tag，而每个版本会
    发两个 tag（x64_x86 / x64_arm64），徽章会在两者间漂移且带架构噪音；
    改为由 CI 在发版时写入本 JSON，徽章只展示版本号本身。
    """
    payload = {"schemaVersion": 1, "label": label, "message": version, "color": color}
    return json.dumps(payload, ensure_ascii=False) + "\n"


def empty_row(columns: int) -> str:
    """占位空行：列数与表头一致，所有单元格留空（用于释放不足时占位）。"""
    return "|" + "|".join(["  "] * max(columns, 1)) + "|"


def _table_head(block: str, combo: str) -> tuple[str, str, str]:
    """取标记区间内的表标题、表头与分隔行（中/英等语言版本保持各自原样）。"""
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    label = lines[0] if lines and not lines[0].startswith("|") else f"**{format_targets(combo)}**"
    table_lines = [ln for ln in lines if ln.startswith("|")]
    header = table_lines[0] if table_lines else TABLE_HEADER
    divider = table_lines[1] if len(table_lines) > 1 else TABLE_DIVIDER
    return label, header, divider


def _data_rows(block: str, header: str) -> list[str]:
    """从表格块中取出数据行（跳过表头、分隔行、占位空行与列数不符的旧格式行）。"""
    columns = len(_split_cells(header))
    rows = []
    for raw in block.splitlines():
        line = raw.strip()
        if not line.startswith("|") or set(line) <= set("|- "):
            continue
        if line == header:  # 表头
            continue
        cells = _split_cells(line)
        if len(cells) != columns:
            continue
        if not any(cells):  # 占位空行（tab 等空白字符未被上一条件过滤时兜底）
            continue  # pragma: no cover
        rows.append(line)
    return rows


def _prune_table_block(block: str, combo: str, known_tags: set[str]) -> str:
    """按现存 Release tag 过滤单个表格区块中的死链行，并保持原有行数与表头。"""
    label, header, divider = _table_head(block, combo)
    columns = len(_split_cells(header))
    table_lines = [ln.strip() for ln in block.splitlines() if ln.strip().startswith("|")]
    row_slots = max(len(table_lines) - 2, 0)
    rows = [r for r in _data_rows(block, header) if row_tag(r) in known_tags][:row_slots]
    rows += [empty_row(columns)] * (row_slots - len(rows))
    return "\n".join([label, "", header, divider, *rows])


def prune_known_tags(text: str, known_tags: set[str]) -> str:
    """清理所有 releases-table 区块中指向不存在 Release 的死链行（幂等）。"""

    def _replace(match: re.Match[str]) -> str:
        start, slug, block, end = (
            match.group(1),
            match.group(2),
            match.group(3),
            match.group(4),
        )
        pruned = _prune_table_block(block, slug.replace("_", ","), known_tags)
        return f"{start}\n{pruned}\n{end}"

    return _TABLE_BLOCK_RE.sub(_replace, text)


def table_tags(text: str) -> list[str]:
    """按表格出现顺序提取所有数据行链接中的 Release tag（跳过占位空行）。"""
    tags: list[str] = []
    for match in _TABLE_BLOCK_RE.finditer(text):
        combo = match.group(2).replace("_", ",")
        _label, header, _divider = _table_head(match.group(3), combo)
        for row in _data_rows(match.group(3), header):
            tag = row_tag(row)
            if tag:
                tags.append(tag)
    return tags


def update_download_table(
    text: str,
    new_row: str,
    targets: str = DEFAULT_TARGETS,
    keep: int = DEFAULT_KEEP,
    known_tags: set[str] | None = None,
) -> str:
    """把 new_row 写入对应架构的表格，按版本倒序排列并只保留前 keep 行。

    通常每行对应一个版本；同一版本存在标准/非标准组合多行时会占用多个行槽位。

    - 新增/替换行只改动 targets 所属的那张表；
    - known_tags 非空时，所有表格（含另一张表）中链接指向不存在 Release 的行都会
      被剔除，避免清理旧 Release 后在未更新的表格里残留死链；
    - 实际行数不足 keep 行时补空行占位，不做任何填充；
    - 表标题、表头与分隔行沿用 README 中已有的写法（中/英各自保持自己的语言）；
      标记缺失时抛 ReadmeTableError（宁可报错也不静默写坏 README）。
    """
    combo = table_combo(targets)
    start, end = table_markers(combo)
    if start not in text or end not in text:
        raise ReadmeTableError(f"README 中缺少表格标记 {start} / {end}")
    head, rest = text.split(start, 1)
    block, tail = rest.split(end, 1)

    label, header, divider = _table_head(block, combo)
    columns = len(_split_cells(header))
    new_tag = row_tag(new_row)

    rows = [r for r in _data_rows(block, header) if row_tag(r)]
    if known_tags is not None:
        rows = [r for r in rows if row_tag(r) in known_tags]
    if new_tag:
        rows = [r for r in rows if row_tag(r) != new_tag]
        rows.append(new_row)
    # 表格展示「最新 N 个版本」：按版本号倒序，避免依赖发布先后顺序
    rows.sort(key=lambda r: version_key(tag_version(row_tag(r))), reverse=True)

    keep = max(int(keep), 1)
    rows = rows[:keep]
    rows += [empty_row(columns)] * (keep - len(rows))

    table = "\n".join([label, "", header, divider, *rows])
    result = f"{head}{start}\n{table}\n{end}{tail}"
    if known_tags is not None:
        result = prune_known_tags(result, known_tags)
    return result
