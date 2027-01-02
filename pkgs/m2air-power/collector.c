// J413 passive sampler. The units and IRQ aliases follow m2air-bench.py.
// Missing measurements are NULL. Never collect command lines, environment,
// window titles or untrusted process labels: only fixed workload buckets.
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <math.h>
#include <signal.h>
#include <sqlite3.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#define BAT "/sys/class/power_supply/macsmc-battery/"
#define CPU "/sys/devices/system/cpu/"
#define N(a) (sizeof(a) / sizeof((a)[0]))
static sqlite3 *db;
static volatile sig_atomic_t stopping;
static void stop(int sig) {
  (void)sig;
  stopping = 1;
}
static void check(int rc) {
  if (rc != SQLITE_OK && rc != SQLITE_DONE) {
    fprintf(stderr, "telemetry: %s\n", sqlite3_errmsg(db));
    exit(1);
  }
}
static void sql(const char *fmt, ...) {
  va_list ap;
  va_start(ap, fmt);
  char *s = sqlite3_vmprintf(fmt, ap);
  va_end(ap);
  if (!s)
    abort();
  check(sqlite3_exec(db, s, NULL, NULL, NULL));
  sqlite3_free(s);
}
static double seconds(clockid_t clock) {
  struct timespec t;
  clock_gettime(clock, &t);
  return t.tv_sec + t.tv_nsec / 1e9;
}
static void line(char *out, int len, const char *path) {
  FILE *f = fopen(path, "r");
  out[0] = 0;
  if (f) {
    if (fgets(out, len, f))
      out[strcspn(out, "\n")] = 0;
    fclose(f);
  }
}
static double number(const char *fmt, ...) {
  char path[512], v[64], *end;
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(path, sizeof path, fmt, ap);
  va_end(ap);
  line(v, sizeof v, path);
  double d = strtod(v, &end);
  return end == v ? NAN : d;
}
static const char *linkname(const char *path, char buf[256]) {
  ssize_t n = readlink(path, buf, 255);
  if (n < 1 || n >= 255)
    return "unknown";
  buf[n] = 0;
  char *p = strrchr(buf, '/');
  return p ? p + 1 : buf;
}
static char rails[3][256], light[256], gpu[256], als[256];
static void discover(void) {
  glob_t g = {0};
  glob("/sys/class/hwmon/hwmon*/power*_label", 0, NULL, &g);
  const char *names[] = {"Total System Power", "Heatpipe Power",
                         "AC Input Power"};
  for (size_t i = 0; i < g.gl_pathc; i++) {
    char name[64];
    line(name, sizeof name, g.gl_pathv[i]);
    for (int j = 0; j < 3; j++)
      if (!strcmp(name, names[j])) {
        snprintf(rails[j], 256, "%s", g.gl_pathv[i]);
        strcpy(strstr(rails[j], "_label"), "_input");
      }
  }
  globfree(&g);
  if (!glob("/sys/class/backlight/*", 0, NULL, &g))
    snprintf(light, sizeof light, "%s", g.gl_pathv[0]);
  globfree(&g);
  if (!glob("/sys/class/drm/card*/device/agx_stats", 0, NULL, &g))
    snprintf(gpu, sizeof gpu, "%s", g.gl_pathv[0]);
  globfree(&g);
  glob("/sys/bus/iio/devices/iio:device*/name", 0, NULL, &g);
  for (size_t i = 0; i < g.gl_pathc; i++) {
    char name[64];
    line(name, sizeof name, g.gl_pathv[i]);
    if (!strcmp(name, "aop-sensors-als")) {
      *strrchr(g.gl_pathv[i], '/') = 0;
      snprintf(als, sizeof als, "%s/in_illuminance_input", g.gl_pathv[i]);
      break;
    }
  }
  globfree(&g);
}
static int screens(int *lit) {
  int n = 0;
  glob_t g = {0};
  *lit = 0;
  glob("/sys/class/drm/card*-*/status", 0, NULL, &g);
  for (size_t i = 0; i < g.gl_pathc; i++) {
    char v[32];
    line(v, sizeof v, g.gl_pathv[i]);
    if (strcmp(v, "connected"))
      continue;
    n++;
    strcpy(strrchr(g.gl_pathv[i], '/') + 1, "dpms");
    line(v, sizeof v, g.gl_pathv[i]);
    *lit += !strcmp(v, "On");
  }
  globfree(&g);
  return n;
}
struct counters {
  double busy[8], total[8], pd[8], entries[8], irq, ctxt, gpu, jobs;
  double io[13];
  double freq_ticks[2], freq_weighted[2], thermal_pressure[2];
};
static const char *irqnames[] = {"arch_timer",
                                 "206408000.mbox-recv",
                                 "231c08000.mbox-recv",
                                 "brcmf_pcie_intr",
                                 "nvme-apple",
                                 "Function call interrupts",
                                 "Rescheduling interrupts"};
static const char *keys[] = {
    "timer_irq", "gpu_irq",     "dcp_irq",    "wifi_irq", "nvme_irq",
    "ipi_call",  "ipi_resched", "rx",         "tx",       "swap_in",
    "swap_out",  "read_bytes",  "write_bytes"};
