"""
SettingsManager 单元测试（适配精准信号 setting_changed）
运行方式: pytest tests/test_settings_manager.py -v
"""

import json
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QStandardPaths

from phonemic.utils import paths
from phonemic.utils.settings_manager import SettingsManager


@pytest.fixture(scope="session")
def qapp():
    """提供 QCoreApplication 实例（信号机制需要）"""
    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication([])
    yield app


@pytest.fixture
def mock_config_path(tmp_path):
    """临时替换 QStandardPaths 返回的配置目录"""
    mock_app_config = tmp_path / "PhoneMic/config"
    mock_app_config.mkdir(parents=True, exist_ok=True)

    def fake_writable_location():
        return Path(tmp_path)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(paths, "_get_local_app_data", fake_writable_location)
        yield mock_app_config


@pytest.fixture
def reset_singleton():
    """重置 SettingsManager 单例状态"""
    SettingsManager._instance = None
    yield
    SettingsManager._instance = None


def test_singleton(reset_singleton):
    """测试单例模式"""
    sm1 = SettingsManager.instance()
    sm2 = SettingsManager.instance()
    assert sm1 is sm2


def test_load_default_config_when_file_missing(mock_config_path, reset_singleton, monkeypatch):
    """配置文件不存在时，自动创建默认配置"""
    monkeypatch.setattr("phonemic.utils.system_lang.detect_system_language", lambda: "zh_CN")
    sm = SettingsManager.instance()
    config_file = mock_config_path / "settings.json"
    assert config_file.exists()

    assert sm.get("hud_timeout_sec") == 5
    assert sm.get("hud_font_size") == 14
    assert sm.get("hud_escape_enabled") is True
    assert sm.get("mobile_max_records") == 10
    assert sm.get("language") == "zh_CN"

    with open(config_file, "r", encoding="utf-8") as f:
        saved = json.load(f)
    assert saved["hud_timeout_sec"] == 5


def test_set_and_save(mock_config_path, reset_singleton):
    """修改配置后自动保存并发射精准信号"""
    sm = SettingsManager.instance()
    received_key = None
    received_value = None

    def on_changed(key, value):
        nonlocal received_key, received_value
        received_key = key
        received_value = value

    sm.setting_changed.connect(on_changed)

    sm.set("hud_timeout_sec", 10)
    sm.set("hud_font_size", "system")

    assert sm.get("hud_timeout_sec") == 10
    assert sm.get("hud_font_size") == "system"

    config_file = mock_config_path / "settings.json"
    with open(config_file, "r", encoding="utf-8") as f:
        saved = json.load(f)
    assert saved["hud_timeout_sec"] == 10
    assert saved["hud_font_size"] == "system"

    assert received_key == "hud_font_size"
    assert received_value == "system"


def test_set_same_value_no_save(mock_config_path, reset_singleton):
    """设置相同值时不应保存文件也不发射信号"""
    sm = SettingsManager.instance()
    config_file = mock_config_path / "settings.json"
    original_mtime = config_file.stat().st_mtime

    call_count = 0

    def on_changed(key, value):
        nonlocal call_count
        call_count += 1

    sm.setting_changed.connect(on_changed)

    sm.set("hud_timeout_sec", 5)
    time.sleep(0.01)
    new_mtime = config_file.stat().st_mtime
    assert new_mtime == original_mtime
    assert call_count == 0


def test_load_merges_new_default_keys(mock_config_path, reset_singleton):
    """旧配置文件缺少新增字段时，加载时自动合并默认值"""
    old_config = {
        "hud_timeout_sec": 3,
        "hud_font_size": 18,
        "mobile_max_records": 20,
        "language": "en-US"
    }
    config_file = mock_config_path / "settings.json"
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump(old_config, f)

    sm = SettingsManager.instance()
    assert sm.get("hud_escape_enabled") is True
    assert sm.get("network_selection_mode") == "ask"
    assert sm.get("last_network_mac") is None
    assert sm.get("close_action") is None
    assert sm.get("hud_timeout_sec") == 3


def test_load_corrupted_json_resets_to_default(mock_config_path, reset_singleton):
    """配置文件损坏（非法 JSON）时，重置为默认配置并覆盖原文件"""
    config_file = mock_config_path / "settings.json"
    with open(config_file, "w", encoding="utf-8") as f:
        f.write("this is not json{")

    sm = SettingsManager.instance()
    assert sm.get("hud_timeout_sec") == 5

    with open(config_file, "r", encoding="utf-8") as f:
        content = json.load(f)
    assert content["hud_timeout_sec"] == 5


