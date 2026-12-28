"""XDG launchers for a per-user PhoneMic source installation."""
import os
import sys
from pathlib import Path

from phonemic.utils.paths import get_app_root


def _xdg(name, default):
    path = Path(os.environ.get(name, ""))
    return path if path.is_absolute() else Path.home() / default


def autostart_path():
    return _xdg("XDG_CONFIG_HOME", ".config") / "autostart/phonemic.desktop"


def _command():
    # Desktop Entry Exec has two escaping layers. Keep the venv path, even
    # when its interpreter is a symlink to uv's shared Python installation.
    exe = sys.executable.replace("%", "%%")
    quoted = "".join("\\" + c if c in '\\"$`' else c for c in exe)
    return '"' + quoted.replace("\\", "\\\\") + '" -m phonemic.PhoneMic'


def write_launcher(path, silent=False):
    command = _command() + (" --silent" if silent else "")
    icon = get_app_root() / "LOGO.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "[Desktop Entry]\nType=Application\nName=PhoneMic\n"
        "Comment=Send voice typing from your phone to the desktop\n"
        "Comment[zh_CN]=用手机语音输入电脑文字\n"
        f"Exec={command}\nIcon={icon}\nTerminal=false\nCategories=Utility;\n",
        encoding="utf-8",
    )


def is_enabled():
    try:
        lines = autostart_path().read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return False
    return ("Hidden=true" not in lines and "X-GNOME-Autostart-enabled=false" not in lines
            and any("Exec=" + _command() + suffix in lines for suffix in ("", " --silent")))


def set_enabled(enabled, silent):
    path = autostart_path()
    if enabled:
        write_launcher(path, silent)
    else:
        path.unlink(missing_ok=True)


if __name__ == "__main__":
    launcher = _xdg("XDG_DATA_HOME", ".local/share") / "applications/phonemic.desktop"
    write_launcher(launcher)
    print(launcher)
