import QtQuick
import QtQuick.Layouts
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import qs.Ui as Ui

Panel {
  id: root
  moduleName: "omarchnix.sharing"
  ipcTarget: "omarchnix.sharing"
  manageIpc: false

  readonly property var engine: bar && bar.shell && typeof bar.shell.serviceFor === "function"
    ? bar.shell.serviceFor("omarchnix.sharing")
    : null

  ShellIpc {
    target: root.ipcTarget
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    function share(payloadJson: string): string {
      if (root.engine) root.engine.stageFilesJson(payloadJson)
      root.open()
      return "ok"
    }
    function sendClipboard(): string {
      if (root.engine) root.engine.sendClipboardToPhone("--all", "")
      return "ok"
    }
  }

  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgentColor: bar ? bar.urgent : Commons.Color.urgent
  readonly property color dim: Qt.darker(foreground, 1.45)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  readonly property bool anyReceiving: engine ? engine.anyReceiving : false
  readonly property bool urgentPrompt: engine ? engine.hasUrgentPrompt : false
  readonly property bool hasActiveTransfer: engine ? engine.hasActiveTransfer : false
  readonly property real transferProgress: engine ? engine.activeTransferProgress : -1
  readonly property string transferLabel: engine ? engine.activeTransferLabel : ""
  readonly property var devices: engine ? engine.unifiedDevices : []
  readonly property var kcConnected: engine ? engine.kdeconnectConnectedDevices : []
  readonly property var qsTransfer: engine ? engine.quicksharePromptTransfer : null
  readonly property var nearbyReq: engine ? engine.nearbyIncoming : null
  readonly property string nearbyText: engine ? engine.nearbyIncomingText : ""
  readonly property var qrSend: engine ? engine.qrSend : null
  readonly property string notice: engine ? engine.transientNotice : ""
  readonly property string qsDiagnostic: engine ? engine.quickshareDiagnostic : ""

  property real pulseAlpha: 1.0
  SequentialAnimation {
    running: root.urgentPrompt
    loops: Animation.Infinite
    NumberAnimation { target: root; property: "pulseAlpha"; from: 1.0; to: 0.42; duration: 750; easing.type: Easing.InOutSine }
    NumberAnimation { target: root; property: "pulseAlpha"; from: 0.42; to: 1.0; duration: 750; easing.type: Easing.InOutSine }
  }

  // Proximity metaphor: subtle radar at rest, active broadcast waves when receiving/transferring.
  readonly property string barGlyph: (anyReceiving || urgentPrompt || hasActiveTransfer) ? "󰀃" : "󰐻"

  readonly property color barIconTint: {
    if (urgentPrompt) return urgentColor
    if (anyReceiving || hasActiveTransfer) return Commons.Color.accent
    return barForeground
  }

  readonly property string barTooltip: {
    if (urgentPrompt) return "Share: Action needed — click to review"
    if (hasActiveTransfer && transferLabel !== "") return "Share · " + transferLabel
    if (anyReceiving) {
      var activeList = []
      if (engine.quickshareDiscoverable) activeList.push("Quick Share")
      if (engine.nearbyReceiving) activeList.push("LocalSend")
      if (engine.airdropReceiving) activeList.push("AirDrop")
      var rem = engine.minRemainingSeconds > 0 ? (" · " + engine.formatCountdown(engine.minRemainingSeconds)) : ""
      return "Receiving (" + activeList.join(", ") + ")" + rem
    }
    if (devices.length > 0 && devices[0].protocol === "usb") {
      return "Share · " + devices[0].name + " (USB) — Right-click: Receive 10m"
    }
    return "Share — Right-click: Receive 10m"
  }

  readonly property string heroMeta: {
    if (!engine) return "STARTING"
    if (urgentPrompt) return "ACTION NEEDED"
    if (hasActiveTransfer) return "TRANSFERRING"
    if (engine.airdropBusy || (engine.airdropReceiving && !engine.airdropVisible)) return "WAKING AIRDROP RADIO…"
    if (anyReceiving) {
      var countdown = engine.minRemainingSeconds > 0 ? (" · " + engine.formatCountdown(engine.minRemainingSeconds)) : ""
      return "RECEIVING" + countdown
    }
    if (devices.length > 0 && devices[0].protocol === "usb") {
      return "USB READY · " + String(devices[0].name || "ANDROID").toUpperCase()
    }
    return "QUICK SHARE · LOCALSEND · AIRDROP · USB"
  }

  property bool viewRegistered: false
  property bool steppedAsideForPicker: false

  function syncOpenState() {
    if (!engine || opened === viewRegistered) return
    viewRegistered = opened
    if (opened) engine.viewOpened()
    else engine.viewClosed()
  }

  onOpenedChanged: syncOpenState()
  onEngineChanged: { viewRegistered = false; syncOpenState() }
  Component.onCompleted: syncOpenState()
  Component.onDestruction: if (engine && viewRegistered) engine.viewClosed()

  Connections {
    target: root.engine
    function onRequestCloseForPicker() {
      if (root.opened) {
        root.steppedAsideForPicker = true
        root.close()
      }
    }
    function onRequestReopenAfterPicker() {
      if (root.steppedAsideForPicker) {
        root.steppedAsideForPicker = false
        root.open()
      }
    }
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    slotSize: Style.bar.statusSlot
    tooltipText: root.barTooltip
    text: root.barGlyph
    foreground: root.barIconTint
    active: root.anyReceiving || root.urgentPrompt || root.hasActiveTransfer
    activeColor: root.barIconTint
    opacity: root.urgentPrompt ? root.pulseAlpha : 1.0
    onPressed: function(mouseBtn) {
      if (mouseBtn === Qt.RightButton) {
        if (root.engine) root.engine.toggleReceiveAll()
      } else {
        root.toggle()
      }
    }
  }

  KeyboardPanel {
    id: popup
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: popup.fittedContentWidth(Style.space(344))
    contentHeight: popup.fittedContentHeight(column.implicitHeight, Style.space(620))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onCloseRequested: root.close()
      onActivateRequested: if (root.engine) root.engine.toggleReceiveAll()

      Flickable {
        id: bodyFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height + 1

        ColumnLayout {
          id: column
          width: bodyFlick.width
          spacing: Style.space(10)

          // ── Hero ──────────────────────────────────────────────────────────
          PanelHero {
            Layout.fillWidth: true
            title: "Share"
            meta: root.heroMeta
            foreground: root.foreground
            iconComponent: Text {
              text: root.barGlyph
              color: root.urgentPrompt ? root.urgentColor : ((root.anyReceiving || root.hasActiveTransfer) ? Commons.Color.accent : root.foreground)
              font.family: root.fontFamily
              font.pixelSize: Style.space(24)
            }
            trailingControl: Ui.Button {
              bordered: true
              selected: root.anyReceiving
              foreground: root.foreground
              fontSize: Style.font.caption
              text: root.anyReceiving ? "Turn Off" : "Receive"
              tooltipText: root.anyReceiving
                ? "Stop receiving on all active protocols"
                : "Make this Mac visible on Quick Share & LocalSend (10 min)"
              onClicked: if (root.engine) root.engine.toggleReceiveAll()
            }
          }

          // ── Protocol Pills (Quick Share · LocalSend · AirDrop) ───────────
          RowLayout {
            Layout.fillWidth: true
            spacing: Style.space(6)

            Ui.Button {
              visible: root.engine ? root.engine.quickshareAvailable : true
              Layout.fillWidth: true
              bordered: true
              selected: root.engine ? root.engine.quickshareDiscoverable : false
              foreground: root.foreground
              fontSize: Style.font.caption
              iconText: "󰄜"
              text: {
                if (!root.engine || !root.engine.quickshareDiscoverable) return "Quick Share"
                var rem = root.engine.formatCountdown(root.engine.quickshareRemaining)
                return rem !== "" ? ("QS " + rem) : "Quick Share"
              }
              tooltipText: "Android Quick Share (BLE + LAN)"
              onClicked: if (root.engine) root.engine.toggleQuickshare()
            }

            Ui.Button {
              visible: root.engine ? root.engine.nearbyAvailable : true
              Layout.fillWidth: true
              bordered: true
              selected: root.engine ? root.engine.nearbyReceiving : false
              foreground: root.foreground
              fontSize: Style.font.caption
              iconText: "󰌗"
              text: {
                if (!root.engine || !root.engine.nearbyReceiving) return "LocalSend"
                var rem = root.engine.formatCountdown(root.engine.nearbyRemaining)
                return rem !== "" ? ("LS " + rem) : "LocalSend"
              }
              tooltipText: "LocalSend v2 (iOS, Android, macOS, Linux)"
              onClicked: if (root.engine) root.engine.toggleNearby()
            }

            Ui.Button {
              visible: root.engine ? root.engine.airdropAvailable : true
              Layout.fillWidth: true
              bordered: true
              selected: root.engine
                ? (root.engine.airdropBusy ? root.engine.airdropPendingEnable : root.engine.airdropReceiving)
                : false
              foreground: root.foreground
              fontSize: Style.font.caption
              iconText: "󰀵"
              text: {
                if (root.engine && root.engine.airdropBusy) return "AirDrop…"
                if (!root.engine || !root.engine.airdropReceiving) return "AirDrop"
                if (!root.engine.airdropVisible) return "Waking…"
                var rem = root.engine.formatCountdown(root.engine.airdropRemaining)
                return rem !== "" ? ("AD " + rem) : "AirDrop"
              }
              tooltipText: "Apple AirDrop P2P (works on isolated guest Wi-Fi)"
              onClicked: {
                if (!root.engine) return
                if (root.engine.airdropBusy) root.engine.cancelAirdropWake()
                else root.engine.toggleAirdrop()
              }
            }
          }

          // ── Diagnostic Banner (only shown when something actually blocks) ─
          BorderSurface {
            visible: root.qsDiagnostic !== ""
            Layout.fillWidth: true
            implicitHeight: diagRow.implicitHeight + Style.space(12)
            radius: Style.cornerRadius
            color: Qt.alpha(root.urgentColor, 0.12)
            borderSpec: Border.localOrSurfaceSpec(
              "sharing-diag", "border",
              Qt.alpha(root.urgentColor, 0.45),
              Qt.alpha(root.urgentColor, 0.45),
              Math.max(1, Style.normalBorderWidth)
            )

            RowLayout {
              id: diagRow
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.margins: Style.space(8)
              spacing: Style.space(6)

              Text {
                text: "󰀦"
                color: root.urgentColor
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
              }
              Text {
                Layout.fillWidth: true
                text: root.qsDiagnostic
                textFormat: Text.PlainText
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.Wrap
              }
            }
          }

          // ── Quick Share Incoming Acceptance ──────────────────────────────
          BorderSurface {
            visible: root.qsTransfer !== null && String(root.qsTransfer.state) === "waiting_acceptance"
            Layout.fillWidth: true
            implicitHeight: qsPromptCol.implicitHeight + Style.space(16)
            radius: Style.cornerRadius
            color: Qt.alpha(root.urgentColor, 0.10)
            borderSpec: Border.localOrSurfaceSpec(
              "qs-prompt", "border",
              Qt.alpha(root.urgentColor, 0.5),
              Qt.alpha(root.urgentColor, 0.5),
              Math.max(1, Style.normalBorderWidth)
            )

            ColumnLayout {
              id: qsPromptCol
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.margins: Style.space(10)
              spacing: Style.space(6)

              Text {
                Layout.fillWidth: true
                textFormat: Text.PlainText
                text: "Quick Share from " + (root.qsTransfer ? String(root.qsTransfer.device_name || "Android") : "")
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                font.bold: true
                elide: Text.ElideRight
              }
              Text {
                visible: root.qsTransfer && String(root.qsTransfer.pin_code || "") !== ""
                Layout.fillWidth: true
                textFormat: Text.PlainText
                text: "PIN: " + (root.qsTransfer ? String(root.qsTransfer.pin_code || "") : "")
                color: root.urgentColor
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }
              RowLayout {
                Layout.fillWidth: true
                spacing: Style.space(8)
                Ui.Button {
                  Layout.fillWidth: true
                  bordered: true
                  selected: true
                  text: "Accept"
                  foreground: root.foreground
                  onClicked: if (root.engine && root.qsTransfer) root.engine.respondQuickshare(root.qsTransfer.id, true)
                }
                Ui.Button {
                  Layout.fillWidth: true
                  bordered: true
                  text: "Decline"
                  foreground: root.urgentColor
                  onClicked: if (root.engine && root.qsTransfer) root.engine.respondQuickshare(root.qsTransfer.id, false)
                }
              }
            }
          }

          // ── LocalSend Incoming Acceptance ────────────────────────────────
          BorderSurface {
            visible: root.nearbyReq !== null
            Layout.fillWidth: true
            implicitHeight: nearbyPromptCol.implicitHeight + Style.space(16)
            radius: Style.cornerRadius
            color: Qt.alpha(root.urgentColor, 0.10)
            borderSpec: Border.localOrSurfaceSpec(
              "nearby-prompt", "border",
              Qt.alpha(root.urgentColor, 0.5),
              Qt.alpha(root.urgentColor, 0.5),
              Math.max(1, Style.normalBorderWidth)
            )

            ColumnLayout {
              id: nearbyPromptCol
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.margins: Style.space(10)
              spacing: Style.space(6)

              Text {
                Layout.fillWidth: true
                textFormat: Text.PlainText
                text: "LocalSend from " + (root.nearbyReq ? String(root.nearbyReq.sender || "Device") : "")
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                font.bold: true
                elide: Text.ElideRight
              }
              RowLayout {
                Layout.fillWidth: true
                spacing: Style.space(8)
                Ui.Button {
                  Layout.fillWidth: true
                  bordered: true
                  selected: true
                  text: "Accept"
                  foreground: root.foreground
                  onClicked: if (root.engine) root.engine.acceptNearby()
                }
                Ui.Button {
                  Layout.fillWidth: true
                  bordered: true
                  text: "Decline"
                  foreground: root.urgentColor
                  onClicked: if (root.engine) root.engine.declineNearby()
                }
              }
            }
          }

          // ── LocalSend Incoming Text ──────────────────────────────────────
          BorderSurface {
            visible: root.nearbyText !== ""
            Layout.fillWidth: true
            implicitHeight: textCol.implicitHeight + Style.space(16)
            radius: Style.cornerRadius
            color: Qt.alpha(root.foreground, 0.06)
            borderSpec: Border.localOrSurfaceSpec(
              "nearby-text", "border",
              Qt.alpha(root.foreground, 0.18),
              Qt.alpha(root.foreground, 0.18),
              Math.max(1, Style.normalBorderWidth)
            )

            ColumnLayout {
              id: textCol
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.margins: Style.space(10)
              spacing: Style.space(6)

              Text {
                Layout.fillWidth: true
                textFormat: Text.PlainText
                text: root.nearbyText
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                wrapMode: Text.Wrap
                maximumLineCount: 4
                elide: Text.ElideRight
              }
              RowLayout {
                Layout.fillWidth: true
                spacing: Style.space(8)
                Ui.Button {
                  Layout.fillWidth: true
                  bordered: true
                  text: "Copy"
                  iconText: "󰆏"
                  foreground: root.foreground
                  onClicked: if (root.engine) root.engine.copyNearbyText()
                }
                Ui.Button {
                  bordered: true
                  text: "Dismiss"
                  foreground: root.dim
                  onClicked: if (root.engine) root.engine.dismissNearbyText()
                }
              }
            }
          }

          // ── Active Transfer Progress ─────────────────────────────────────
          BorderSurface {
            visible: root.hasActiveTransfer
            Layout.fillWidth: true
            implicitHeight: xferCol.implicitHeight + Style.space(14)
            radius: Style.cornerRadius
            color: Qt.alpha(Commons.Color.accent, 0.10)
            borderSpec: Border.localOrSurfaceSpec(
              "xfer", "border",
              Qt.alpha(Commons.Color.accent, 0.4),
              Qt.alpha(Commons.Color.accent, 0.4),
              Math.max(1, Style.normalBorderWidth)
            )

            ColumnLayout {
              id: xferCol
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.margins: Style.space(8)
              spacing: Style.space(6)

              RowLayout {
                Layout.fillWidth: true
                spacing: Style.space(6)
                Text {
                  Layout.fillWidth: true
                  textFormat: Text.PlainText
                  text: root.transferLabel || "Transferring…"
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  elide: Text.ElideRight
                }
                PanelActionButton {
                  visible: root.engine ? !root.engine.usbBusy : true
                  iconText: "󰅖"
                  tooltipText: "Cancel transfer"
                  foreground: root.foreground
                  hoverColor: root.urgentColor
                  fontFamily: root.fontFamily
                  onClicked: if (root.engine) root.engine.cancelActiveTransfer()
                }
              }

              Rectangle {
                Layout.fillWidth: true
                height: 3
                radius: 2
                color: Qt.alpha(root.foreground, 0.14)
                Rectangle {
                  width: root.transferProgress >= 0 ? parent.width * root.transferProgress : parent.width * 0.35
                  height: parent.height
                  radius: 2
                  color: Commons.Color.accent
                }
              }
            }
          }

          // ── QR Send Card (only while active) ─────────────────────────────
          BorderSurface {
            visible: root.qrSend !== null
            Layout.fillWidth: true
            implicitHeight: qrCol.implicitHeight + Style.space(16)
            radius: Style.cornerRadius
            color: Qt.alpha(root.foreground, 0.05)
            borderSpec: Border.localOrSurfaceSpec(
              "qr-card", "border",
              Qt.alpha(root.foreground, 0.16),
              Qt.alpha(root.foreground, 0.16),
              Math.max(1, Style.normalBorderWidth)
            )

            ColumnLayout {
              id: qrCol
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.margins: Style.space(10)
              spacing: Style.space(8)

              RowLayout {
                Layout.fillWidth: true
                Text {
                  Layout.fillWidth: true
                  textFormat: Text.PlainText
                  text: "Scan on Android · " + (root.engine ? root.engine.formatCountdown(root.engine.qrRemaining) : "")
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }
                PanelActionButton {
                  iconText: "󰅖"
                  tooltipText: "Stop QR share"
                  foreground: root.foreground
                  hoverColor: root.urgentColor
                  fontFamily: root.fontFamily
                  onClicked: if (root.engine) root.engine.stopQr()
                }
              }

              Rectangle {
                Layout.alignment: Qt.AlignHCenter
                width: Style.space(164)
                height: Style.space(164)
                radius: Style.cornerRadius
                color: "#FFFFFF"
                Image {
                  anchors.fill: parent
                  anchors.margins: Style.space(8)
                  source: root.qrSend && root.qrSend.qr_svg_path ? ("file://" + root.qrSend.qr_svg_path) : ""
                  fillMode: Image.PreserveAspectFit
                  smooth: false
                }
              }
            }
          }

          // ── Staged Files Banner ──────────────────────────────────────────
          BorderSurface {
            visible: root.engine && root.engine.stagedFilesSummary !== ""
            Layout.fillWidth: true
            implicitHeight: stagedRow.implicitHeight + Style.space(12)
            radius: Style.cornerRadius
            color: Qt.alpha(Commons.Color.accent, 0.10)
            borderSpec: Border.localOrSurfaceSpec(
              "staged", "border",
              Qt.alpha(Commons.Color.accent, 0.35),
              Qt.alpha(Commons.Color.accent, 0.35),
              Math.max(1, Style.normalBorderWidth)
            )

            RowLayout {
              id: stagedRow
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.margins: Style.space(8)
              spacing: Style.space(6)

              Text {
                text: "󰈔"
                color: Commons.Color.accent
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
              }
              Text {
                Layout.fillWidth: true
                textFormat: Text.PlainText
                text: "Ready: " + (root.engine ? root.engine.stagedFilesSummary : "")
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                elide: Text.ElideMiddle
              }
              PanelActionButton {
                iconText: "󰅖"
                tooltipText: "Clear selected files"
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: if (root.engine) root.engine.clearStagedFiles()
              }
            }
          }

          // ── DEVICES (USB · AirDrop · Quick Share · LocalSend · Phone) ────
          Text {
            Layout.fillWidth: true
            textFormat: Text.PlainText
            text: "DEVICES"
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
            font.letterSpacing: 1.0
          }

          ColumnLayout {
            Layout.fillWidth: true
            spacing: Style.space(6)
            visible: root.devices.length > 0 || root.kcConnected.length > 0

            Repeater {
              model: root.devices
              delegate: BorderSurface {
                required property var modelData
                Layout.fillWidth: true
                implicitHeight: devRow.implicitHeight + Style.space(12)
                radius: Style.cornerRadius
                color: Qt.alpha(root.foreground, 0.05)
                borderSpec: Border.localOrSurfaceSpec(
                  "dev-row", "border",
                  Qt.alpha(root.foreground, modelData.protocol === "usb" ? 0.24 : 0.12),
                  Qt.alpha(root.foreground, 0.12),
                  Math.max(1, Style.normalBorderWidth)
                )

                RowLayout {
                  id: devRow
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  anchors.margins: Style.space(8)
                  spacing: Style.space(8)

                  Text {
                    text: modelData.icon || "󰄜"
                    color: modelData.protocol === "usb" ? Commons.Color.accent : root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.subtitle
                  }

                  ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 1
                    Text {
                      Layout.fillWidth: true
                      textFormat: Text.PlainText
                      text: modelData.name || "Device"
                      color: root.foreground
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.bodySmall
                      font.bold: true
                      elide: Text.ElideRight
                    }
                    Text {
                      Layout.fillWidth: true
                      textFormat: Text.PlainText
                      text: modelData.protocol === "usb" ? "USB · Fast transfer" : (modelData.badge || "")
                      color: root.dim
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                      elide: Text.ElideRight
                    }
                  }

                  PanelActionButton {
                    visible: modelData.protocol === "usb"
                    iconText: "󰇚"
                    tooltipText: "Pull latest photo / download from device to ~/Downloads"
                    foreground: root.foreground
                    hoverColor: Commons.Color.accent
                    fontFamily: root.fontFamily
                    enabled: root.engine ? !root.engine.usbBusy : true
                    onClicked: if (root.engine) root.engine.pullLatestFromUsb(modelData.serial, modelData.name)
                  }

                  Ui.Button {
                    bordered: true
                    text: "Send"
                    foreground: root.foreground
                    fontSize: Style.font.caption
                    verticalPadding: Style.space(4)
                    horizontalPadding: Style.space(10)
                    onClicked: if (root.engine) root.engine.pickAndSend(modelData)
                  }
                }
              }
            }

            Repeater {
              model: root.kcConnected
              delegate: BorderSurface {
                required property var modelData
                Layout.fillWidth: true
                implicitHeight: kcRow.implicitHeight + Style.space(12)
                radius: Style.cornerRadius
                color: Qt.alpha(root.foreground, 0.05)
                borderSpec: Border.localOrSurfaceSpec(
                  "kc-row", "border",
                  Qt.alpha(root.foreground, 0.12),
                  Qt.alpha(root.foreground, 0.12),
                  Math.max(1, Style.normalBorderWidth)
                )

                RowLayout {
                  id: kcRow
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  anchors.margins: Style.space(8)
                  spacing: Style.space(8)

                  Text {
                    text: "󰄜"
                    color: root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.subtitle
                  }

                  ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 1
                    Text {
                      Layout.fillWidth: true
                      textFormat: Text.PlainText
                      text: modelData.name || "Phone"
                      color: root.foreground
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.bodySmall
                      font.bold: true
                      elide: Text.ElideRight
                    }
                    Text {
                      Layout.fillWidth: true
                      textFormat: Text.PlainText
                      text: modelData.battery >= 0 ? ("KDE Connect · " + modelData.battery + "%") : "KDE Connect"
                      color: root.dim
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                    }
                  }

                  PanelActionButton {
                    iconText: "󰅌"
                    tooltipText: "Send clipboard to " + (modelData.name || "phone")
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    onClicked: if (root.engine) root.engine.sendClipboardToPhone(modelData.id, modelData.name)
                  }

                  Ui.Button {
                    bordered: true
                    text: "Send"
                    foreground: root.foreground
                    fontSize: Style.font.caption
                    verticalPadding: Style.space(4)
                    horizontalPadding: Style.space(10)
                    onClicked: if (root.engine) root.engine.pickAndSend({
                      protocol: "kdeconnect",
                      deviceId: modelData.id,
                      name: modelData.name
                    })
                  }
                }
              }
            }
          }

          // Empty state
          Text {
            visible: root.devices.length === 0 && root.kcConnected.length === 0
            Layout.fillWidth: true
            textFormat: Text.PlainText
            text: "Plug in Razr via USB, or tap Receive / AirDrop to discover nearby devices."
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.Wrap
          }

          // Transient status / error line
          Text {
            visible: root.notice !== ""
            Layout.fillWidth: true
            textFormat: Text.PlainText
            text: root.notice
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.Wrap
          }

          // ── Footer Actions ───────────────────────────────────────────────
          RowLayout {
            Layout.fillWidth: true
            spacing: Style.space(6)

            Ui.Button {
              Layout.fillWidth: true
              bordered: true
              iconText: "󰈔"
              text: "Pick files"
              foreground: root.foreground
              fontSize: Style.font.caption
              onClicked: if (root.engine) root.engine.pickAndStageFiles()
            }

            Ui.Button {
              visible: root.engine ? root.engine.quickshareAvailable : false
              Layout.fillWidth: true
              bordered: true
              iconText: "󰐲"
              text: "QR Share"
              tooltipText: "Share files to any Android phone via QR code"
              foreground: root.foreground
              fontSize: Style.font.caption
              onClicked: if (root.engine) root.engine.pickAndQr()
            }

            PanelActionButton {
              iconText: "󰉋"
              tooltipText: "Open ~/Downloads"
              foreground: root.foreground
              fontFamily: root.fontFamily
              bordered: true
              onClicked: if (root.engine) root.engine.openDownloads()
            }
          }
        }
      }
    }
  }
}
