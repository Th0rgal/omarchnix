#!/usr/bin/env python3
"""Patch Omarchy's notification daemon (`shell/plugins/notifications/Service.qml`)
to provide a frosted-glass 'Clear all' button above the stack whenever 2+
notifications are active, plus Shift+Delete/Backspace clear-all in keyboard mode.
"""

import pathlib
import sys


def replace_once(src: str, old: str, new: str, label: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(f"Expected 1 match for {label}, found {count}")
    return src.replace(old, new, 1)


def main() -> None:
    out_dir = pathlib.Path(sys.argv[1])
    svc_qml = out_dir / "shell" / "plugins" / "notifications" / "Service.qml"
    src = svc_qml.read_text(encoding="utf-8")

    # 1. Import qs.Ui so Service.qml can draw the Clear all pill with BorderSurface.
    src = replace_once(
        src,
        "import qs.Commons\nimport qs.Commons as Commons\n",
        "import qs.Commons\nimport qs.Commons as Commons\nimport qs.Ui\n",
        "Service.qml qs.Ui import",
    )

    # 2. Reset deck hover/expansion cleanly when the last toast leaves.
    src = replace_once(
        src,
        """  ListModel {
    id: toasts
    onCountChanged: {
      if (count === 0) service.deckDisplayName = ""
      if (service.keyboardMode) Qt.callLater(function() { service.keepSelection(0) })
    }
  }""",
        """  ListModel {
    id: toasts
    onCountChanged: {
      if (count === 0) {
        service.deckDisplayName = ""
        service.clearButtonHovered = false
        service.pointerIn = false
        service.expanded = false
        service.openDeck = ""
        service.hoverKey = ""
      }
      if (service.keyboardMode) Qt.callLater(function() { service.keepSelection(0) })
    }
  }""",
        "toasts.onCountChanged reset",
    )

    # 3. Track active count, Clear all visibility, and Clear all hover state.
    src = replace_once(
        src,
        """  property bool pointerIn: false
  property bool expanded: false
  property string openDeck: ""
  property string hoverKey: ""     // the card under the pointer, when open""",
        """  property bool pointerIn: false
  property bool clearButtonHovered: false
  property bool expanded: false
  property string openDeck: ""
  property string hoverKey: ""     // the card under the pointer, when open
  readonly property int activeCount: Object.keys(layout.placements).length
  readonly property int totalClearableCount: activeCount + held.length
  readonly property bool showClearAll: activeCount >= 1 && totalClearableCount >= 2
  readonly property real clearHeaderHeight: showClearAll ? (Style.spacing.controlHeight + gap) : 0
  onShowClearAllChanged: if (!showClearAll) clearButtonHovered = false""",
        "clear-all state properties",
    )

    # 4. Keep the deck open and held while the pointer rests on the Clear all pill.
    src = replace_once(
        src,
        """  Timer {
    id: collapseGrace
    interval: 120
    onTriggered: {
      // The keyboard holds the deck open while the pointer passes through.
      if (service.keyboardMode) return
      service.commit(function() { service.expanded = false; service.openDeck = "" })
      service.releaseHeld()
    }
  }

  // New cards wait while the deck is held open, so nothing moves mid-read.
  property var held: []

  function holding() { return (pointerIn || keyboardMode) && expanded }""",
        """  Timer {
    id: collapseGrace
    interval: 120
    onTriggered: {
      // The keyboard or Clear all hover holds the deck open while the pointer passes through.
      if (service.keyboardMode || service.clearButtonHovered) return
      service.commit(function() { service.expanded = false; service.openDeck = "" })
      service.releaseHeld()
    }
  }

  // New cards wait while the deck is held open, so nothing moves mid-read.
  property var held: []

  function holding() { return (pointerIn || clearButtonHovered || keyboardMode) && expanded }""",
        "collapseGrace and holding() clearButtonHovered guard",
    )

    src = replace_once(
        src,
        """    // With the pointer over the deck, hover stays where the pointer put it.
    if (!pointerIn) {
      hoverKey = ""
      collapseGrace.restart()
    }""",
        """    // With the pointer over the deck or Clear all pill, hover stays where the pointer put it.
    if (!pointerIn && !clearButtonHovered) {
      hoverKey = ""
      collapseGrace.restart()
    }""",
        "stopKeyboard clearButtonHovered guard",
    )

    # 5. Account for the Clear all header when computing keyboard-reachable cards.
    src = replace_once(
        src,
        "    var room = screen.height - marginsFor(targetDisplayName).top - gap",
        "    var room = screen.height - marginsFor(targetDisplayName).top - (service.clearHeaderHeight || 0) - gap",
        "reachable() clearHeaderHeight room",
    )

    # 6. Support Shift+Delete / Shift+Backspace in keyboard mode to clear all.
    src = replace_once(
        src,
        """  // True when the key was ours.
  function keyboardPressed(key, text) {
    if (!keyboardMode) return false
    keyboardIdle.restart()
    var selected = keyboardKey
    if (key === Qt.Key_Escape) {
      stopKeyboard()
    } else if (key === Qt.Key_Down || key === Qt.Key_J || key === Qt.Key_Tab) {
      moveSelection(1)
    } else if (key === Qt.Key_Up || key === Qt.Key_K || key === Qt.Key_Backtab) {
      moveSelection(-1)
    } else if (key === Qt.Key_Return || key === Qt.Key_Enter) {
      stopKeyboard()
      activate(selected)
    } else if (key === Qt.Key_Delete || key === Qt.Key_Backspace) {
      var at = keyboardOrder().indexOf(selected)
      closeToast(selected, "dismissed")
      keepSelection(at)""",
        """  // True when the key was ours.
  function keyboardPressed(key, text, modifiers) {
    if (!keyboardMode) return false
    keyboardIdle.restart()
    var selected = keyboardKey
    if (key === Qt.Key_Escape) {
      stopKeyboard()
    } else if (key === Qt.Key_Down || key === Qt.Key_J || key === Qt.Key_Tab) {
      moveSelection(1)
    } else if (key === Qt.Key_Up || key === Qt.Key_K || key === Qt.Key_Backtab) {
      moveSelection(-1)
    } else if (key === Qt.Key_Return || key === Qt.Key_Enter) {
      stopKeyboard()
      activate(selected)
    } else if (key === Qt.Key_Delete || key === Qt.Key_Backspace) {
      if ((Number(modifiers) & Qt.ShiftModifier) !== 0) {
        stopKeyboard()
        clearAll("dismissed", true)
      } else {
        var at = keyboardOrder().indexOf(selected)
        closeToast(selected, "dismissed")
        keepSelection(at)
      }""",
        "keyboardPressed Shift+Delete clearAll",
    )

    # 7. Expose activeCount and showClearAll in `probe()` for diagnostics & tests.
    src = replace_once(
        src,
        """    function probe(): string {
      return JSON.stringify({ toasts: toasts.count,
        doNotDisturb: service.doNotDisturb, expanded: service.expanded,""",
        """    function probe(): string {
      return JSON.stringify({ toasts: toasts.count,
        activeCount: service.activeCount, showClearAll: service.showClearAll,
        doNotDisturb: service.doNotDisturb, expanded: service.expanded,""",
        "probe() clear-all fields",
    )

    # 8. Add the frosted-glass Clear all pill above the deck and union it into the input mask.
    old_surface = """      readonly property bool hasSomethingToShow: showingNotifications && toasts.count > 0
      visible: !stepAside || hasSomethingToShow
      color: "transparent"

      WlrLayershell.namespace: "omarchy-notifications"
      WlrLayershell.layer: WlrLayer.Overlay
      readonly property bool takesKeyboard: service.keyboardMode && service.targetDisplayName === String(modelData.name)
      WlrLayershell.keyboardFocus: takesKeyboard ? WlrKeyboardFocus.Exclusive : WlrKeyboardFocus.None
      exclusionMode: ExclusionMode.Ignore

      // Constant width and full height, so the buffer is allocated once.
      anchors { top: true; bottom: true; right: true }
      implicitWidth: clipper.width + Style.space(10)

      mask: Region { item: surface.showingNotifications ? deck : null }

      Item {
        focus: surface.takesKeyboard
        Keys.onPressed: function(event) {
          event.accepted = service.keyboardPressed(event.key, event.text)
        }
      }

      Item {
        id: clipper
        visible: surface.showingNotifications
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.topMargin: surface.margins.top
        // Room for the arrival's scale animation, and the gap from the edge.
        readonly property int motionInset: Style.spacing.sm
        width: service.notificationWidth + motionInset + surface.margins.right
        height: deck.y + deck.height + motionInset
        clip: true

        Item {
          id: deck
          x: clipper.motionInset
          width: service.notificationWidth
          height: service.deckHeight"""

    new_surface = """      readonly property bool hasSomethingToShow: showingNotifications && toasts.count > 0
      readonly property bool hasLeaving: Object.keys(service.leaving).length > 0
      property bool holdClearSpace: service.showClearAll
      visible: !stepAside || hasSomethingToShow
      color: "transparent"

      function syncClearSpace() {
        if (service.showClearAll) holdClearSpace = true
        else if (!hasLeaving) holdClearSpace = false
      }
      onHasLeavingChanged: syncClearSpace()
      Connections {
        target: service
        function onShowClearAllChanged() { surface.syncClearSpace() }
      }

      WlrLayershell.namespace: "omarchy-notifications"
      WlrLayershell.layer: WlrLayer.Overlay
      readonly property bool takesKeyboard: service.keyboardMode && service.targetDisplayName === String(modelData.name)
      WlrLayershell.keyboardFocus: takesKeyboard ? WlrKeyboardFocus.Exclusive : WlrKeyboardFocus.None
      exclusionMode: ExclusionMode.Ignore

      // Constant width and full height, so the buffer is allocated once.
      anchors { top: true; bottom: true; right: true }
      implicitWidth: clipper.width + Style.space(10)

      mask: Region {
        item: surface.showingNotifications ? deck : null
        Region { item: surface.showingNotifications && service.showClearAll ? clearPill : null }
      }

      Item {
        focus: surface.takesKeyboard
        Keys.onPressed: function(event) {
          event.accepted = service.keyboardPressed(event.key, event.text, event.modifiers)
        }
      }

      Item {
        id: clipper
        visible: surface.showingNotifications
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.topMargin: surface.margins.top
        // Room for the arrival's scale animation, and the gap from the edge.
        readonly property int motionInset: Style.spacing.sm
        width: service.notificationWidth + motionInset + surface.margins.right
        height: deck.y + deck.height + motionInset
        clip: true

        Item {
          id: clearPill
          anchors.top: parent.top
          anchors.right: deck.right
          z: 100
          readonly property bool hot: clearMouse.containsMouse
          width: clearRow.implicitWidth + clearPlate.contentLeftInset + clearPlate.contentRightInset + Style.space(20)
          height: Math.max(Style.spacing.controlHeight,
                           clearRow.implicitHeight + clearPlate.contentTopInset + clearPlate.contentBottomInset + Style.space(8))
          opacity: service.showClearAll ? 1 : 0
          visible: opacity > 0.01
          enabled: service.showClearAll

          Behavior on opacity {
            enabled: !service.jumping
            NumberAnimation { duration: Style.duration(150); easing.type: Easing.InOutQuad }
          }

          BorderSurface {
            id: clearPlate
            anchors.fill: parent
            radius: Style.cornerRadius
            color: Commons.Color.notifications.background
            borderSpec: Border.surfaceSpec("notifications", "border", Commons.Color.notifications.border,
                                           Math.max(1, Style.space(2)))
          }

          Rectangle {
            anchors.fill: clearPlate
            anchors {
              leftMargin: clearPlate.borderLeft; rightMargin: clearPlate.borderRight
              topMargin: clearPlate.borderTop; bottomMargin: clearPlate.borderBottom
            }
            radius: Math.max(0, clearPlate.radius - Math.max(clearPlate.borderLeft, clearPlate.borderTop))
            color: clearMouse.pressed
              ? Style.pressedFillFor(Commons.Color.notifications.text, Commons.Color.accent)
              : clearPill.hot
                ? Style.hoverFillFor(Commons.Color.notifications.text, Commons.Color.accent)
                : "transparent"
            Behavior on color { ColorAnimation { duration: Style.duration(120) } }
          }

          Row {
            id: clearRow
            anchors.centerIn: parent
            spacing: Style.space(6)

            Text {
              textFormat: Text.PlainText
              anchors.verticalCenter: parent.verticalCenter
              text: "✕"
              color: clearPill.hot ? Commons.Color.notifications.text : Qt.darker(Commons.Color.notifications.text, 1.35)
              font.pixelSize: Style.font.caption
            }

            Text {
              textFormat: Text.PlainText
              anchors.verticalCenter: parent.verticalCenter
              text: service.totalClearableCount > 1
                ? "Clear all (" + service.totalClearableCount + ")"
                : "Clear all"
              color: clearPill.hot ? Commons.Color.notifications.text : Qt.darker(Commons.Color.notifications.text, 1.15)
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
              font.weight: Font.Medium
            }
          }

          MouseArea {
            id: clearMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onContainsMouseChanged: {
              service.clearButtonHovered = containsMouse
              if (containsMouse) {
                collapseGrace.stop()
              } else if (!service.pointerIn && service.expanded) {
                service.pointerLeft()
              }
            }
            onClicked: {
              service.clearButtonHovered = false
              service.pointerIn = false
              service.stopKeyboard()
              service.clearAll("dismissed")
            }
          }
        }

        Item {
          id: deck
          x: clipper.motionInset
          y: surface.holdClearSpace ? clearPill.height + service.gap : 0
          width: service.notificationWidth
          height: service.deckHeight

          Behavior on y {
            enabled: !service.jumping && toasts.count > 0
            NumberAnimation {
              duration: Math.max(1, Style.duration(service.arriveDuration))
              easing.type: Easing.Bezier
              easing.bezierCurve: service.sceneCurve
            }
          }"""

    src = replace_once(src, old_surface, new_surface, "PanelWindow clear-all pill and mask")
    svc_qml.write_text(src, encoding="utf-8")


if __name__ == "__main__":
    main()
