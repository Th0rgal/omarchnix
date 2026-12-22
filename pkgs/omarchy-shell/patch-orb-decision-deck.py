#!/usr/bin/env python3
"""Extend omarchy-shell's existing bar-anchored notification deck and bar/panel
with Orb pending approvals, async decisions (`kind == "decision"`), high-signal
`Needs You` items, live countdown timers, and a compact Focus/AFK mode toggle.

Single abstraction: patches `shell/plugins/notifications/` in place rather than
creating a second notification daemon. Preserves transient-history exclusion,
lockscreen fail-closed discipline, and zero idle CPU when no reversible decision
countdown is active.
"""

import pathlib
import sys


def replace_once(src: str, old: str, new: str, label: str) -> str:
    count = src.count(old)
    if count != 1:
        raise RuntimeError(f"Expected 1 match for {label}, found {count}")
    return src.replace(old, new, 1)


def patch_store_js(out: pathlib.Path) -> None:
    path = out / "shell" / "plugins" / "notifications" / "Store.js"
    if not path.is_file():
        return
    src = path.read_text(encoding="utf-8")

    old_roles = "\n".join([
        'var ROLES = ["originalId", "senderPid", "execArgv", "execActions", "glyph", "transient", "app", "appIcon", "summary", "body", "rawBody", "bodyRich",',
        '             "bodyLine", "source", "groupKey", "image", "urgency",',
        '             "expireTimeout", "duration", "ts",',
        '             "code", "codes", "link"]',
    ])
    new_roles = "\n".join([
        'var ROLES = ["originalId", "senderPid", "execArgv", "execActions", "glyph", "transient", "app", "appIcon", "summary", "body", "rawBody", "bodyRich",',
        '             "bodyLine", "source", "groupKey", "image", "urgency",',
        '             "expireTimeout", "duration", "ts",',
        '             "code", "codes", "link",',
        '             "orbKind", "orbDueEpoch", "orbReversible", "orbDefaultChoice", "orbActions"]',
    ])
    src = replace_once(src, old_roles, new_roles, "Store.js ROLES")

    old_shape = "\n".join([
        "var SHAPE = {",
        '  key: "", originalId: 0, senderPid: 0, execArgv: "", execActions: "", glyph: "", transient: false, app: "", appIcon: "", summary: "", body: "",',
        '  bodyRich: "", bodyLine: "", rawBody: "", source: "", groupKey: "", image: "",',
        '  code: "", codes: "", link: "",',
        "  urgency: 1, expireTimeout: 0, duration: 0, ts: 0,",
        "  restored: false",
        "}",
    ])
    new_shape = "\n".join([
        "var SHAPE = {",
        '  key: "", originalId: 0, senderPid: 0, execArgv: "", execActions: "", glyph: "", transient: false, app: "", appIcon: "", summary: "", body: "",',
        '  bodyRich: "", bodyLine: "", rawBody: "", source: "", groupKey: "", image: "",',
        '  code: "", codes: "", link: "",',
        "  urgency: 1, expireTimeout: 0, duration: 0, ts: 0,",
        "  restored: false,",
        '  orbKind: "", orbDueEpoch: 0, orbReversible: false, orbDefaultChoice: "", orbActions: ""',
        "}",
    ])
    src = replace_once(src, old_shape, new_shape, "Store.js SHAPE")

    old_group = "  out.groupKey = Markup.regroup(out)"
    new_group = '  out.groupKey = out.orbKind ? "orb:approvals" : Markup.regroup(out)'
    src = replace_once(src, old_group, new_group, "Store.js groupKey")

    path.write_text(src, encoding="utf-8")