def test_hud_font_size_type_validation(mock_config_path, reset_singleton):
    """类型校验：hud_font_size 只接受 int 或 "system" """
    invalid_config = {
        "hud_timeout_sec": 5,
        "hud_font_size": "14px",
        "hud_escape_enabled": True,
        "mobile_max_records": 10,
        "language": "zh-CN"
    }
    config_file = mock_config_path / "settings.json"
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump(invalid_config, f)

    sm = SettingsManager.instance()
    assert sm.get("hud_font_size") == 14

    sm.set("hud_font_size", "system")
    assert sm.get("hud_font_size") == "system"


def test_get_all_returns_copy(mock_config_path, reset_singleton):
    """get_all() 返回字典副本，修改返回的字典不影响内部状态"""
    sm = SettingsManager.instance()
    all_config = sm.get_all()
    all_config["hud_timeout_sec"] = 999
    assert sm.get("hud_timeout_sec") == 5


def test_connect_changed_convenience_method(mock_config_path, reset_singleton):
    """connect_changed 便捷方法：为特定 key 绑定回调，自动过滤"""
    sm = SettingsManager.instance()
    timeout_received = None
    font_received = None

    def on_timeout(value):
        nonlocal timeout_received
        timeout_received = value

    def on_font(value):
        nonlocal font_received
        font_received = value

    sm.connect_changed("hud_timeout_sec", on_timeout)
    sm.connect_changed("hud_font_size", on_font)

    sm.set("hud_timeout_sec", 8)
    assert timeout_received == 8
    assert font_received is None

    sm.set("hud_font_size", 16)
    assert font_received == 16


def test_setting_changed_signal_emits_key_and_value(mock_config_path, reset_singleton, qapp):
    """setting_changed 信号携带 (key, new_value)"""
    sm = SettingsManager.instance()
    received = []

    def handler(key, value):
        received.append((key, value))

    sm.setting_changed.connect(handler)
    sm.set("mobile_max_records", 15)
    sm.set("language", "en-US")

    assert len(received) == 2
    assert received[0] == ("mobile_max_records", 15)
    assert received[1] == ("language", "en-US")


def test_network_selection_mode_validation(mock_config_path, reset_singleton):
    """校验 network_selection_mode 只接受有效值"""
    invalid_config = {
        "hud_timeout_sec": 5,
        "hud_font_size": 14,
        "mobile_max_records": 10,
        "language": "zh_CN",
        "network_selection_mode": "invalid_mode"
    }
    config_file = mock_config_path / "settings.json"
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump(invalid_config, f)

    sm = SettingsManager.instance()
    assert sm.get("network_selection_mode") == "ask"


def test_e2ee_algorithm_none_migrates_to_tofu(mock_config_path, reset_singleton):
    """e2ee_algorithm: "none" 迁移为 auth_method: "tofu"（手动审批）"""
    config_file = mock_config_path / "settings.json"
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump({"e2ee_algorithm": "none"}, f)

    sm = SettingsManager.instance()
    assert sm.get("auth_method") == "tofu"
    assert sm.get("e2ee_algorithm") is None  # 旧键已删除


def test_e2ee_algorithm_auto_migrates_to_url_fragment(mock_config_path, reset_singleton):
    """e2ee_algorithm: "auto" 迁移为 auth_method: "url_fragment"（扫码认证）"""
    config_file = mock_config_path / "settings.json"
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump({"e2ee_algorithm": "auto"}, f)

    sm = SettingsManager.instance()
    assert sm.get("auth_method") == "url_fragment"
    assert sm.get("e2ee_algorithm") is None


def test_e2ee_algorithm_legacy_migrates_to_url_fragment(mock_config_path, reset_singleton):
    """历史算法值（xsalsa20/xchacha20）迁移为 auth_method: "url_fragment" """
    config_file = mock_config_path / "settings.json"
    for old_val in ("xchacha20", "xsalsa20"):
        SettingsManager._instance = None
        with open(config_file, "w", encoding="utf-8") as f:
            json.dump({"e2ee_algorithm": old_val}, f)
        sm = SettingsManager.instance()
        assert sm.get("auth_method") == "url_fragment"
        assert sm.get("e2ee_algorithm") is None


