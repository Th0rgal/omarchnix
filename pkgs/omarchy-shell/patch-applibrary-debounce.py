import pathlib
import sys

p = pathlib.Path(sys.argv[1]) / "shell/services/AppLibrary.qml"
if not p.exists():
    raise SystemExit(0)

s = p.read_text()

old_t = """  Timer {
    id: iconIndexDebounce
    interval: 750
    onTriggered: if (!iconIndexScan.running) iconIndexScan.running = true
  }"""

new_t = """  property string lastDesktopIdsKey: ""

  function desktopIdsKey() {
    var vals = DesktopEntries.applications.values || []
    var ids = []
    for (var i = 0; i < vals.length; i++) {
      if (vals[i] && vals[i].id) ids.push(String(vals[i].id))
    }
    ids.sort()
    return ids.join("\\n")
  }

  Timer {
    id: iconIndexDebounce
    interval: 1500
    onTriggered: {
      var key = root.desktopIdsKey()
      if (!key) return
      if (key === root.lastDesktopIdsKey && Object.keys(root.iconIndex).length > 0) return
      root.lastDesktopIdsKey = key
      if (!hiddenEntryScan.running) hiddenEntryScan.running = true
      if (!iconIndexScan.running) iconIndexScan.running = true
      root.appsChanged()
    }
  }"""

old_c = """  Connections {
    target: DesktopEntries.applications
    function onValuesChanged() {
      hiddenEntryScan.running = true
      iconIndexDebounce.restart()
      root.appsChanged()
    }
  }"""

new_c = """  Connections {
    target: DesktopEntries.applications
    function onValuesChanged() {
      iconIndexDebounce.restart()
    }
  }"""

if old_t in s and old_c in s:
    p.write_text(s.replace(old_t, new_t, 1).replace(old_c, new_c, 1))