static double rate(double a, double b, double dt) {
  return dt > 0 && a >= b ? (a - b) / dt : NAN;
}
static void counters(struct counters *c) {
  char buf[4096];
  FILE *f = fopen("/proc/stat", "r");
  while (f && fgets(buf, sizeof buf, f)) {
    int i;
    double v[8];
    if (buf[3] >= '0' && buf[3] <= '7' &&
        sscanf(buf, "cpu%d %lf %lf %lf %lf %lf %lf %lf %lf", &i, v, v + 1,
               v + 2, v + 3, v + 4, v + 5, v + 6, v + 7) == 9 &&
        i < 8) {
      for (int j = 0; j < 8; j++)
        c->total[i] += v[j];
      c->busy[i] = c->total[i] - v[3] - v[4];
      c->pd[i] = number(CPU "cpu%d/cpuidle/state1/time", i);
      c->entries[i] = number(CPU "cpu%d/cpuidle/state1/usage", i);
    }
    sscanf(buf, "ctxt %lf", &c->ctxt);
    sscanf(buf, "intr %lf", &c->irq);
  }
  if (f)
    fclose(f);
  for (int j = 0; j < 2; j++) {
    char path[128];
    snprintf(path, sizeof path, CPU "cpufreq/policy%d/stats/time_in_state",
             j * 4);
    f = fopen(path, "r");
    if (f) {
      double khz, ticks;
      while (fscanf(f, "%lf %lf", &khz, &ticks) == 2) {
        c->freq_ticks[j] += ticks;
        c->freq_weighted[j] += ticks * khz;
      }
      fclose(f);
    }
    c->thermal_pressure[j] = number(CPU "cpu%d/thermal_pressure", j * 4);
  }
  // An unavailable controller (or denied /proc/interrupts) is unknown.
  for (size_t j = 0; j < N(irqnames); j++)
    c->io[j] = NAN;
  f = fopen("/proc/interrupts", "r");
  while (f && fgets(buf, sizeof buf, f)) {
    char *p = strchr(buf, ':');
    if (!p)
      continue;
    p++;
    for (size_t j = 0; j < N(irqnames); j++)
      if (strstr(p, irqnames[j])) {
        for (int i = 0; i < 8; i++) {
          char *end;
          double n = strtod(p, &end);
          if (end == p)
            break;
          if (!isfinite(c->io[j]))
            c->io[j] = 0;
          c->io[j] += n;
          p = end;
        }
        break;
      }
  }
  if (f)
    fclose(f);
  f = fopen("/proc/net/dev", "r");
  while (f && fgets(buf, sizeof buf, f)) {
    char *p = strchr(buf, ':');
    if (!p || strstr(buf, "lo:"))
      continue;
    double rx, tx;
    if (sscanf(p + 1, "%lf %*s %*s %*s %*s %*s %*s %*s %lf", &rx, &tx) == 2) {
      c->io[7] += rx;
      c->io[8] += tx;
    }
  }
  if (f)
    fclose(f);
  f = fopen("/proc/vmstat", "r");
  while (f && fgets(buf, sizeof buf, f)) {
    sscanf(buf, "pswpin %lf", c->io + 9);
    sscanf(buf, "pswpout %lf", c->io + 10);
  }
  if (f)
    fclose(f);
  f = fopen("/proc/diskstats", "r");
  while (f && fgets(buf, sizeof buf, f)) {
    char dev[64];
    double r, w;
    if (sscanf(buf, "%*s %*s %63s %*s %*s %lf %*s %*s %*s %lf", dev, &r, &w) ==
            3 &&
        !strncmp(dev, "nvme", 4) && !strchr(dev, 'p')) {
      c->io[11] += 512 * r;
      c->io[12] += 512 * w;
    }
  }
  if (f)
    fclose(f);
}
// Read fixed cgroups only; service and application scope names may include
// document paths. Aggregate descendants and count CPU controller throttling.
static void metric(sqlite3_str *, const char *, double);
static void slices(sqlite3_str *details, double dt) {
  static const char *names[] = {"app", "background", "utility", "maintenance",
                                "nix_daemon"};
  static double previous[N(names)][2];
  for (size_t i = 0; i < N(names); i++) {
    char path[256], key[64], field[48];
    if (i == N(names) - 1)
      snprintf(path, sizeof path,
               "/sys/fs/cgroup/system.slice/nix-daemon.service/cpu.stat");
    else
      snprintf(path, sizeof path,
               "/sys/fs/cgroup/user.slice/user-%u.slice/user@%u.service/"
               "%s.slice/cpu.stat",
               getuid(), getuid(), names[i]);
    FILE *f = fopen(path, "r");
    double v[2] = {NAN, NAN}, n;
    if (f) {
      while (fscanf(f, "%47s %lf", field, &n) == 2) {
        if (!strcmp(field, "usage_usec"))
          v[0] = n;
        if (!strcmp(field, "throttled_usec"))
          v[1] = n;
      }
      fclose(f);
    }
    for (int j = 0; j < 2; j++) {
      double r = rate(v[j], previous[i][j], dt);
      previous[i][j] = v[j];
      if (!isfinite(r))
        continue;
      snprintf(key, sizeof key, "%s_%s", names[i],
               j ? "throttle_us_s" : "cpu_pct");
      metric(details, key, j ? r : r / 10000);
    }
  }
}
// Only recognize known executables or their Linux TASK_COMM_LEN truncations.
// No process or thread identifier, free-form name or command line is persisted.
static const char *groups[] = {"orb-locald",
                               "orb-desktop",
                               "WebKit",
                               "WPEWeb",
                               "quickshell",
                               "Hyprland",
                               "helium",
                               "firefox",
                               "ChatGPT",
                               "pipewire",
                               "speakerguard",
                               "nix",
                               "lean",
                               "rustc",
                               "clang",
                               "electron",
                               "chromium",
                               "rencal",
                               "WPE network",
                               "orb-desktop/WPEWeb",
                               "orb-desktop/WPE network",
                               "orb-desktop/WebKit",
                               "rencal/WebKit",
                               "other"};