def patch_delivery_js(out: pathlib.Path) -> None:
    path = out / "shell" / "plugins" / "notifications" / "Delivery.js"
    if not path.is_file():
        return
    src = path.read_text(encoding="utf-8")

    old_bypass = "\n".join([
        "function bypassesQuiet(row) {",
        '  var app = String((row && row.app) || "")',
    ])
    new_bypass = "\n".join([
        "var MAX_ORB_ACTIONS = 6",
        "",
        "function parseOrbActions(value) {",
        '  var text = String(value || "")',
        "  if (!text || text.length > Security.MAX_BODY) return []",
        "  var parsed",
        "  try { parsed = JSON.parse(text) } catch (e) { return [] }",
        "  if (!Array.isArray(parsed) || parsed.length === 0 || parsed.length > MAX_ORB_ACTIONS) return []",
        "  var out = []",
        "  for (var i = 0; i < parsed.length; i++) {",
        "    var entry = parsed[i]",
        '    if (!entry || typeof entry !== "object" || typeof entry.label !== "string") return []',
        "    var label = entry.label.slice(0, Security.MAX_ACTION_LABEL)",
        "    var argv = Security.parseExecArgv(entry.argv)",
        "    if (!label.trim() || !argv) return []",
        "    out.push({ label: label, argv: argv })",
        "  }",
        "  return out",
        "}",
        "",
        "function formatCountdownDuration(remainingSeconds) {",
        "  var secs = Math.max(0, Math.floor(Number(remainingSeconds) || 0))",
        "  var hours = Math.floor(secs / 3600)",
        "  var mins = Math.floor((secs % 3600) / 60)",
        "  var rem = secs % 60",
        '  var pad = function(n) { return n < 10 ? "0" + n : String(n) }',
        '  if (hours > 0) return hours + "h" + pad(mins) + "m" + pad(rem) + "s"',
        '  if (mins > 0) return mins + "m" + pad(rem) + "s"',
        '  return rem + "s"',
        "}",
        "",
        "function formatDecisionCountdown(reversible, defaultChoice, dueEpoch, nowMs) {",
        '  if (reversible !== true) return "Needs you · blocked"',
        "  var due = Number(dueEpoch || 0)",
        "  var nowSec = (isFinite(Number(nowMs)) ? Number(nowMs) : Date.now()) / 1000",
        "  var rem = isFinite(due) && due > 0 ? Math.max(0, Math.ceil(due - nowSec)) : 0",
        '  return formatCountdownDuration(rem) + " → auto: " + String(defaultChoice || "").trim()',
        "}",
        "",
        "function bypassesQuiet(row) {",
        '  if (row && String(row.orbKind || "") !== "") return true',
        '  var app = String((row && row.app) || "")',
    ])
    src = replace_once(src, old_bypass, new_bypass, "Delivery.js Orb helpers and bypassesQuiet")

    old_deeds_tail = "\n".join([
        "  var actions = senderActions || []",
        "  for (var i = 0; i < actions.length; i++)",
        '    out.push({ kind: "action", value: String(actions[i].id), label: String(actions[i].text || "") })',
        "  return out",
    ])
    new_deeds_tail = "\n".join([
        "  var orb = parseOrbActions(row && row.orbActions)",
        "  for (var o = 0; o < orb.length; o++)",
        '    out.push({ kind: "orb", value: o, label: orb[o].label })',
        "  var actions = senderActions || []",
        "  for (var i = 0; i < actions.length; i++)",
        '    out.push({ kind: "action", value: String(actions[i].id), label: String(actions[i].text || "") })',
        "  return out",
    ])
    src = replace_once(src, old_deeds_tail, new_deeds_tail, "Delivery.js deeds orb actions")

    path.write_text(src, encoding="utf-8")


