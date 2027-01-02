#!/usr/bin/env python3
"""Read-only local reports for m2air-power. Intervals end at ts, all times Unix seconds."""
import argparse
import collections
import html
import json
import os
from pathlib import Path
import re
import random
import sqlite3
import subprocess
import tempfile
import time

DB = Path(os.environ.get("M2AIR_POWER_DB", "~/.local/state/m2air-power/power.db")).expanduser()


def stamp(t):
    return time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(t))


def point(value, now):
    if value == "today":
        return int(time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1)))
    if value.isdigit():
        return int(value)
    if re.fullmatch(r"[1-9][0-9]*[smhd]", value):
        return now - int(value[:-1]) * dict(s=1, m=60, h=3600, d=86400)[value[-1]]
    raise ValueError("use Unix seconds, today, or a duration such as 30m, 24h or 7d")


def panel(db, now):
    out = dict(watts=None, minutes=None, age=None, profile="unknown", charging=None)
    row = db.execute("SELECT * FROM samples WHERE ts<=? ORDER BY ts DESC LIMIT 1", (now,)).fetchone()
    if not row:
        return out
    out["age"] = now - row["ts"]
    if out["age"] > 120:
        return out
    status = json.loads(row["details"] or "{}").get("status")
    out.update(watts=row["watts"], profile=row["profile"] or "unknown",
               charging=status == "Charging" if status else None)
    if row["ac"] == 0 and status == "Discharging" and row["wh"] is not None:
        # Use actual discharge over the latest contiguous battery segment only.
        secs = joules = 0
        for r in db.execute("SELECT * FROM samples WHERE ts BETWEEN ? AND ? ORDER BY ts DESC",
                            (now - 900, now)):
            if (r["ac"] != 0 or r["dt"] <= 0 or not r["battery_w"]
                    or json.loads(r["details"] or "{}").get("status") != "Discharging"):
                break
            secs += r["dt"]
            joules += r["dt"] * abs(r["battery_w"])
        if secs >= 120 and joules > 0:
            out["minutes"] = round(60 * row["wh"] * secs / joules)
    return out


class Average:
    def __init__(self):
        self.seconds = self.joules = 0.0

    def add(self, seconds, value):
        if value is not None and seconds > 0:
            self.seconds += seconds
            self.joules += seconds * value

    def mean(self):
        return round(self.joules / self.seconds, 3) if self.seconds else None

    def summary(self):
        return dict(seconds=round(self.seconds, 2), watts=self.mean(),
                    wh=round(self.joules / 3600, 4) if self.seconds else None)