static size_t group(const char *name) {
  for (size_t i = 0; i < N(groups) - 1; i++)
    if (!strcasecmp(name, groups[i]))
      return i;
  return N(groups) - 1;
}
static size_t classify(const char *name) {
  if (*name == '.')
    name++;
  if (!strncasecmp(name, "orb-webview", 11) ||
      !strncasecmp(name, "orb-desktop", 11))
    return group("orb-desktop");
  if (!strncasecmp(name, "WPENetwork", 10))
    return group("WPE network");
  if (!strncasecmp(name, "WPEWeb", 6))
    return group("WPEWeb");
  if (!strncasecmp(name, "WebKit", 6))
    return group("WebKit");
  for (size_t i = 0; i < N(groups) - 1; i++) {
    size_t n = strlen(groups[i]);
    if (!strncasecmp(name, groups[i], n) &&
        (!name[n] || name[n] == '-' || name[n] == '_'))
      return i;
  }
  return group("other");
}

struct task {
  int pid, ppid;
  unsigned long long birth, ticks;
  size_t role;
};
static int by_pid(const void *a, const void *b) {
  const struct task *x = a, *y = b;
  return (x->pid > y->pid) - (x->pid < y->pid);
}
static const struct task *find(const struct task *all, size_t count, int pid) {
  struct task key = {.pid = pid};
  return bsearch(&key, all, count, sizeof key, by_pid);
}
static int read_task(struct task *t, int pid, const char *path) {
  char buf[1024];
  line(buf, sizeof buf, path);
  char *p = strrchr(buf, ')'), *name = strchr(buf, '(');
  if (!name || !p || p <= name)
    return 0;
  *p = 0;
  unsigned long long u, s, b;
  int parent;
  if (sscanf(p + 1,
             "%*s %d %*s %*s %*s %*s %*s %*s %*s %*s %*s %llu %llu %*s %*s "
             "%*s %*s %*s %*s %llu",
             &parent, &u, &s, &b) != 4)
    return 0;
  *t = (struct task){pid, parent, b, u + s, classify(name + 1)};
  return 1;
}
// A sandbox can interpose multiple bwrap helpers. Only resolve known
// renderer roles, never charge unrelated descendants of a compositor.
static size_t attributed(const struct task *all, size_t count,
                         const struct task *t) {
  size_t role = t->role;
  if (role != group("WebKit") && role != group("WPEWeb") &&
      role != group("WPE network"))
    return role;
  for (int i = 0; i < 16 && t->ppid > 1; i++) {
    const struct task *parent = find(all, count, t->ppid);
    if (!parent || parent->birth > t->birth)
      break;
    if (parent->role == group("orb-desktop")) {
      if (role == group("WPEWeb"))
        return group("orb-desktop/WPEWeb");
      if (role == group("WPE network"))
        return group("orb-desktop/WPE network");
      return group("orb-desktop/WebKit");
    }
    if (parent->role == group("rencal") && role == group("WebKit"))
      return group("rencal/WebKit");
    t = parent;
  }
  return role;
}

// Voluntary context switches are a scheduling proxy, not hardware wakeups.
// Read all threads of recognized interactive applications every four minutes
// while awake. Exclude short-lived threads and reused IDs. No extra timers.
static int comparable(const struct task *last, const struct task *t) {
  return last && last->pid == t->pid && last->birth == t->birth &&
         last->role == t->role && t->ticks >= last->ticks;
}
static void switches(long ts, double now, int reset, const struct task *all,
                     size_t count) {
  static struct task snapshots[2][4096];
  static size_t nprev;
  static int slot;
  static double prev;
  if (reset)
    prev = 0;
  if (prev && now - prev < 240)
    return;
  struct task *cur = snapshots[slot], *old = snapshots[!slot];
  size_t n = 0;
  double changes[N(groups)] = {0};
  int seen[N(groups)] = {0};
  for (size_t i = 0; i < count && n < N(snapshots[0]); i++) {
    int pid = all[i].pid;
    size_t role = all[i].role;
    if (role == group("other") ||
        (role >= group("nix") && role <= group("clang")))
      continue;
    char path[96];
    snprintf(path, sizeof path, "/proc/%d/task", pid);
    DIR *d = opendir(path);
    if (!d)
      continue;
    struct dirent *e;
    while (n < N(snapshots[0]) && (e = readdir(d))) {
      int tid = atoi(e->d_name);
      if (!tid)
        continue;
      snprintf(path, sizeof path, "/proc/%d/task/%d/stat", pid, tid);
      struct task t;
      if (!read_task(&t, tid, path))
        continue;
      snprintf(path, sizeof path, "/proc/%d/task/%d/status", pid, tid);
      FILE *f = fopen(path, "r");
      if (!f)
        continue;
      char buf[512];
      int ok = 0;
      while (fgets(buf, sizeof buf, f))
        if (buf[0] == 'v' &&
            sscanf(buf, "voluntary_ctxt_switches: %llu", &t.ticks) == 1) {
          ok = 1;
          break;
        }
      fclose(f);
      if (!ok)
        continue;
      t.role = role;
      cur[n++] = t;
      const struct task *last = find(old, nprev, tid);
      if (prev && comparable(last, &t)) {
        changes[role] += t.ticks - last->ticks;
        seen[role] = 1;
      }
    }
    closedir(d);
  }
  if (n < N(snapshots[0])) {
    qsort(cur, n, sizeof *cur, by_pid);
    for (size_t i = 0; i < N(groups); i++)
      if (seen[i])
        sql("INSERT INTO switches VALUES(%ld,%Q,%.3f,%.3f)", ts, groups[i],
            now - prev, changes[i] / (now - prev));
    nprev = n;
    slot = !slot;
  } else
    nprev = 0; // Discard incomplete samples.
  prev = now;
}