def patch_toast_qml(out: pathlib.Path) -> None:
    path = out / "shell" / "plugins" / "notifications" / "Toast.qml"
    if not path.is_file():
        return
    src = path.read_text(encoding="utf-8")

    old_sig = "  signal execInvoked(int index)"
    new_sig = "\n".join([
        "  signal execInvoked(int index)",
        "  signal orbActionInvoked(int index)",
    ])
    src = replace_once(src, old_sig, new_sig, "Toast.qml orbActionInvoked signal")

    old_body_lines = "\n".join([
        "  readonly property bool bodyOpen: expanded || (hovered && sole)",
        "  readonly property int bodyLines: bodyOpen ? 8 : 2",
    ])
    new_body_lines = "\n".join([
        '  readonly property bool isOrbCard: String(row.orbKind || "") !== ""',
        '  readonly property bool isDecisionCard: String(row.orbKind || "") === "decision" || String(row.orbKind || "") === "needs_you"',
        "  readonly property string decisionCountdownLine: isDecisionCard",
        '    ? Delivery.formatDecisionCountdown(row.orbReversible === true, String(row.orbDefaultChoice || ""), Number(row.orbDueEpoch || 0), now)',
        '    : ""',
        "  readonly property bool bodyOpen: expanded || (hovered && sole)",
        "  readonly property int bodyLines: isOrbCard ? 12 : (bodyOpen ? 8 : 2)",
    ])
    src = replace_once(src, old_body_lines, new_body_lines, "Toast.qml Orb properties and bodyLines")

    old_do_deed = '    if (kind === "exec") { execInvoked(Number(deed.value)); return }'
    new_do_deed = "\n".join([
        '    if (kind === "exec") { execInvoked(Number(deed.value)); return }',
        '    if (kind === "orb") { orbActionInvoked(Number(deed.value)); return }',
    ])
    src = replace_once(src, old_do_deed, new_do_deed, "Toast.qml doDeed orb handler")

    old_blocks = "\n".join([
        "  readonly property real textBlock:",
        "      headline.height + (hasBody ? column.spacing + bodyBox.height : 0)",
        "",
        "  // The same block at its two-line height: the icon is centred on this so a",
        "  // body opening on hover does not walk it down the card.",
        "  readonly property real restingBlock:",
        "      headline.height + (hasBody ? column.spacing + bodyBox.restHeight : 0)",
    ])
    new_blocks = "\n".join([
        "  readonly property real decisionStatusExtra:",
        "      isDecisionCard ? (column.spacing + decisionStatus.implicitHeight) : 0",
        "  readonly property real textBlock:",
        "      headline.height + decisionStatusExtra + (hasBody ? column.spacing + bodyBox.height : 0)",
        "",
        "  // The same block at its two-line height: the icon is centred on this so a",
        "  // body opening on hover does not walk it down the card.",
        "  readonly property real restingBlock:",
        "      headline.height + decisionStatusExtra + (hasBody ? column.spacing + bodyBox.restHeight : 0)",
    ])
    src = replace_once(src, old_blocks, new_blocks, "Toast.qml textBlock/restingBlock")

    old_metrics = "\n".join([
        "        FontMetrics {",
        "          id: metrics",
    ])
    new_metrics = "\n".join([
        "        Text {",
        "          id: decisionStatus",
        "          width: parent.width",
        "          visible: card.isDecisionCard",
        "          opacity: card.contentOpacity",
        "          textFormat: Text.PlainText",
        "          text: card.decisionCountdownLine",
        "          color: card.row.orbReversible === true ? Commons.Color.notifications.countdown : Commons.Color.urgent",
        "          font.family: Style.font.family",
        "          font.pixelSize: Style.font.bodySmall",
        "          font.bold: true",
        "          elide: Text.ElideRight",
        "        }",
        "",
        "        FontMetrics {",
        "          id: metrics",
    ])
    src = replace_once(src, old_metrics, new_metrics, "Toast.qml decisionStatus countdown strip")

    path.write_text(src, encoding="utf-8")


