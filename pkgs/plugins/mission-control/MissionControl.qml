import Quickshell
import Quickshell.Io
import Quickshell.Hyprland
import QtQuick
import qs.Commons as Commons

// macOS-style Mission Control overlay. One MonitorView per screen spreads out
// the windows of that monitor's active workspace; a Spaces bar on top shows
// every workspace on the monitor and supports drag-to-reorder.
//
//   omarchy-shell shell toggle io.github.joaovitor2763.mission-control '{}'
Item {
  id: root

  property var shell: null
  property var manifest: null

  // Host contract: toggle() reads `opened`. It flips to false as soon as a
  // close starts so a second toggle during the close animation reopens.
  property bool opened: false
  // Keeps the windows mapped until the close animation has finished.
  property bool mapped: false
  // 0 = previews sit on top of the real windows, 1 = spread out.
  property real progress: 0

  readonly property int slots: 10
  readonly property string pluginId: (manifest && manifest.id) || "io.github.joaovitor2763.mission-control"
  readonly property string backgroundLink: Quickshell.env("HOME") + "/.local/state/omarchy/current/background"
  readonly property string wsWallpapersConfigPath: Quickshell.env("HOME") + "/.config/omarchy/workspace-wallpapers.json"
  readonly property string monitorBlocksPath: (Quickshell.env("XDG_STATE_HOME") || (Quickshell.env("HOME") + "/.local/state")) + "/omarchy/monitors/workspaces"
  readonly property bool isLight:
    (0.2126 * Commons.Color.background.r + 0.7152 * Commons.Color.background.g + 0.0722 * Commons.Color.background.b) > 0.5
  property string backgroundPath: ""
  property string defaultWorkspaceWallpaper: ""
  property var workspaceWallpapers: ({})
  property var workspaceWallpaperVariants: ({})
  property var monitorBlocks: ({})
  property string pendingFocusKind: ""
  property string pendingFocusTarget: ""
  property string pendingFocusMonitor: ""
  property string activatingAddress: ""

  Component.onCompleted: backgroundProc.running = true

  function parseMonitorBlocks(text) {
    var next = {}
    var lines = String(text || "").split("\n")
    for (var i = 0; i < lines.length; i++) {
      var fields = lines[i].split("\t")
      if (fields.length >= 3 && fields[1] !== "") {
        var b = parseInt(fields[0], 10)
        if (!isNaN(b) && b >= 0) next[fields[1]] = b
      }
    }
    root.monitorBlocks = next
  }

  function blockForMonitor(monName, activeWsId) {
    if (monName && root.monitorBlocks[monName] !== undefined) {
      return root.monitorBlocks[monName]
    }
    if (activeWsId > 0 && activeWsId < 9000) {
      return Math.floor((activeWsId - 1) / root.slots)
    }
    return 0
  }

  function slotLabelForWorkspace(wsId) {
    var n = parseInt(String(wsId || ""), 10)
    if (!isNaN(n) && n > 0 && n < 9000) {
      var slot = ((n - 1) % root.slots) + 1
      return slot === root.slots ? "0" : String(slot)
    }
    return String(wsId || "")
  }

  function sanitizeWallpaperBucket(obj) {
    if (!obj || typeof obj !== "object") return null
    var def = typeof obj.default === "string" ? obj.default.trim() : ""
    var ws = {}
    var hasWs = false
    if (obj.workspaces && typeof obj.workspaces === "object") {
      for (var k in obj.workspaces) {
        var v = String(obj.workspaces[k] || "").trim()
        if (v) {
          ws[String(k)] = v
          hasWs = true
        }
      }
    }
    if (!def && !hasWs) return null
    return { "default": def, "workspaces": ws }
  }

  function parseWorkspaceWallpapers(raw) {
    var text = String(raw || "").trim()
    if (!text) return
    try {
      var obj = JSON.parse(text)
      if (obj && typeof obj === "object") {
        root.defaultWorkspaceWallpaper = typeof obj.default === "string" ? obj.default.trim() : ""
        var map = {}
        if (obj.workspaces && typeof obj.workspaces === "object") {
          for (var k in obj.workspaces) {
            var v = String(obj.workspaces[k] || "").trim()
            if (v) map[String(k)] = v
          }
        }
        root.workspaceWallpapers = map
        var nextVariants = {}
        if (obj.variants && typeof obj.variants === "object") {
          var vDark = sanitizeWallpaperBucket(obj.variants.dark)
          var vLight = sanitizeWallpaperBucket(obj.variants.light)
          if (vDark) nextVariants.dark = vDark
          if (vLight) nextVariants.light = vLight
          if (obj.variants.portrait && typeof obj.variants.portrait === "object") {
            var pObj = obj.variants.portrait
            var pNext = {}
            var pDark = sanitizeWallpaperBucket(pObj.dark)
            var pLight = sanitizeWallpaperBucket(pObj.light)
            var pFlat = sanitizeWallpaperBucket(pObj)
            if (pDark) pNext.dark = pDark
            if (pLight) pNext.light = pLight
            if (pFlat) {
              pNext.default = pFlat.default
              pNext.workspaces = pFlat.workspaces
            }
            if (Object.keys(pNext).length > 0) nextVariants.portrait = pNext
          }
        }
        root.workspaceWallpaperVariants = nextVariants
      }
    } catch (e) {
    }
  }

  function wallpaperForWorkspace(wsId, isPortrait) {
    var num = parseInt(String(wsId || ""), 10)
    var exact = (!isNaN(num) && num > 0) ? String(num) : ""
    var slot = (!isNaN(num) && num > 0) ? String(((num - 1) % root.slots) + 1) : ""
    var key = (!exact) ? String(wsId || "") : ""
    var mode = root.isLight ? "light" : "dark"
    var v = root.workspaceWallpaperVariants || {}
    var buckets = []
    if (isPortrait && v.portrait && typeof v.portrait === "object") {
      if (v.portrait[mode]) buckets.push(v.portrait[mode])
      if (v.portrait.default || v.portrait.workspaces) buckets.push(v.portrait)
    }
    if (v[mode]) buckets.push(v[mode])
    buckets.push({ "default": root.defaultWorkspaceWallpaper, "workspaces": root.workspaceWallpapers || {} })
    for (var i = 0; i < buckets.length; i++) {
      var b = buckets[i]
      if (!b) continue
      var map = b.workspaces || {}
      if (exact && map[exact]) return String(map[exact])
      if (slot && map[slot]) return String(map[slot])
      if (key && map[key]) return String(map[key])
      if (b.default) return String(b.default)
    }
    return root.backgroundPath
  }

  function open(payloadJson) {
    if (root.opened) return
    pendingFocusTimer.stop()
    root.pendingFocusKind = ""
    root.pendingFocusTarget = ""
    root.activatingAddress = ""
    root.opened = true
    Hyprland.refreshToplevels()
    Hyprland.refreshWorkspaces()
    Hyprland.refreshMonitors()
    // Brief 1-frame yield for geometry refresh before starting spread.
    openDelay.restart()
  }

  function close() {
    openDelay.stop()
    if (!root.mapped) {
      root.opened = false
      return
    }
    root.opened = false
    openAnim.stop()
    closeAnim.restart()
  }

  function closeImmediate() {
    openDelay.stop()
    openAnim.stop()
    closeAnim.stop()
    root.opened = false
    root.progress = 0
    root.mapped = false
  }

  function dismiss() {
    if (root.shell && typeof root.shell.hide === "function")
      root.shell.hide(root.pluginId)
    else
      root.close()
  }

  // Release WlrKeyboardFocus.Exclusive first so Hyprland's layer focus-restore
  // runs before we focus the chosen window or workspace, instead of yanking
  // focus back to the pre-overlay window afterward.
  function activateWindowAndDismiss(address) {
    root.activatingAddress = String(address || "")
    root.pendingFocusKind = "window"
    root.pendingFocusTarget = String(address || "")
    root.pendingFocusMonitor = ""
    root.dismiss()
    pendingFocusTimer.restart()
  }

  function switchWorkspaceAndDismiss(workspace, sameWorkspace, monitorName) {
    root.activatingAddress = ""
    if (!sameWorkspace) {
      // Release WlrKeyboardFocus.Exclusive first so Hyprland's layer focus-restore
      // runs before we switch Spaces instead of yanking focus back to the pre-overlay
      // window's Space afterward. Keep workspace slide animation disabled across the
      // deferred switch so Mission Control zooms straight into the chosen Space.
      Hyprland.dispatch('function() hl.animation({ leaf = "workspaces", enabled = false }) end')
      root.pendingFocusKind = "workspace"
      root.pendingFocusTarget = String(workspace)
      root.pendingFocusMonitor = String(monitorName || "")
      root.dismiss()
      pendingFocusTimer.restart()
      restoreWsAnimTimer.restart()
    } else {
      root.dismiss()
    }
  }

  Timer {
    id: restoreWsAnimTimer
    interval: 160
    onTriggered: {
      Hyprland.dispatch('function() hl.animation({ leaf = "workspaces", enabled = true, speed = 3, bezier = "easeOutQuint", style = "slide" }) end')
    }
  }

  function toggle() {
    if (root.opened) root.dismiss()
    else root.open("{}")
  }

  // Omarchy's Hyprland config is Lua, so dispatchers are Lua expressions.
  function dispatch(expression) {
    Hyprland.dispatch("hl.dsp." + expression)
  }

  function focusWindow(address) {
    var clean = String(address).replace(/^0x/, "")
    Hyprland.dispatch("function() "
      + "hl.dispatch(hl.dsp.focus({ window = 'address:0x" + clean + "' })) "
      + "hl.dispatch(hl.dsp.window.bring_to_top()) "
      + "end")
  }

  Timer {
    id: pendingFocusTimer
    interval: 35
    onTriggered: {
      var kind = root.pendingFocusKind
      var target = root.pendingFocusTarget
      var mon = root.pendingFocusMonitor
      root.pendingFocusKind = ""
      root.pendingFocusTarget = ""
      root.pendingFocusMonitor = ""
      if (!target) return
      if (kind === "window") root.focusWindow(target)
      else if (kind === "workspace") root.focusWorkspace(target, mon)
    }
  }

  function cleanAddress(address) {
    return String(address || "").replace(/^0x/i, "")
  }

  function luaWorkspaceArg(workspace) {
    var s = String(workspace)
    return /^\d+$/.test(s) ? String(Number(s)) : ("'" + s + "'")
  }

  function closeWindow(address) {
    var clean = cleanAddress(address)
    if (!clean) return
    dispatch("window.close({ window = 'address:0x" + clean + "' })")
  }

  function focusWorkspace(workspace, monitorName) {
    var num = parseInt(String(workspace || ""), 10)
    if (!isNaN(num) && num > 0 && num < 9000 && monitorName) {
      var slot = ((num - 1) % root.slots) + 1
      var block = Math.floor((num - 1) / root.slots)
      var monBlock = root.blockForMonitor(monitorName, num)
      if (block === monBlock) {
        Hyprland.dispatch("function() "
          + "if o and o.workspaces and o.workspaces.focus then "
          +   "o.workspaces.focus(" + slot + ", " + JSON.stringify(monitorName) + ")() "
          + "else "
          +   "hl.dispatch(hl.dsp.focus({ monitor = " + JSON.stringify(monitorName) + " })) "
          +   "hl.dispatch(hl.dsp.focus({ workspace = " + num + " })) "
          + "end "
          + "end")
        return
      }
    }
    dispatch("focus({ workspace = " + luaWorkspaceArg(workspace) + " })")
  }

  function moveWindow(address, workspace, ensureCeiling) {
    var clean = cleanAddress(address)
    if (!clean) return
    if (ensureCeiling && /^\d+$/.test(String(workspace))) {
      var targetId = Number(workspace)
      Hyprland.dispatch("function() "
        + "if _G.__omarchnix_spaces then _G.__omarchnix_spaces.add_space(" + targetId + ") end "
        + "hl.dispatch(hl.dsp.window.move({ workspace = " + targetId + ", follow = false, window = 'address:0x" + clean + "' })) "
        + "end")
      return
    }
    dispatch("window.move({ workspace = " + luaWorkspaceArg(workspace) + ", follow = false, window = 'address:0x" + clean + "' })")
  }

  function createSpace(targetId) {
    var id = Math.max(1, Math.floor(Number(targetId) || 1))
    Hyprland.dispatch("function() if _G.__omarchnix_spaces then _G.__omarchnix_spaces.add_space(" + id + ") end end")
  }

  function removeSpace(spaceId) {
    var id = Math.max(1, Math.floor(Number(spaceId) || 1))
    Hyprland.dispatch("function() if _G.__omarchnix_spaces then _G.__omarchnix_spaces.close_space(" + id + ") end end")
  }

  // Atomically renumber workspaces in-place via temporary free IDs so split
  // layouts, floating positions, fullscreen state, and focus stay intact.
  function reorderWorkspaces(pairs) {
    if (!pairs || pairs.length === 0) return
    var entries = pairs
      .filter(function(p) { return p.from !== p.to })
      .map(function(p) { return "{" + Number(p.from) + "," + Number(p.to) + "}" })
    if (entries.length === 0) return
    var lua = "function() "
      + "local moves = {" + entries.join(",") + "} "
      + "if _G.__omarchnix_spaces and _G.__omarchnix_spaces.reorder then "
      +   "_G.__omarchnix_spaces.reorder(moves) "
      +   "return "
      + "end "
      + "local items = {} "
      + "local next_tmp = 9001 "
      + "for _, m in ipairs(moves) do "
      +   "if hl.get_workspace(m[1]) then "
      +     "while hl.get_workspace(next_tmp) ~= nil do next_tmp = next_tmp + 1 end "
      +     "items[#items + 1] = { from = m[1], to = m[2], tmp = next_tmp } "
      +     "next_tmp = next_tmp + 1 "
      +   "end "
      + "end "
      + "for _, it in ipairs(items) do "
      +   "hl.dispatch(hl.dsp.workspace.change_id({ workspace = tostring(it.from), id = it.tmp })) "
      + "end "
      + "for _, it in ipairs(items) do "
      +   "hl.dispatch(hl.dsp.workspace.change_id({ workspace = tostring(it.tmp), id = it.to })) "
      + "end "
      + "end"
    Hyprland.dispatch(lua)
  }

  Timer {
    id: openDelay
    interval: 16
    onTriggered: {
      if (!root.opened) return
      closeAnim.stop()
      root.progress = 0
      root.mapped = true
      openAnim.restart()
    }
  }

  NumberAnimation {
    id: openAnim
    target: root
    property: "progress"
    to: 1
    duration: 260
    easing.type: Easing.OutQuint
  }

  SequentialAnimation {
    id: closeAnim
    NumberAnimation {
      target: root
      property: "progress"
      to: 0
      duration: 190
      easing.type: Easing.OutCubic
    }
    ScriptAction {
      script: {
        root.mapped = false
        root.activatingAddress = ""
      }
    }
  }

  FileView {
    id: wsWallpapersFile
    path: root.wsWallpapersConfigPath
    watchChanges: true
    printErrors: false
    onLoaded: root.parseWorkspaceWallpapers(text())
    onFileChanged: reload()
  }

  FileView {
    id: monitorBlocksFile
    path: root.monitorBlocksPath
    watchChanges: true
    printErrors: false
    onLoaded: root.parseMonitorBlocks(text())
    onLoadFailed: root.parseMonitorBlocks("")
    onFileChanged: reload()
  }

  Process {
    id: backgroundProc
    command: ["readlink", "-f", root.backgroundLink]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.backgroundPath = String(text || "").trim()
    }
  }

  Variants {
    model: Quickshell.screens

    MonitorView {
      required property var modelData
      screen: modelData
      controller: root
    }
  }
}