def test_auth_method_valid_values_kept(mock_config_path, reset_singleton):
    """合法 auth_method 值原样保留"""
    config_file = mock_config_path / "settings.json"
    for method in ("tofu", "url_fragment"):
        SettingsManager._instance = None
        with open(config_file, "w", encoding="utf-8") as f:
            json.dump({"auth_method": method}, f)
        sm = SettingsManager.instance()
        assert sm.get("auth_method") == method


def test_auth_method_invalid_value_reset_to_default(mock_config_path, reset_singleton):
    """非法 auth_method 值重置为默认 tofu"""
    config_file = mock_config_path / "settings.json"
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump({"auth_method": "bogus"}, f)

    sm = SettingsManager.instance()
    assert sm.get("auth_method") == "tofu"


def test_text_input_mode_direct_is_kept(mock_config_path, reset_singleton):
    """上屏方式三种取值都能持久化（漏加白名单会被静默重置为 paste）"""
    config_file = mock_config_path / "settings.json"
    for mode in ("paste", "type", "direct"):
        SettingsManager._instance = None
        with open(config_file, "w", encoding="utf-8") as f:
            json.dump({"text_input_mode": mode}, f)
        sm = SettingsManager.instance()
        assert sm.get("text_input_mode") == mode


def test_text_input_mode_invalid_value_reset_to_default(mock_config_path, reset_singleton):
    config_file = mock_config_path / "settings.json"
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump({"text_input_mode": "bogus_mode"}, f)

    sm = SettingsManager.instance()
    assert sm.get("text_input_mode") == "paste"


def test_mobile_send_mode_default_is_empty(mock_config_path, reset_singleton):
    """默认值为空串，表示不下发偏好，手机端用自己的默认（自动发送）"""
    sm = SettingsManager.instance()
    assert sm.get("mobile_send_mode") == ""


def test_mobile_send_mode_valid_values(mock_config_path, reset_singleton):
    config_file = mock_config_path / "settings.json"
    for mode in ("", "auto", "manual"):
        SettingsManager._instance = None
        with open(config_file, "w", encoding="utf-8") as f:
            json.dump({"mobile_send_mode": mode}, f)
        sm = SettingsManager.instance()
        assert sm.get("mobile_send_mode") == mode


def test_mobile_send_mode_invalid_value_reset_to_default(mock_config_path, reset_singleton):
    config_file = mock_config_path / "settings.json"
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump({"mobile_send_mode": "sometimes"}, f)

    sm = SettingsManager.instance()
    assert sm.get("mobile_send_mode") == ""


def test_mobile_quick_bar_defaults_to_off(mock_config_path, reset_singleton):
    """快捷按钮行出厂默认关闭：新装用户看到的界面与加这个功能之前一致。

    垃圾桶按钮默认仍是开的（那是原有界面的一部分），两者别一起改。
    """
    sm = SettingsManager.instance()
    assert sm.get("mobile_show_quick_bar") is False
    assert sm.get("mobile_show_clear_btn") is True
    assert sm.get("mobile_ios_voice_probe") is True


def test_mobile_quick_bar_missing_key_merges_as_off(mock_config_path, reset_singleton):
    """老配置文件里没有这个键 → 合并成关闭，而不是给它开一行它从没见过的按钮"""
    config_file = mock_config_path / "settings.json"
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump({"mobile_max_records": 20}, f)

    sm = SettingsManager.instance()
    assert sm.get("mobile_show_quick_bar") is False
    assert sm.get("mobile_max_records") == 20


def test_tunnel_max_attempts_default_is_five(mock_config_path, reset_singleton):
    """Cloudflare 最多尝试次数默认 5（含首次）——对应管理器的 DEFAULT_MAX_ATTEMPTS。"""
    sm = SettingsManager.instance()
    assert sm.get("tunnel_max_attempts") == 5


@pytest.mark.parametrize(
    "raw, expected",
    [
        pytest.param(999, 20, id="out-of-range-clamped"),
        pytest.param("abc", 5, id="bad-type-falls-back"),
    ],
)
def test_tunnel_max_attempts_load_validation(
    mock_config_path, reset_singleton, raw, expected
):
    """读盘时必须过一遍校验：越界夹回 20，脏类型回落默认。

    具体边界（1/20、bool 等）由 clamp_max_attempts 自己的参数化用例管；这里只守
    「加载路径确实调用了校验」，不重复枚举。
    """
    config_file = mock_config_path / "settings.json"
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump({"tunnel_max_attempts": raw}, f)

    sm = SettingsManager.instance()
    assert sm.get("tunnel_max_attempts") == expected


if __name__ == "__main__":
    pytest.main([__file__, "-v"])