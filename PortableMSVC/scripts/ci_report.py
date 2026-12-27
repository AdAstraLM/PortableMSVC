"""把 CI 各项检查的结果汇总到 GitHub Actions 的运行摘要（Step Summary）。

由 .github/workflows/test.yml 在最后一步调用：
  python3 scripts/ci_report.py >> "$GITHUB_STEP_SUMMARY"

输入：
- 环境变量 RUFF / RUFF_FORMAT / MYPY / ACTIONLINT / UNITTEST / COVERAGE：对应步骤的 outcome
  （success / failure / skipped / cancelled）；
- 当前目录下的日志文件：ruff.log / ruff-format.log / mypy.log / actionlint.log /
  unittest.log / coverage.log（各步骤用重定向生成，失败时也保留输出）。

输出：Markdown 摘要（检查项表格 + 结论 + 问题用例列表 + 失败/未执行项日志尾部）。
任一检查未通过、被取消或未执行时返回 1，让 job 失败。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Optional

# Windows 控制台默认编码可能不是 UTF-8；与其它脚本保持一致
for _stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, "reconfigure", None)
    if _reconfigure is None:
        continue
    try:
        _reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

# (展示名, outcome 环境变量, 日志文件名)
CHECKS = (
    ("ruff lint", "RUFF", "ruff.log"),
    ("ruff format", "RUFF_FORMAT", "ruff-format.log"),
    ("mypy", "MYPY", "mypy.log"),
    ("actionlint", "ACTIONLINT", "actionlint.log"),
    ("单元测试", "UNITTEST", "unittest.log"),
    ("覆盖率", "COVERAGE", "coverage.log"),
)

# 覆盖率统计范围（与根目录 pyproject.toml 的 [tool.coverage.run] source 一致）
COVERAGE_SCOPE = "app/core、app/utils"

_RAN_RE = re.compile(r"^Ran (\d+) tests?", re.MULTILINE)
_OK_RE = re.compile(r"^(OK|FAILED)(?:\s*\((.*)\))?\s*$", re.MULTILINE)
_COUNT_RE = re.compile(r"([a-z][a-z ]*?)=(\d+)")


def _read_log(directory: Path, name: str) -> str:
    path = directory / name
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _tail(text: str, limit: int = 80) -> str:
    lines = text.rstrip().splitlines()
    return "\n".join(lines[-limit:])


def _label(outcome: str) -> str:
    if outcome == "success":
        return "通过"
    if outcome == "skipped":
        return "未执行"
    if outcome == "cancelled":
        return "已取消"
    return "失败"


def _unittest_detail(log: str) -> str:
    """从 unittest 输出提取用例总数与通过/失败/错误/跳过数量。"""
    if not log:
        return ""
    ran = _RAN_RE.search(log)
    if not ran:
        return ""
    total = int(ran.group(1))
    status = _OK_RE.search(log)
    if not status:
        return f"{total} 个用例"
    counts = {key.strip(): int(value) for key, value in _COUNT_RE.findall(status.group(2) or "")}
    skipped = counts.get("skipped", 0)
    failed = counts.get("failures", 0) + counts.get("unexpected successes", 0)
    errors = counts.get("errors", 0)
    passed = max(total - skipped - failed - errors, 0)
    parts = [f"{passed} 通过"]
    if failed:
        parts.append(f"{failed} 失败")
    if errors:
        parts.append(f"{errors} 错误")
    if skipped:
        parts.append(f"{skipped} 跳过")
    return f"{total} 个用例：" + "，".join(parts)


def _problem_cases(log: str) -> list[str]:
    """从 unittest 输出提取失败/错误用例名。"""
    return [line.strip() for line in log.splitlines() if line.startswith(("FAIL:", "ERROR:"))]


def _coverage_detail(log: str) -> str:
    for line in log.splitlines():
        fields = line.split()
        if fields and fields[0] == "TOTAL" and len(fields) >= 4:
            stmts, miss, cover = fields[1:4]
            return f"{stmts} 条语句，{miss} 条未覆盖，覆盖率 {cover}（{COVERAGE_SCOPE}）"
    return ""


def _details(title: str, log: str, limit: int = 80) -> list[str]:
    body = _tail(log, limit)
    if not body:
        return []
    return [
        f"<details><summary>{title}</summary>",
        "",
        "```text",
        body,
        "```",
        "",
        "</details>",
        "",
    ]


def build_report(directory: Path) -> tuple[str, bool]:
    """返回 (Markdown 文本, 是否全部通过)。skipped / cancelled 均不计为通过。"""
    rows: list[str] = []
    sections: list[str] = []
    problem_cases: list[str] = []
    failed: list[str] = []
    cancelled: list[str] = []
    skipped: list[str] = []

    for name, env_key, log_name in CHECKS:
        outcome = os.environ.get(env_key, "skipped")
        log = _read_log(directory, log_name)
        label = _label(outcome)
        detail = ""
        if name == "单元测试":
            detail = _unittest_detail(log)
            problem_cases = _problem_cases(log)
        elif name == "覆盖率":
            detail = _coverage_detail(log)
        rows.append(f"| {name} | {label} | {detail or '—'} |")
        if outcome != "success":
            if outcome == "skipped":
                skipped.append(name)
            elif outcome == "cancelled":
                cancelled.append(name)
            else:
                failed.append(name)
            sections.extend(_details(f"{name} 输出（尾部）", log))

    total = len(CHECKS)
    passed = total - len(failed) - len(cancelled) - len(skipped)
    lines = [
        "## 测试与静态检查结果",
        "",
        "| 检查项 | 结果 | 详情 |",
        "| --- | --- | --- |",
        *rows,
        "",
    ]
    if not failed and not cancelled and not skipped:
        lines.append(f"**结论**：全部通过（{total} / {total}）")
    else:
        parts = [f"通过 {passed} / {total}"]
        if failed:
            parts.append("失败项 " + "、".join(failed))
        if cancelled:
            parts.append("已取消项 " + "、".join(cancelled))
        if skipped:
            parts.append("未执行项 " + "、".join(skipped))
        lines.append("**结论**：" + "；".join(parts))
    if problem_cases:
        lines.extend(["", "### 问题用例", ""])
        lines.extend(f"- `{case}`" for case in problem_cases[:10])
        if len(problem_cases) > 10:
            lines.append(f"- 其余 {len(problem_cases) - 10} 个见下方日志")
    lines.append("")
    lines.extend(sections)
    return "\n".join(lines), not failed and not cancelled and not skipped


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="生成 CI 运行摘要")
    parser.add_argument("--dir", default=".", help="日志所在目录（默认当前目录）")
    args = parser.parse_args(argv)

    report, ok = build_report(Path(args.dir))
    print(report)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