def patch_service_qml(out: pathlib.Path) -> None:
    path = out / "shell" / "plugins" / "notifications" / "Service.qml"
    if not path.is_file():
        return
    src = path.read_text(encoding="utf-8")

    old_run_deed = '    else if (deed.kind === "exec") runExecAction(key, Number(deed.value))'
    new_run_deed = "\n".join([
        '    else if (deed.kind === "exec") runExecAction(key, Number(deed.value))',
        '    else if (deed.kind === "orb") runOrbAction(key, Number(deed.value))',
    ])
    src = replace_once(src, old_run_deed, new_run_deed, "Service.qml runDeed orb dispatch")

    old_activate = "\n".join([
        "  function activate(key, instant) {",
        "    var at = rowIndexFor(key)",
        "    var row = at >= 0 ? toasts.get(at) : null",
    ])
    new_activate = "\n".join([
        "  function activate(key, instant) {",
        "    var at = rowIndexFor(key)",
        "    var row = at >= 0 ? toasts.get(at) : null",
        '    if (row && String(row.orbKind || "") !== "") {',
        "      if (!isLockAllowed()) return",
        "      var orbActs = Delivery.parseOrbActions(row.orbActions)",
        "      if (orbActs.length > 0) Util.execArgv(orbActs[orbActs.length - 1].argv)",
        '      else Util.execArgv(["omarchy-orb-agent", "pending-open"])',
        "      return",
        "    }",
    ])
    src = replace_once(src, old_activate, new_activate, "Service.qml activate Orb card lock-gated open")

    old_show_row_guard = "\n".join([
        "      if (service.liveKeys[key] !== pending || pending.held || !pending.row) return",
        "      var row = pending.row",
        "      pending.row = null",
    ])
    new_show_row_guard = "\n".join([
        "      if (service.liveKeys[key] !== pending || pending.held || !pending.row) return",
        "      var row = pending.row",
        "      pending.row = null",
        '      if (String(row.orbKind || "") !== "" && !service.isLockAllowed()) {',
        "        service.releaseLive(key)",
        "        return",
        "      }",
    ])
    src = replace_once(src, old_show_row_guard, new_show_row_guard, "Service.qml lock-during-deferred-insertion guard")

    old_finish_close = "\n".join([
        '    if (key.indexOf("placeholder") !== 0) storeClose(key, reason)',
        "    layoutRevision += 1",
        "  }",
    ])
    new_finish_close = "\n".join([
        '    if (key.indexOf("placeholder") !== 0) storeClose(key, reason)',
        "    layoutRevision += 1",
        '    if (key.indexOf("orb_") === 0) recomputeOrbState()',
        "  }",
    ])
    src = replace_once(src, old_finish_close, new_finish_close, "Service.qml finishClose recomputeOrbState")

    old_ipc_header = "  // ------------------------------------------------------------- IPC"
    orb_section = "\n".join([
        "  // --------------------------------------------------- Orb approvals & decisions",
        "  readonly property var lockService: shell && typeof shell.firstPartyServiceFor === \"function\"",
        '    ? shell.firstPartyServiceFor("omarchy.lock")',
        "    : null",
        "  property bool wasLocked: false",
        '  property string decisionAutoMode: "focus"',
        "  property int decisionTimeoutSeconds: 300",
        '  readonly property bool decisionAfkMode: decisionAutoMode === "afk" || decisionTimeoutSeconds === 0',
        "  property int orbCardCount: 0",
        "  property bool hasLiveDecisionCountdown: false",
        "",
        "  // Fail closed when the lock service is absent or locked.",
        "  function isLockAllowed() {",
        "    if (!lockService || typeof lockService.currentlyLocked !== \"function\") return false",
        "    return lockService.currentlyLocked() === false",
        "  }",
        "",
        "  Connections {",
        "    target: service.lockService",
        "    ignoreUnknownSignals: true",
        "    function onLockedChanged() {",
        "      var locked = !service.isLockAllowed()",
        "      if (locked) {",
        "        service.wasLocked = true",
        "        service.clearOrbApprovals()",
        "      } else if (service.wasLocked) {",
        "        service.wasLocked = false",
        '        Util.execArgv(["omarchy-orb-agent", "pending-update"])',
        "      }",
        "    }",
        "  }",
        "",
        "  // Live 1s countdown clock runs ONLY while a reversible decision card is visible.",
        "  Timer {",
        "    id: orbCountdownClock",
        "    interval: 1000",
        "    repeat: true",
        "    triggeredOnStart: true",
        "    running: service.hasLiveDecisionCountdown && toasts.count > 0",
        "    onTriggered: service.nowTick = Date.now()",
        "  }",
        "",
        "  function recomputeOrbState() {",
        "    var count = 0",
        "    var liveCountdown = false",
        "    for (var i = 0; i < toasts.count; i++) {",
        "      var row = toasts.get(i)",
        "      if (!row || leaving[row.key]) continue",
        '      var kind = String(row.orbKind || "")',
        "      if (!kind) continue",
        "      count++",
        '      if (kind === "decision" && row.orbReversible === true) liveCountdown = true',
        "    }",
        "    orbCardCount = count",
        "    hasLiveDecisionCountdown = liveCountdown",
        "  }",
        "",
        "  function setDecisionModeState(mode, timeoutSecs) {",
        '    var m = String(mode || "").trim().toLowerCase()',
        "    var t = parseInt(String(timeoutSecs), 10)",
        '    if (m === "afk" || (m === "" && isFinite(t) && t === 0)) {',
        '      decisionAutoMode = "afk"',
        "      decisionTimeoutSeconds = 0",
        "    } else {",
        '      decisionAutoMode = "focus"',
        "      decisionTimeoutSeconds = (isFinite(t) && t > 0) ? t : 300",
        "    }",
        "  }",
        "",
        "  function toggleDecisionMode() {",
        "    if (!isLockAllowed()) return false",
        '    Util.execArgv(["omarchy-orb-agent", "decision-mode", "toggle"])',
        "    return true",
        "  }",
        "",
        "  function setDecisionMode(mode) {",
        "    if (!isLockAllowed()) return false",
        '    var target = String(mode || "").trim().toLowerCase() === "afk" ? "afk" : "focus"',
        '    Util.execArgv(["omarchy-orb-agent", "decision-mode", target])',
        "    return true",
        "  }",
        "",
        "  function orbKeyFor(kind, id) {",
        '    var raw = "orb_" + String(kind || "") + "_" + String(id || "").replace(/[^A-Za-z0-9_-]/g, "_")',
        "    return raw.slice(0, 120)",
        "  }",
        "",
        "  function clearOrbApprovals() {",
        "    var keys = []",
        "    for (var key in liveKeys) {",
        '      if (key.indexOf("orb_") === 0) keys.push(key)',
        "    }",
        "    if (keys.length > 0) closeToasts(keys, \"dismissed\", true)",
        "    orbCardCount = 0",
        "    hasLiveDecisionCountdown = false",
        "  }",
        "",
        "  function buildOrbRow(item) {",
        '    var kind = String(item.kind || "")',
        '    var id = String(item.id || "")',
        "    if (!kind || !id) return null",
        "    var key = orbKeyFor(kind, id)",
        '    var requester = String(item.requester || "Orb")',
        '    var missionId = String(item.missionId || "")',
        '    var digest = String(item.digest || "")',
        '    var detail = String(item.detail || "")',
        '    var reason = String(item.reason || "")',
        "    var actions = []",
        '    var summary = ""',
        '    var bodyParts = []',
        "    var urgency = NotificationUrgency.Normal",
        '    var glyph = "󰌆"',
        "    var reversible = false",
        "    var dueEpoch = 0",
        '    var defaultChoice = ""',
        "",
        '    if (kind === "decision") {',
        '      glyph = item.reversible === true ? "󰔟" : "󰀨"',
        '      summary = String(item.question || item.target || "Decision needed")',
        "      reversible = item.reversible === true",
        "      dueEpoch = Number(item.dueEpoch || 0)",
        '      defaultChoice = String(item.defaultChoice || "")',
        "      urgency = reversible ? NotificationUrgency.Normal : NotificationUrgency.Critical",
        '      bodyParts.push(requester)',
        "      if (detail) bodyParts.push(detail)",
        "      var opts = Array.isArray(item.options) ? item.options : []",
        "      for (var i = 0; i < opts.length && i < 3; i++) {",
        '        var opt = String(opts[i] || "").trim()',
        "        if (!opt) continue",
        '        var cmd = ["omarchy-orb-agent", "pending-decide", id, opt]',
        "        if (digest) cmd.push(digest)",
        "        actions.push({ label: opt, argv: cmd })",
        "      }",
        "      if (reversible && item.canProceedNow === true) {",
        '        var proceedCmd = ["omarchy-orb-agent", "pending-proceed", id]',
        "        if (digest) proceedCmd.push(digest)",
        '        actions.push({ label: "Let agent proceed now", argv: proceedCmd })',
        "      }",
        '      actions.push({ label: "Open Orb", argv: missionId ? ["omarchy-orb-agent", "pending-open", missionId] : ["omarchy-orb-agent", "pending-open"] })',
        '    } else if (kind === "needs_you") {',
        '      glyph = "󰀨"',
        '      summary = String(item.question || item.target || "Needs you")',
        "      reversible = false",
        "      urgency = NotificationUrgency.Critical",
        '      bodyParts.push(requester)',
        "      if (detail) bodyParts.push(detail)",
        "      else if (reason && reason !== summary) bodyParts.push(reason)",
        '      actions.push({ label: "Open Orb", argv: missionId ? ["omarchy-orb-agent", "pending-open", missionId] : ["omarchy-orb-agent", "pending-open"] })',
        "    } else {",
        '      var tier = String(item.tier || "")',
        '      var target = String(item.target || "")',
        '      var risk = String(item.risk || "routine")',
        '      urgency = risk === "critical" ? NotificationUrgency.Critical : NotificationUrgency.Normal',
        '      summary = kind + (tier ? " · " + tier : "") + (target ? " · " + target : "")',
        '      bodyParts.push(requester + " · " + risk)',
        "      if (reason) bodyParts.push(reason)",
        "      if (detail) bodyParts.push(detail)",
        "      if (item.canApprove === true && digest) {",
        '        var approveLabel = risk === "critical" ? "Confirm critical · fingerprint" : "Approve · fingerprint"',
        '        actions.push({ label: approveLabel, argv: ["omarchy-orb-agent", "pending-approve", kind, id, digest] })',
        "      }",
        '      actions.push({ label: "Open Orb", argv: ["omarchy-orb-agent", "pending-open"] })',
        "    }",
        "",
        "    var row = Store.normalise({",
        "      key: key,",
        '      app: "Orb",',
        "      glyph: glyph,",
        "      transient: true,",
        "      summary: summary,",
        '      body: bodyParts.join("\\n"),',
        "      urgency: urgency,",
        "      expireTimeout: 0,",
        "      duration: 0,",
        "      ts: Date.now() / 1000,",
        "      orbKind: kind,",
        "      orbDueEpoch: dueEpoch,",
        "      orbReversible: reversible,",
        "      orbDefaultChoice: defaultChoice,",
        "      orbActions: JSON.stringify(actions)",
        "    })",
        "    row.duration = 0",
        "    return row",
        "  }",
        "",
        "  function syncApprovals(payload) {",
        "    if (!isLockAllowed()) {",
        "      clearOrbApprovals()",
        '      return "locked"',
        "    }",
        "    var parsed",
        '    try { parsed = JSON.parse(String(payload || "")) } catch (e) { return "invalid" }',
        '    if (!Array.isArray(parsed)) return "invalid"',
        "    var keep = Object.create(null)",
        "    var liveCountdown = false",
        "    var count = 0",
        "    for (var i = 0; i < parsed.length; i++) {",
        "      var item = parsed[i]",
        '      if (!item || typeof item !== "object") continue',
        "      var row = buildOrbRow(item)",
        "      if (!row) continue",
        "      keep[row.key] = true",
        "      count++",
        '      if (row.orbKind === "decision" && row.orbReversible === true) liveCountdown = true',
        "      showRow(row)",
        "    }",
        "    var stale = []",
        "    for (var existing in liveKeys) {",
        '      if (existing.indexOf("orb_") === 0 && !keep[existing]) stale.push(existing)',
        "    }",
        '    if (stale.length > 0) closeToasts(stale, "expired", true)',
        "    orbCardCount = count",
        "    hasLiveDecisionCountdown = liveCountdown",
        '    return "ok"',
        "  }",
        "",
        "  function runOrbAction(key, index) {",
        "    if (!isLockAllowed()) return",
        "    var at = rowIndexFor(key)",
        "    if (at < 0) return",
        "    var actions = Delivery.parseOrbActions(toasts.get(at).orbActions)",
        "    if (!actions || index < 0 || index >= actions.length) return",
        "    Util.execArgv(actions[index].argv)",
        "  }",
        "",
        old_ipc_header,
    ])
    src = replace_once(src, old_ipc_header, orb_section, "Service.qml Orb approvals & decisions section")

    old_ipc_ping = '    function ping(): string { return "ok" }'
    new_ipc_ping = "\n".join([
        '    function ping(): string { return "ok" }',
        "",
        '    function approvalsAllowed(): string { return service.isLockAllowed() ? "yes" : "no" }',
        "",
        "    function syncApprovals(payload: string): string { return service.syncApprovals(payload) }",
        "",
        "    function decisionMode(): string {",
        "      return JSON.stringify({",
        "        decisionAutoMode: service.decisionAutoMode,",
        "        decisionTimeoutSeconds: service.decisionTimeoutSeconds,",
        "        afk: service.decisionAfkMode",
        "      })",
        "    }",
        "",
        "    function setDecisionMode(mode: string, timeoutSecs: string): string {",
        "      service.setDecisionModeState(mode, timeoutSecs)",
        "      return service.decisionAutoMode",
        "    }",
        "",
        "    function toggleDecisionMode(): string {",
        '      return service.toggleDecisionMode() ? "ok" : "locked"',
        "    }",
    ])
    src = replace_once(src, old_ipc_ping, new_ipc_ping, "Service.qml ShellIpc Orb methods")

    old_toast_exec = "              onExecInvoked: function(index) { service.stopKeyboard(); service.runExecAction(model.key, index) }"
    new_toast_exec = "\n".join([
        "              onExecInvoked: function(index) { service.stopKeyboard(); service.runExecAction(model.key, index) }",
        "              onOrbActionInvoked: function(index) { service.stopKeyboard(); service.runOrbAction(model.key, index) }",
    ])
    src = replace_once(src, old_toast_exec, new_toast_exec, "Service.qml Toast onOrbActionInvoked")

    path.write_text(src, encoding="utf-8")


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


