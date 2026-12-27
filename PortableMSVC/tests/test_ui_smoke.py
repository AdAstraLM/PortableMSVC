"""UI 层冒烟测试（Qt offscreen 模式）。

无 PySide6 的环境会自动跳过；CI 还会设置 PORTABLEMSVC_SKIP_GUI=1 显式跳过
（即使镜像里意外装上了 PySide6 也不会误跑）。本地在 PortableMSVC/ 下用仓库根的 .venv 运行：
    uv run python -m unittest discover -s tests -q
"""

from __future__ import annotations

import os

# 必须在导入 PySide6 之前指定 offscreen 平台插件，避免无显示器环境创建窗口失败
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# CI 显式开关：把“故意不跑 GUI 用例”写成配置，而不是依赖“恰好没装 PySide6”
GUI_DISABLED_BY_ENV = bool(os.environ.get("PORTABLEMSVC_SKIP_GUI"))

try:
    from PySide6.QtWidgets import QApplication

    from app.core.models import EnvCheck, PipelineConfig, PipelineResult
    from app.ui.main_window import STAGES, MainWindow

    HAS_QT = True
except ImportError:  # 未安装 PySide6 或缺少 Qt 系统库：跳过 GUI 冒烟测试
    HAS_QT = False

SKIP_REASON = (
    "CI 显式跳过 GUI 冒烟（PORTABLEMSVC_SKIP_GUI=1）"
    if GUI_DISABLED_BY_ENV
    else "需要 PySide6（本地请用项目 .venv 运行）"
)
HAS_QT = HAS_QT and not GUI_DISABLED_BY_ENV


class _FakeSettings:
    """内存版 QSettings，避免测试读写真实用户配置目录。"""

    IniFormat = 0
    UserScope = 0

    def __init__(self, *args, **kwargs):
        self._data: dict = {}

    def value(self, key, default=None, type=None):
        return self._data.get(key, default)

    def setValue(self, key, value):
        self._data[key] = value

    def sync(self):
        pass


def _ensure_app():
    return QApplication.instance() or QApplication([])


