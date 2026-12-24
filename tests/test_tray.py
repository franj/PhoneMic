"""
SystemTray 托盘菜单单元测试。

托盘图标视为不可用（fixture 把 QSystemTrayIcon.isSystemTrayAvailable() 打桩成
False），_create_tray 会提前返回、不建真图标。因此这里直接调用 _create_tray_menu()
构建菜单，验证菜单结构与「上屏方式」勾选逻辑。
"""

import sys
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QSystemTrayIcon, QWidget

from phonemic.gui.commands_dialog import CommandsDialog
from phonemic.gui.dashboard import Dashboard
from phonemic.gui.dictionary_dialog import DictionaryDialog
from phonemic.gui.settings_dialog import SettingsDialog
from phonemic.gui.tray import SystemTray
from phonemic.tunnel.mode import TunnelMode
from phonemic.utils.settings_manager import SettingsManager

SECOND, THIRD = ("terminal", "copy") if sys.platform == "linux" else ("type", "direct")


@pytest.fixture
def tray(qtbot, tmp_path, monkeypatch):
    # 隔离配置：指向临时目录并重置单例，避免读写真实用户配置
    import phonemic.utils.settings_manager as sm_mod
    monkeypatch.setattr(sm_mod, "get_config_dir", lambda: tmp_path)
    # 本模块只验证菜单结构，不需要真托盘图标。但真机上 isSystemTrayAvailable() 返回
    # True 时 _create_tray() 会真的建出 QSystemTrayIcon 并 show()，它活到解释器收尾
    # 阶段才被销毁，进程会以 0xC0000005（访问违规）退出——15 条用例全过却拿不到
    # 绿灯退出码。强制走「托盘不可用」分支，退出码随之恢复 0。
    monkeypatch.setattr(
        QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False)
    )
    SettingsManager._instance = None
    try:
        with patch("phonemic.gui.dashboard.get_mode", return_value=TunnelMode.LAN):
            d = Dashboard("192.168.1.100", 12000)
            d._is_force_quitting = True  # prevent closeEvent tray access
            qtbot.addWidget(d)
            t = SystemTray(d, icon_path="")
            yield t
    finally:
        SettingsManager._instance = None


@pytest.fixture
def isolated_commands_dir(tmp_path, monkeypatch):
    """把 CommandsManager / DictionaryManager 的配置目录指向 tmp_path 并复位单例。

    两个对话框真实构造时会读 commands.json / dictionary.json，
    不隔离就会写进真实用户配置。
    """
    from phonemic.utils import commands_manager as cm_mod
    from phonemic.utils import dictionary_manager as dm_mod
    from phonemic.utils import paths as paths_mod

    monkeypatch.setattr(paths_mod, "_get_local_app_data", lambda: tmp_path)
    cm_mod.CommandsManager._instance = None
    dm_mod.DictionaryManager._instance = None
    yield tmp_path
    cm_mod.CommandsManager._instance = None
    dm_mod.DictionaryManager._instance = None


def _item_labels(menu):
    """按顺序返回菜单项标签，分隔线记为 None。"""
    return [None if a.isSeparator() else a.text() for a in menu.actions()]


class TestTrayMenuStructure:
    def test_labels_and_separators(self, tray):
        i18n = tray.i18n
        menu = tray._create_tray_menu()
        assert _item_labels(menu) == [
            i18n.tr("tray.menu_show"),
            None,
            i18n.tr("tray.menu_settings"),
            i18n.tr("dashboard.menu_command"),
            i18n.tr("dashboard.menu_dictionary"),
            None,
            *[i18n.tr(f"dashboard.input_{key}") for key in
              (("paste", "terminal", "copy") if sys.platform == "linux"
               else ("clipboard", "type", "direct"))],
            None,
            i18n.tr("tray.menu_about"),
            i18n.tr("tray.menu_quit"),
        ]


