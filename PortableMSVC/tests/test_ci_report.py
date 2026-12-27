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
        self._write("unittest.log", "Ran 333 tests in 1s\n\nOK\n")
        self._write("coverage.log", "Name Stmts\nTOTAL 1341 0 100.0%\n")
        with mock.patch.dict(os.environ, ALL_ENV):
            report, ok = ci_report.build_report(self.tmp)
        self.assertTrue(ok)
        self.assertIn("| ruff lint | 通过 |", report)
        self.assertIn("Ran 333 tests，OK", report)
        self.assertIn("TOTAL 1341 0 100.0%", report)
        self.assertIn("**结论**：全部通过", report)

    def test_failure_and_skipped_distinguished(self):
        self._write("ruff.log", "E501 line too long")
        env = dict(ALL_ENV, RUFF="failure", RUFF_FORMAT="skipped")
        with mock.patch.dict(os.environ, env):
            report, ok = ci_report.build_report(self.tmp)
        self.assertFalse(ok)
        self.assertIn("| ruff lint | 失败 |", report)
        self.assertIn("| ruff format | 未执行 |", report)
        self.assertIn("**结论**：失败项 ruff lint；未执行项 ruff format", report)
        self.assertIn("E501 line too long", report)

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
            "Ran 3 tests in 0s\n\nFAILED (failures=1)\nFAIL: test_x (t.T)\n",
        )
        env = dict(ALL_ENV, UNITTEST="failure")
        with mock.patch.dict(os.environ, env):
            report, ok = ci_report.build_report(self.tmp)
        self.assertFalse(ok)
        self.assertIn("问题用例：FAIL: test_x (t.T)", report)


if __name__ == "__main__":
    unittest.main()