class Exposure(Average):
    """Keep contiguous time blocks so individual samples are never treated as trials."""
    def __init__(self):
        super().__init__()
        self.blocks = collections.defaultdict(Average)

    def record(self, t, seconds, value):
        self.add(seconds, value)
        self.blocks[int((t - 1) // 300)].add(seconds, value)


def uncertainty(matches, seconds):
    # Fixed matched strata. Cluster residuals by five-minute wall clock block.
    # Require replication within strata and across blocks on both sides.
    if seconds < 1800:
        return {}
    scores = collections.Counter()
    for side in (0, 1):
        mass = collections.Counter()
        for pair in matches:
            item = pair[side]
            if len(item.blocks) < 2:
                return {}
            weight = min(x.seconds for x in pair) / item.seconds / seconds
            for block, part in item.blocks.items():
                mass[block] += weight * part.seconds
                residual = part.joules - part.seconds * item.joules / item.seconds
                scores[block] += (2 * side - 1) * weight * residual
        if len(mass) < 12 or max(mass.values()) > .2:
            return {}
    # Reproducible wild cluster bootstrap, conditional on observed overlap.
    rng = random.Random(413)
    values = [scores[k] for k in sorted(scores)]
    draws = sorted(abs(sum(v * rng.choice((-1, 1)) for v in values)) for _ in range(999))
    if draws[949] < 0.001:
        return {}
    return {"half_width": draws[949]}


def paired(groups, before=None, after=None):
    """Match exact strata and weight both sides by the shorter exposure."""
    result = {"available": list(groups), "matched_seconds": 0}
    keys = list(groups)
    if len(keys) < 2:
        return result
    def resolve(prefix, fallback):
        if prefix is None:
            return fallback
        hits = [k for k in keys if k.startswith(prefix) or k.removeprefix("Linux version ").startswith(prefix)]
        if len(hits) != 1:
            raise ValueError(f"{prefix} absent or ambiguous. Available: {', '.join(keys)}")
        return hits[0]
    b = resolve(after, keys[-1])
    a = resolve(before, next(k for k in reversed(keys) if k != b))
    if a == b:
        raise ValueError("choose two different configurations")
    result.update(before=a, after=b)
    x, y = Average(), Average()
    matches = []
    for key in sorted(groups[a].keys() & groups[b].keys(), key=repr):
        left, right = groups[a][key], groups[b][key]
        matches.append((left, right))
        dt = min(left.seconds, right.seconds)
        x.add(dt, left.mean())
        y.add(dt, right.mean())
    result["matched_seconds"] = round(x.seconds, 1)
    if x.seconds >= 60:
        result.update(before_w=x.mean(), after_w=y.mean(), delta_w=round(y.mean() - x.mean(), 3))
        width = uncertainty(matches, x.seconds).get("half_width")
        if width:
            delta = result["delta_w"]
            result["ci95_w"] = [round(delta - width, 3), round(delta + width, 3)]
            result["regression_signal"] = delta - width > 0.25
    return result


def conditions(detail):
    # A missing peripheral inventory is distinct from an observed empty bus.
    return tuple(detail.get(k) for k in ("status", "dpms", "usb_sources", "usb_sinks",
                 "usb_devices", "remarkable", "charge_cap_pct")) + (json.dumps(detail.get("usb_ports"), sort_keys=True),)


def report(db, start, end, kernels=False, before=None, after=None):
    if start >= end:
        raise ValueError("--since must precede --until")
    span = end - start
    step = next((i for i in [60, 300, 900, 3600, 21600, 86400] if span <= i * 120), 86400)
    timeline = collections.defaultdict(Average)
    power = collections.defaultdict(Average)
    modes = collections.defaultdict(Average)
    health = {}
    daily = {}
    sources = {"ac": Average(), "battery": Average()}
    metrics = ["watts", "heat_w", "gpu_w", "e_idle", "p_idle", "gpu_jobs", "irq",
               "e_pct", "p_pct", "brightness", "temp", "gpu_pct", "gpu_mhz", "ac_w"]
    extras = ["timer_irq", "gpu_irq", "dcp_irq", "wifi_irq", "nvme_irq", "ctxt",
              "rx", "tx", "swap_in", "swap_out", "memory_psi10", "read_bytes", "write_bytes",
              "collector_cpu_pct", "collector_rss_kib", "lux", "keyboard_pct"]
    versions = collections.defaultdict(dict)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='software'").fetchone():
        for boot, gen, name, store in db.execute("SELECT boot,generation,name,store FROM software ORDER BY name"):
            versions[boot, gen][name] = store
    fields = ("kernel", "generation", "profile", "ac", "boot")
    changes, previous, groups = [], None, {}
    activity = collections.Counter()
    apps = collections.defaultdict(list)
    switches = []
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='switches'").fetchone():
        switches = [dict(r) for r in db.execute("""
            SELECT name, round(sum(seconds*voluntary_s)/sum(seconds),2) AS voluntary_s,
                   round(sum(seconds),1) AS seconds FROM switches
            WHERE ts-seconds>=? AND ts<=? AND seconds>0 GROUP BY name ORDER BY voluntary_s DESC
        """, (start, end))]
    previous_app = current_app = None
    for t, name, cpu, details in db.execute("""SELECT ts,name,cpu,details FROM apps JOIN samples USING(ts)
            WHERE ts BETWEEN ? AND ? ORDER BY ts,cpu DESC,name""",
                                   (start - 60, end)):
        if t != current_app:
            previous_app, current_app = current_app, t
        if t > start:
            # Older collectors omitted this field. Estimate only across short gaps.
            window = json.loads(details or "{}").get("apps_seconds")
            if window is None:
                window = t - previous_app if previous_app and t - previous_app <= 40 else 20
            activity[name] += cpu * min(t - start, window)
        if cpu >= 1:
            apps[t].append(name)
    # CPU deltas describe a window ending at a scan, not the next 40 seconds
    # of arbitrary activity. Keep only the recent power intervals until then.
    pending = collections.deque()
    archived = Average()
    first = db.execute("SELECT MIN(ts) FROM samples").fetchone()[0]
    cutoff = min(end, first if first is not None else end)
    if cutoff - start >= 3600:
        step = max(3600, step)
        # Partial hours cannot be recovered after raw samples expire.
        for t, secs, wh in db.execute("SELECT ts,seconds,wh FROM hourly WHERE ts>=? AND ts+3600<=? ORDER BY ts",
                                      (start, cutoff)):
            if secs > 0 and wh is not None:
                w = 3600 * wh / secs
                archived.add(secs, w)
                power["watts"].add(secs, w)
                timeline[t // step * step].add(secs, w)
    last = None
    samples = 0
    for row in db.execute("SELECT * FROM samples WHERE ts BETWEEN ? AND ? ORDER BY ts", (start - 610, end)):
        t = row["ts"]
        prev, last = last, row
        if t <= start:
            continue
        samples += 1
        detail = json.loads(row["details"] or "{}")
        health = {k: detail.get(k) for k in ("cycles", "design_wh", "health_pct", "charge_cap_pct",
                  "status", "usb_sources", "usb_sinks", "usb_devices", "usb_ports", "remarkable", "lux",
                  "light_populated", "nap_populated", "collector_installed")}
        health.update(ts=t, full_wh=row["full_wh"], usb_output_w=None)
        if row["full_wh"] and health["design_wh"]:
            health["health_pct"] = round(100 * row["full_wh"] / health["design_wh"], 2)
        daily[t // 86400] = (t, row["full_wh"], health["cycles"], health["health_pct"])
        context = {k: row[k] for k in fields}
        software = versions.get((row["boot"], row["generation"]), {})
        context["software"] = software
        context["collector_installed"] = detail.get("collector_installed")
        if previous != context:
            changes.append(dict(ts=t, **context))
            previous = context
        dt = min(row["dt"], t - start)
        if (dt <= 0 or row["watts"] is None or prev is None or prev["watts"] is None
                or prev["boot"] != row["boot"] or abs(t - prev["ts"] - row["dt"]) > 2):
            continue
        watts = row["watts"] + (prev["watts"] - row["watts"]) * dt / (2 * row["dt"])
        prior = json.loads(prev["details"] or "{}")
        same = conditions(detail) == conditions(prior)
        if same and prev["ac"] == row["ac"] and row["ac"] in (0, 1) and isinstance(detail.get("dpms"), int) and detail["dpms"] >= 0:
            supply = "AC" if row["ac"] else "Battery"
            screen = "on" if detail["dpms"] else "off"
            usb = detail.get("usb_sources")
            mode = (supply, screen, detail.get("status"), usb, detail.get("remarkable"))
            modes[mode].add(dt, watts)
        for k in extras:
            power[k].add(dt, detail.get(k))
        for k in metrics:
            power[k].add(dt, watts if k == "watts" else row[k])
        if row["ac"] in (0, 1) and prev["ac"] == row["ac"]:
            sources["ac" if row["ac"] else "battery"].add(dt, watts)
        pos = t
        while pos > t - dt:
            bucket = ((pos - 1) // step) * step
            left = max(bucket, t - dt)
            timeline[bucket].add(pos - left, watts)
            pos = left
        if not same or any(row[k] != prev[k] for k in fields):
            continue
        label = software.get("booted-kernel", row["kernel"]) if kernels else row["generation"]
        if not label:
            continue
        group = groups.setdefault(label, collections.defaultdict(Exposure))
        # Keep preview energy in history, but never assign it to the installed revision.
        # Older samples without provenance can still match other historical samples.
        installed = detail.get("collector_installed", "legacy")
        if installed not in (1, "legacy") or installed != prior.get("collector_installed", "legacy"):
            continue
        # No guessing through missing application observations or offline sensors.
        if (any(row[k] is None for k in ("brightness", "temp", "ac", "displays", "profile", "e_pct", "p_pct"))
                or detail.get("dpms") is None):
            continue
        key = (installed, conditions(detail), row["ac"], int(row["brightness"] // 10), row["displays"], detail["dpms"],
               row["profile"], int(row["temp"] // 5),
               int(row["e_pct"] // 10), int(row["p_pct"] // 5),
               None if row["gpu_pct"] is None else int(row["gpu_pct"] // 5),
               detail.get("online"), detail.get("boost"), detail.get("e_max_khz"), detail.get("p_max_khz"))
        # A skipped interval breaks continuity. A scan with no busy app also
        # closes the window, so the next busy scan cannot inherit idle time.
        if pending and (prev["ts"] != pending[-1][0] or "apps_seconds" in prior or prev["ts"] in apps):
            pending.clear()
        while pending and t - pending[0][0] > 40:
            pending.popleft()
        pending.append((t, dt, watts, key))
        if t not in apps:
            continue
        # Older records lack an explicit duration. Use only the ending sample.
        window = detail.get("apps_seconds", row["dt"])
        if window is None or not 0 < window <= 40:
            continue
        # Reject the entire snapshot if it straddled a transition. Timestamps
        # are integer seconds, while the scan duration is measured to milliseconds.
        if pending[0][0] - pending[0][1] > t - window + 1:
            continue
        names = tuple(sorted(apps[t][:2]))
        for at, duration, draw, bucket in pending:
            if at - duration >= t - window - 1:
                group[bucket + (names,)].record(at, duration, draw)
    def events(table):
        return [dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE ts>? AND ts<=? ORDER BY ts", (start, end))]
    runtime = []
    for (supply, screen, status, usb, tablet), avg in modes.items():
        draw = avg.mean()
        def hours(capacity):
            if (supply == "Battery" and status == "Discharging" and screen == "on"
                    and avg.seconds >= 600 and draw and draw > 0 and capacity and capacity > 0):
                return round(0.8 * capacity / draw, 2)
        runtime.append(dict(supply=supply, screen=screen, status=status, usb_sources=usb,
                            remarkable=tablet, current_h=hours(health["full_wh"]),
                            new_h=hours(52.6), **avg.summary()))
    return dict(start=start, end=end, samples=samples, battery=health,
                daily_capacity=list(daily.values()), modes=runtime, **power["watts"].summary(),
                coverage_pct=round(100 * power["watts"].seconds / span, 2),
                averages={k: power[k].mean() for k in metrics + extras}, archived=archived.summary(),
                sources={k: v.summary() for k, v in sources.items()},
                bucket_seconds=step, history=[dict(ts=k, **v.summary()) for k, v in timeline.items()],
                app_observation_count=sum(t > start for t in apps),
                apps=[dict(name=k, cpu_score=round(v, 2)) for k, v in activity.most_common(12)],
                switches=switches, sleeps=events("sleeps"), incidents=events("incidents"), changes=changes,
                comparison=paired(groups, before, after))


def fmt(v, unit=""):
    return "—" if v is None else f"{v:g}{unit}"


def comparison(c):
    if "delta_w" not in c:
        return f"Insufficient shared conditions ({c['matched_seconds']:g} s). Need two revisions and ≥60 matched seconds."
    ci = c.get("ci95_w")
    note = f"Approx. 95% block CI {ci[0]:+.2f} to {ci[1]:+.2f} W." if ci else "Insufficient replicated blocks for CI."
    if c.get("regression_signal"):
        note += " Possible regression (>0.25 W)."
    return (f"{c['before']} → {c['after']}   {c['before_w']} → {c['after_w']} W   "
            f"{c['delta_w']:+.3f} W over {c['matched_seconds']} matched seconds. {note} Association only.")


def application_rows(d):
    total = sum(a["cpu_score"] for a in d["apps"])
    return [(a["name"], f"{a['cpu_score'] / total:.1%}") for a in d["apps"] if total]


def collector_status(value):
    return {1: "Installed collector", 0: "Different collector"}.get(value, "Collector identity unknown")


def battery_rows(d):
    h = d["battery"]
    if not h:
        return []
    rows = [("Latest", stamp(h["ts"]), h["status"] or "Unknown",
             "Cap " + fmt(h["charge_cap_pct"], "%"), fmt(h["lux"], " lux")),
            ("USB sources", fmt(h["usb_sources"]), "USB devices", fmt(h["usb_devices"]),
             "Output watts unavailable")]
    rows.append(("Service cgroups populated", "Light " + fmt(h["light_populated"]),
                 "App Nap " + fmt(h["nap_populated"])))
    rows.append(("Running collector", collector_status(h.get("collector_installed"))))
    for port in h["usb_ports"] or []:
        rows.append(("Port " + str(port["port"]), port["role"], "Limit only", fmt(port["limit_w"], " W")))
    rows.append(("Daily last sample", "Full Wh", "Cycles", "Capacity vs design"))
    rows.extend((stamp(t), fmt(full), fmt(cycles), fmt(pct, "%")) for t, full, cycles, pct in d["daily_capacity"])
    return rows


def sections(d):
    return {
        "battery": ("Battery and USB", battery_rows(d)),
        "modes": ("System draw and projected 90–10% runtime", [
            (r["supply"] + " · screen " + r["screen"], r["status"] or "Unknown",
             "USB sources " + fmt(r["usb_sources"]), "reMarkable " + fmt(r["remarkable"]),
             fmt(r["seconds"], " s"), fmt(r["watts"], " W"), fmt(r["wh"], " Wh"),
             "Current " + fmt(r["current_h"], " h"), "52.6 Wh " + fmt(r["new_h"], " h"))
            for r in d["modes"]]),
        "apps": ("Sampled CPU share among listed applications • not watts", application_rows(d)),
        "incidents": ("Power incidents", [(stamp(r["ts"]), r["reason"]) for r in d["incidents"]]),
        "sleep": ("Sleep • approximate battery loss", [(stamp(r["ts"]), fmt(r["seconds"], " s"),
                 fmt(r["wh"], " Wh"), r["wake"]) for r in d["sleeps"]]),
        "changes": ("Configuration timeline", [(stamp(r["ts"]), r["software"].get("booted-kernel", r["kernel"]), r["generation"], r["profile"],
                     {0: "Battery", 1: "AC"}.get(r["ac"], "—"), collector_status(r.get("collector_installed"))) for r in d["changes"]])
    }


def text_report(d, cmd):
    print(stamp(d["start"]), "→", stamp(d["end"]))
    print(f"{d['samples']} samples • {d['coverage_pct']}% coverage • {fmt(d['watts'],' W')} system • {fmt(d['wh'],' Wh')} observed")
    if d["archived"]["seconds"]:
        print("Includes", d["archived"]["seconds"], "s of archived system totals. Other metrics use raw intervals only.")
    if cmd in ("report", "diagnose", "apps") and d["switches"]:
        print("Voluntary switches/s (surviving threads, wakeup proxy)")
        for row in d["switches"][:12]:
            print(row["name"], row["voluntary_s"], "over", row["seconds"], "s")
    if cmd == "history":
        for r in d["history"]:
            print(stamp(r["ts"]), fmt(r["watts"], " W"), fmt(r["wh"], " Wh"))
        return
    if cmd in ("compare", "report", "explain", "diagnose"):
        print(comparison(d["comparison"]))
        print("Available:", ", ".join(d["comparison"]["available"]) or "none")
    if cmd in ("report", "explain", "diagnose", "energy"):
        for key, row in d["sources"].items():
            print(key, fmt(row["watts"], " W"), fmt(row["wh"], " Wh"), fmt(row["seconds"], " s"))
        print("Time-weighted:", json.dumps(d["averages"]))
    for key, (title, rows) in sections(d).items():
        if cmd in (key, "report", "explain", "diagnose"):
            print(title)
            if not rows:
                print("No observations")
            for r in rows:
                print("  ".join(str(x) for x in r))


STYLE = """
:root {color-scheme:dark; font:15px/1.5 system-ui; background:#0b141b; color:#e6eff1}
body {margin:auto; max-width:1100px; padding:4vw; background:radial-gradient(ellipse at 30% 0%, #173443, transparent 56%)}
header,nav,.metrics,.pair {display:flex; gap:14px; align-items:center; flex-wrap:wrap}
header {justify-content:space-between}
h1 {font-size:clamp(28px,5vw,46px); font-weight:550; margin:4px 0; letter-spacing:-.04em}
h2 {font-size:17px; font-weight:600; margin:0 0 12px}
small,p {color:#b4c6cf}
small {font-size:12px; text-transform:uppercase; letter-spacing:.12em}
nav a {text-decoration:none; color:#84efce; border-radius:24px; padding:6px 14px; background:#193842}
nav a:focus,nav a:hover {background:#296560;color:white}
section {padding:22px; background:#13242edb; border:1px solid #ffffff15; border-radius:18px; margin:8px 0; overflow-wrap:anywhere}
.metrics section {flex:1; min-width:155px}
b {display:block; font-size:29px; font-weight:580; letter-spacing:-.03em; font-variant-numeric:tabular-nums}
.pair {align-items:stretch}
.pair section {flex:1; min-width:min(340px,75vw)}
table {width:100%;border-collapse:collapse; font-variant-numeric:tabular-nums; font-size:14px}
td {border-top:1px solid #ffffff14; padding:9px 5px}
td:last-child {text-align:right;color:#86e2d3}
figure {height:210px; margin:18px 0 0; display:flex;gap:1px; align-items:end; background:repeating-linear-gradient(#20353f 0 1px, transparent 1px 25%); border-bottom:1px solid #4f6570}
i {flex:1; border-radius:3px 3px 0 0; background:linear-gradient(#8df2d4,#328697)}
i:hover {background:#ffc067}
aside {display:flex; justify-content:space-between; color:#b4c6cf; font-size:12px}
strong {color:#8df2d4}
@media(max-width:620px){section{padding:14px}table,tbody,tr,td{display:block}td{padding:2px;border:none}tr{padding:8px 0;border-top:1px solid #ffffff16}td:last-child{text-align:left}}
"""


def safe(value):
    return html.escape(str(value) if value is not None else "—")


def chart(d):
    points = {r["ts"]: r["watts"] for r in d["history"]}
    if not points:
        return "<p>No valid power intervals in this window. Run the collector and reopen the dashboard.</p>"
    step = d["bucket_seconds"]
    peak = max(1, max(points.values()))
    bars = []
    for t in range(d["start"] // step * step, d["end"], step):
        value = points.get(t)
        height = 100 * value / peak if value else 0
        bars.append(f'<i style="height:{height:.2f}%" title="{stamp(t)} · {fmt(value," W")}"></i>')
    return (f'<aside>Peak bucket {peak:g} W · {step // 60} min intervals</aside>'
            f'<figure>{"".join(bars)}</figure><aside><span>{stamp(d["start"])}</span>'
            f'<span>{stamp(d["end"])}</span></aside>')


def card(label, value):
    return f"<section><small>{safe(label)}</small><b>{safe(value)}</b></section>"


def page(d, links):
    tables = []
    for title, rows in sections(d).values():
        content = "".join("<tr>" + "".join(f"<td>{safe(v)}</td>" for v in row) + "</tr>" for row in rows[-40:])
        content = f"<table>{content}</table>" if rows else "<p>No observations in this window.</p>"
        more = "<p>Showing the latest 40 entries.</p>" if len(rows) > 40 else ""
        tables.append(f"<section><h2>{safe(title)}</h2>{content}{more}</section>")
    a = d["averages"]
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>M2 Air · Energy history</title><style>{STYLE}</style>
<header><div><small>M2 Air / local snapshot</small><h1>Energy history</h1></div><nav>{links}</nav></header>
<p>{stamp(d["start"])} — {stamp(d["end"])} · {d["samples"]:,} samples</p>
<div class="metrics">{card("Mean system",fmt(d["watts"], " W"))}{card("Observed energy",fmt(d["wh"], " Wh"))}
{card("Coverage",fmt(d["coverage_pct"], "%"))}{card("On battery",fmt(d["sources"]["battery"]["watts"]," W"))}</div>
<section><h2>System draw · Apple SMC</h2>{chart(d)}
<p>Blank intervals contain no measured draw. Energy covers sampled awake intervals only. Sleep losses appear separately. Includes {d["archived"]["seconds"]:g} s of archived system totals. Other metrics use raw intervals only.</p></section>
<div class="metrics">{card("E deep idle",fmt(a["e_idle"], "%"))}{card("P deep idle",fmt(a["p_idle"], "%"))}
{card("Estimated GPU",fmt(a["gpu_w"], " W"))}{card("Heatpipe rail",fmt(a["heat_w"], " W"))}</div>
<section><h2>Matched comparison</h2><strong>{safe(comparison(d["comparison"]))}</strong>
<p>Grouped by power source, charging and USB context where recorded, display count, panel state, brightness, battery temperature, CPU policy, CPU load and sampled applications. Runtime projects observed system draw over at least ten minutes on battery. USB limits are not measurements. Associations alone do not identify a cause.</p></section>
<div class="pair">{tables[0]}{tables[1]}</div>{"".join(tables[2:])}
<p>Generated locally. Run m2air-power dashboard --open to refresh. No background browser polling.</p></html>"""


def dashboard(db, args, data):
    # Private, static snapshots. No HTTP service, external resources or JS.
    directory = args.db.parent / "dashboard"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    windows = ("1h", "24h", "7d", "30d")
    links = "".join(f'<a href="{w}.html">{w}</a>' for w in windows)
    for window in (*windows, "index"):
        d = data if window == "index" else report(db, point(window, data["end"]), data["end"], args.kernels)
        target = directory / (window + ".html")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as f:
            f.write(page(d, links))
        os.replace(f.name, target)
    db.rollback()  # Release the read snapshot before launching the browser.
    print(target)
    if args.open:
        subprocess.run(["xdg-open", target.absolute().as_uri()], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB)
    actions = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("panel", "status", "top", "apps", "energy", "history", "sleep", "incidents",
                "report", "explain", "compare", "diagnose", "dashboard"):
        p = actions.add_parser(cmd)
        if cmd not in ("panel", "dashboard"):
            p.add_argument("--json", action="store_true")
        if cmd in ("panel", "top", "status"):
            continue
        p.add_argument("--since", default="7d" if cmd == "compare" else "24h")
        p.add_argument("--until", help="Unix seconds or relative duration")
        p.add_argument("--today", action="store_true")
        p.add_argument("--kernels", action="store_true", help="compare kernels instead of generations")
        p.add_argument("--from", dest="before", help="earlier revision prefix")
        p.add_argument("--to", dest="after", help="later revision prefix")
        if cmd == "dashboard":
            p.add_argument("--open", action="store_true")
        if cmd == "diagnose":
            p.add_argument("--duration", type=int, help="analyze the last N seconds of local measurements")
    args = parser.parse_args()
    args.db = args.db.expanduser().absolute()
    try:
        db = sqlite3.connect(args.db.as_uri() + "?mode=ro", uri=True, timeout=1)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        if args.cmd in ("status", "top", "panel"):
            while True:
                out = panel(db, int(time.time()))
                if args.cmd != "panel":
                    row = db.execute("SELECT * FROM samples ORDER BY ts DESC LIMIT 1").fetchone()
                    if row:
                        out.update(kernel=row["kernel"], generation=row["generation"], ac=row["ac"],
                                   controls=json.loads(row["details"] or "{}"))
                if args.cmd == "panel" or args.json:
                    print(json.dumps(out), flush=True)
                else:
                    print(stamp(time.time()), fmt(out["watts"], " W"), "· remaining", fmt(out["minutes"], " min"),
                          "· saved profile", out["profile"], "· sample age", fmt(out["age"], " s"), flush=True)
                    if args.cmd == "status":
                        print(json.dumps(out.get("controls", {}), indent=2))
                if args.cmd != "top":
                    return
                time.sleep(5)
        now = int(time.time())
        end = point(args.until, now) if args.until else now
        start = point("today" if args.today else args.since, end)
        if getattr(args, "duration", None) is not None:
            start = end - args.duration
        if start < 0 or end > now or end - start > 366 * 86400:
            raise ValueError("use a past interval up to one year")
        db.execute("BEGIN")
        data = report(db, start, end, args.kernels, args.before, args.after)
        if args.cmd == "dashboard":
            dashboard(db, args, data)
        elif args.json:
            print(json.dumps(data, indent=2))
        else:
            text_report(data, args.cmd)
    except (OSError, sqlite3.Error, ValueError, subprocess.CalledProcessError) as err:
        if args.cmd == "panel":
            print(json.dumps(dict(watts=None, minutes=None, profile="unknown", age=None, charging=None)))
        else:
            parser.error(f"{err}. Check m2air-power service and --db.")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