@unittest.skipUnless(HAS_QT, SKIP_REASON)
class MainWindowSmokeTest(unittest.TestCase):
    """主窗口构建、配置收集、运行状态与结果展示的冒烟覆盖。"""

    @classmethod
    def setUpClass(cls):
        cls._app = _ensure_app()

    def setUp(self):
        patcher = mock.patch("app.ui.main_window.QSettings", _FakeSettings)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.win = MainWindow()
        self.addCleanup(self.win.close)

        self.tmp = Path(tempfile.mkdtemp(prefix="msvcgui_ui_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_constructs_with_defaults(self):
        win = self.win
        self.assertEqual(win.windowTitle(), "便携版 MSVC 工具链")
        self.assertEqual(win.vs_combo.currentData(), "latest")
        self.assertEqual(win.host_combo.currentData(), "x64")
        self.assertTrue(win.target_checks["x64"].isChecked())
        self.assertTrue(win.target_checks["x86"].isChecked())
        self.assertFalse(win.target_checks["arm64"].isChecked())
        self.assertTrue(win.pack_check.isChecked())
        self.assertEqual(win.pack_level_combo.currentData(), 5)
        self.assertTrue(win.vcpkg_check.isChecked())
        self.assertTrue(win.license_check.isChecked())
        self.assertFalse(win.preview_check.isChecked())
        self.assertTrue(win.result_panel.isHidden())
        self.assertTrue(win.cancel_btn.isHidden())
        self.assertEqual(len(win._stage_chips), len(STAGES))

    def test_collect_config_maps_all_fields(self):
        win = self.win
        win.output_edit.setText(str(self.tmp))
        win.vs_combo.setCurrentIndex(win.vs_combo.findData("2022"))
        win.host_combo.setCurrentIndex(win.host_combo.findData("arm64"))
        for arch, check in win.target_checks.items():
            check.setChecked(arch in ("x64", "arm64"))
        win.msvc_edit.setText(" 14.42 ")
        win.sdk_edit.setText("10.0.26100.0")
        win.preview_check.setChecked(True)
        win.pack_check.setChecked(False)
        win.pack_level_combo.setCurrentIndex(win.pack_level_combo.findData(9))
        win.vcpkg_check.setChecked(False)

        cfg = win._collect_config()

        self.assertIsInstance(cfg, PipelineConfig)
        self.assertEqual(cfg.vs, "2022")
        self.assertEqual(cfg.host, "arm64")
        self.assertEqual(cfg.targets, ["x64", "arm64"])
        self.assertEqual(cfg.msvc_version, "14.42")  # 首尾空格被清理
        self.assertEqual(cfg.sdk_version, "10.0.26100.0")
        self.assertTrue(cfg.preview)
        self.assertFalse(cfg.pack)
        self.assertEqual(cfg.pack_level, 9)
        self.assertFalse(cfg.vcpkg)
        self.assertTrue(cfg.accept_license)
        self.assertEqual(cfg.output_dir, self.tmp)
        self.assertEqual(cfg.validate(), [])

    def test_set_running_toggles_controls(self):
        win = self.win
        win._set_running(True)
        self.assertFalse(win.start_btn.isEnabled())
        self.assertFalse(win.env_check_btn.isEnabled())
        self.assertFalse(win.cancel_btn.isHidden())
        self.assertFalse(win.config_area.isEnabled())
        self.assertTrue(win.result_panel.isHidden())
        self.assertEqual(win.stage_label.text(), "执行中…")

        win._set_running(True, check_only=True)
        self.assertEqual(win.stage_label.text(), "环境检测中…")

        win._set_running(False)
        self.assertTrue(win.start_btn.isEnabled())
        self.assertTrue(win.config_area.isEnabled())
        self.assertTrue(win.cancel_btn.isHidden())
        self.assertEqual(win.stage_label.text(), "就绪")

    def test_progress_updates_segments_and_chips(self):
        win = self.win
        win._on_progress(50)
        self.assertEqual(win.progress_bar.value(), 50)
        self.assertEqual(win.progress_pct.text(), "50%")
        states = [chip.property("stageState") for chip in win._stage_chips]
        self.assertEqual(states[0], "done")  # 配置 0-2
        self.assertEqual(states[1], "active")  # 下载 2-84
        self.assertEqual(states[2], "idle")  # 解包 84-86

        win._on_progress(100)
        self.assertTrue(all(c.property("stageState") == "done" for c in win._stage_chips))

    def test_env_checks_are_appended_to_log(self):
        self.win._on_env_checks_done(
            [
                EnvCheck("网络连通", "info", "可访问"),
                EnvCheck("磁盘空间", "error", "不足"),
            ]
        )
        text = self.win.log_panel.toPlainText()
        self.assertIn("环境检测结果", text)
        self.assertIn("✓ 网络连通", text)
        self.assertIn("✗ 磁盘空间", text)
        self.assertIn("1 个阻断性问题", text)

    def test_success_shows_result_panel(self):
        archive = self.tmp / "PortableMSVC.7z"
        archive.write_bytes(b"x")
        bat = self.tmp / "setup_x64.bat"
        bat.write_text("x")
        result = PipelineResult(
            ok=True,
            msvc_dir=self.tmp,
            msvc_version="14.42",
            msvc_full="14.42.34433",
            sdk_version="10.0.26100.0",
            archive=archive,
            setup_bats=[bat],
        )

        self.win._on_succeeded(result)

        self.assertEqual(self.win.stage_label.text(), "完成")
        self.assertEqual(self.win.progress_bar.value(), 100)
        self.assertFalse(self.win.result_panel.isHidden())
        self.assertEqual(self.win.result_title.text(), "执行成功，工具链已就绪")
        detail = self.win.result_detail.text()
        self.assertIn("MSVC 版本：14.42.34433", detail)
        self.assertIn("10.0.26100.0", detail)
        self.assertIn("setup_x64.bat", detail)
        self.assertTrue(self.win.open_dir_btn.isEnabled())

    def test_cancel_button_reenabled_for_next_run(self):
        win = self.win
        win._worker = mock.Mock()
        win._set_running(True)
        win._on_cancel()
        self.assertFalse(win.cancel_btn.isEnabled())
        win._worker = None
        win._set_running(False)
        win._set_running(True)
        self.assertTrue(win.cancel_btn.isEnabled())

    def test_result_title_style_updates_with_state(self):
        from app.main import _load_stylesheet

        app = QApplication.instance()
        old_sheet = app.styleSheet()
        app.setStyleSheet(_load_stylesheet())
        try:
            win = self.win
            win._show_result(PipelineResult(ok=True), failed=False)
            success = win.result_title.palette().color(win.result_title.foregroundRole()).name()
            win._show_result(PipelineResult(ok=False, error="x"), failed=True)
            failed = win.result_title.palette().color(win.result_title.foregroundRole()).name()
            win._show_result(PipelineResult(ok=False, cancelled=True), cancelled=True)
            cancelled = win.result_title.palette().color(win.result_title.foregroundRole()).name()
            self.assertNotEqual(success, failed)
            self.assertNotEqual(success, cancelled)
            self.assertNotEqual(failed, cancelled)
        finally:
            app.setStyleSheet(old_sheet)

    def test_close_waits_for_running_catalog_worker(self):
        win = self.win
        worker = mock.Mock()
        worker.isRunning.return_value = True
        win._catalog_worker = worker
        self.assertFalse(win.close())
        self.assertTrue(win._close_pending)
        self.assertEqual(win.stage_label.text(), "正在结束版本拉取…")
        worker.isRunning.return_value = False
        win._on_catalog_finished()
        self.assertFalse(win._close_pending)

    def test_failure_and_cancel_states(self):
        win = self.win
        bad_dir = self.tmp / "PortableMSVC"
        bad_dir.mkdir()
        win._on_failed(PipelineResult(ok=False, error="boom", msvc_dir=bad_dir))
        self.assertEqual(win.stage_label.text(), "失败")
        self.assertEqual(win.result_title.text(), "执行失败")
        self.assertIn("boom", win.result_detail.text())
        self.assertIn("已生成的不完整目录", win.result_detail.text())
        self.assertTrue(win.open_dir_btn.isEnabled())

        win._reset_state()
        win._on_cancelled(PipelineResult(ok=False, cancelled=True, msvc_dir=bad_dir))
        self.assertEqual(win.stage_label.text(), "已取消")
        self.assertEqual(win.result_title.text(), "操作已取消")
        self.assertIn("已生成的不完整目录", win.result_detail.text())
        self.assertTrue(win.open_dir_btn.isEnabled())

    def test_env_check_cancel_message(self):
        win = self.win
        win._running_check_only = True
        win._on_cancelled(PipelineResult(ok=False, cancelled=True, error="环境检测已取消"))
        self.assertEqual(win.result_title.text(), "环境检测已取消")
        self.assertIn("未修改任何文件", win.result_detail.text())
        self.assertNotIn("下载缓存", win.result_detail.text())
        self.assertFalse(win.open_dir_btn.isEnabled())

    def test_failure_result_does_not_reuse_previous_success(self):
        win = self.win
        old_dir = self.tmp / "old"
        old_dir.mkdir()
        old_archive = self.tmp / "old.7z"
        old_archive.write_bytes(b"x")
        win._last_result = PipelineResult(ok=True, msvc_dir=old_dir, archive=old_archive)
        new_dir = self.tmp / "new"
        new_dir.mkdir()
        win._on_failed(PipelineResult(ok=False, error="boom", msvc_dir=new_dir))
        self.assertEqual(win._last_result.msvc_dir, new_dir)
        detail = win.result_detail.text()
        self.assertIn(str(new_dir), detail)
        self.assertNotIn(str(old_dir), detail)

    def test_start_worker_resets_previous_result(self):
        win = self.win
        win._last_result = PipelineResult(ok=True)

        class _FakePipelineWorker:
            def __init__(self, cfg, check_only=False):
                self.progress = mock.Mock()
                self.log = mock.Mock()
                self.env_checks_done = mock.Mock()
                self.succeeded = mock.Mock()
                self.cancelled = mock.Mock()
                self.failed = mock.Mock()
                self.finished = mock.Mock()

            def start(self):
                pass

            def isRunning(self):
                return False

        with mock.patch("app.ui.main_window.PipelineWorker", _FakePipelineWorker):
            win._start_worker(win._collect_config(), check_only=False)
        self.assertIsNone(win._last_result)

    def test_reset_state_restores_idle(self):
        win = self.win
        win._on_progress(60)
        win._on_log("something")
        win._on_succeeded(PipelineResult(ok=True))

        win._reset_state()

        self.assertEqual(win.progress_bar.value(), 0)
        self.assertEqual(win.progress_pct.text(), "0%")
        self.assertEqual(win.stage_label.text(), "就绪")
        self.assertTrue(win.result_panel.isHidden())
        self.assertEqual(win.log_panel.toPlainText(), "")
        self.assertTrue(win.start_btn.isEnabled())
        self.assertTrue(win.config_area.isEnabled())
        self.assertTrue(win.cancel_btn.isHidden())

    def test_corrupted_pack_level_falls_back_to_default(self):
        fake = _FakeSettings()
        fake._data["pack_level"] = "bad"
        self.win._settings = fake
        self.win._apply_defaults()
        self.assertEqual(self.win.pack_level_combo.currentData(), 5)

    def test_env_check_warns_when_log_setup_fails(self):
        win = self.win
        win.output_edit.setText(str(self.tmp))
        with (
            mock.patch("app.ui.main_window.logger.setup_log_file", side_effect=OSError("denied")),
            mock.patch("app.ui.main_window.QMessageBox.warning") as m_warn,
        ):
            win._on_env_check()
        m_warn.assert_called_once()
        self.assertEqual(m_warn.call_args.args[1], "输出目录不可用")
        self.assertIsNone(win._worker)
        self.assertNotIn("output_dir", win._settings._data)

    def test_invalid_config_not_saved(self):
        win = self.win
        win.output_edit.setText(str(self.tmp))
        for check in win.target_checks.values():
            check.setChecked(False)
        with mock.patch("app.ui.main_window.QMessageBox.warning") as m_warn:
            win._on_start()
        m_warn.assert_called_once()
        self.assertNotIn("targets", win._settings._data)

    def test_start_aborts_when_log_setup_fails(self):
        win = self.win
        win.output_edit.setText(str(self.tmp))
        with (
            mock.patch("app.ui.main_window.logger.setup_log_file", side_effect=OSError("denied")),
            mock.patch("app.ui.main_window.QMessageBox.warning") as m_warn,
        ):
            win._on_start()
        m_warn.assert_called_once()
        self.assertEqual(m_warn.call_args.args[1], "输出目录不可用")
        self.assertIsNone(win._worker)

    def test_version_menu_lists_fetched_versions(self):
        win = self.win
        win._catalog_versions = {"msvc": ["14.42"], "sdk": ["10.0.26100.0"]}
        menu = win._build_version_menu()
        texts = [action.text() for action in menu.actions() if not action.isSeparator()]
        self.assertIn("14.42", texts)
        self.assertIn("10.0.26100.0", texts)

    def test_version_choice_error_detects_unknown_version(self):
        win = self.win
        win._catalog_versions = {"msvc": ["14.42"], "sdk": ["10.0.26100.0"]}
        win.msvc_edit.setText("14.99")
        cfg = win._collect_config()
        self.assertIn("14.99", win._version_choice_error(cfg))

    def test_version_choice_error_accepts_prefix_and_full_sdk(self):
        win = self.win
        win._catalog_versions = {"msvc": ["14.42"], "sdk": ["10.0.26100.0"]}
        win.msvc_edit.setText("14.4")  # 唯一前缀
        win.sdk_edit.setText("10.0.26100.0")  # 完整 SDK 版本号
        cfg = win._collect_config()
        self.assertEqual(win._version_choice_error(cfg), "")

        win.sdk_edit.setText("10.0.26100")  # 三段前缀
        self.assertEqual(win._version_choice_error(win._collect_config()), "")
        win.sdk_edit.setText("26100")  # 单独 build 号
        self.assertEqual(win._version_choice_error(win._collect_config()), "")

        win._catalog_versions = {"msvc": ["14.40", "14.42"], "sdk": ["10.0.26100.0"]}
        win.msvc_edit.setText("14.4")  # 多个候选前缀不唯一
        self.assertIn("14.4", win._version_choice_error(win._collect_config()))

    def test_version_choice_error_skips_without_catalog(self):
        win = self.win
        win.msvc_edit.setText("14.99")
        cfg = win._collect_config()
        self.assertEqual(win._version_choice_error(cfg), "")

    def test_invalidate_catalog_clears_versions(self):
        win = self.win
        win._catalog_versions = {"msvc": ["14.42"]}
        win._catalog_request = ("latest", False)
        win._invalidate_catalog()
        self.assertEqual(win._catalog_versions, {})
        self.assertIsNone(win._catalog_request)

    def test_fetch_versions_records_request_context(self):
        win = self.win

        class _FakeCatalogWorker:
            def __init__(self, vs, preview=False):
                self.vs = vs
                self.preview = preview
                self.versions = mock.Mock()
                self.failed = mock.Mock()
                self.finished = mock.Mock()

            def start(self):
                pass

            def isRunning(self):
                return False

        with mock.patch("app.ui.main_window.CatalogWorker", _FakeCatalogWorker):
            win._on_fetch_versions()
        self.assertEqual(win._catalog_request, ("latest", False))

    def test_stale_catalog_result_ignored_after_channel_switch(self):
        win = self.win
        win._catalog_request = ("latest", False)
        win.vs_combo.setCurrentIndex(win.vs_combo.findData("2022"))  # 触发失效
        win._on_versions_ready({"msvc": ["14.42"], "sdk": ["10.0.26100.0"]})
        self.assertEqual(win._catalog_versions, {})
        self.assertIsNone(win._catalog_request)
        self.assertIn("已忽略过期通道的可用版本结果", win.log_panel.toPlainText())

    def test_stale_catalog_failure_ignored_after_preview_toggle(self):
        win = self.win
        win._catalog_request = ("latest", False)
        win.preview_check.setChecked(True)  # 触发失效
        with mock.patch("app.ui.main_window.QMessageBox.warning") as m_warn:
            win._on_versions_failed("boom")
        m_warn.assert_not_called()
        self.assertIsNone(win._catalog_request)
        self.assertIn("已忽略过期通道的版本拉取失败", win.log_panel.toPlainText())

    def test_current_catalog_result_accepted(self):
        win = self.win
        win._catalog_request = ("latest", False)
        with mock.patch.object(win, "_show_version_menu") as m_menu:
            win._on_versions_ready({"msvc": ["14.42"], "sdk": ["10.0.26100.0"]})
        self.assertEqual(win._catalog_versions["msvc"], ["14.42"])
        self.assertIsNone(win._catalog_request)
        m_menu.assert_called_once()


@unittest.skipUnless(HAS_QT, SKIP_REASON)
class AppEntryHelpersTest(unittest.TestCase):
    """app.main 中的路径/样式加载辅助函数（不启动事件循环）。"""

    @classmethod
    def setUpClass(cls):
        cls._app = _ensure_app()

    def test_dev_mode_helpers(self):
        import app.main as app_main
        from app.utils import logger

        self.assertFalse(logger.is_compiled())
        self.assertEqual(app_main._resource_root(), Path(app_main.__file__).resolve().parents[1])
        self.assertTrue(app_main._icon_path().exists())
        self.assertTrue(app_main._load_stylesheet())

    def test_settings_file_prefers_portable_dir(self):
        from app.ui import main_window as mw

        self.assertEqual(mw._settings_file().name, "PortableMSVC.ini")

    def test_settings_file_falls_back_when_dir_not_writable(self):
        from app.ui import main_window as mw

        with (
            mock.patch("app.ui.main_window.os.access", return_value=False),
            mock.patch(
                "app.ui.main_window.QStandardPaths.writableLocation",
                return_value="/fallback-config",
            ),
        ):
            self.assertEqual(mw._settings_file(), Path("/fallback-config/PortableMSVC.ini"))


if __name__ == "__main__":
    unittest.main()
