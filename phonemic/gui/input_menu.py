"""Text insertion choices shared by the main window and system tray."""
import sys

from PySide6.QtGui import QActionGroup

from phonemic.utils.i18n import I18n

if sys.platform == "linux":
    LABELS = {"paste": "input_paste", "terminal": "input_terminal", "copy": "input_copy"}
else:
    LABELS = {"paste": "input_clipboard", "type": "input_type", "direct": "input_direct"}


def add_input_actions(menu, select):
    group = QActionGroup(menu)
    group.setExclusive(True)
    actions = {}
    tr = I18n.instance().tr
    for mode, label in LABELS.items():
        action = menu.addAction(tr("dashboard." + label))
        action.setCheckable(True)
        action.triggered.connect(lambda checked=False, choice=mode: select(choice))
        group.addAction(action)
        if mode == "direct":
            action.setToolTip(tr("settings.input_mode_tooltip"))
        actions[mode] = action
    return actions
