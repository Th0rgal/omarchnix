#!/usr/bin/env python3
"""Add a subtle, Orb-safe "Clear all" / "Clear group" frosted floating pill and
keyboard/gesture shortcuts to omarchy-shell's notification deck.

Design invariants:
- Zero chrome at rest: the pill only appears when >= 2 dismissible (non-Orb)
  notifications are present AND the pointer hovers the deck or keyboard mode is
  active.
- Zero layout shift: anchored below the deck inside the same PanelWindow and
  hover/input mask, below hoverArea's z-order so moving the pointer onto the
  pill never flickers collapseGrace.
- Orb-safe by default: clicking "Clear all" or invoking `dismissAll` clears
  standard notifications while preserving live `orb_*` approval/decision cards.
  Shift+Click (or `dismissAll all`) clears everything including Orb cards.
- Zero idle timers: counts recompute reactively on layoutRevision / model changes.
"""

import pathlib
import sys


def replace_once(src: str, old: str, new: str, label: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(f"Expected 1 match for {label}, found {count}")
    return src.replace(old, new, 1)


def patch_toast_qml(out: pathlib.Path) -> None:
    path = out / "shell" / "plugins" / "notifications" / "Toast.qml"
    if not path.is_file():
        return
    src = path.read_text(encoding="utf-8")

    src = replace_once(
        src,
        "  signal dismissed()",
        "  signal dismissed()\n  signal groupDismissed()",
        "Toast.qml groupDismissed signal",
    )

    src = replace_once(
        src,
        "                  onClicked: card.dismissed()",
        "                  onClicked: function(mouse) {\n"
        "                    if (mouse && (mouse.modifiers & Qt.ShiftModifier)) card.groupDismissed()\n"
        "                    else card.dismissed()\n"
        "                  }",
        "Toast.qml Shift+Click on close mark dismisses group",
    )

    src = replace_once(
        src,
        "      onClicked: function(mouse) {\n"
        "        if (mouse.button === Qt.LeftButton) card.activated()\n"
        "        else card.dismissed()\n"
        "      }",
        "      onClicked: function(mouse) {\n"
        "        if (mouse.button === Qt.LeftButton) card.activated()\n"
        "        else if (mouse.modifiers & Qt.ShiftModifier) card.groupDismissed()\n"
        "        else card.dismissed()\n"
        "      }",
        "Toast.qml Shift+RightClick dismisses group",
    )

    path.write_text(src, encoding="utf-8")


def patch_service_qml(out: pathlib.Path) -> None:
    path = out / "shell" / "plugins" / "notifications" / "Service.qml"
    if not path.is_file():
        return
    src = path.read_text(encoding="utf-8")

    if "import qs.Ui" not in src:
        src = replace_once(
            src,
            "import qs.Commons as Commons",
            "import qs.Commons as Commons\nimport qs.Ui",
            "Service.qml import qs.Ui",
        )

    # Reactive dismissible counts (excluding live orb_* approval/decision cards)
    src = replace_once(
        src,
        "  property int layoutRevision: 0",
        "  property int layoutRevision: 0\n"
        "  property int dismissibleCount: 0\n"
        "  property int openDeckDismissibleCount: 0\n"
        '  property string openDeckLabel: ""\n'
        "  onLayoutRevisionChanged: recomputeDismissibleCounts()\n"
        "  onOpenDeckChanged: recomputeDismissibleCounts()",
        "Service.qml dismissible count properties",
    )

    src = replace_once(
        src,
        "  onExpandedChanged: fresh = ({})",
        "  onExpandedChanged: {\n"
        "    fresh = ({})\n"
        "    recomputeDismissibleCounts()\n"
        "  }",
        "Service.qml onExpandedChanged recomputeDismissibleCounts",
    )

    # Keyboard mode: pass modifiers + support Shift+Delete / Shift+Backspace / X
    src = replace_once(
        src,
        "  // True when the key was ours.\n"
        "  function keyboardPressed(key, text) {",
        "  // True when the key was ours.\n"
        "  function keyboardPressed(key, text, modifiers) {\n"
        "    var mods = Number(modifiers || 0)",
        "Service.qml keyboardPressed modifiers signature",
    )

    src = replace_once(
        src,
        "    } else if (key === Qt.Key_Delete || key === Qt.Key_Backspace) {\n"
        "      var at = keyboardOrder().indexOf(selected)\n"
        '      closeToast(selected, "dismissed")\n'
        "      keepSelection(at)",
        "    } else if (key === Qt.Key_Delete || key === Qt.Key_Backspace) {\n"
        "      if (mods & Qt.ShiftModifier) {\n"
        "        stopKeyboard()\n"
        '        clearDismissible("dismissed", true)\n'
        "      } else {\n"
        "        var at = keyboardOrder().indexOf(selected)\n"
        '        closeToast(selected, "dismissed")\n'
        "        keepSelection(at)\n"
        "      }\n"
        "    } else if (key === Qt.Key_X) {\n"
        "      stopKeyboard()\n"
        '      if (mods & Qt.ShiftModifier) clearAll("dismissed", true)\n'
        '      else clearDismissible("dismissed", true)',
        "Service.qml keyboardPressed Shift+Delete/Backspace and X clear all",
    )

    src = replace_once(
        src,
        "          event.accepted = service.keyboardPressed(event.key, event.text)",
        "          event.accepted = service.keyboardPressed(event.key, event.text, event.modifiers)",
        "Service.qml Keys.onPressed pass modifiers",
    )

    # Clear helpers (Orb-safe clearDismissible + clearGroup)
    old_clear_all = (
        "  function clearAll(reason, instant) {\n"
        "    var keys = Object.keys(liveKeys)\n"
        "    closeToasts(keys, reason, instant)\n"
        "    return keys.length\n"
        "  }"
    )
    new_clear_helpers = "\n".join([
        "  function isOrbRow(row) {",
        "    if (!row) return false",
        '    if (String(row.orbKind || "") !== "") return true',
        '    return String(row.key || "").indexOf("orb_") === 0',
        "  }",
        "",
        "  function recomputeDismissibleCounts() {",
        "    var total = 0",
        "    var openCount = 0",
        '    var label = ""',
        "    for (var i = 0; i < toasts.count; i++) {",
        "      var row = toasts.get(i)",
        "      if (!row || leaving[row.key] || isOrbRow(row)) continue",
        "      total++",
        "      if (expanded && openDeck && Layout.groupKeyFor(row) === openDeck) {",
        "        openCount++",
        "        if (!label) {",
        '          var raw = String(row.source || row.app || "").trim()',
        '          if (raw === "omarchy-action" || raw === "notify-send") raw = ""',
        "          label = raw.length > 16 ? (raw.slice(0, 15) + \"…\") : raw",
        "        }",
        "      }",
        "    }",
        "    dismissibleCount = total",
        "    openDeckDismissibleCount = openCount",
        "    openDeckLabel = label",
        "  }",
        "",
        "  function clearAll(reason, instant) {",
        "    var keys = Object.keys(liveKeys)",
        "    closeToasts(keys, reason, instant)",
        "    return keys.length",
        "  }",
        "",
        "  // Clear every standard notification while preserving live Orb approval/decision cards.",
        "  function clearDismissible(reason, instant) {",
        "    var keys = []",
        "    for (var key in liveKeys) {",
        '      if (key.indexOf("orb_") === 0) continue',
        "      keys.push(key)",
        "    }",
        '    if (keys.length > 0) closeToasts(keys, reason || "dismissed", instant)',
        "    return keys.length",
        "  }",
        "",
        "  function clearGroup(groupKey, reason, instant) {",
        '    var target = String(groupKey || "")',
        "    if (!target) return 0",
        "    var keys = []",
        "    for (var i = 0; i < toasts.count; i++) {",
        "      var row = toasts.get(i)",
        "      if (!row || leaving[row.key] || isOrbRow(row)) continue",
        "      if (Layout.groupKeyFor(row) === target) keys.push(String(row.key))",
        "    }",
        '    if (keys.length > 0) closeToasts(keys, reason || "dismissed", instant)',
        "    return keys.length",
        "  }",
    ])
    src = replace_once(src, old_clear_all, new_clear_helpers, "Service.qml clearDismissible and clearGroup")

    # IPC dismissAll: keep 0-arg signature for strict Quickshell IpcHandler arity
    # (Orb-safe by default; expose dismissAllIncludingOrb + dismissGroup separately).
    old_ipc_dismiss_all = (
        '    // Every card, every stack.\n'
        '    function dismissAll(): string { service.clearAll("dismissed", true); return "ok" }'
    )
    new_ipc_dismiss_all = "\n".join([
        "    // Every dismissible card (preserves live Orb approval/decision cards).",
        '    function dismissAll(): string { service.clearDismissible("dismissed", true); return "ok" }',
        "",
        "    // Every card, including transient Orb approval/decision cards.",
        '    function dismissAllIncludingOrb(): string { service.clearAll("dismissed", true); return "ok" }',
        "",
        "    function dismissGroup(groupKey: string): string {",
        '      return service.clearGroup(groupKey, "dismissed", true) > 0 ? "ok" : "none"',
        "    }",
    ])
    src = replace_once(src, old_ipc_dismiss_all, new_ipc_dismiss_all, "Service.qml IPC dismissAll/dismissGroup")

    # Extend mask, clipper, and deck to host the subtle bottom floating Clear pill
    old_mask_and_clipper = "\n".join([
        "      mask: Region { item: surface.showingNotifications ? deck : null }",
        "",
        "      Item {",
        "        focus: surface.takesKeyboard",
        "        Keys.onPressed: function(event) {",
        "          event.accepted = service.keyboardPressed(event.key, event.text, event.modifiers)",
        "        }",
        "      }",
        "",
        "      Item {",
        "        id: clipper",
        "        visible: surface.showingNotifications",
        "        anchors.right: parent.right",
        "        anchors.top: parent.top",
        "        anchors.topMargin: surface.margins.top",
        "        // Room for the arrival's scale animation, and the gap from the edge.",
        "        readonly property int motionInset: Style.spacing.sm",
        "        width: service.notificationWidth + motionInset + surface.margins.right",
        "        height: deck.y + deck.height + motionInset",
        "        clip: true",
        "",
        "        Item {",
        "          id: deck",
        "          x: clipper.motionInset",
        "          width: service.notificationWidth",
        "          height: service.deckHeight",
    ])
    new_mask_and_clipper = "\n".join([
        "      readonly property bool showClearPill: surface.showingNotifications",
        "          && service.dismissibleCount >= 2",
        "          && (service.pointerIn || service.keyboardMode)",
        "      readonly property real clearPillGap: Style.space(6)",
        "      readonly property real clearPillHeight: Style.space(26)",
        "      readonly property real clearFooterRoom: showClearPill ? (clearPillGap + clearPillHeight) : 0",
        "",
        "      mask: Region { item: surface.showingNotifications ? deck : null }",
        "",
        "      Item {",
        "        focus: surface.takesKeyboard",
        "        Keys.onPressed: function(event) {",
        "          event.accepted = service.keyboardPressed(event.key, event.text, event.modifiers)",
        "        }",
        "      }",
        "",
        "      Item {",
        "        id: clipper",
        "        visible: surface.showingNotifications",
        "        anchors.right: parent.right",
        "        anchors.top: parent.top",
        "        anchors.topMargin: surface.margins.top",
        "        // Room for the arrival's scale animation, and the gap from the edge.",
        "        readonly property int motionInset: Style.spacing.sm",
        "        width: service.notificationWidth + motionInset + surface.margins.right",
        "        height: deck.y + deck.height + motionInset",
        "        clip: true",
        "",
        "        Item {",
        "          id: deck",
        "          x: clipper.motionInset",
        "          width: service.notificationWidth",
        "          height: service.deckHeight + surface.clearFooterRoom",
    ])
    src = replace_once(src, old_mask_and_clipper, new_mask_and_clipper, "Service.qml clipper/deck clearFooterRoom")

    # Wire onGroupDismissed on Toast and add the subtle frosted Clear All pill inside deck
    old_toast_tail = "\n".join([
        '              onDismissed: { service.stopKeyboard(); service.closeToast(model.key, "dismissed") }',
        "            }",
        "          }",
        "        }",
        "      }",
    ])
    new_toast_tail = "\n".join([
        '              onDismissed: { service.stopKeyboard(); service.closeToast(model.key, "dismissed") }',
        '              onGroupDismissed: { service.stopKeyboard(); service.clearGroup(Layout.groupKeyFor(model), "dismissed", false) }',
        "            }",
        "          }",
        "",
        "          // Subtle frosted Clear pill: appears below the deck only on hover / keyboard mode",
        "          // when >= 2 dismissible notifications are live (zero chrome at rest, zero layout shift).",
        "          BorderSurface {",
        "            id: clearPill",
        "            z: 2000",
        "            anchors.right: parent.right",
        "            y: service.deckHeight + surface.clearPillGap",
        "            height: surface.clearPillHeight",
        "            width: clearRow.implicitWidth",
        "            radius: Style.cornerRadius",
        "            color: Commons.Color.notifications.background",
        '            borderSpec: Border.surfaceSpec("notifications", "border", Commons.Color.notifications.border, 1)',
        "            opacity: surface.showClearPill ? 1 : 0",
        "            visible: opacity > 0.01",
        "            enabled: surface.showClearPill",
        "            clip: true",
        "            Behavior on opacity { NumberAnimation { duration: Style.duration(150); easing.type: Easing.OutCubic } }",
        "",
        "            readonly property color dimColor: Qt.darker(Commons.Color.notifications.text, 1.4)",
        "            readonly property color ruleColor: Qt.rgba(dimColor.r, dimColor.g, dimColor.b, 0.35)",
        "            readonly property bool showGroupSegment: service.expanded",
        "                && service.openDeckDismissibleCount >= 2",
        "                && service.openDeckDismissibleCount < service.dismissibleCount",
        '                && service.openDeckLabel !== ""',
        "",
        "            function pointerInItem(item) {",
        "              if (!surface.showClearPill || !service.pointerIn) return false",
        "              var o = item.mapToItem(deck, 0, 0)",
        "              return service.hoverX >= o.x && service.hoverX <= o.x + item.width",
        "                  && service.hoverY >= o.y && service.hoverY <= o.y + item.height",
        "            }",
        "",
        "            Row {",
        "              id: clearRow",
        "              height: parent.height",
        "              spacing: 0",
        "",
        "              // Optional left segment: clear only the currently expanded app stack",
        "              Item {",
        "                id: clearGroupSeg",
        "                visible: clearPill.showGroupSegment",
        "                width: visible ? (clearGroupLabel.implicitWidth + Style.space(18)) : 0",
        "                height: parent.height",
        "                readonly property bool hot: clearPill.pointerInItem(clearGroupSeg)",
        "",
        "                Rectangle {",
        "                  anchors.fill: parent",
        "                  anchors.margins: 1",
        "                  color: clearGroupSeg.hot ? Style.hoverFillFor(Commons.Color.notifications.text, Commons.Color.accent) : \"transparent\"",
        "                  Behavior on color { ColorAnimation { duration: Style.duration(120) } }",
        "                }",
        "",
        "                Text {",
        "                  id: clearGroupLabel",
        "                  anchors.centerIn: parent",
        "                  textFormat: Text.PlainText",
        '                  text: "Clear " + service.openDeckLabel + " · " + service.openDeckDismissibleCount',
        "                  color: clearGroupSeg.hot ? Commons.Color.notifications.text : clearPill.dimColor",
        "                  font.family: Style.font.family",
        "                  font.pixelSize: Style.font.caption",
        "                }",
        "",
        "                MouseArea {",
        "                  anchors.fill: parent",
        "                  cursorShape: Qt.PointingHandCursor",
        "                  onClicked: {",
        "                    service.stopKeyboard()",
        '                    service.clearGroup(service.openDeck, "dismissed", false)',
        "                  }",
        "                }",
        "              }",
        "",
        "              Rectangle {",
        "                visible: clearPill.showGroupSegment",
        "                width: 1",
        "                height: parent.height - 2",
        "                anchors.verticalCenter: parent.verticalCenter",
        "                color: clearPill.ruleColor",
        "              }",
        "",
        "              // Primary segment: Orb-safe Clear all (Shift+Click includes Orb cards)",
        "              Item {",
        "                id: clearAllSeg",
        "                width: clearAllContent.implicitWidth + Style.space(18)",
        "                height: parent.height",
        "                readonly property bool hot: clearPill.pointerInItem(clearAllSeg)",
        "",
        "                Rectangle {",
        "                  anchors.fill: parent",
        "                  anchors.margins: 1",
        "                  color: clearAllSeg.hot ? Style.hoverFillFor(Commons.Color.notifications.text, Commons.Color.accent) : \"transparent\"",
        "                  Behavior on color { ColorAnimation { duration: Style.duration(120) } }",
        "                }",
        "",
        "                Row {",
        "                  id: clearAllContent",
        "                  anchors.centerIn: parent",
        "                  spacing: Style.space(5)",
        "",
        "                  Text {",
        "                    anchors.verticalCenter: parent.verticalCenter",
        "                    textFormat: Text.PlainText",
        '                    text: "✕"',
        "                    color: clearAllSeg.hot ? Commons.Color.notifications.text : clearPill.dimColor",
        "                    font.pixelSize: Style.font.caption",
        "                  }",
        "",
        "                  Text {",
        "                    anchors.verticalCenter: parent.verticalCenter",
        "                    textFormat: Text.PlainText",
        '                    text: "Clear all · " + service.dismissibleCount',
        "                    color: clearAllSeg.hot ? Commons.Color.notifications.text : clearPill.dimColor",
        "                    font.family: Style.font.family",
        "                    font.pixelSize: Style.font.caption",
        "                  }",
        "                }",
        "",
        "                MouseArea {",
        "                  anchors.fill: parent",
        "                  cursorShape: Qt.PointingHandCursor",
        "                  onClicked: function(mouse) {",
        "                    service.stopKeyboard()",
        "                    if (mouse && (mouse.modifiers & Qt.ShiftModifier))",
        '                      service.clearAll("dismissed", false)',
        "                    else",
        '                      service.clearDismissible("dismissed", false)',
        "                  }",
        "                }",
        "              }",
        "            }",
        "          }",
        "        }",
        "      }",
    ])
    src = replace_once(src, old_toast_tail, new_toast_tail, "Service.qml Clear All floating pill")

    path.write_text(src, encoding="utf-8")


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <omarchy-share-dir>", file=sys.stderr)
        return 2
    out = pathlib.Path(sys.argv[1])
    patch_toast_qml(out)
    patch_service_qml(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