class TestTrayInputModeMenu:
    def test_default_is_paste(self, tray):
        tray._create_tray_menu()
        assert tray.input_actions["paste"].isChecked() is True
        assert tray.input_actions[SECOND].isChecked() is False
        assert tray.input_actions[THIRD].isChecked() is False

    def test_set_type_persists_and_checks(self, tray):
        tray._create_tray_menu()
        tray._set_input_mode(SECOND)
        assert tray.sm.get("text_input_mode") == SECOND
        assert tray.input_actions[SECOND].isChecked() is True
        assert tray.input_actions["paste"].isChecked() is False

    def test_switch_back_to_paste(self, tray):
        tray._create_tray_menu()
        tray._set_input_mode(SECOND)
        tray._set_input_mode("paste")
        assert tray.sm.get("text_input_mode") == "paste"
        assert tray.input_actions["paste"].isChecked() is True
        assert tray.input_actions[SECOND].isChecked() is False

    def test_triggering_action_switches(self, tray):
        """直接触发菜单项（等价于用户点击）也能切到模拟键盘。"""
        tray._create_tray_menu()
        tray.input_actions[SECOND].trigger()
        assert tray.sm.get("text_input_mode") == SECOND
        assert tray.input_actions[SECOND].isChecked() is True

    def test_external_change_syncs_checks(self, tray):
        """主界面菜单 / 偏好设置改动配置后，托盘勾选应同步。"""
        tray._create_tray_menu()
        tray.sm.set("text_input_mode", SECOND)
        assert tray.input_actions[SECOND].isChecked() is True
        assert tray.input_actions["paste"].isChecked() is False

    def test_uses_exclusive_group_like_dashboard(self, tray):
        """与主界面「上屏方式」菜单外观统一：用互斥组（Qt 画成单选圆点）。"""
        tray._create_tray_menu()
        group = tray.input_actions["paste"].actionGroup()
        assert group is not None
        assert group.isExclusive() is True
        assert tray.input_actions[SECOND].actionGroup() is group
        assert len(group.actions()) == 3

    def test_reclicking_selected_item_keeps_checked(self, tray):
        """互斥组：重复点击已选中项不会被取消勾选。"""
        tray._create_tray_menu()
        tray.input_actions[SECOND].trigger()
        assert tray.input_actions[SECOND].isChecked() is True
        assert tray.input_actions["paste"].isChecked() is False

    def test_sync_without_menu_is_safe(self, tray):
        """托盘不可用、菜单未构建时同步不应抛异常。"""
        tray._sync_input_checks()  # 无 _act_input_paste，应安全返回


class TestTrayDirectInputMenu:
    def test_set_direct_persists_and_checks(self, tray):
        tray._create_tray_menu()
        tray._set_input_mode(THIRD)
        assert tray.sm.get("text_input_mode") == THIRD
        assert tray.input_actions[THIRD].isChecked() is True
        assert tray.input_actions["paste"].isChecked() is False
        assert tray.input_actions[SECOND].isChecked() is False

    def test_triggering_action_switches(self, tray):
        tray._create_tray_menu()
        tray.input_actions[THIRD].trigger()
        assert tray.sm.get("text_input_mode") == THIRD
        assert tray.input_actions[THIRD].isChecked() is True

    def test_external_change_syncs_checks(self, tray):
        tray._create_tray_menu()
        tray.sm.set("text_input_mode", THIRD)
        assert tray.input_actions[THIRD].isChecked() is True
        assert tray.input_actions["paste"].isChecked() is False


class TestTrayDialogEntries:
    """托盘菜单里的两个对话框入口：parent 必须是 QWidget。

    回归：_open_commands_dialog 曾把 SystemTray（QObject）当 parent 传给
    QDialog —— QDialog.__init__(parent) 只接受 QWidget | None，于是**从托盘
    右键点「命令配置」必抛 TypeError**；从主窗口菜单进入则正常（那里 self 是
    QMainWindow），所以这条路径长期没人碰到。
    """

    @staticmethod
    def _spy_on(dialog_cls, mocker):
        """记录 parent 但走**真实** __init__，并让 exec 不进入事件循环。"""
        recorded = []
        real_init = dialog_cls.__init__

        def recording_init(self, parent=None, *args, **kwargs):
            recorded.append(parent)
            real_init(self, parent, *args, **kwargs)

        mocker.patch.object(dialog_cls, "__init__", recording_init)
        mocker.patch.object(dialog_cls, "exec", return_value=0)
        return recorded

    def test_open_commands_dialog_passes_dashboard(self, tray, isolated_commands_dir, mocker):
        recorded = self._spy_on(CommandsDialog, mocker)

        tray._open_commands_dialog()

        assert recorded == [tray.dashboard]

    def test_open_settings_dialog_passes_dashboard(self, tray, isolated_commands_dir, mocker):
        recorded = self._spy_on(SettingsDialog, mocker)

        tray._open_settings()

        assert recorded == [tray.dashboard]

    def test_open_dictionary_dialog_passes_dashboard(self, tray, isolated_commands_dir, mocker):
        recorded = self._spy_on(DictionaryDialog, mocker)

        tray._open_dictionary_dialog()

        assert recorded == [tray.dashboard]

    def test_dialog_parent_must_be_qwidget(self, tray, mocker):
        """用替身锁住类型契约：即便将来 Qt 放宽构造签名，也不该传 QObject。"""
        seen = []

        class _FakeDialog:
            def __init__(self, parent=None, *args, **kwargs):
                seen.append(parent)

            def exec(self, *args, **kwargs):
                return 0

        mocker.patch("phonemic.gui.tray.CommandsDialog", _FakeDialog)
        mocker.patch("phonemic.gui.tray.DictionaryDialog", _FakeDialog)
        mocker.patch("phonemic.gui.tray.SettingsDialog", _FakeDialog)

        tray._open_commands_dialog()
        tray._open_dictionary_dialog()
        tray._open_settings()

        assert len(seen) == 3
        for parent in seen:
            assert isinstance(parent, QWidget)
