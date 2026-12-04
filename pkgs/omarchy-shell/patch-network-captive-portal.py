#!/usr/bin/env python3
"""Patch omarchy-shell's network panel for reliable captive-portal detection and Helium sign-in."""

from __future__ import annotations

import pathlib
import sys


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise SystemExit(f"patch-network-captive-portal: expected 1 match for {label}, found {count}")
    return text.replace(old, new, 1)


def patch_model_js(path: pathlib.Path) -> None:
    text = path.read_text(encoding="utf-8")
    text = replace_once(
        text,
        'var captivePortalUrl = "http://ping.omacom.io/nm-check.txt"',
        'var captivePortalUrl = "http://nmcheck.gnome.org/check_network_status.txt"',
        "Model.js captivePortalUrl",
    )
    path.write_text(text, encoding="utf-8")


def patch_panel_qml(path: pathlib.Path) -> None:
    text = path.read_text(encoding="utf-8")

    # 1. Replace connectivity / portal state + functions with probe-backed state.
    old_block = """  readonly property bool hasCaptivePortal: connectivity === "portal"
  readonly property bool restricted: hasCaptivePortal || connectivity === "limited"
  readonly property string icon: Model.connectionIcon(kind, signalStrength, connectivity)
  // Keyed on the device rather than the SSID: on an OWE transition-mode
  // network the listed network comes and goes with every scan while the link
  // stays up, and a real network switch already passes through "disconnected".
  readonly property string connectionKey: kind === "wifi" && wifiDevice
    ? kind + ":" + wifiDevice.name
    : (kind === "ethernet" && wiredDevice ? kind + ":" + wiredDevice.name : "")

  onConnectionKeyChanged: Qt.callLater(checkConnectivity)
  onConnectivityChecksEnabledChanged: Qt.callLater(checkConnectivity)
  onHasCaptivePortalChanged: {
    if (hasCaptivePortal && opened && passwordSsid === "") {
      focusSection = "portal"
      cursorActive = true
    } else if (!hasCaptivePortal && focusSection === "portal") {
      focusSection = headerActionCount > 0 ? "header" : "dns"
      headerIndex = 0
    }
  }
  onRestrictedChanged: {
    connectionPhraseSwap.stop()
    if (panel.loadedContent) panel.loadedContent.heroMeta.opacity = 1.0
  }

  function checkConnectivity() {
    if (connectivityChecksEnabled && kind !== "disconnected") Networking.checkConnectivity()
  }

  function openCaptivePortal() {
    if (!hasCaptivePortal) return
    // Explicit user action only. argv (not a shell string), and a fixed HTTP
    // URL: let the browser handle the redirect without trusting portal input.
    // The command pauses a Tailscale exit node and re-checks quickly until the
    // sign-in completes.
    Quickshell.execDetached(["omarchy-network-captive-portal", Model.captivePortalUrl])
    close()
  }

  // Keep checking while login is needed, even with the panel closed in favour
  // of the browser. Normal connected operation relies on NM's own schedule.
  Timer {
    id: connectivityPoll
    interval: 10000
    repeat: true
    running: root.restricted && root.connectivityChecksEnabled
    onTriggered: root.checkConnectivity()
  }"""

    new_block = """  property bool portalProbing: false
  property bool portalDetected: false
  property string portalProbeState: ""
  property string portalUrl: ""
  property string portalDisplayUrl: ""
  property string portalSsid: ""
  property string portalSource: ""
  property bool portalSecondaryWifi: false
  property string portalBrowserName: "Helium"
  property bool portalCopied: false
  property string lastNotifiedPortalKey: ""
  property int portalRetryCount: 0
  readonly property var portalRetryDelays: [1500, 3000, 5000, 8000]

  readonly property string effectivePortalUrl: portalUrl !== "" ? portalUrl : Model.captivePortalUrl
  readonly property string effectivePortalDisplayUrl: portalDisplayUrl !== ""
    ? portalDisplayUrl
    : effectivePortalUrl.replace(/^https?:\\/\\//, "")
  readonly property bool hasCaptivePortal: connectivity === "portal" || portalDetected
  readonly property bool probeLimited: portalProbeState === "limited" && !portalDetected
  readonly property bool portalCardVisible: hasCaptivePortal || connectivity === "limited" || probeLimited
  readonly property bool restricted: hasCaptivePortal || connectivity === "limited" || probeLimited
  readonly property string effectiveConnectivity: hasCaptivePortal ? "portal" : (probeLimited ? "limited" : connectivity)
  readonly property string icon: Model.connectionIcon(kind, signalStrength, effectiveConnectivity)
  // Keyed on the device rather than the SSID: on an OWE transition-mode
  // network the listed network comes and goes with every scan while the link
  // stays up, and a real network switch already passes through "disconnected".
  readonly property string connectionKey: kind === "wifi" && wifiDevice
    ? kind + ":" + wifiDevice.name
    : (kind === "ethernet" && wiredDevice ? kind + ":" + wiredDevice.name : "")
  readonly property string connectedWifiSsid: connectedWifiNetwork ? (connectedWifiNetwork.name || "") : ""

  function schedulePortalProbe(resetRetries) {
    if (resetRetries) portalRetryCount = 0
    var idx = Math.min(portalRetryCount, portalRetryDelays.length - 1)
    portalAutoProbe.interval = portalRetryDelays[idx]
    portalAutoProbe.restart()
  }

  Component.onCompleted: {
    schedulePortalProbe(true)
  }

  onConnectionKeyChanged: {
    Qt.callLater(checkConnectivity)
    schedulePortalProbe(true)
  }
  onConnectedWifiSsidChanged: {
    if (connectedWifiSsid === "") {
      portalDetected = false
      portalProbeState = ""
      portalUrl = ""
      portalDisplayUrl = ""
      portalSsid = ""
      portalSource = ""
      portalSecondaryWifi = false
      lastNotifiedPortalKey = ""
      portalRetryCount = 0
      portalAutoProbe.stop()
    } else {
      schedulePortalProbe(true)
    }
  }
  onConnectivityChanged: {
    if (connectivity === "portal" || connectivity === "limited") {
      probeCaptivePortal()
    } else if (connectivity === "full" && !portalDetected) {
      lastNotifiedPortalKey = ""
    }
  }
  onConnectivityChecksEnabledChanged: Qt.callLater(checkConnectivity)
  onHasCaptivePortalChanged: {
    if (hasCaptivePortal && opened && passwordSsid === "") {
      focusSection = "portal"
      cursorActive = true
    } else if (!portalCardVisible && focusSection === "portal") {
      focusSection = headerActionCount > 0 ? "header" : "dns"
      headerIndex = 0
    }
  }
  onRestrictedChanged: {
    connectionPhraseSwap.stop()
    if (panel.loadedContent) panel.loadedContent.heroMeta.opacity = 1.0
  }

  function probeCaptivePortal() {
    if (kind === "disconnected" && connectedWifiSsid === "") {
      portalDetected = false
      portalProbeState = ""
      portalUrl = ""
      portalDisplayUrl = ""
      portalSsid = ""
      portalSource = ""
      portalSecondaryWifi = false
      return
    }
    if (portalProbeProc.running) return
    portalProbing = true
    portalProbeProc.command = ["omarchnix-captive-portal", "probe"]
    portalProbeProc.running = true
  }

  function checkConnectivity() {
    if (connectivityChecksEnabled && kind !== "disconnected") Networking.checkConnectivity()
    probeCaptivePortal()
  }

  function openCaptivePortal() {
    if (!portalCardVisible) return
    Quickshell.execDetached(["omarchnix-captive-portal", "open", root.effectivePortalUrl])
    close()
  }

  function copyCaptivePortalUrl() {
    if (!root.effectivePortalUrl) return
    Quickshell.execDetached(["omarchnix-captive-portal", "copy", root.effectivePortalUrl])
    portalCopied = true
    portalCopiedReset.restart()
  }

  Process {
    id: portalProbeProc
    stdout: StdioCollector {
      onStreamFinished: {
        root.portalProbing = false
        try {
          var data = JSON.parse(this.text || "{}")
          var st = String(data.state || "")
          root.portalProbeState = st
          root.portalDetected = !!data.portalDetected
          root.portalUrl = String(data.portalUrl || "")
          root.portalDisplayUrl = String(data.displayUrl || "")
          root.portalSsid = String(data.ssid || "")
          root.portalSource = String(data.source || "")
          root.portalSecondaryWifi = !!data.secondaryWifi
          if (data.browserName) root.portalBrowserName = String(data.browserName)

          // Retry through slow DHCP / association transitions instead of giving up
          // after a single early probe.
          var needsRetry = !root.portalDetected
            && (st === "connecting" || ((st === "none" || st === "unknown") && (root.kind !== "disconnected" || root.connectedWifiSsid !== "")))
          if (needsRetry && root.portalRetryCount < root.portalRetryDelays.length) {
            root.portalRetryCount += 1
            root.schedulePortalProbe(false)
          } else {
            root.portalRetryCount = 0
          }

          if (root.portalDetected && root.portalUrl !== "") {
            var notifyKey = root.portalSsid + "|" + root.portalUrl
            if (notifyKey !== root.lastNotifiedPortalKey) {
              root.lastNotifiedPortalKey = notifyKey
              var title = root.portalSsid !== ""
                ? "Sign in to " + root.portalSsid
                : Commons.I18n.t("network.signInToNetwork")
              Quickshell.execDetached([
                "omarchy-notification-send",
                "-g", "󰤩",
                title,
                root.effectivePortalDisplayUrl,
                "-t", "10000",
                "--action", "Open in " + root.portalBrowserName,
                "omarchnix-captive-portal", "open", "--",
                "--with", root.portalUrl
              ])
            }
          } else if (!root.portalDetected) {
            root.lastNotifiedPortalKey = ""
          }
        } catch (e) {
          root.portalProbing = false
        }
      }
    }
    onExited: root.portalProbing = false
  }

  Timer {
    id: portalAutoProbe
    interval: 1500
    repeat: false
    onTriggered: root.probeCaptivePortal()
  }

  Timer {
    id: portalCopiedReset
    interval: 1800
    repeat: false
    onTriggered: root.portalCopied = false
  }

  // Keep checking while login is needed, even with the panel closed in favour
  // of the browser. Normal connected operation relies on NM's own schedule.
  Timer {
    id: connectivityPoll
    interval: 10000
    repeat: true
    running: root.restricted
    onTriggered: root.checkConnectivity()
  }"""

    text = replace_once(text, old_block, new_block, "Panel.qml captive portal state & probe")

    # 2. Update tooltip on BarIconButton to mention the portal SSID when known.
    text = replace_once(
        text,
        """    tooltipText: root.hasCaptivePortal ? Commons.I18n.t("network.signInToNetwork")
      : (root.restricted ? Commons.I18n.t("network.limitedAccess") : "")""",
        """    tooltipText: root.hasCaptivePortal
      ? (root.portalSsid !== "" ? "Sign in to " + root.portalSsid : Commons.I18n.t("network.signInToNetwork"))
      : (root.restricted ? Commons.I18n.t("network.limitedAccess") : "")""",
        "Panel.qml BarIconButton tooltip",
    )

    # 3. Allow keyboard navigation into portal section whenever portalCardVisible is true,
    #    and allow 'c' to copy URL when focused on portal.
    text = replace_once(
        text,
        """              if (root.hasCaptivePortal) {
                root.focusSection = "portal"
              } else if (root.canSelectBand) {""",
        """              if (root.portalCardVisible) {
                root.focusSection = "portal"
              } else if (root.canSelectBand) {""",
        "Panel.qml keynav header -> portal",
    )
    text = replace_once(
        text,
        """              } else if (root.hasCaptivePortal) {
                root.focusSection = "portal"
              } else if (root.headerActionCount > 0) {
                root.focusSection = "header"
                root.headerIndex = 0
              }
            } else if (root.bandAutoFocused && root.bandPillsVisible) {""",
        """              } else if (root.portalCardVisible) {
                root.focusSection = "portal"
              } else if (root.headerActionCount > 0) {
                root.focusSection = "header"
                root.headerIndex = 0
              }
            } else if (root.bandAutoFocused && root.bandPillsVisible) {""",
        "Panel.qml keynav band -> portal",
    )
    text = replace_once(
        text,
        """              } else if (root.hasCaptivePortal) {
                root.focusSection = "portal"
              } else if (root.headerActionCount > 0) {
                root.focusSection = "header"
                root.headerIndex = 0
              }
            } else if (root.wifiNetworks.length > 0) {""",
        """              } else if (root.portalCardVisible) {
                root.focusSection = "portal"
              } else if (root.headerActionCount > 0) {
                root.focusSection = "header"
                root.headerIndex = 0
              }
            } else if (root.wifiNetworks.length > 0) {""",
        "Panel.qml keynav dns -> portal",
    )
    text = replace_once(
        text,
        """      onTextKey: function(t) {
        if (t === "r" || t === "R") root.refresh()
        else if (t === "w" || t === "W") root.toggleNetwork()
      }""",
        """      onTextKey: function(t) {
        if (t === "r" || t === "R") root.refresh()
        else if (t === "w" || t === "W") root.toggleNetwork()
        else if ((t === "c" || t === "C") && root.portalCardVisible && root.focusSection === "portal") root.copyCaptivePortalUrl()
      }""",
        "Panel.qml onTextKey copy shortcut",
    )

    # 4. Replace bare portalAction Button with rich frosted Captive Portal Card.
    old_portal_ui = """      Button {
        id: portalAction
        visible: root.hasCaptivePortal
        width: parent.width
        text: Commons.I18n.t("network.openCaptivePortal")
        iconText: "󰏌"
        foreground: root.bar.urgent
        accent: root.bar.urgent
        fontFamily: root.bar.fontFamily
        verticalPadding: Style.space(10)
        bordered: true
        active: true
        hasCursor: root.cursorActive && root.focusSection === "portal"
        onHovered: function(on) {
          if (!on) return
          root.cursorActive = true
          root.focusSection = "portal"
        }
        onClicked: root.openCaptivePortal()
      }"""

    new_portal_ui = """      BorderSurface {
        id: portalAction
        visible: root.portalCardVisible
        width: parent.width
        implicitHeight: portalCardCol.implicitHeight + Style.space(20)
        radius: Style.cornerRadius
        color: Qt.alpha(root.bar.urgent, 0.10)
        borderSpec: Border.localOrSurfaceSpec(
          "portal", "border",
          Qt.alpha(root.bar.urgent, root.cursorActive && root.focusSection === "portal" ? 0.85 : 0.45),
          Qt.alpha(root.bar.urgent, 0.45),
          Math.max(1, Style.normalBorderWidth)
        )

        Column {
          id: portalCardCol
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.top: parent.top
          anchors.margins: Style.space(10)
          spacing: Style.space(8)

          RowLayout {
            width: parent.width
            spacing: Style.space(6)

            Text {
              textFormat: Text.PlainText
              text: "󰤩"
              color: root.bar.urgent
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.subtitle
              Layout.alignment: Qt.AlignVCenter
            }

            Text {
              textFormat: Text.PlainText
              text: {
                var label = root.hasCaptivePortal
                  ? Commons.I18n.t("network.signInRequired").toUpperCase()
                  : Commons.I18n.t("network.limitedAccessHeader").toUpperCase()
                if (root.portalSecondaryWifi && root.portalSsid !== "")
                  return label + " · " + root.portalSsid.toUpperCase()
                return label
              }
              color: root.bar.urgent
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.caption
              font.bold: true
              font.letterSpacing: 1.0
              elide: Text.ElideRight
              Layout.fillWidth: true
              Layout.alignment: Qt.AlignVCenter
            }

            PanelActionButton {
              iconText: "󰑓"
              tooltipText: root.portalProbing ? "Checking portal…" : "Re-check portal"
              foreground: root.bar.foreground
              hoverColor: root.bar.urgent
              fontFamily: root.bar.fontFamily
              enabled: !root.portalProbing
              Layout.alignment: Qt.AlignVCenter
              onClicked: root.checkConnectivity()
            }
          }

          Rectangle {
            width: parent.width
            implicitHeight: portalUrlText.implicitHeight + Style.space(10)
            radius: Style.cornerRadius
            color: Qt.alpha(root.bar.foreground, portalUrlMouse.containsMouse ? 0.11 : 0.06)
            border.width: 1
            border.color: Qt.alpha(root.bar.foreground, 0.12)

            Text {
              id: portalUrlText
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.leftMargin: Style.space(8)
              anchors.rightMargin: Style.space(8)
              textFormat: Text.PlainText
              text: root.effectivePortalDisplayUrl
              color: root.bar.foreground
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.bodySmall
              elide: Text.ElideMiddle
            }

            MouseArea {
              id: portalUrlMouse
              anchors.fill: parent
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onClicked: root.copyCaptivePortalUrl()
            }

            PanelToolTip {
              visible: portalUrlMouse.containsMouse && root.effectivePortalUrl !== ""
              text: root.effectivePortalUrl + "\\n(Click to copy)"
              fontFamily: root.bar.fontFamily
            }
          }

          RowLayout {
            width: parent.width
            spacing: Style.space(8)

            Button {
              Layout.fillWidth: true
              text: "Open in " + root.portalBrowserName
              iconText: "󰖟"
              foreground: root.bar.urgent
              accent: root.bar.urgent
              fontFamily: root.bar.fontFamily
              verticalPadding: Style.space(8)
              bordered: true
              active: true
              hasCursor: root.cursorActive && root.focusSection === "portal"
              onHovered: function(on) {
                if (!on) return
                root.cursorActive = true
                root.focusSection = "portal"
              }
              onClicked: root.openCaptivePortal()
            }

            Button {
              text: root.portalCopied ? "Copied" : "Copy"
              iconText: root.portalCopied ? "󰄬" : "󰆏"
              tooltipText: "Copy login URL to clipboard"
              foreground: root.bar.foreground
              accent: root.bar.urgent
              fontFamily: root.bar.fontFamily
              verticalPadding: Style.space(8)
              horizontalPadding: Style.space(10)
              bordered: true
              onClicked: root.copyCaptivePortalUrl()
            }
          }
        }
      }"""

    text = replace_once(text, old_portal_ui, new_portal_ui, "Panel.qml portalAction UI")

    # 5. Also highlight the connected Wi-Fi row with "Sign in required" even when
    #    Wi-Fi is secondary behind USB tethering / Ethernet.
    text = replace_once(
        text,
        'if (isConnected && root.kind === "wifi" && root.hasCaptivePortal) return Commons.I18n.t("network.signInRequired")',
        'if (isConnected && (root.kind === "wifi" || root.portalSsid === net.ssid) && root.hasCaptivePortal) return Commons.I18n.t("network.signInRequired")',
        "Panel.qml NetworkRow statusText",
    )
    text = replace_once(
        text,
        'if (isConnected && root.kind === "wifi" && root.hasCaptivePortal) return root.bar.urgent',
        'if (isConnected && (root.kind === "wifi" || root.portalSsid === net.ssid) && root.hasCaptivePortal) return root.bar.urgent',
        "Panel.qml NetworkRow statusColor",
    )

    path.write_text(text, encoding="utf-8")


def patch_captive_portal_bin(path: pathlib.Path) -> None:
    path.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
url="${1:-http://nmcheck.gnome.org/check_network_status.txt}"
exec omarchnix-captive-portal open "$url"
""",
        encoding="utf-8",
    )


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        raise SystemExit("Usage: patch-network-captive-portal.py <omarchy-share-out>")
    out = pathlib.Path(argv[1])
    patch_model_js(out / "shell/plugins/panels/network/Model.js")
    patch_panel_qml(out / "shell/plugins/panels/network/Panel.qml")
    patch_captive_portal_bin(out / "bin/omarchy-network-captive-portal")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
