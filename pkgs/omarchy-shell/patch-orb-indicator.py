import pathlib
import sys


def replace_once(src: str, old: str, new: str, label: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(f"Expected 1 match for {label}, found {count}")
    return src.replace(old, new, 1)


def patch_bar_indicators(out: pathlib.Path) -> None:
    ind_dir = out / "shell" / "plugins" / "bar" / "indicators"
    if ind_dir.is_dir():
        orb_afk = ind_dir / "OrbAfk.qml"
        orb_afk.write_text(
            "\n".join([
                "import QtQuick",
                "import qs.Commons",
                "import qs.Ui",
                "",
                "BarIndicator {",
                "  id: root",
                "",
                '  readonly property var notificationService: bar?.shell?.firstPartyServiceFor("omarchy.notifications")',
                "  readonly property bool afk: notificationService ? notificationService.decisionAfkMode === true : false",
                "",
                "  active: afk",
                '  activeText: "󰒲"',
                '  inactiveText: "󰔟"',
                '  activeTooltipText: "Orb AFK (0s auto-resume) — click for Focus (300s)"',
                '  inactiveTooltipText: "Orb Focus (300s countdown) — click for AFK (0s auto-resume)"',
                "",
                "  onPressed: function() {",
                "    if (root.notificationService) {",
                "      root.notificationService.toggleDecisionMode()",
                "    }",
                "  }",
                "}",
                "",
            ]),
            encoding="utf-8",
        )

    widgets_ind = out / "shell" / "plugins" / "bar" / "widgets" / "Indicators.qml"
    if widgets_ind.is_file():
        src = widgets_ind.read_text(encoding="utf-8")
        old_entries = '  readonly property var defaultIndicatorEntries: [ "PasswordlessSudo", "PasswordlessLogin", "ScreenRecording", "RemoteSession", "Reminder", "NightLight", "Dnd", "StayAwake" ]'
        new_entries = '  readonly property var defaultIndicatorEntries: [ "PasswordlessSudo", "PasswordlessLogin", "ScreenRecording", "RemoteSession", "Reminder", "NightLight", "Dnd", "OrbAfk", "StayAwake" ]'
        src = replace_once(src, old_entries, new_entries, "Indicators.qml defaultIndicatorEntries")
        widgets_ind.write_text(src, encoding="utf-8")



patch_bar_indicators(pathlib.Path(sys.argv[1]))
