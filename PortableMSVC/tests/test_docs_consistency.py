"""文档与实现一致性校验（纯标准库，CI 与本地通用）。

把「容易漂移但规则明确」的约定固化为可执行断言：
- 文档声明的用例数、测试模块数与实际一致；
- workflow 参数、CI 摘要检查项、覆盖率范围与代码常量一致；
- README 下载表格符合生成器规范（格式、排序、行数、中英文一致、徽章同步、幂等）；
- 文档引用的路径、相对链接与页内锚点真实存在；
- 防止 SDK 主版本被重新写死、Release 说明与回读正则的契约被破坏。

约定变更时请同步修改本文件与文档，不要放宽断言。
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
import tomllib
import unittest
from pathlib import Path
from urllib.parse import unquote

from app.core.models import ALL_TARGETS, ALL_VS
from app.core.readme import (
    DEFAULT_KEEP,
    DEFAULT_TARGETS,
    build_badge_json,
    build_row,
    normalize_sdk_version,
    prune_known_tags,
    row_tag,
    table_markers,
    table_tags,
    tag_version,
    update_download_table,
    version_key,
)

ROOT = Path(__file__).resolve().parents[1]  # PortableMSVC/
REPO = ROOT.parent  # 仓库根
WORKFLOWS = REPO / ".github" / "workflows"
COMBOS = ("x64,x86", "x64,arm64")
_TAG_RE = re.compile(r"^msvc-(\d+(?:\.\d+)+)(?:-([a-z0-9_]+))?$")


def _load_script(name: str):
    """按文件路径加载 CI 脚本；若其它测试已登记同名模块则复用，避免互相覆盖。"""
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载脚本: {name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check_update = _load_script("check_update")
ci_report = _load_script("ci_report")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _count_test_methods() -> dict[str, int]:
    """用 AST 统计每个测试文件的 test_* 方法数（不导入测试模块，无副作用）。"""
    counts: dict[str, int] = {}
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        tree = ast.parse(_read(path))
        counts[path.name] = sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
        )
    return counts


class DeclaredNumbersTest(unittest.TestCase):
    """文档里手写的用例数 / 模块数必须与代码实际一致。"""

    @classmethod
    def setUpClass(cls):
        cls.counts = _count_test_methods()
        cls.total = sum(cls.counts.values())
        cls.ui = cls.counts["test_ui_smoke.py"]
        cls.worker = cls.counts["test_worker_smoke.py"]
        cls.smoke = cls.ui + cls.worker
        cls.tests_readme = _read(ROOT / "tests" / "README.md")
        cls.readme_zh = _read(REPO / "README.md")
        cls.readme_en = _read(REPO / "README.en.md")

    def test_tests_readme_scale_line_matches_actual(self):
        m = re.search(
            r"当前规模：(\d+) 个用例（(\d+) 个 UI / worker 冒烟：(\d+) 个 UI \+ (\d+) 个 worker",
            self.tests_readme,
        )
        self.assertIsNotNone(m, "tests/README.md 缺少「当前规模」声明")
        if m is None:  # pragma: no cover - 断言失败时提前退出
            return
        self.assertEqual(
            tuple(int(x) for x in m.groups()),
            (self.total, self.smoke, self.ui, self.worker),
        )

    def test_all_declared_case_counts_match(self):
        declared = {int(n) for n in re.findall(r"(\d+) 个用例", self.tests_readme)}
        self.assertEqual(declared, {self.total})
        declared_ran = {int(n) for n in re.findall(r"Ran (\d+) tests", self.tests_readme)}
        self.assertEqual(declared_ran, {self.total})

    def test_skip_counts_match_smoke_counts(self):
        self.assertIn(f"skipped={self.smoke}", self.tests_readme)
        self.assertIn(f"skipped={self.smoke + 1}", self.tests_readme)

    def test_module_count_and_lists_match(self):
        modules = sorted(name.removesuffix(".py") for name in self.counts)
        for label, text in (("README.md", self.readme_zh), ("README.en.md", self.readme_en)):
            with self.subTest(doc=label):
                declared = re.search(r"(?:全部|all) (\d+) (?:个|modules)", text)
                self.assertIsNotNone(declared, f"{label} 缺少测试模块总数声明")
                if declared is None:  # pragma: no cover - 断言失败时提前退出
                    continue
                self.assertEqual(int(declared.group(1)), len(modules))
                listed = re.findall(r"tests\.(test_\w+)", text)
                self.assertEqual(sorted(listed), modules)

    def test_tests_readme_index_lists_every_test_file(self):
        indexed = re.findall(r"^\| \[(test_\w+\.py)\]\(\1\) \|", self.tests_readme, re.MULTILINE)
        self.assertEqual(sorted(indexed), sorted(self.counts))

    def test_changelog_and_pyproject_version_match(self):
        data = tomllib.loads(_read(REPO / "pyproject.toml"))
        version = data["project"]["version"]
        m = re.search(r"当前为 ([0-9][0-9A-Za-z.\-+]*)", _read(REPO / "CHANGELOG.md"))
        self.assertIsNotNone(m, "CHANGELOG.md 缺少当前版本声明")
        if m is None:  # pragma: no cover - 断言失败时提前退出
            return
        self.assertEqual(m.group(1), version)

    def test_readme_python_requirement_matches_pyproject(self):
        data = tomllib.loads(_read(REPO / "pyproject.toml"))
        requires = data["project"]["requires-python"]
        self.assertTrue(requires.startswith(">="), requires)
        version = requires.removeprefix(">=")
        self.assertIn(f"≥ {version}", self.readme_zh)
        self.assertIn(f"≥ {version}", self.readme_en)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _workflow_input_block(text: str, name: str) -> list[str]:
    """取 workflow_dispatch.inputs.<name> 下的缩进块（无 YAML 依赖）。"""
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip() == f"{name}:"), None)
    if start is None:
        return []
    base = _indent(lines[start])
    block: list[str] = []
    for ln in lines[start + 1 :]:
        if ln.strip() and _indent(ln) <= base:
            break
        block.append(ln)
    return block


def _workflow_input_options(text: str, name: str) -> list[str]:
    block = _workflow_input_block(text, name)
    for i, ln in enumerate(block):
        inline = re.match(r"^\s*options:\s*\[(.*)\]\s*$", ln)
        if inline:
            return list(json.loads("[" + inline.group(1) + "]"))
        if ln.strip() == "options:":
            indent = _indent(ln)
            options: list[str] = []
            for sub in block[i + 1 :]:
                if sub.strip() and _indent(sub) <= indent:
                    break
                item = re.match(r'^\s*-\s*"([^"]+)"\s*$', sub)
                if item:
                    options.append(item.group(1))
            return options
    return []


def _workflow_input_default(text: str, name: str) -> str:
    for ln in _workflow_input_block(text, name):
        m = re.match(r'^\s*default:\s*"([^"]+)"\s*$', ln)
        if m:
            return m.group(1)
    return ""


def _workflow_steps(text: str) -> list[str]:
    """按「      - name:」切分 job 步骤块。"""
    return re.findall(r"^ {6}- name:.*?(?=^ {6}- name:|\Z)", text, re.MULTILINE | re.DOTALL)


class WorkflowConsistencyTest(unittest.TestCase):
    """workflow 参数与代码常量必须来自同一事实来源。"""

    @classmethod
    def setUpClass(cls):
        cls.release = _read(WORKFLOWS / "release.yml")
        cls.test_yml = _read(WORKFLOWS / "test.yml")
        cls.pyproject = tomllib.loads(_read(REPO / "pyproject.toml"))

    def test_release_vs_options_match_all_vs(self):
        self.assertEqual(_workflow_input_options(self.release, "vs"), list(ALL_VS))

    def test_release_targets_options_cover_standard_combos(self):
        options = _workflow_input_options(self.release, "targets")
        standard = list(check_update.STANDARD_COMBOS)
        for combo in options:
            tokens = combo.split(",")
            self.assertTrue(tokens and all(tokens), combo)
            self.assertTrue(set(tokens) <= set(ALL_TARGETS), f"含未知架构: {combo}")
            self.assertEqual(len(tokens), len(set(tokens)), f"组合含重复架构: {combo}")
        for combo in standard:
            self.assertIn(combo, options)
        self.assertEqual(_workflow_input_default(self.release, "targets"), standard[0])

    def test_release_target_combos_env_matches_standard(self):
        m = re.search(
            r"TARGET_COMBOS:\s*\$\{\{\s*inputs\.targets \|\| '([^']+)'\s*\}\}", self.release
        )
        self.assertIsNotNone(m, "release.yml 缺少 TARGET_COMBOS 默认组合")
        if m is None:  # pragma: no cover - 断言失败时提前退出
            return
        self.assertEqual(m.group(1).split("|"), list(check_update.STANDARD_COMBOS))

    def test_ci_report_checks_match_workflow_steps(self):
        env_pairs = re.findall(r"(\w+):\s*\$\{\{\s*steps\.(\w+)\.outcome\s*\}\}", self.test_yml)
        env_to_step = dict(env_pairs)
        self.assertEqual(set(env_to_step), {env for _, env, _ in ci_report.CHECKS})
        steps = _workflow_steps(self.test_yml)
        for _name, env_key, log_name in ci_report.CHECKS:
            step_id = env_to_step.get(env_key, "")
            with self.subTest(env=env_key):
                self.assertTrue(step_id, f"test.yml 汇总步骤缺少环境变量 {env_key}")
                matched = [s for s in steps if re.search(rf"^\s*id:\s*{step_id}\s*$", s, re.M)]
                self.assertEqual(len(matched), 1, f"test.yml 缺少步骤 id: {step_id}")
                self.assertIn(log_name, matched[0], f"步骤 {step_id} 未写入日志 {log_name}")

    def test_coverage_scope_matches_pyproject(self):
        source = self.pyproject["tool"]["coverage"]["run"]["source"]
        self.assertEqual(ci_report.COVERAGE_SCOPE, "、".join(source))
        self.assertEqual(self.pyproject["tool"]["coverage"]["report"]["fail_under"], 100)

    def test_release_retention_matches_default_keep(self):
        self.assertEqual(DEFAULT_KEEP, 3)
        keep_releases = 2 * DEFAULT_KEEP
        self.assertIn(f"-le {keep_releases}", self.release)
        self.assertIn(f".[{keep_releases}:]", self.release)
        readme_zh = _read(REPO / "README.md")
        self.assertIn(f"最近 {DEFAULT_KEEP} 个版本", readme_zh)
        self.assertIn(f"**{keep_releases} 个**", readme_zh)


def _table_block(text: str, combo: str) -> str:
    start, end = table_markers(combo)
    return text.split(start, 1)[1].split(end, 1)[0]


def _table_lines(block: str) -> list[str]:
    return [ln.strip() for ln in block.splitlines() if ln.strip().startswith("|")]


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _tag_targets(tag: str) -> str:
    m = _TAG_RE.match(tag)
    if not m:
        raise AssertionError(f"tag 格式不合法: {tag}")
    suffix = m.group(2)
    return suffix.replace("_", ",") if suffix else DEFAULT_TARGETS


def _canonical_row(row: str) -> str:
    """解析表格行并按生成器规则重建，用于逐字符比对。"""
    cells = _cells(row)
    if len(cells) != 7:
        raise AssertionError(f"列数应为 7: {row}")
    vc, sdk_cell, vs_cell, targets_cell, size_cell, date_cell, download_cell = cells
    tag = row_tag(row)
    m = _TAG_RE.match(tag)
    if not m:
        raise AssertionError(f"下载链接 tag 不合法: {row}")
    version = m.group(1)
    if vc != f"v{version}":
        raise AssertionError(f"VC 列与 tag 不一致: {row}")
    sdk = sdk_cell.removeprefix("v")
    if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", sdk) or normalize_sdk_version(sdk) != sdk:
        raise AssertionError(f"SDK 应为四段完整版本: {sdk_cell}")
    size_m = re.fullmatch(r"(\d+) MB", size_cell)
    if not size_m:
        raise AssertionError(f"体积格式不合法: {size_cell}")
    if not re.fullmatch(r"\d{4}/\d{2}/\d{2}", date_cell):
        raise AssertionError(f"日期格式不合法: {date_cell}")
    link_m = re.fullmatch(r"\[\.(7z|zip)\]\(\.\./\.\./releases/tag/([^)]+)\)", download_cell)
    if not link_m:
        raise AssertionError(f"下载列格式不合法: {download_cell}")
    ext, link_tag = link_m.groups()
    if link_tag != tag:
        raise AssertionError(f"下载列 tag 与行不一致: {row}")
    targets = _tag_targets(tag)
    if targets_cell != " + ".join(targets.split(",")):
        raise AssertionError(f"架构列应为「x + y」写法: {row}")
    return build_row(
        tag,
        sdk,
        int(size_m.group(1)) * 1024 * 1024,
        date_cell,
        channel="",
        targets=targets,
        archive_ext=ext,
    )


class ReadmeTableConsistencyTest(unittest.TestCase):
    """README 下载表格必须符合生成器规范，且中英文与徽章保持同步。"""

    @classmethod
    def setUpClass(cls):
        cls.readmes = {
            "README.md": _read(REPO / "README.md"),
            "README.en.md": _read(REPO / "README.en.md"),
        }

    def test_markers_exist_and_pair(self):
        for doc, text in self.readmes.items():
            with self.subTest(doc=doc):
                for combo in COMBOS:
                    start, end = table_markers(combo)
                    self.assertEqual(text.count(start), 1, f"缺少或重复标记 {start}")
                    self.assertEqual(text.count(end), 1, f"缺少或重复标记 {end}")
                    self.assertLess(text.index(start), text.index(end))

    def test_rows_follow_generator_format(self):
        for doc, text in self.readmes.items():
            for combo in COMBOS:
                with self.subTest(doc=doc, combo=combo):
                    block = _table_block(text, combo)
                    lines = _table_lines(block)
                    self.assertGreaterEqual(len(lines), 3, f"{doc} {combo} 表格不完整")
                    header, divider, rows = lines[0], lines[1], lines[2:]
                    columns = len(_cells(header))
                    self.assertEqual(columns, 7)
                    self.assertRegex(divider, r"^\|(?:-+\|)+$")
                    self.assertEqual(len(_cells(divider)), columns)
                    self.assertEqual(len(rows), DEFAULT_KEEP, "每张表的行槽位应等于 DEFAULT_KEEP")
                    seen_placeholder = False
                    seen_tags: list[str] = []
                    for row in rows:
                        cells = _cells(row)
                        self.assertEqual(len(cells), columns, f"列数不符: {row}")
                        if not any(cells):
                            seen_placeholder = True
                            continue
                        self.assertFalse(seen_placeholder, f"数据行不能出现在占位空行之后: {row}")
                        tag = row_tag(row)
                        self.assertTrue(tag, f"下载列缺少 Release 链接: {row}")
                        seen_tags.append(tag)
                        self.assertEqual(row, _canonical_row(row), f"行不符合生成器规范: {row}")
                    self.assertEqual(len(seen_tags), len(set(seen_tags)), "表格存在重复 tag")
                    versions = [version_key(tag_version(t)) for t in seen_tags]
                    self.assertEqual(versions, sorted(versions, reverse=True), "应按版本倒序")

    def test_both_languages_have_same_rows(self):
        zh, en = self.readmes["README.md"], self.readmes["README.en.md"]
        self.assertEqual(table_tags(zh), table_tags(en))
        for combo in COMBOS:
            with self.subTest(combo=combo):
                zh_rows = [row_tag(r) for r in _table_lines(_table_block(zh, combo))[2:]]
                en_rows = [row_tag(r) for r in _table_lines(_table_block(en, combo))[2:]]
                self.assertEqual(zh_rows, en_rows)

    def test_badge_matches_newest_version(self):
        tags = table_tags(self.readmes["README.md"])
        self.assertTrue(tags, "README 表格中没有任何版本行")
        newest = max((tag_version(t) for t in tags), key=version_key)
        self.assertEqual(_read(REPO / "badges" / "release.json"), build_badge_json(newest))

    def test_generator_is_idempotent_on_real_readme(self):
        for doc, text in self.readmes.items():
            known = set(table_tags(text))
            with self.subTest(doc=doc, step="prune"):
                self.assertEqual(prune_known_tags(text, known), text)
            for combo in COMBOS:
                for row in _table_lines(_table_block(text, combo))[2:]:
                    tag = row_tag(row)
                    if not tag:
                        continue
                    with self.subTest(doc=doc, tag=tag):
                        self.assertEqual(
                            update_download_table(
                                text,
                                row,
                                targets=_tag_targets(tag),
                                keep=DEFAULT_KEEP,
                                known_tags=known,
                            ),
                            text,
                        )


def _strip_fenced_blocks(text: str) -> list[str]:
    """返回不在围栏代码块内的行（用于标题 / 链接解析）。"""
    lines: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            lines.append(line)
    return lines


def _github_slug(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s+", "-", text)


def _tree_block(text: str, heading: str) -> str:
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip() == heading), None)
    if start is None:
        raise AssertionError(f"缺少章节: {heading}")
    for i in range(start + 1, len(lines)):
        if not lines[i].strip().startswith("```"):
            continue
        block: list[str] = []
        for ln in lines[i + 1 :]:
            if ln.strip().startswith("```"):
                return "\n".join(block)
            block.append(ln)
    raise AssertionError(f"章节 {heading} 后缺少目录树代码块")


def _tree_entries(block: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for raw in block.splitlines():
        path_part, _, comment = raw.partition("#")
        token = re.sub(r"^[\s│├└─]+", "", path_part).strip()
        if token:
            entries.append((token, comment))
    return entries


class DocsLinksTest(unittest.TestCase):
    """文档引用的文件、相对链接与页内锚点必须真实存在。"""

    def test_relative_links_resolve(self):
        docs = (
            REPO / "README.md",
            REPO / "README.en.md",
            REPO / "CHANGELOG.md",
            ROOT / "tests" / "README.md",
        )
        for path in docs:
            text = "\n".join(_strip_fenced_blocks(_read(path)))
            for target in re.findall(r"!?\[[^\]]*\]\(([^)]+)\)", text):
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                link_path = unquote(target.split("#", 1)[0])
                if not link_path or link_path.startswith("../../releases"):
                    continue  # GitHub Releases 相对链接（不在仓库内）
                with self.subTest(doc=path.name, target=target):
                    resolved = (path.parent / link_path).resolve()
                    self.assertTrue(resolved.exists(), f"{path.name} 引用了不存在的路径: {target}")

    def test_internal_anchors_resolve(self):
        for name in ("README.md", "README.en.md"):
            lines = _strip_fenced_blocks(_read(REPO / name))
            headings = {
                _github_slug(ln.lstrip("#").strip()) for ln in lines if re.match(r"^#{1,6}\s", ln)
            }
            text = "\n".join(lines)
            anchors = set(re.findall(r'href="#([^"]+)"', text))
            anchors |= set(re.findall(r"\]\(#([^)]+)\)", text))
            for anchor in anchors:
                with self.subTest(doc=name, anchor=anchor):
                    self.assertIn(unquote(anchor), headings)

    def test_readme_tree_paths_exist(self):
        skip = {".git", ".venv", "__pycache__", "output", "dist"}
        files: set[str] = set()
        dirs: set[str] = set()
        for path in REPO.rglob("*"):
            rel = path.relative_to(REPO)
            if any(part in skip for part in rel.parts):
                continue
            if path.is_file():
                files.add(rel.as_posix())
            elif path.is_dir():
                dirs.add(rel.as_posix())
        for doc, heading in (
            ("README.md", "## 目录结构"),
            ("README.en.md", "## Repository layout"),
        ):
            block = _tree_block(_read(REPO / doc), heading)
            entries = _tree_entries(block)
            for token, _comment in entries:
                with self.subTest(doc=doc, token=token):
                    if token.endswith("/"):
                        name = token.rstrip("/")
                        self.assertTrue(
                            name == REPO.name
                            or any(d == name or d.endswith("/" + name) for d in dirs),
                            f"{doc} 目录树引用了不存在的目录: {token}",
                        )
                    else:
                        self.assertTrue(
                            token in files or any(f.endswith("/" + token) for f in files),
                            f"{doc} 目录树引用了不存在的文件: {token}",
                        )
            comments = " ".join(comment for _token, comment in entries)
            for token in re.findall(
                r"[A-Za-z0-9_.\-/]+\.(?:py|md|yml|yaml|toml|json|png|ico|qss|lock|txt)\b",
                comments,
            ):
                with self.subTest(doc=doc, comment_token=token):
                    self.assertTrue(
                        token in files or any(f.endswith("/" + token) for f in files),
                        f"{doc} 目录树注释引用了不存在的文件: {token}",
                    )

    def test_every_script_listed_in_readme_tree(self):
        for doc, heading in (
            ("README.md", "## 目录结构"),
            ("README.en.md", "## Repository layout"),
        ):
            block = _tree_block(_read(REPO / doc), heading)
            for script in sorted((ROOT / "scripts").glob("*.py")):
                with self.subTest(doc=doc, script=script.name):
                    self.assertIn(script.stem, block, f"{doc} 目录树未列出脚本 {script.stem}")


def _non_docstring_strings(path: Path) -> list[str]:
    """取源码中非 docstring 的字符串常量（f-string 用 {表达式} 还原）。"""
    tree = ast.parse(_read(path))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
    joined_parts: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            joined_parts.update(id(value) for value in node.values)
    texts: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings and id(node) not in joined_parts:
                texts.append(node.value)
        elif isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for value in node.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    parts.append(value.value)
                elif isinstance(value, ast.FormattedValue):
                    parts.append("{" + ast.unparse(value.value) + "}")
            texts.append("".join(parts))
    return texts


class RegressionGuardsTest(unittest.TestCase):
    """防止已修复的硬编码 / 契约回退。"""

    def test_no_hardcoded_sdk_version_in_core_and_scripts(self):
        allowed = {("manifest.py", "10.0.{build}")}
        violations: list[str] = []
        for folder in (ROOT / "app" / "core", ROOT / "scripts"):
            for path in sorted(folder.glob("*.py")):
                for text in _non_docstring_strings(path):
                    if re.search(r"\b10\.0\b", text) and not re.search(r"10\.0\.\d{5}", text):
                        if (path.name, text) not in allowed:
                            violations.append(f"{path.name}: {text!r}")
                    if re.search(r"Windows Kits[\\/]10\b", text):
                        violations.append(f"{path.name}: {text!r}")
        self.assertEqual(
            violations, [], "发现硬编码 SDK 主版本（应使用 parse_sdk_version 等动态逻辑）"
        )

    def test_release_notes_contract_with_publish_parser(self):
        release = _read(WORKFLOWS / "release.yml")
        self.assertIn('"- Windows SDK: $sdkText"', release)
        self.assertIn(r"Windows SDK: (\d+\.\d+\.\d+\.\d+)", release)
        for doc in ("README.md", "README.en.md"):
            self.assertNotIn("SHA256SUMS", _read(REPO / doc))


if __name__ == "__main__":
    unittest.main()
