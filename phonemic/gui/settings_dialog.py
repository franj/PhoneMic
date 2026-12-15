# settings_dialog.py (完整文件)

"""
设置对话框 - 通用配置
支持窗口水平拉伸，便于后续扩展复杂配置（如动作映射表）
支持国际化（I18n）
"""
import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QFormLayout, QHBoxLayout,
    QGroupBox, QSpinBox, QComboBox, QCheckBox, QLabel,
    QDialogButtonBox, QScrollArea, QWidget, QMessageBox
)

from phonemic.utils.settings_manager import (
    SettingsManager,
    TUNNEL_MAX_ATTEMPTS_MIN,
    TUNNEL_MAX_ATTEMPTS_MAX,
    TUNNEL_MAX_ATTEMPTS_DEFAULT,
)
from phonemic.utils.i18n import I18n
from phonemic.utils import i18n
# 暂时导入 startup 桩（后续实现）
from phonemic.utils import startup

logger = logging.getLogger(__name__)

class SettingsDialog(QDialog):
    """应用设置对话框（可调整宽度）"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sm = SettingsManager.instance()
        self.i18n = I18n.instance()

        self.setWindowTitle(self.i18n.tr("settings.title"))
        self.setModal(True)

        self.setMinimumWidth(620)   # 两列各留约 300px，窄于此「手机端」说明文字会挤成细条

        self._setup_ui()
        self._load_settings()
        # 手机端「设置」里改了这两项 → 本对话框实时跟上（理由见 _sync_mobile_widgets）
        self.sm.setting_changed.connect(self._sync_mobile_widgets)
        self.accepted.connect(self._save_settings)

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(12, 12, 12, 12)
        main_layout.setSpacing(12)

        content_widget = QWidget()
        main_layout.addWidget(content_widget)
        columns_layout = QHBoxLayout(content_widget)
        columns_layout.setSpacing(16)
        columns_layout.setContentsMargins(0, 0, 0, 0)

        # 两列排布：左列「功能与设备」（悬浮窗 / 手机端 / 隧道），
        # 右列「应用行为与系统」（启动 / 关闭 / 其它）。列高尽量对齐，一屏看全；
        # 分组与控件均未改动，窗口仍可横向拉伸，两列等分。
        left_column = QVBoxLayout()
        left_column.setSpacing(16)
        left_column.addWidget(self._create_hud_group())
        # 上屏方式只由主界面菜单栏与托盘菜单提供，不进设置窗口
        left_column.addWidget(self._create_mobile_group())
        left_column.addWidget(self._create_tunnel_group())
        left_column.addStretch()

        right_column = QVBoxLayout()
        right_column.setSpacing(16)
        right_column.addWidget(self._create_startup_group())
        right_column.addWidget(self._create_close_action_group())
        right_column.addWidget(self._create_other_group())
        right_column.addStretch()

        columns_layout.addLayout(left_column, 1)
        columns_layout.addLayout(right_column, 1)

        self.button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)
        main_layout.addWidget(self.button_box)
        self.adjustSize()

    @staticmethod
    def set_combo_index(combo, data):
        index = combo.findData(data)
        if index >= 0:
            combo.setCurrentIndex(index)
        else:
            combo.setCurrentIndex(0)

    def _create_hud_group(self):
        group = QGroupBox(self.i18n.tr("settings.hud_group"))
        layout = QFormLayout(group)
        layout.setSpacing(12)
        layout.setContentsMargins(12, 16, 12, 12)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(1, 30)
        self.timeout_spin.setSuffix(self.i18n.tr("settings.seconds_suffix"))
        self.timeout_spin.setToolTip(self.i18n.tr("settings.hud_timeout_tooltip"))
        layout.addRow(self.i18n.tr("settings.hud_timeout") + ":", self.timeout_spin)

        self.font_combo = QComboBox()
        self.font_combo.addItem(self.i18n.tr("settings.font_follow_system"), "system")
        for size in [12, 14, 16, 18, 20, 22, 24]:
            self.font_combo.addItem(str(size), size)
        self.font_combo.setToolTip(self.i18n.tr("settings.font_size_tooltip"))
        layout.addRow(self.i18n.tr("settings.hud_font_size") + ":", self.font_combo)

        return group

    def _create_mobile_group(self):
        group = QGroupBox(self.i18n.tr("settings.mobile_group"))
        layout = QFormLayout(group)
        layout.setSpacing(12)
        layout.setContentsMargins(12, 16, 12, 12)

        self.max_records_spin = QSpinBox()
        self.max_records_spin.setRange(5, 50)
        self.max_records_spin.setSuffix(self.i18n.tr("settings.records_suffix"))
        self.max_records_spin.setToolTip(self.i18n.tr("settings.max_records_tooltip"))
        layout.addRow(self.i18n.tr("settings.max_records") + ":", self.max_records_spin)

        # 发送方式：留空表示不下发偏好，手机端沿用自身默认（自动发送）
        self.send_mode_combo = QComboBox()
        self.send_mode_combo.addItem(self.i18n.tr("settings.send_mode_default"), "")
        self.send_mode_combo.addItem(self.i18n.tr("settings.send_mode_auto"), "auto")
        self.send_mode_combo.addItem(self.i18n.tr("settings.send_mode_manual"), "manual")
        self.send_mode_combo.setToolTip(self.i18n.tr("settings.send_mode_tooltip"))
        layout.addRow(self.i18n.tr("settings.send_mode") + ":", self.send_mode_combo)

        # 说明：这两项在手机端「设置」tab 里也能改，那边的改动会实时反映到这里
        hint = QLabel(self.i18n.tr("settings.mobile_phone_hint"))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888; font-size: 11px;")
        layout.addRow(hint)

        return group

    def _create_tunnel_group(self):
        group = QGroupBox(self.i18n.tr("settings.tunnel_group"))
        layout = QFormLayout(group)
        layout.setSpacing(12)
        layout.setContentsMargins(12, 16, 12, 12)

        # 「最多尝试次数」：含首次，用尽才弹失败框并回退局域网。
        # 范围上限与 SettingsManager 的校验常量同源，避免两处各写一个数。
        self.tunnel_attempts_spin = QSpinBox()
        self.tunnel_attempts_spin.setRange(TUNNEL_MAX_ATTEMPTS_MIN, TUNNEL_MAX_ATTEMPTS_MAX)
        self.tunnel_attempts_spin.setSuffix(self.i18n.tr("settings.attempts_suffix"))
        self.tunnel_attempts_spin.setToolTip(
            self.i18n.tr("settings.tunnel_max_attempts_tooltip")
        )
        layout.addRow(
            self.i18n.tr("settings.tunnel_max_attempts") + ":",
            self.tunnel_attempts_spin,
        )

        return group

    def _sync_mobile_widgets(self, key: str, value) -> None:
        """手机端改了这两项配置时，让本对话框里的控件跟上（避免「打开着的对话框」显示旧值）。

        不这样做会有一个真实的覆盖风险：对话框开着 → 手机改了发送方式 → 用户回来点「确定」，
        `_save_settings` 会把对话框里的旧值整体写回，把手机刚改的覆盖掉。
        """
        if key == "mobile_max_records" and isinstance(value, int):
            self.max_records_spin.setValue(value)
        elif key == "mobile_send_mode":
            self.set_combo_index(self.send_mode_combo, value or "")

    def _create_close_action_group(self):
        group = QGroupBox(self.i18n.tr("settings.close_group"))
        layout = QFormLayout(group)
        layout.setSpacing(12)
        layout.setContentsMargins(12, 16, 12, 12)

        self.close_combo = QComboBox()
        # 占位项
        self.close_combo.addItem(self.i18n.tr("settings.close_placeholder"), None)
        model = self.close_combo.model()
        if model:
            item = model.item(0, 0)
            if item:
                item.setFlags(item.flags() & ~Qt.ItemIsSelectable)
        # 有效选项
        self.close_combo.addItem(self.i18n.tr("settings.close_quit"), "quit")
        self.close_combo.addItem(self.i18n.tr("settings.close_tray"), "tray")

        self.close_combo.setToolTip(self.i18n.tr("settings.close_tooltip"))
        layout.addRow(self.i18n.tr("settings.close_behavior") + ":", self.close_combo)

        return group

    def _create_startup_group(self):
        group = QGroupBox(self.i18n.tr("settings.startup_group"))
        layout = QFormLayout(group)
        layout.setSpacing(12)
        layout.setContentsMargins(12, 16, 12, 12)

        # 开机自启动复选框
        self.auto_start_check = QCheckBox(self.i18n.tr("settings.auto_start"))
        self.auto_start_check.setToolTip(self.i18n.tr("settings.auto_start_tooltip"))
        layout.addRow(self.auto_start_check)

        # 开机静默启动复选框（依赖开机自启）
        self.silent_start_check = QCheckBox(self.i18n.tr("settings.auto_start_silent"))
        self.silent_start_check.setToolTip(self.i18n.tr("settings.auto_start_silent_tooltip"))
        layout.addRow(self.silent_start_check)

        # 联动：自启状态变化时，启用/禁用静默复选框
        self.auto_start_check.toggled.connect(self._update_silent_check_state)

        # 网络选择策略下拉框
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(self.i18n.tr("settings.mode_auto"), "auto")
        self.mode_combo.addItem(self.i18n.tr("settings.mode_last"), "last")
        self.mode_combo.addItem(self.i18n.tr("settings.mode_ask"), "ask")
        self.mode_combo.setToolTip(self.i18n.tr("settings.mode_tooltip"))
        layout.addRow(self.i18n.tr("settings.mode_label") + ":", self.mode_combo)

        return group

    def _update_silent_check_state(self, auto_start_enabled: bool):
        """根据开机自启状态联动静默复选框：禁用时自动取消勾选"""
        self.silent_start_check.setEnabled(auto_start_enabled)
        if not auto_start_enabled:
            self.silent_start_check.setChecked(False)

    def _create_other_group(self):
        group = QGroupBox(self.i18n.tr("settings.other_group"))
        layout = QFormLayout(group)
        layout.setSpacing(12)
        layout.setContentsMargins(12, 16, 12, 12)

        self.lang_combo = QComboBox()
        self.lang_combo.clear()
        languages = i18n.get_available_languages()
        for code, display in languages:
            self.lang_combo.addItem(display, code)
        layout.addRow(self.i18n.tr("settings.language") + ":", self.lang_combo)

        return group

    def _load_settings(self):
        self.timeout_spin.setValue(self.sm.get("hud_timeout_sec", 5))

        font_val = self.sm.get("hud_font_size", 14)
        self.set_combo_index(self.font_combo, font_val)

        self.max_records_spin.setValue(self.sm.get("mobile_max_records", 10))
        self.set_combo_index(self.send_mode_combo, self.sm.get("mobile_send_mode", "") or "")

        self.tunnel_attempts_spin.setValue(
            self.sm.get("tunnel_max_attempts", TUNNEL_MAX_ATTEMPTS_DEFAULT)
        )

        # 关闭行为
        close_action = self.sm.get("close_action", None)
        if close_action == "quit":
            self.close_combo.setCurrentIndex(1)
        elif close_action == "tray":
            self.close_combo.setCurrentIndex(2)
        else:
            self.close_combo.setCurrentIndex(0)

        # 启动选项
        # 开机自启动状态从注册表读取
        auto_start_on = startup.is_auto_start_enabled()
        self.auto_start_check.setChecked(auto_start_on)
        # 静默启动偏好从配置读取（仅在自启开启时有意义）
        self.silent_start_check.setChecked(
            auto_start_on and self.sm.get("auto_start_silent", False)
        )
        # 同步初始启用/禁用状态
        self._update_silent_check_state(auto_start_on)
        # 网络选择策略
        mode = self.sm.get("network_selection_mode", "ask")
        self.set_combo_index(self.mode_combo, mode)

        lang = self.sm.get("language", "zh_CN")
        self.set_combo_index(self.lang_combo, lang)

    def _save_settings(self):
        self.sm.set("hud_timeout_sec", self.timeout_spin.value())

        selected_data = self.font_combo.currentData()
        if selected_data == "system":
            self.sm.set("hud_font_size", "system")
        else:
            self.sm.set("hud_font_size", selected_data)

        self.sm.set("mobile_max_records", self.max_records_spin.value())

        # 发送方式（""=默认，不下发偏好）
        self.sm.set("mobile_send_mode", self.send_mode_combo.currentData() or "")

        self.sm.set("tunnel_max_attempts", self.tunnel_attempts_spin.value())

        # 关闭行为
        current_index = self.close_combo.currentIndex()
        if current_index != 0:
            self.sm.set("close_action", self.close_combo.currentData())

        # 启动选项
        # 开机自启动：注册表实际生效，静默偏好作为启动参数
        auto_start_on = self.auto_start_check.isChecked()
        silent_pref = self.silent_start_check.isChecked()
        startup.set_auto_start_enabled(auto_start_on, silent=silent_pref)
        # 持久化静默偏好（即使自启关闭也存，下次开启自启时恢复更友好）
        self.sm.set("auto_start_silent", silent_pref)
        # 网络选择策略
        self.sm.set("network_selection_mode", self.mode_combo.currentData())

        old_lang = self.sm.get("language", "zh_CN")
        new_lang = self.lang_combo.currentData()
        if old_lang != new_lang:
            self.sm.set("language", new_lang)
            QMessageBox.information(
                self,
                self.i18n.tr("settings.restart_title"),
                self.i18n.tr("settings.restart_message")
            )