def patch_agents_panel(out: pathlib.Path) -> None:
    panel = out / "shell" / "plugins" / "agents" / "Panel.qml"
    if not panel.is_file():
        return
    src = panel.read_text(encoding="utf-8")

    old_ref = "  function refreshNow() {"
    new_ref = "\n".join([
        '  readonly property var orbNotificationService: bar && bar.shell && typeof bar.shell.firstPartyServiceFor === "function"',
        '    ? bar.shell.firstPartyServiceFor("omarchy.notifications")',
        "    : null",
        "  readonly property bool orbAfkMode: orbNotificationService ? orbNotificationService.decisionAfkMode === true : false",
        "",
        "  function toggleOrbDecisionMode() {",
        "    if (orbNotificationService && typeof orbNotificationService.toggleDecisionMode === \"function\") {",
        "      orbNotificationService.toggleDecisionMode()",
        "    } else {",
        '      Util.execArgv(["omarchy-orb-agent", "decision-mode", "toggle"])',
        "    }",
        "  }",
        "",
        "  function refreshNow() {",
    ])
    src = replace_once(src, old_ref, new_ref, "agents/Panel.qml Orb AFK state helpers")

    old_trailing = "\n".join([
        "            trailingControl: Component {",
        "              Row {",
        "                spacing: Style.space(6)",
        "                visible: root.addButtonShown",
        "",
        "                HeroButton {",
    ])
    new_trailing = "\n".join([
        "            trailingControl: Component {",
        "              Row {",
        "                spacing: Style.space(6)",
        "                visible: true",
        "",
        "                BorderSurface {",
        "                  id: afkToggle",
        "                  anchors.verticalCenter: parent.verticalCenter",
        "                  implicitWidth: afkRow.implicitWidth + Style.space(14)",
        "                  implicitHeight: Style.space(26)",
        "                  radius: Style.cornerRadius",
        "                  color: root.orbAfkMode",
        "                    ? Style.selectedFillFor(root.foreground, Commons.Color.accent)",
        "                    : (afkMouse.containsMouse",
        "                      ? Style.hoverFillFor(root.foreground, Commons.Color.accent)",
        '                      : "transparent")',
        '                  borderSpec: Border.controlSpec(root.orbAfkMode ? "selected" : "subtle", root.foreground, Commons.Color.accent)',
        "",
        "                  Row {",
        "                    id: afkRow",
        "                    anchors.centerIn: parent",
        "                    spacing: Style.space(5)",
        "",
        "                    Text {",
        "                      textFormat: Text.PlainText",
        "                      anchors.verticalCenter: parent.verticalCenter",
        '                      text: root.orbAfkMode ? "󰒲" : "󰔟"',
        "                      color: root.orbAfkMode ? Commons.Color.accent : root.dim",
        "                      font.family: root.fontFamily",
        "                      font.pixelSize: Style.font.caption",
        "                    }",
        "",
        "                    Text {",
        "                      textFormat: Text.PlainText",
        "                      anchors.verticalCenter: parent.verticalCenter",
        '                      text: root.orbAfkMode ? "AFK · 0s" : "Focus · 5m"',
        "                      color: root.orbAfkMode ? Commons.Color.accent : root.foreground",
        "                      font.family: root.fontFamily",
        "                      font.pixelSize: Style.font.caption",
        "                      font.weight: root.orbAfkMode ? Font.DemiBold : Font.Normal",
        "                    }",
        "                  }",
        "",
        "                  MouseArea {",
        "                    id: afkMouse",
        "                    anchors.fill: parent",
        "                    hoverEnabled: true",
        "                    cursorShape: Qt.PointingHandCursor",
        "                    onClicked: root.toggleOrbDecisionMode()",
        "                  }",
        "",
        "                  PanelToolTip {",
        "                    visible: afkMouse.containsMouse",
        "                    text: root.orbAfkMode",
        '                      ? "AFK mode: reversible decisions auto-resume immediately (0s) — click for Focus (300s)"',
        '                      : "Focus mode: 300s countdown before auto-resume — click for AFK (0s)"',
        "                  }",
        "                }",
        "",
        "                HeroButton {",
    ])
    src = replace_once(src, old_trailing, new_trailing, "agents/Panel.qml Focus/AFK toggle pill")

    panel.write_text(src, encoding="utf-8")


def main() -> None:
    out = pathlib.Path(sys.argv[1])
    patch_store_js(out)
    patch_delivery_js(out)
    patch_toast_qml(out)
    patch_service_qml(out)
    patch_bar_indicators(out)
    patch_agents_panel(out)


if __name__ == "__main__":
    main()