static void applications(long ts, double now, double elapsed) {
  static struct task snapshots[2][16384];
  static int slot;
  static size_t nprev;
  struct task *cur = snapshots[slot], *old = snapshots[!slot];
  size_t n = 0;
  double cpu[N(groups)] = {0};
  DIR *d = opendir("/proc");
  if (!d) {
    nprev = 0;
    return;
  }
  struct dirent *e;
  while (n < N(snapshots[0]) && (e = readdir(d))) {
    int pid = atoi(e->d_name);
    if (!pid)
      continue;
    char path[64];
    snprintf(path, sizeof path, "/proc/%d/stat", pid);
    if (read_task(&cur[n], pid, path))
      n++;
  }
  closedir(d);
  if (n == N(snapshots[0])) {
    nprev = 0;
    return;
  }
  qsort(cur, n, sizeof *cur, by_pid);
  for (size_t i = 0; i < n; i++) {
    struct task *t = &cur[i];
    t->role = attributed(cur, n, t);
    const struct task *last = find(old, nprev, t->pid);
    if (elapsed > 0 && comparable(last, t))
      cpu[t->role] += t->ticks - last->ticks;
  }
  switches(ts, now, !elapsed || !nprev, cur, n);
  if (elapsed > 0)
    for (size_t i = 0; i < N(groups); i++)
      if (cpu[i])
        sql("INSERT INTO apps VALUES(%ld,%Q,%.3f)", ts, groups[i],
            cpu[i] * 100 / sysconf(_SC_CLK_TCK) / elapsed);
  slot = !slot;
  nprev = n;
}
static void metric(sqlite3_str *s, const char *key, double v) {
  sqlite3_str_appendf(s, ",\"%w\":", key);
  if (isfinite(v))
    sqlite3_str_appendf(s, "%.3f", v);
  else
    sqlite3_str_appendall(s, "null");
}
// J413 Type-C ports and their TPS supplies share an I2C controller.
// current_now can mirror current_max even on an offline source. Neither
// is a meter. Only report an online sink's negotiated input ceiling.
static double input_limit(const char *port) {
  char pattern[512];
  snprintf(pattern, sizeof pattern, "%s/../../power_supply/tps6598x-*", port);
  glob_t g = {0};
  double limit = NAN;
  if (!glob(pattern, 0, NULL, &g) && g.gl_pathc == 1) {
    const char *s = g.gl_pathv[0];
    if (number("%s/online", s) == 1) {
      double uv = number("%s/voltage_now", s), ua = number("%s/current_max", s);
      if (uv > 0 && ua > 0)
        limit = uv * ua / 1e12;
    }
  }
  globfree(&g);
  return limit;
}

