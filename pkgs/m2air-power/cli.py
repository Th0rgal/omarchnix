#!/usr/bin/env python3
"""Read-only local reports for m2air-power. Intervals end at ts, all times Unix seconds."""
import argparse
import collections
import html
import json
import os
from pathlib import Path
import re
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
    for key in groups[a].keys() & groups[b].keys():
        left, right = groups[a][key], groups[b][key]
        dt = min(left.seconds, right.seconds)
        x.add(dt, left.mean())
        y.add(dt, right.mean())
    result["matched_seconds"] = round(x.seconds, 1)
    if x.seconds >= 60:
        result.update(before_w=x.mean(), after_w=y.mean(), delta_w=round(y.mean() - x.mean(), 3))
    return result


def report(db, start, end, kernels=False, before=None, after=None):
    if start >= end:
        raise ValueError("--since must precede --until")
    span = end - start
    step = next((i for i in [60, 300, 900, 3600, 21600, 86400] if span <= i * 120), 86400)
    timeline = collections.defaultdict(Average)
    power = collections.defaultdict(Average)
    sources = {"ac": Average(), "battery": Average()}
    metrics = ["watts", "heat_w", "gpu_w", "e_idle", "p_idle", "gpu_jobs", "irq",
               "e_pct", "p_pct", "brightness", "temp", "gpu_pct", "gpu_mhz", "ac_w"]
    extras = ["timer_irq", "gpu_irq", "dcp_irq", "wifi_irq", "nvme_irq", "ctxt",
              "rx", "tx", "swap_in", "swap_out", "memory_psi10", "read_bytes", "write_bytes"]
    versions = collections.defaultdict(dict)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='software'").fetchone():
        for boot, gen, name, store in db.execute("SELECT boot,generation,name,store FROM software ORDER BY name"):
            versions[boot, gen][name] = store
    fields = ("kernel", "generation", "profile", "ac", "boot")
    changes, previous, groups = [], None, {}
    activity = collections.Counter()
    apps = collections.defaultdict(list)
    for t, name, cpu in db.execute("SELECT ts,name,cpu FROM apps WHERE ts BETWEEN ? AND ? ORDER BY ts,cpu DESC",
                                   (start - 60, end)):
        if t > start:
            activity[name] += cpu
        if cpu >= 1:
            apps[t].append(name)
    # The collector computes CPU deltas over the interval ending at each app snapshot.
    app_times = iter(sorted(apps))
    observation = next(app_times, None)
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
        while observation is not None and observation < t:
            observation = next(app_times, None)
        if t <= start:
            continue
        samples += 1
        context = {k: row[k] for k in fields}
        software = versions.get((row["boot"], row["generation"]), {})
        context["software"] = software
        if previous != context:
            changes.append(dict(ts=t, **context))
            previous = context
        dt = min(row["dt"], t - start)
        if (dt <= 0 or row["watts"] is None or prev is None or prev["watts"] is None
                or prev["boot"] != row["boot"] or abs(t - prev["ts"] - row["dt"]) > 2):
            continue
        watts = row["watts"] + (prev["watts"] - row["watts"]) * dt / (2 * row["dt"])
        detail = json.loads(row["details"] or "{}")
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
        if any(row[k] != prev[k] for k in fields):
            continue
        label = software.get("booted-kernel", row["kernel"]) if kernels else row["generation"]
        if not label:
            continue
        group = groups.setdefault(label, collections.defaultdict(Average))
        # No guessing through missing application observations or offline sensors.
        if (observation is None or observation - t > 40 or
                any(row[k] is None for k in ("brightness", "temp", "ac", "displays", "profile", "e_pct"))
                or detail.get("dpms") is None):
            continue
        key = (row["ac"], int(row["brightness"] // 10), row["displays"], detail["dpms"],
               row["profile"], int(row["temp"] // 5), tuple(sorted(apps[observation][:2])),
               int((row["e_pct"] + (row["p_pct"] or 0)) // 20),
               detail.get("online"), detail.get("boost"), detail.get("e_max_khz"), detail.get("p_max_khz"))
        group[key].add(dt, watts)
    def events(table):
        return [dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE ts>? AND ts<=? ORDER BY ts", (start, end))]
    return dict(start=start, end=end, samples=samples, **power["watts"].summary(),
                coverage_pct=round(100 * power["watts"].seconds / span, 2),
                averages={k: power[k].mean() for k in metrics + extras}, archived=archived.summary(),
                sources={k: v.summary() for k, v in sources.items()},
                bucket_seconds=step, history=[dict(ts=k, **v.summary()) for k, v in timeline.items()],
                app_observation_count=sum(t > start for t in apps),
                apps=[dict(name=k, cpu_score=round(v, 2)) for k, v in activity.most_common(12)],
                sleeps=events("sleeps"), incidents=events("incidents"), changes=changes,
                comparison=paired(groups, before, after))


def fmt(v, unit=""):
    return "—" if v is None else f"{v:g}{unit}"


def comparison(c):
    if "delta_w" not in c:
        return f"Insufficient shared conditions ({c['matched_seconds']:g} s). Need two revisions and ≥60 matched seconds."
    return (f"{c['before']} → {c['after']}   {c['before_w']} → {c['after_w']} W   "
            f"{c['delta_w']:+.3f} W over {c['matched_seconds']} matched seconds. Association only.")


def application_rows(d):
    total = sum(a["cpu_score"] for a in d["apps"])
    return [(a["name"], f"{a['cpu_score'] / total:.1%}") for a in d["apps"] if total]


def sections(d):
    return {
        "apps": ("Sampled CPU share among listed applications • not watts", application_rows(d)),
        "incidents": ("Power incidents", [(stamp(r["ts"]), r["reason"]) for r in d["incidents"]]),
        "sleep": ("Sleep • approximate battery loss", [(stamp(r["ts"]), fmt(r["seconds"], " s"),
                 fmt(r["wh"], " Wh"), r["wake"]) for r in d["sleeps"]]),
        "changes": ("Configuration timeline", [(stamp(r["ts"]), r["software"].get("booted-kernel", r["kernel"]), r["generation"], r["profile"],
                     {0: "Battery", 1: "AC"}.get(r["ac"], "—")) for r in d["changes"]])
    }


def text_report(d, cmd):
    print(stamp(d["start"]), "→", stamp(d["end"]))
    print(f"{d['samples']} samples • {d['coverage_pct']}% coverage • {fmt(d['watts'],' W')} system • {fmt(d['wh'],' Wh')} observed")
    if d["archived"]["seconds"]:
        print("Includes", d["archived"]["seconds"], "s of archived system totals. Other metrics use raw intervals only.")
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
<p>Grouped by power source, display count, panel state, brightness, battery temperature, CPU policy, CPU load and sampled applications. Associations alone do not identify a cause.</p></section>
<div class="pair">{tables[0]}{tables[1]}</div>{tables[2]}{tables[3]}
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
