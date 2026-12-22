#!/usr/bin/env bash
# No laptop sensors, elevated permissions or network required.
set -euo pipefail
python3 - "${1:?pass collector binary}" <<'PY'
import os, json, sqlite3, stat, subprocess, sys, tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as work:
    work = Path(work)
    db = work / 'data.db'
    exe = [str(Path(sys.argv[1]).resolve()), str(db)]
    os.environ['XDG_STATE_HOME'] = str(work)
    active = work / 'omarchy/powerprofiles/active'
    active.parent.mkdir(parents=True)
    active.write_text('never-log-anything-else')
    subprocess.run(exe + ['1','2'], check=True, timeout=20)
    assert stat.S_IMODE(db.stat().st_mode) == 0o600
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    a,b = list(con.execute("select * from samples order by ts"))
    assert a["profile"] == "unknown" and a["dt"] == 0
    assert 0 < b["dt"] < 4 and b["ts"] > a["ts"]
    assert a['e_pct'] is None and a['irq'] is None
    assert "boost" in json.loads(b["details"])
    assert "never-log-anything-else" not in str(list(map(tuple, con.execute("select * from samples"))))
    if a["watts"] is not None and b["watts"] is not None:
        wh = con.execute("select sum(wh) from hourly").fetchone()[0]
        assert abs(wh - (a["watts"] + b["watts"]) * b["dt"] / 7200) < 1e-7
    else:
        assert con.execute("select count(*) from hourly").fetchone()[0] == 0
    con.execute("insert into samples(ts) values(1)")
    con.execute("insert into apps values(1,'other',5)")
    con.execute("insert into hourly values(0,100,1)")
    con.commit()
    with subprocess.Popen(exe + ['1','0']) as child:
        try:
            import time
            for _ in range(100):
                if not con.execute("select count(*) from samples where ts=1").fetchone()[0]:
                    break
                time.sleep(.05)
            assert child.poll() is None
            assert subprocess.run(exe + ['1','1'], timeout=3).returncode != 0
        finally:
            child.terminate()
            child.wait(timeout=5)
    for table in ('samples','apps','hourly'):
        assert con.execute(f"select count(*) from {table} where ts<2").fetchone()[0] == 0
    assert con.execute("pragma integrity_check").fetchone()[0] == "ok"
    con.close()
PY

# Exercise energy math with deterministic samples regardless of build host.
# The package's stdenv supplies CC, the direct binary-only smoke run needn't.
if [[ -n ${CC:-} ]]; then
  temp=$(mktemp -d)
  trap 'rm -rf "$temp"' EXIT
  "$CC" -std=gnu11 -I"$(dirname "$0")" -x c - -lsqlite3 -lm -o "$temp/hourly" <<'C'
#define main daemon_main
#include "collector.c"
#undef main
int main(void) {
  check(sqlite3_open(":memory:", &db));
  init();
  integrate(3598, 3602, 4, 2, 10); // 2..6W in hour 0, 6..10W in hour 1
  integrate(3602, 3604, 2, 10, 10); // 20J
  integrate(3604, 3804, 0, 10, 10); // suspend
  integrate(3804, 4004, 5, 10, 10); // clock jump
  integrate(4004, 4009, 5, NAN, 10); // missing sample
  sqlite3_stmt *q = NULL;
  check(sqlite3_prepare_v2(db,
      "SELECT ts, seconds, wh*3600 FROM hourly ORDER BY ts",-1,&q,NULL));
  for (int i=0; i<2; ++i) {
    if (sqlite3_step(q)!=SQLITE_ROW || sqlite3_column_int(q,0)!=i*3600 ||
        sqlite3_column_double(q,1)!=(i?4:2) ||
        fabs(sqlite3_column_double(q,2)-(i?36:8))>0.00001) return 1;
  }
  if (sqlite3_step(q)!=SQLITE_DONE) return 1;
  check(sqlite3_finalize(q));
  check(sqlite3_close(db));
  return 0;
}
C
  "$temp/hourly"
fi
