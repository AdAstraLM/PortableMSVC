"""ci_report.py 运行摘要生成回归测试。"""

from __future__ import annotations

import importlib.util
import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location("ci_report", ROOT / "scripts" / "ci_report.py")
ci_report = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = ci_report
_spec.loader.exec_module(ci_report)

ALL_ENV = {
    "RUFF": "success",
    "RUFF_FORMAT": "success",
    "MYPY": "success",
    "ACTIONLINT": "success",
    "UNITTEST": "success",
    "COVERAGE": "success",
}


class BuildReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="msvcgui_ci_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _write(self, name: str, text: str):
        (self.tmp / name).write_text(text, encoding="utf-8")

    def test_all_success(self):
        self._write("unittest.log", "Ran 350 tests in 2s\n\nOK (skipped=40)\n")
        self._write("coverage.log", "Name Stmts Miss Cover\nTOTAL 1376 0 100.0%\n")
        with mock.patch.dict(os.environ, ALL_ENV):
            report, ok = ci_report.build_report(self.tmp)
        self.assertTrue(ok)
        self.assertIn("| 检查项 | 结果 | 详情 |", report)
        self.assertIn("| ruff lint | 通过 | — |", report)
        self.assertIn("| actionlint | 通过 | — |", report)
        self.assertIn("| 单元测试 | 通过 | 350 个用例：310 通过，40 跳过 |", report)
        self.assertIn(
            "| 覆盖率 | 通过 | 1376 条语句，0 条未覆盖，覆盖率 100.0%（app/core、app/utils） |",
            report,
        )
        self.assertIn("**结论**：全部通过（6 / 6）", report)
        self.assertNotIn("问题用例", report)

    def test_failure_and_skipped_distinguished(self):
        self._write("ruff.log", "E501 line too long")
        env = dict(ALL_ENV, RUFF="failure", RUFF_FORMAT="skipped")
        with mock.patch.dict(os.environ, env):
            report, ok = ci_report.build_report(self.tmp)
        self.assertFalse(ok)
        self.assertIn("| ruff lint | 失败 | — |", report)
        self.assertIn("| ruff format | 未执行 | — |", report)
        self.assertIn("**结论**：通过 4 / 6；失败项 ruff lint；未执行项 ruff format", report)
        self.assertIn("E501 line too long", report)

    def test_cancelled_label_and_conclusion(self):
        env = dict(ALL_ENV, MYPY="cancelled")
        with mock.patch.dict(os.environ, env):
            report, ok = ci_report.build_report(self.tmp)
        self.assertFalse(ok)
        self.assertIn("| mypy | 已取消 | — |", report)
        self.assertIn("**结论**：通过 5 / 6；已取消项 mypy", report)

    def test_main_returns_nonzero_when_skipped(self):
        env = dict(ALL_ENV, MYPY="skipped")
        with (
            mock.patch.dict(os.environ, env),
            redirect_stdout(io.StringIO()),
        ):
            rc = ci_report.main(["--dir", str(self.tmp)])
        self.assertEqual(rc, 1)

    def test_unittest_failure_lists_problem_cases(self):
        self._write(
            "unittest.log",
            "Ran 5 tests in 0s\n\nFAILED (failures=1, errors=1, skipped=1)\n"
            "FAIL: test_x (t.T)\nERROR: test_y (t.T)\n",
        )
        env = dict(ALL_ENV, UNITTEST="failure")
        with mock.patch.dict(os.environ, env):
            report, ok = ci_report.build_report(self.tmp)
        self.assertFalse(ok)
        self.assertIn("| 单元测试 | 失败 | 5 个用例：2 通过，1 失败，1 错误，1 跳过 |", report)
        self.assertIn("### 问题用例", report)
        self.assertIn("- `FAIL: test_x (t.T)`", report)
        self.assertIn("- `ERROR: test_y (t.T)`", report)

    def test_unittest_detail_variants(self):
        self.assertEqual(ci_report._unittest_detail(""), "")
        self.assertEqual(ci_report._unittest_detail("no summary here"), "")
        self.assertEqual(
            ci_report._unittest_detail("Ran 4 tests in 0s\n\nFAILED (failures=1)\n"),
            "4 个用例：3 通过，1 失败",
        )
        self.assertEqual(ci_report._unittest_detail("Ran 4 tests in 0s\n"), "4 个用例")
        self.assertEqual(
            ci_report._unittest_detail("Ran 4 tests in 0s\n\nOK (unexpected successes=1)\n"),
            "4 个用例：3 通过，1 失败",
        )

    def test_problem_cases_truncated_after_ten(self):
        cases = "\n".join(f"FAIL: test_{i} (t.T)" for i in range(12))
        self._write("unittest.log", f"Ran 12 tests in 0s\n\nFAILED (failures=12)\n{cases}\n")
        env = dict(ALL_ENV, UNITTEST="failure")
        with mock.patch.dict(os.environ, env):
            report, _ = ci_report.build_report(self.tmp)
        self.assertIn("- `FAIL: test_9 (t.T)`", report)
        self.assertNotIn("- `FAIL: test_10 (t.T)`", report)
        self.assertIn("- 其余 2 个见下方日志", report)

    def test_coverage_detail_fallback(self):
        self.assertEqual(ci_report._coverage_detail("Name Stmts\n"), "")
        self.assertEqual(ci_report._coverage_detail("TOTAL 10 0\n"), "")

    def test_all_skipped_without_env(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            report, ok = ci_report.build_report(self.tmp)
        self.assertFalse(ok)
        self.assertIn("| ruff lint | 未执行 | — |", report)
        self.assertIn(
            "**结论**：通过 0 / 6；未执行项 ruff lint、ruff format、mypy、actionlint、单元测试、覆盖率",
            report,
        )


if __name__ == "__main__":
    unittest.main()