static void usb_metrics(sqlite3_str *s, const char *root) {
  char pattern[512], path[512], value[64];
  glob_t g = {0};
  int sources = 0, sinks = 0, connected = 0;
  snprintf(pattern, sizeof pattern, "%s/class/typec/port[0-9]", root);
  int known = !glob(pattern, 0, NULL, &g);
  sqlite3_str_appendall(s, ",\"usb_ports\":[");
  for (size_t i = 0; i < g.gl_pathc; i++) {
    const char *port = g.gl_pathv[i];
    snprintf(path, sizeof path, "%s-partner", port);
    if (access(path, F_OK)) {
      if (errno != ENOENT)
        known = 0;
      continue;
    }
    snprintf(path, sizeof path, "%s/power_role", port);
    line(value, sizeof value, path);
    int source = strstr(value, "[source]") != NULL;
    int sink = strstr(value, "[sink]") != NULL;
    if (source == sink)
      known = 0;
    sources += source;
    sinks += sink;
    sqlite3_str_appendf(s, "%s{\"port\":%d,\"role\":\"%s\"",
                        connected++ ? "," : "", port[strlen(port) - 1] - '0',
                        source == sink ? "unknown"
                        : source       ? "source"
                                       : "sink");
    metric(s, "limit_w", sink && !source ? input_limit(port) : NAN);
    sqlite3_str_appendall(s, "}");
  }
  globfree(&g);
  sqlite3_str_appendall(s, "],\"usb_output_w\":null");
  metric(s, "usb_sources", known ? sources : NAN);
  metric(s, "usb_sinks", known ? sinks : NAN);

  // Count devices (including hubs), excluding root hubs and interfaces.
  // Only persist a boolean for the known tablet, never arbitrary strings,
  // bus addresses, serial numbers or USB identifiers.
  snprintf(pattern, sizeof pattern, "%s/bus/usb/devices", root);
  if (access(pattern, R_OK | X_OK))
    return;
  snprintf(pattern, sizeof pattern, "%s/bus/usb/devices/[0-9]*-*", root);
  int rc = glob(pattern, GLOB_ERR, NULL, &g);
  int devices = 0, suspended = 0, tablet = 0, pm_known = 1, ids_known = 1;
  for (size_t i = 0; i < g.gl_pathc; i++) {
    const char *dev = g.gl_pathv[i];
    if (strchr(strrchr(dev, '/'), ':'))
      continue;
    devices++;
    snprintf(path, sizeof path, "%s/power/runtime_status", dev);
    line(value, sizeof value, path);
    if (!strcmp(value, "suspended"))
      suspended++;
    else if (strcmp(value, "active"))
      pm_known = 0;
    // Match the observed reMarkable 2 USB mode. A different mode may
    // enumerate separately. No serial or free-form descriptors are read.
    snprintf(path, sizeof path, "%s/idVendor", dev);
    line(value, sizeof value, path);
    if (!*value)
      ids_known = 0;
    if (!strcasecmp(value, "04b3")) {
      snprintf(path, sizeof path, "%s/idProduct", dev);
      line(value, sizeof value, path);
      if (!*value)
        ids_known = 0;
      if (!strcmp(value, "4010"))
        tablet = 1;
    }
  }
  globfree(&g);
  if (!rc || rc == GLOB_NOMATCH) {
    metric(s, "usb_devices", devices);
    metric(s, "usb_suspended", pm_known ? suspended : NAN);
    metric(s, "remarkable", ids_known || tablet ? tablet : NAN);
  }
}

// Presence of running tasks is a lifecycle diagnostic, not service health.
static double populated(const char *unit) {
  char path[256];
  snprintf(path, sizeof path,
           "/sys/fs/cgroup/user.slice/user-%u.slice/user@%u.service/app.slice",
           getuid(), getuid());
  if (access(path, X_OK))
    return NAN;
  size_t len = strlen(path);
  snprintf(path + len, sizeof path - len, "/%s.service/cgroup.events", unit);
  FILE *f = fopen(path, "r");
  if (!f)
    return errno == ENOENT ? 0 : NAN;
  char field[64];
  double n, result = NAN;
  while (fscanf(f, "%63s %lf", field, &n) == 2)
    if (!strcmp(field, "populated"))
      result = n;
  fclose(f);
  return result;
}

static void environment_metrics(sqlite3_str *s, double full, double dt) {
  // Rebuilds can switch /run/current-system while an old service keeps running.
  // Compare file identities without storing executable paths or process arguments.
  struct stat running, installed;
  double matches = NAN;
  if (!stat("/proc/self/exe", &running) &&
      !stat("/run/current-system/sw/bin/m2air-telemetry", &installed))
    matches = running.st_dev == installed.st_dev && running.st_ino == installed.st_ino;
  metric(s, "collector_installed", matches);
  static double previous_cpu;
  double cpu = seconds(CLOCK_PROCESS_CPUTIME_ID);
  metric(s, "collector_cpu_pct", rate(cpu, previous_cpu, dt) * 100);
  previous_cpu = cpu;
  FILE *f = fopen("/proc/self/statm", "r");
  double pages;
  if (f) {
    if (fscanf(f, "%*s %lf", &pages) == 1)
      metric(s, "collector_rss_kib", pages * sysconf(_SC_PAGESIZE) / 1024);
    fclose(f);
  }
  double design = number(BAT "energy_full_design") / 1e6;
  metric(s, "design_wh", design);
  metric(s, "health_pct", design > 0 && full > 0 ? 100 * full / design : NAN);
  metric(s, "cycles", number(BAT "cycle_count"));
  metric(s, "charge_cap_pct", number(BAT "charge_control_end_threshold"));
  double lux = als[0] ? number("%s", als) : NAN;
  metric(s, "lux", lux >= 0 ? lux : NAN);
  double keyboard = number("/sys/class/leds/kbd_backlight/brightness");
  double max = number("/sys/class/leds/kbd_backlight/max_brightness");
  metric(s, "keyboard_raw", keyboard);
  metric(s, "keyboard_pct", max > 0 ? keyboard * 100 / max : NAN);
  metric(s, "light_populated", populated("m2air-light"));
  metric(s, "nap_populated", populated("omarchnix-app-napd"));
  usb_metrics(s, "/sys");
}
// Pin the Nix store identities, even if the kernel release string has
// stayed constant across rebuilds. Only public system symlinks are read.
static void software(const char *boot, const char *generation) {
  const char *names[] = {"booted-system", "booted-kernel", "installed-kernel",
                         "mesa",          "hyprland",      "orb",
                         "firefox",       "helium",        "omarchy"};
  const char *paths[] = {"/run/booted-system",
                         "/run/booted-system/kernel",
                         "/run/current-system/kernel",
                         "/run/opengl-driver/lib/dri/asahi_dri.so",
                         "/run/current-system/sw/bin/Hyprland",
                         "/run/current-system/sw/bin/orb-desktop",
                         "/run/current-system/sw/bin/firefox",
                         "/run/current-system/sw/bin/helium",
                         "/run/current-system/sw/bin/omarchy-shell"};
  for (size_t i = 0; i < N(paths); i++) {
    char *p = realpath(paths[i], NULL);
    if (p && !strncmp(p, "/nix/store/", 11)) {
      p[11 + strcspn(p + 11, "/")] = 0;
      sql("INSERT OR IGNORE INTO software VALUES(%Q,%Q,%Q,%Q)", boot,
          generation, names[i], p + 11);
    }
    free(p);
  }
}
// Never bridge an unknown interval, including suspend and restart. Split
// linearly interpolated trapezoids at UTC boundaries using wall-clock
// fractions, preserving elapsed monotonic time and energy across buckets.
static void integrate(long start, long ts, double dt, double a, double b) {
  if (!dt || !isfinite(a) || !isfinite(b) || ts <= start ||
      fabs(ts - start - dt) > 2)
    return;
  for (long hour = start - start % 3600; hour < ts; hour += 3600) {
    double begin = start < hour ? (hour - start) / (double)(ts - start) : 0;
    double end =
        ts > hour + 3600 ? (hour + 3600 - start) / (double)(ts - start) : 1;
    double duration = dt * (end - begin);
    double wh = (a + (b - a) * (begin + end) / 2) * duration / 3600;
    sql("INSERT INTO hourly VALUES(%ld,%.6f,%.9f) ON CONFLICT(ts) DO UPDATE "
        "SET seconds=seconds+excluded.seconds,wh=wh+excluded.wh",
        hour, duration, wh);
  }
}
static void init(void) {
  sql("PRAGMA page_size=4096; PRAGMA auto_vacuum=INCREMENTAL; PRAGMA "
      "journal_mode=WAL; PRAGMA "
      "synchronous=NORMAL;"
      "PRAGMA cache_size=-1024; PRAGMA wal_autocheckpoint=256; PRAGMA "
      "max_page_count=57000;"
      "CREATE TABLE IF NOT EXISTS software(boot TEXT,generation TEXT,name "
      "TEXT,store TEXT,PRIMARY KEY(boot,generation,name)) WITHOUT ROWID;"
      "CREATE TABLE IF NOT EXISTS samples(ts INTEGER PRIMARY KEY,dt REAL,watts "
      "REAL,heat_w REAL,ac_w REAL,ac INTEGER,battery_w REAL,wh REAL,full_wh "
      "REAL,pct REAL,brightness REAL,displays INTEGER,gpu_w REAL,gpu_pct "
      "REAL,gpu_jobs REAL,gpu_mhz REAL,e_pct REAL,p_pct REAL,e_idle "
      "REAL,p_idle REAL,irq REAL,temp REAL,kernel TEXT,generation TEXT,boot "
      "TEXT,profile TEXT,details TEXT);"
      "CREATE TABLE IF NOT EXISTS apps(ts INTEGER,name TEXT,cpu REAL,PRIMARY "
      "KEY(ts,name)) WITHOUT ROWID;"
      "CREATE TABLE IF NOT EXISTS switches(ts INTEGER,name TEXT,seconds "
      "REAL,voluntary_s REAL,PRIMARY KEY(ts,name)) WITHOUT ROWID;"
      "CREATE TABLE IF NOT EXISTS sleeps(ts INTEGER PRIMARY KEY,seconds "
      "REAL,wh REAL,wake TEXT);"
      "CREATE TABLE IF NOT EXISTS hourly(ts INTEGER PRIMARY KEY,seconds "
      "REAL,wh REAL);"
      "CREATE TABLE IF NOT EXISTS incidents(ts INTEGER PRIMARY KEY,reason "
      "TEXT);");
}

static void retain(long ts) {
  // Large details and aggressive sampling can fill the database before age
  // retention applies. Expire the oldest tenth *before* reaching the hard cap.
  sqlite3_stmt *st = NULL;
  check(sqlite3_prepare_v2(db,
                           "SELECT page_count-freelist_count FROM "
                           "pragma_page_count,pragma_freelist_count",
                           -1, &st, NULL));
  if (sqlite3_step(st) == SQLITE_ROW && sqlite3_column_int(st, 0) > 50000) {
    check(sqlite3_finalize(st));
    st = NULL;
    sql("DELETE FROM switches WHERE ts<=(SELECT ts FROM samples ORDER BY ts "
        "LIMIT 1 OFFSET (SELECT count(*)/10 FROM samples));"
        "DELETE FROM apps WHERE ts<=(SELECT ts FROM samples ORDER BY ts LIMIT "
        "1 OFFSET (SELECT count(*)/10 FROM samples));"
        "DELETE FROM samples WHERE ts<=(SELECT ts FROM samples ORDER BY ts "
        "LIMIT 1 OFFSET (SELECT count(*)/10 FROM samples));");
  }
  check(sqlite3_finalize(st));
  sql("DELETE FROM switches WHERE ts<%ld; DELETE FROM samples WHERE ts<%ld; "
      "DELETE FROM apps WHERE ts<%ld; DELETE "
      "FROM hourly WHERE ts<%ld; DELETE FROM sleeps WHERE ts<%ld; DELETE FROM "
      "incidents WHERE ts<%ld; PRAGMA incremental_vacuum(512)",
      ts - 7 * 86400, ts - 7 * 86400, ts - 7 * 86400, ts - 365 * 86400,
      ts - 365 * 86400, ts - 90 * 86400);
}
int main(int argc, char **argv) {
  if (argc < 2 || argc > 4) {
    fprintf(stderr,
            "usage: m2air-telemetry DB [interval_seconds] [sample_count]\n");
    return 2;
  }
  int interval = argc >= 3 ? atoi(argv[2]) : 5,
      limit = argc >= 4 ? atoi(argv[3]) : 0;
  if (interval < 1 || interval > 300 || limit < 0)
    return 2;
  umask(077);
  int fd = open(argv[1], O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0600);
  if (fd < 0 || flock(fd, LOCK_EX | LOCK_NB)) {
    perror("telemetry database");
    return 1;
  }
  check(sqlite3_open(argv[1], &db));
  sqlite3_busy_timeout(db, 3000);
  init();
  discover();
  signal(SIGTERM, stop);
  signal(SIGINT, stop);
  char kernel[256], boot[64], profile_path[1024];
  const char *state = getenv("XDG_STATE_HOME");
  const char *home = getenv("HOME");
  snprintf(profile_path, sizeof profile_path,
           "%s%s/omarchy/powerprofiles/active",
           state ? state : (home ? home : ""), state ? "" : "/.local/state");
  line(kernel, sizeof kernel, "/proc/version");
  line(boot, sizeof boot, "/proc/sys/kernel/random/boot_id");
  double last = 0, offset = 0, last_wh = NAN, last_ac = NAN, last_w = NAN,
         last_apps = 0, high = 0, deep_until = 0;
  struct counters old = {0};
  char last_gen[256] = {0};
  long prev_ts = 0, incident = 0;
  int delay = interval;
  for (int k = 0; !stopping && (!limit || k < limit); k++) {
    long ts = time(NULL);
    double now = seconds(CLOCK_MONOTONIC), off = seconds(CLOCK_BOOTTIME) - now;
    double gap = last ? off - offset : 0;
    double dt = last && gap < 1 && now - last < delay * 2 + 2 && ts > prev_ts
                    ? now - last
                    : 0;
    if (dt && fabs(ts - prev_ts - dt) > 2)
      dt = 0;
    if (!k || ts / 3600 != prev_ts / 3600)
      retain(ts);
    struct counters c = {0};
    counters(&c);
    c.gpu = c.jobs = NAN;
    double gw = NAN, hz = NAN, gtemp = NAN, gscale = NAN;
    char buf[256];
    FILE *f = fopen(gpu, "r");
    while (f && fgets(buf, sizeof buf, f)) {
      sscanf(buf, "busy_ns %lf", &c.gpu);
      sscanf(buf, "jobs %lf", &c.jobs);
      sscanf(buf, "power_mw %lf", &gw);
      sscanf(buf, "temperature_raw %lf", &gtemp);
      sscanf(buf, "temperature_scale %lf", &gscale);
      sscanf(buf, "requested_frequency_hz %lf", &hz);
    }
    if (f)
      fclose(f);
    double watts = number("%s", rails[0]) / 1e6,
           ac = number("/sys/class/power_supply/macsmc-ac/online"),
           wh = number(BAT "energy_now") / 1e6;
    int lit, displays = screens(&lit);
    char status[32], online[64], profile[48], gen[256];
    line(status, sizeof status, BAT "status");
    line(online, sizeof online, CPU "online");
    line(profile, sizeof profile, profile_path);
    if (strcmp(profile, "balanced") && strcmp(profile, "performance") &&
        strcmp(profile, "power-saver") && strcmp(profile, "endurance"))
      strcpy(profile, "unknown");
    sqlite3_str *details = sqlite3_str_new(db);
    sqlite3_str_appendf(details,
                        "{\"online\":\"%w\",\"status\":\"%w\",\"dpms\":%d",
                        online, status, lit);
    int scan_apps = !dt || now - last_apps >= 20 || now < deep_until ||
                    (limit && k + 1 == limit);
    double app_dt = dt && last_apps ? now - last_apps : 0;
    if (scan_apps)
      metric(details, "apps_seconds", app_dt);
    slices(details, dt);
    metric(details, "gpu_temp_raw", gtemp);
    metric(details, "gpu_temp_scale", gscale);
    metric(details, "boost", number(CPU "cpufreq/boost"));
    metric(details, "ctxt", rate(c.ctxt, old.ctxt, dt));
    double full = number(BAT "energy_full") / 1e6;
    environment_metrics(details, full, dt);
    for (size_t i = 0; i < N(keys); i++)
      metric(details, keys[i], rate(c.io[i], old.io[i], dt));
    double usage[2], idle[2];
    for (int j = 0; j < 2; j++) {
      double busy = 0, total = 0, pd = 0, n = 0;
      for (int i = j * 4; i < j * 4 + 4; i++)
        if (c.total[i] && old.total[i] && c.total[i] >= old.total[i]) {
          busy += c.busy[i] - old.busy[i];
          total += c.total[i] - old.total[i];
          double deep = rate(c.pd[i], old.pd[i], dt) / 10000;
          pd += deep;
          n++;
          char key[24];
          snprintf(key, sizeof key, "cpu%d_pd", i);
          metric(details, key, deep);
          snprintf(key, sizeof key, "cpu%d_exits", i);
          metric(details, key, rate(c.entries[i], old.entries[i], dt));
        }
      double ticks = c.freq_ticks[j] - old.freq_ticks[j];
      // time_in_state is frequency-policy residency, including CPU idle.
      metric(details, j ? "p_residency_khz" : "e_residency_khz",
             dt && ticks > 0
                 ? rate(c.freq_weighted[j], old.freq_weighted[j], ticks)
                 : NAN);
      if (isfinite(c.thermal_pressure[j]))
        metric(details, j ? "p_thermal_pressure" : "e_thermal_pressure",
               c.thermal_pressure[j]);
      usage[j] = dt && total ? busy * 100 / total : NAN;
      idle[j] = n ? pd / n : NAN;
      metric(details, j ? "p_max_khz" : "e_max_khz",
             number(CPU "cpufreq/policy%d/scaling_max_freq", j * 4));
      metric(details, j ? "p_khz" : "e_khz",
             number(CPU "cpufreq/policy%d/scaling_cur_freq", j * 4));
    }
    f = fopen("/proc/pressure/memory", "r");
    double psi = NAN;
    if (f) {
      if (fgets(buf, sizeof buf, f))
        sscanf(buf, "some avg10=%lf", &psi);
      fclose(f);
    }
    metric(details, "memory_psi10", psi);
    sqlite3_str_appendall(details, "}");
    char *json = sqlite3_str_finish(details);
    double values[] = {dt,
                       watts,
                       number("%s", rails[1]) / 1e6,
                       number("%s", rails[2]) / 1e6,
                       ac,
                       fabs(number(BAT "power_now") / 1e6),
                       wh,
                       full,
                       number(BAT "capacity"),
                       number("%s/brightness", light) * 100 /
                           number("%s/max_brightness", light),
                       displays,
                       gw / 1000,
                       rate(c.gpu, old.gpu, dt) / 1e7,
                       rate(c.jobs, old.jobs, dt),
                       hz / 1e6,
                       usage[0],
                       usage[1],
                       idle[0],
                       idle[1],
                       rate(c.irq, old.irq, dt),
                       number(BAT "temp") / 10};
    sql("BEGIN IMMEDIATE");
    sqlite3_stmt *st = NULL;
    check(sqlite3_prepare_v2(
        db,
        "INSERT OR IGNORE INTO samples "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        -1, &st, NULL));
    check(sqlite3_bind_int64(st, 1, ts));
    for (size_t i = 0; i < N(values); i++)
      if (isfinite(values[i]))
        check(sqlite3_bind_double(st, i + 2, values[i]));
    const char *generation = linkname("/run/current-system", gen);
    const char *texts[] = {kernel, generation, boot, profile, json};
    for (size_t i = 0; i < N(texts); i++)
      check(sqlite3_bind_text(st, 23 + i, texts[i], -1, SQLITE_STATIC));
    check(sqlite3_step(st));
    check(sqlite3_finalize(st));
    sqlite3_free(json);
    if (sqlite3_changes(db)) {
      if (strcmp(generation, last_gen)) {
        software(boot, generation);
        snprintf(last_gen, sizeof last_gen, "%s", generation);
      }
      integrate(prev_ts, ts, dt, last_w, watts);
      if (gap >= 1) {
        char wake[32];
        line(wake, sizeof wake, "/sys/power/pm_wakeup_irq");
        if (ac == 0 && last_ac == 0 && last_wh >= wh)
          sql("INSERT INTO sleeps VALUES(%ld,%.3f,%.6f,%Q)", ts, gap,
              last_wh - wh, wake);
        else
          sql("INSERT INTO sleeps VALUES(%ld,%.3f,NULL,%Q)", ts, gap, wake);
      }
      high = watts > 10 && usage[0] < 10 &&
                     (!isfinite(usage[1]) || usage[1] < 5) && dt
                 ? high + dt
                 : 0;
      if (high >= 90 && ts - incident > 1800) {
        incident = ts;
        deep_until = now + 30;
        sql("INSERT INTO incidents VALUES(%ld,'High system watts at low CPU "
            "utilization')",
            ts);
      }
      if (scan_apps) {
        applications(ts, now, app_dt);
        last_apps = now;
      }
    }
    sql("COMMIT");
    old = c;
    last = now;
    offset = off;
    prev_ts = ts;
    last_wh = wh;
    last_ac = ac;
    last_w = watts;
    delay = limit               ? interval
            : now < deep_until  ? 2
            : !lit && watts < 5 ? interval * 3
                                : interval;
    if (!stopping && (!limit || k + 1 < limit))
      sleep(delay);
  }
  sqlite3_close(db);
  close(fd);
  return 0;
}
