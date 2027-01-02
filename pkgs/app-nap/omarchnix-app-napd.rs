//! omarchnix-app-napd: Event-driven Linux "App Nap" daemon for Hyprland + systemd cgroup v2.
//!
//! - Zero external crates, <2 MiB RSS, 0.00 idle wakeups/s once steady-state is reached.
//! - Subscribes to Hyprland's `.socket2.sock` and queries `.socket.sock` directly (no `hyprctl` forks).
//! - On AC power or `performance` profile: restores every managed scope (`cgroup.freeze = 0`,
//!   `cpu.uclamp.max = max`, `cpu.weight = 100`).
//! - On `balanced` (battery): Soft Nap (`cpu.uclamp.max = 25.00`, `cpu.weight = 10`) for heavy
//!   GUI/Electron/browser scopes whose windows have been hidden on non-visible workspaces for >= 120 s.
//! - Saver and endurance use soft throttling by default. Hard freeze is opt-in.
//!   Visibility alone cannot tell whether an app is downloading or running a mission.
//! - Automatically suppresses Hyprland's `misc:enable_anr_dialog` while any cgroup is hard-frozen
//!   (and restores it once all cgroups are thawed or on daemon exit) so frozen hidden apps never
//!   trigger false-positive "Application Not Responding" popups.
//! - Ensures the cgroup v2 `cpu` controller is enabled down through `app.slice` parent slices so
//!   `cpu.uclamp.max` and `cpu.weight` actually apply on leaf `.scope` cgroups.
//! - Always thaws & restores every touched cgroup on SIGTERM / SIGINT / exit.

use std::collections::{HashMap, HashSet};
use std::env;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, AtomicI32, Ordering};
use std::time::{Duration, Instant};

static STOP_FLAG: AtomicBool = AtomicBool::new(false);
// signal() can restart a blocked read, even after the flag changed. Put a
// byte on a nonblocking socket pair so poll sees signals arriving before OR
// during the wait. Multiple pending reloads need only one reconciliation.
static SIGNAL_FD: AtomicI32 = AtomicI32::new(-1);

#[repr(C)]
struct PollFd {
    fd: i32,
    events: i16,
    revents: i16,
}

const SIGINT: i32 = 2;
const SIGUSR1: i32 = 10;
const SIGTERM: i32 = 15;

extern "C" {
    fn signal(sig: i32, handler: usize) -> usize;
    fn getuid() -> u32;
    fn write(fd: i32, buf: *const std::ffi::c_void, len: usize) -> isize;
    fn poll(fds: *mut PollFd, count: usize, timeout: i32) -> i32;
}

extern "C" fn on_stop(_sig: i32) {
    STOP_FLAG.store(true, Ordering::SeqCst);
    on_reload(0);
}

extern "C" fn on_reload(_sig: i32) {
    // write(2) is async-signal-safe. EAGAIN means the socket is already readable.
    unsafe { write(SIGNAL_FD.load(Ordering::Relaxed), [1u8].as_ptr().cast(), 1); }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum PowerMode {
    Disabled,   // AC power or performance profile
    SoftNap,    // Balanced on battery
    HardFreeze, // Power-saver
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum NapState {
    Active,
    SoftNapped,
    Frozen,
}

#[derive(Clone, Debug)]
struct ClientInfo {
    pid: i32,
    class: String,
    workspace_id: i64,
    pinned: bool,
}

/// Never nap/freeze terminals, compositor/shell chrome, audio, voice, or sovereign tools.
const WHITELIST_CLASSES: &[&str] = &[
    "ghostty",
    "com.mitchellh.ghostty",
    "foot",
    "foot-scratchpad",
    "org.codeberg.dnkl.foot",
    "kitty",
    "alacritty",
    "wezterm",
    "orb-desktop",
    "orb",
    "flea",
    "com.thisisgm.flea",
    "scribe",
    "scribe-shell",
    "folio",
    "folio-photos",
    "fuji-bridge",
    "relay",
    "relay-shell",
    "hyprland",
    "hyprlock",
    "quickshell",
    "omarchy-shell",
    "missioncenter",
    "io.missioncenter.missioncenter",
    // Serves native messaging IPC (`~/.cache/com.bitwarden.desktop/s.bw`) to browser
    // extensions; freezing or CPU-clamping it stalls extension popups on infinite skeletons.
    "bitwarden",
    "telegram",
    "org.telegram.desktop",
    "discord",
    "signal",
    "slack",
    "spotify",
    "chatgpt",
    "antigravity",
];

/// Heavy browser/Electron classes eligible for Hard Freeze in `power-saver`
/// (and Soft Nap in `balanced` battery).
const FREEZE_ELIGIBLE_PATTERNS: &[&str] = &[
    "helium",
    "chromium",
    "chrome",
    "firefox",
    "zen",
    "brave",
    "claude",
    "chatgpt",
    "antigravity",
    "cursor",
    "code",
    "vesktop",
    "discord",
    "signal",
    "telegram",
    "ledger",
    "notion",
    "electron",
    "slack",
    "spotify",
];

fn is_whitelisted(class: &str) -> bool {
    let low = class.trim().to_ascii_lowercase();
    if low.is_empty() {
        return true;
    }
    WHITELIST_CLASSES
        .iter()
        .any(|w| low == *w || low.starts_with(&format!("{w}.")) || low.ends_with(&format!(".{w}")))
}

fn is_freeze_eligible(class: &str) -> bool {
    if is_whitelisted(class) {
        return false;
    }
    let low = class.trim().to_ascii_lowercase();
    FREEZE_ELIGIBLE_PATTERNS.iter().any(|p| low.contains(p))
}

fn is_on_ac_power() -> bool {
    let ps = Path::new("/sys/class/power_supply");
    let Ok(entries) = fs::read_dir(ps) else {
        return false;
    };
    let mut saw_ac = false;
    for entry in entries.flatten() {
        let p = entry.path();
        let kind = fs::read_to_string(p.join("type")).unwrap_or_default();
        if kind.trim() == "Mains" || entry.file_name().to_string_lossy().contains("ac") {
            saw_ac = true;
            if let Ok(online) = fs::read_to_string(p.join("online")) {
                if online.trim() == "1" {
                    return true;
                }
            }
        }
    }
    // If no AC supply exists (desktop/VM), treat as AC (disabled).
    !saw_ac
}

fn read_power_profile() -> String {
    let home = env::var("HOME").unwrap_or_default();
    let state_home = env::var("XDG_STATE_HOME").unwrap_or_else(|_| format!("{home}/.local/state"));
    let p = PathBuf::from(state_home).join("omarchy/powerprofiles/active");
    if let Ok(raw) = fs::read_to_string(p) {
        let s = raw.trim().to_ascii_lowercase();
        if !s.is_empty() {
            return s;
        }
    }
    "balanced".to_string()
}

fn detect_power_mode() -> PowerMode {
    let profile = read_power_profile();
    if matches!(profile.as_str(), "power-saver" | "endurance") {
        return if env::var("OMARCHNIX_APPNAP_ALLOW_FREEZE").as_deref() == Ok("1") {
            PowerMode::HardFreeze
        } else {
            PowerMode::SoftNap
        };
    }
    if profile == "performance" || is_on_ac_power() {
        return PowerMode::Disabled;
    }
    PowerMode::SoftNap
}

fn hypr_socket_dir() -> Option<PathBuf> {
    let rt = env::var("XDG_RUNTIME_DIR").ok()?;
    let hypr_dir = PathBuf::from(&rt).join("hypr");
    if let Ok(sig) = env::var("HYPRLAND_INSTANCE_SIGNATURE") {
        let cand = hypr_dir.join(sig);
        if cand.join(".socket.sock").exists() {
            return Some(cand);
        }
    }
    for entry in fs::read_dir(&hypr_dir).ok()?.flatten() {
        let cand = entry.path();
        if cand.join(".socket.sock").exists() && cand.join(".socket2.sock").exists() {
            return Some(cand);
        }
    }
    None
}

fn hypr_query(sock_dir: &Path, cmd: &str) -> Option<String> {
    let mut stream = UnixStream::connect(sock_dir.join(".socket.sock")).ok()?;
    stream.set_read_timeout(Some(Duration::from_secs(2))).ok();
    stream.set_write_timeout(Some(Duration::from_secs(2))).ok();
    stream.write_all(cmd.as_bytes()).ok()?;
    let mut buf = String::new();
    stream.read_to_string(&mut buf).ok()?;
    Some(buf)
}

fn parse_anr_enabled(json: &str) -> Option<bool> {
    let pos = json.find("\"bool\"")?;
    let rest = json[pos + "\"bool\"".len()..]
        .trim_start_matches(|c: char| c.is_ascii_whitespace() || c == ':');
    if rest.starts_with("true") {
        Some(true)
    } else if rest.starts_with("false") {
        Some(false)
    } else {
        None
    }
}

fn hypr_anr_enabled(sock_dir: &Path) -> Option<bool> {
    let resp = hypr_query(sock_dir, "j/getoption misc:enable_anr_dialog")?;
    parse_anr_enabled(&resp)
}

fn hypr_set_anr_dialog(sock_dir: &Path, enabled: bool) {
    let val = if enabled { "true" } else { "false" };
    // Hyprland >= 0.57 uses Lua `eval hl.config(...)`; fall back to `keyword` for older versions.
    let lua_cmd = format!("eval hl.config({{ misc = {{ enable_anr_dialog = {val} }} }})");
    if let Some(resp) = hypr_query(sock_dir, &lua_cmd) {
        if resp.trim() == "ok" {
            return;
        }
    }
    let _ = hypr_query(sock_dir, &format!("keyword misc:enable_anr_dialog {val}"));
}

/// Minimal, allocation-light JSON array scanner for Hyprland `j/monitors` activeWorkspace ids.
fn parse_visible_workspaces(json: &str) -> HashSet<i64> {
    let mut out = HashSet::new();
    for field in [r#""activeWorkspace""#, r#""specialWorkspace""#] {
        for rest in json.split(field).skip(1) {
            let workspace = rest.split('}').next().unwrap_or_default();
            if let Some(id) = extract_i64_field(workspace, r#""id""#) {
                if id != 0 {
                    out.insert(id);
                }
            }
        }
    }
    out
}

/// Minimal scanner for Hyprland `j/clients` extracting `(pid, class, workspace.id)`.
fn parse_clients(json: &str) -> Vec<ClientInfo> {
    let mut out = Vec::new();
    let bytes = json.as_bytes();
    let mut depth = 0i32;
    let mut in_str = false;
    let mut esc = false;
    let mut obj_start: Option<usize> = None;

    for (i, &b) in bytes.iter().enumerate() {
        if in_str {
            if esc {
                esc = false;
            } else if b == b'\\' {
                esc = true;
            } else if b == b'"' {
                in_str = false;
            }
            continue;
        }
        match b {
            b'"' => in_str = true,
            b'{' => {
                depth += 1;
                if depth == 1 {
                    obj_start = Some(i);
                }
            }
            b'}' => {
                if depth == 1 {
                    if let Some(start) = obj_start.take() {
                        let slice = &json[start..=i];
                        if let Some(info) = parse_client_object(slice) {
                            out.push(info);
                        }
                    }
                }
                depth -= 1;
            }
            _ => {}
        }
    }
    out
}

fn parse_client_object(obj: &str) -> Option<ClientInfo> {
    let pid = extract_i64_field(obj, "\"pid\"")? as i32;
    if pid <= 1 {
        return None;
    }
    let class = extract_string_field(obj, "\"class\"").unwrap_or_default();
    let ws_pos = obj.find("\"workspace\"")?;
    let ws_slice = &obj[ws_pos..];
    let workspace_id = extract_i64_field(ws_slice, "\"id\"")?;
    Some(ClientInfo {
        pid,
        class,
        workspace_id,
        pinned: obj.split_once(r#""pinned""#)
            .and_then(|(_, tail)| tail.trim_start().strip_prefix(':'))
            .is_some_and(|tail| tail.trim_start().starts_with("true")),
    })
}

fn parse_leading_i64(s: &str) -> Option<i64> {
    let s = s.trim_start_matches(|c: char| c.is_ascii_whitespace() || c == ':');
    let mut end = 0;
    for (idx, ch) in s.char_indices() {
        if (idx == 0 && ch == '-') || ch.is_ascii_digit() {
            end = idx + ch.len_utf8();
        } else {
            break;
        }
    }
    if end == 0 {
        return None;
    }
    s[..end].parse::<i64>().ok()
}

fn extract_i64_field(s: &str, key: &str) -> Option<i64> {
    let pos = s.find(key)?;
    parse_leading_i64(&s[pos + key.len()..])
}

fn extract_string_field(s: &str, key: &str) -> Option<String> {
    let pos = s.find(key)?;
    let rest = s[pos + key.len()..].trim_start_matches(|c: char| c.is_ascii_whitespace() || c == ':');
    if !rest.starts_with('"') {
        return None;
    }
    let mut out = String::new();
    let mut esc = false;
    for ch in rest[1..].chars() {
        if esc {
            out.push(ch);
            esc = false;
        } else if ch == '\\' {
            esc = true;
        } else if ch == '"' {
            return Some(out);
        } else {
            out.push(ch);
        }
    }
    None
}

/// Resolve a process's user-owned leaf `app.slice` cgroup directory (never returns system slices
/// or the top-level `app.slice` itself).
fn user_app_cgroup_for_pid(pid: i32, uid: u32) -> Option<PathBuf> {
    let raw = fs::read_to_string(format!("/proc/{pid}/cgroup")).ok()?;
    let rel = raw.lines().find_map(|l| l.strip_prefix("0::"))?.trim();
    let prefix = format!("/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/");
    if !rel.starts_with(&prefix) {
        return None;
    }
    let tail = &rel[prefix.len()..];
    if tail.is_empty() || !tail.ends_with(".scope") && !tail.ends_with(".service") {
        return None;
    }
    let full = PathBuf::from("/sys/fs/cgroup").join(rel.trim_start_matches('/'));
    if full.join("cgroup.freeze").exists() {
        Some(full)
    } else {
        None
    }
}

/// Query only on a proposed transition. Failed discovery keeps the scope active.
fn active_audio_pids() -> Option<HashSet<i32>> {
    let out = Command::new("timeout").args(["1", "pw-dump", "Node"]).output().ok()?;
    if !out.status.success() {
        return None;
    }
    let text = std::str::from_utf8(&out.stdout).ok()?;
    if !text.contains("PipeWire:Interface:Node") {
        return None;
    }
    Some(audio_nodes(text))
}

fn audio_nodes(text: &str) -> HashSet<i32> {
    let mut pids = HashSet::new();
    // Split on top-level Node entries and capture application.process.id for any `"state": "running"` node.
    for chunk in text.split("\"type\": \"PipeWire:Interface:Node\"") {
        if chunk.contains("\"state\": \"running\"") {
            if let Some(pid) = extract_i64_field(chunk, "\"application.process.id\"") {
                if pid > 1 {
                    pids.insert(pid as i32);
                }
            } else if let Some(pid_s) = extract_string_field(chunk, "\"application.process.id\"") {
                if let Ok(pid) = pid_s.parse::<i32>() {
                    if pid > 1 {
                        pids.insert(pid);
                    }
                }
            }
        }
    }
    pids
}

fn cgroup_contains_any_pid(cg: &Path, targets: &HashSet<i32>) -> bool {
    if targets.is_empty() {
        return false;
    }
    let Ok(raw) = fs::read_to_string(cg.join("cgroup.procs")) else {
        return true;
    };
    raw.lines()
        .filter_map(|l| l.trim().parse::<i32>().ok())
        .any(|p| targets.contains(&p))
}

fn write_cgroup(cg: &Path, file: &str, value: &str) {
    if let Err(err) = fs::write(cg.join(file), value) {
        if cg.exists() {
            eprintln!("App Nap could not apply {file}: {err}");
        }
    }
}

/// Ensure the `cpu` controller is enabled in every ancestor slice between `app.slice` and `cg`
/// so `cpu.weight` and `cpu.uclamp.max` exist on leaf `app-*.scope` cgroups.
fn ensure_cpu_controller(cg: &Path, uid: u32) {
    if cg.join("cpu.weight").exists() {
        return;
    }
    let app_slice = PathBuf::from(format!(
        "/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/app.slice"
    ));
    let Ok(rel) = cg.strip_prefix(&app_slice) else {
        return;
    };
    let mut cur = app_slice;
    let comps: Vec<_> = rel.components().collect();
    if comps.is_empty() {
        return;
    }
    // Walk `app.slice` and any intermediate slices (e.g. `app-graphical.slice`), excluding `cg` itself.
    for i in 0..comps.len() {
        let sc = cur.join("cgroup.subtree_control");
        let has_cpu = fs::read_to_string(&sc)
            .map(|s| s.split_whitespace().any(|tok| tok == "cpu"))
            .unwrap_or(false);
        if !has_cpu {
            let _ = fs::write(&sc, "+cpu\n");
        }
        cur.push(comps[i]);
    }
}

fn apply_state(cg: &Path, uid: u32, state: NapState) {
    if state != NapState::Active {
        ensure_cpu_controller(cg, uid);
    }
    match state {
        NapState::Active => {
            write_cgroup(cg, "cgroup.freeze", "0\n");
            write_cgroup(cg, "cpu.uclamp.max", "max\n");
            write_cgroup(cg, "cpu.weight", "100\n");
        }
        NapState::SoftNapped => {
            write_cgroup(cg, "cgroup.freeze", "0\n");
            write_cgroup(cg, "cpu.uclamp.max", "25.00\n");
            write_cgroup(cg, "cpu.weight", "10\n");
        }
        NapState::Frozen => {
            write_cgroup(cg, "cpu.uclamp.max", "25.00\n");
            write_cgroup(cg, "cpu.weight", "10\n");
            write_cgroup(cg, "cgroup.freeze", "1\n");
        }
    }
}

struct AppNapController {
    uid: u32,
    soft_delay: Duration,
    freeze_delay: Duration,
    hidden_since: HashMap<PathBuf, Instant>,
    states: HashMap<PathBuf, NapState>,
    anr_suppressed: bool,
}

impl AppNapController {
    fn new(uid: u32, soft_secs: u64, freeze_secs: u64) -> Self {
        Self {
            uid,
            soft_delay: Duration::from_secs(soft_secs),
            freeze_delay: Duration::from_secs(freeze_secs),
            hidden_since: HashMap::new(),
            states: HashMap::new(),
            anr_suppressed: false,
        }
    }

    fn has_frozen(&self) -> bool {
        self.states.values().any(|&s| s == NapState::Frozen)
    }

    fn suppress_anr_if_needed(&mut self, sock_dir: &Path) {
        if !self.anr_suppressed && hypr_anr_enabled(sock_dir) == Some(true) {
            hypr_set_anr_dialog(sock_dir, false);
            self.anr_suppressed = true;
        }
    }

    fn restore_anr_if_needed(&mut self, sock_dir: Option<&Path>) {
        if self.anr_suppressed {
            if let Some(dir) = sock_dir {
                hypr_set_anr_dialog(dir, true);
            }
            self.anr_suppressed = false;
        }
    }

    fn on_hypr_config_reload(&mut self, sock_dir: &Path) {
        // A Hyprland config reload resets runtime `keyword` overrides; re-suppress if anything is frozen.
        self.anr_suppressed = false;
        if self.has_frozen() {
            self.suppress_anr_if_needed(sock_dir);
        }
    }

    fn thaw_all(&mut self, sock_dir: Option<&Path>) {
        for (cg, st) in self.states.drain() {
            if st != NapState::Active {
                apply_state(&cg, self.uid, NapState::Active);
            }
        }
        self.hidden_since.clear();
        self.restore_anr_if_needed(sock_dir);
    }

    /// Reconcile cgroup nap states; returns the exact Duration until the next state transition
    /// (or `None` when steady-state is reached so the event loop can sleep indefinitely).
    fn reconcile(&mut self, sock_dir: &Path) -> Option<Duration> {
        let mode = detect_power_mode();
        if mode == PowerMode::Disabled {
            self.thaw_all(Some(sock_dir));
            return None;
        }

        let (Some(monitors_json), Some(clients_json)) = (
            hypr_query(sock_dir, "j/monitors"),
            hypr_query(sock_dir, "j/clients"),
        ) else {
            self.thaw_all(Some(sock_dir));
            return Some(Duration::from_secs(3));
        };
        let visible_ws = parse_visible_workspaces(&monitors_json);
        let clients = parse_clients(&clients_json);

        // Group clients by their leaf app.slice cgroup
        let mut cg_visible: HashMap<PathBuf, bool> = HashMap::new();
        let mut cg_eligible: HashMap<PathBuf, bool> = HashMap::new();
        for c in &clients {
            let Some(cg) = user_app_cgroup_for_pid(c.pid, self.uid) else {
                continue;
            };
            let is_vis = c.pinned || visible_ws.is_empty() || visible_ws.contains(&c.workspace_id);
            *cg_visible.entry(cg.clone()).or_insert(false) |= is_vis;
            let entry = cg_eligible.entry(cg).or_insert(true);
            if !is_freeze_eligible(&c.class) {
                *entry = false;
            }
        }

        // A scope can lose its final window during the grace period, before it
        // ever enters states. Reopening it must start a fresh grace period.
        self.hidden_since.retain(|cg, _| cg_visible.contains_key(cg));

        // Thaw any previously managed cgroup that no longer has clients or became visible
        let tracked: Vec<PathBuf> = self.states.keys().cloned().collect();
        for cg in tracked {
            let visible = cg_visible.get(&cg).copied().unwrap_or(false);
            let eligible = cg_eligible.get(&cg).copied().unwrap_or(false);
            if visible || !eligible || !cg.exists() {
                if self.states.get(&cg).copied() != Some(NapState::Active) {
                    apply_state(&cg, self.uid, NapState::Active);
                }
                self.states.remove(&cg);
                self.hidden_since.remove(&cg);
            }
        }

        let now = Instant::now();
        let delay = match mode {
            PowerMode::SoftNap => self.soft_delay,
            PowerMode::HardFreeze => self.freeze_delay,
            PowerMode::Disabled => return None,
        };
        let desired_idle = match mode {
            PowerMode::SoftNap => NapState::SoftNapped,
            PowerMode::HardFreeze => NapState::Frozen,
            PowerMode::Disabled => NapState::Active,
        };

        let mut next_wakeup: Option<Duration> = None;
        let mut audio_pids_cache = None;

        for (cg, &visible) in &cg_visible {
            if visible || !cg_eligible.get(cg).copied().unwrap_or(false) {
                self.hidden_since.remove(cg);
                continue;
            }
            let since = *self.hidden_since.entry(cg.clone()).or_insert(now);
            let elapsed = now.saturating_duration_since(since);
            if elapsed < delay {
                let rem = delay - elapsed;
                next_wakeup = Some(match next_wakeup {
                    Some(cur) => cur.min(rem),
                    None => rem,
                });
                // Ensure we downgrade Frozen -> SoftNapped immediately if user switched profile
                if mode == PowerMode::SoftNap && self.states.get(cg).copied() == Some(NapState::Frozen) {
                    apply_state(cg, self.uid, NapState::SoftNapped);
                    self.states.insert(cg.clone(), NapState::SoftNapped);
                }
                continue;
            }

            if self.states.get(cg).copied() == Some(desired_idle) {
                continue;
            }

            let audio = audio_pids_cache.get_or_insert_with(active_audio_pids);
            if audio.as_ref().is_none_or(|pids| cgroup_contains_any_pid(cg, pids)) {
                if self.states.remove(cg).is_some() {
                    apply_state(cg, self.uid, NapState::Active);
                }
                // Retry only after another grace period, never on every compositor event.
                self.hidden_since.insert(cg.clone(), now);
                next_wakeup = Some(next_wakeup.map_or(delay, |t| t.min(delay)));
                continue;
            }
            if desired_idle == NapState::Frozen {
                // Suppress Hyprland's ANR dialog before freezing so missed Wayland pings don't
                // trigger false-positive "Application Not Responding" popups.
                self.suppress_anr_if_needed(sock_dir);
            }

            apply_state(cg, self.uid, desired_idle);
            self.states.insert(cg.clone(), desired_idle);
        }

        if !self.has_frozen() {
            self.restore_anr_if_needed(Some(sock_dir));
        }

        next_wakeup
    }
}

fn is_relevant_hypr_event(line: &str) -> bool {
    line.starts_with("workspace>>")
        || line.starts_with("workspacev2>>")
        || line.starts_with("monitoradded>>")
        || line.starts_with("monitoraddedv2>>")
        || line.starts_with("monitorremoved>>")
        || line.starts_with("monitorremovedv2>>")
        || line.starts_with("moveworkspace>>")
        || line.starts_with("moveworkspacev2>>")
        || line.starts_with("focusedmon>>")
        || line.starts_with("focusedmonv2>>")
        || line.starts_with("activewindowv2>>")
        || line.starts_with("openwindow>>")
        || line.starts_with("closewindow>>")
        || line.starts_with("movewindow>>")
        || line.starts_with("movewindowv2>>")
        || line.starts_with("pin>>")
        || line.starts_with("activespecialv2>>")
        || line.starts_with("activespecial>>")
        || line.starts_with("configreloaded>>")
}

fn main() {
    if env::args().skip(1).any(|a| a == "--version" || a == "-V") {
        println!("omarchnix-app-napd 0.1.0 ({})", env::consts::ARCH);
        return;
    }

    let (mut wake, writer) = UnixStream::pair().expect("signal socket");
    writer.set_nonblocking(true).expect("nonblocking signal socket");
    SIGNAL_FD.store(writer.as_raw_fd(), Ordering::Relaxed);
    unsafe {
        signal(SIGTERM, on_stop as *const () as usize);
        signal(SIGINT, on_stop as *const () as usize);
        signal(SIGUSR1, on_reload as *const () as usize);
    }

    let uid = unsafe { getuid() };
    let soft_secs = env::var("OMARCHNIX_APPNAP_SOFT_SECS")
        .ok()
        .and_then(|v| v.parse::<u64>().ok())
        .unwrap_or(120);
    let freeze_secs = env::var("OMARCHNIX_APPNAP_FREEZE_SECS")
        .ok()
        .and_then(|v| v.parse::<u64>().ok())
        .unwrap_or(30);

    let mut ctrl = AppNapController::new(uid, soft_secs, freeze_secs);
    let mut last_sock_dir: Option<PathBuf> = None;

    while !STOP_FLAG.load(Ordering::SeqCst) {
        let Some(sock_dir) = hypr_socket_dir() else {
            std::thread::sleep(Duration::from_secs(3));
            continue;
        };
        let Ok(ev_stream) = UnixStream::connect(sock_dir.join(".socket2.sock")) else {
            std::thread::sleep(Duration::from_secs(3));
            continue;
        };
        last_sock_dir = Some(sock_dir.clone());

        let mut deadline = ctrl.reconcile(&sock_dir).map(|d| Instant::now() + d);
        ev_stream.set_nonblocking(true).expect("nonblocking event socket");
        let mut reader = BufReader::new(ev_stream);
        let mut line = String::new();

        while !STOP_FLAG.load(Ordering::SeqCst) {
            let mut fds = [
                PollFd { fd: reader.get_ref().as_raw_fd(), events: 1, revents: 0 },
                PollFd { fd: wake.as_raw_fd(), events: 1, revents: 0 },
            ];
            let timeout = deadline.map_or(-1, |t| {
                t.saturating_duration_since(Instant::now()).as_millis().min(i32::MAX as u128) as i32
            });
            let ready = unsafe { poll(fds.as_mut_ptr(), fds.len(), timeout) };
            if ready < 0 {
                if std::io::Error::last_os_error().kind() == std::io::ErrorKind::Interrupted {
                    continue;
                }
                break;
            }
            let mut refresh = ready == 0;
            if fds[1].revents != 0 {
                let _ = wake.read(&mut [0; 128]);
                refresh = true;
            }
            if fds[0].revents != 0 {
                let mut disconnected = false;
                loop {
                    match reader.read_line(&mut line) {
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                        Err(_) | Ok(0) => {
                            disconnected = true;
                            break;
                        }
                        Ok(_) => {
                            if line.starts_with("configreloaded>>") {
                                ctrl.on_hypr_config_reload(&sock_dir);
                            }
                            refresh |= is_relevant_hypr_event(&line);
                            line.clear();
                        }
                    }
                }
                if disconnected {
                    break;
                }
            }
            if refresh && !STOP_FLAG.load(Ordering::SeqCst) {
                deadline = ctrl.reconcile(&sock_dir).map(|d| Instant::now() + d);
            }
        }
        ctrl.thaw_all(Some(&sock_dir));
    }

    ctrl.thaw_all(last_sock_dir.as_deref());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pinned_special_and_audio_are_protected() {
        let ids = parse_visible_workspaces(r#"[{"activeWorkspace":{"id":4},"specialWorkspace":{"id":-99}}]"#);
        assert!(ids.contains(&4) && ids.contains(&-99));
        assert!(parse_client_object(r#"{"pid":7,"workspace":{"id":4},"pinned":true}"#).unwrap().pinned);
        assert!(is_relevant_hypr_event("pin>>0x123,1"));
        let pids = audio_nodes(r#"{"type": "PipeWire:Interface:Node","state": "running","application.process.id": "123"}"#);
        assert!(pids.contains(&123));
    }

    #[test]
    fn reload_before_wait_wakes_the_event_loop() {
        let (mut wake, writer) = UnixStream::pair().unwrap();
        writer.set_nonblocking(true).unwrap();
        SIGNAL_FD.store(writer.as_raw_fd(), Ordering::Relaxed);
        on_reload(SIGUSR1);
        let mut fd = PollFd { fd: wake.as_raw_fd(), events: 1, revents: 0 };
        assert_eq!(unsafe { poll(&mut fd, 1, 100) }, 1);
        assert_eq!(wake.read(&mut [0; 1]).unwrap(), 1);
        SIGNAL_FD.store(-1, Ordering::Relaxed);
    }

    #[test]
    fn parses_monitors_and_clients() {
        let mons = r#"[{"id":0,"name":"eDP-1","activeWorkspace":{"id":2,"name":"2"}}]"#;
        let vis = parse_visible_workspaces(mons);
        assert!(vis.contains(&2));
        assert!(!vis.contains(&1));

        let clients = r#"[
          {"address":"0x1","workspace":{"id":1,"name":"1"},"class":"helium","pid":1234},
          {"address":"0x2","workspace":{"id":2,"name":"2"},"class":"com.mitchellh.ghostty","pid":5678}
        ]"#;
        let parsed = parse_clients(clients);
        assert_eq!(parsed.len(), 2);
        assert_eq!(parsed[0].pid, 1234);
        assert_eq!(parsed[0].class, "helium");
        assert_eq!(parsed[0].workspace_id, 1);
        assert_eq!(parsed[1].pid, 5678);
        assert_eq!(parsed[1].workspace_id, 2);
    }

    #[test]
    fn whitelist_and_eligibility_are_safe() {
        assert!(is_whitelisted("com.mitchellh.ghostty"));
        assert!(is_whitelisted("orb-desktop"));
        assert!(is_whitelisted("scribe"));
        assert!(is_whitelisted("scribe-shell"));
        assert!(is_whitelisted("folio-photos"));
        assert!(is_whitelisted("fuji-bridge"));
        assert!(is_whitelisted("relay"));
        assert!(!is_freeze_eligible("com.mitchellh.ghostty"));
        assert!(!is_freeze_eligible("orb-desktop"));
        assert!(!is_freeze_eligible("folio-photos"));
        assert!(!is_freeze_eligible("fuji-bridge"));
        assert!(!is_freeze_eligible("flea"));
        assert!(is_freeze_eligible("helium"));
        assert!(is_freeze_eligible("claude-desktop"));
        assert!(is_freeze_eligible("vesktop"));
        assert!(is_freeze_eligible("Cursor"));
    }

    #[test]
    fn monitor_topology_changes_refresh_visibility() {
        for event in ["monitoradded", "monitoraddedv2", "monitorremoved",
                      "monitorremovedv2", "moveworkspace", "moveworkspacev2"] {
            assert!(is_relevant_hypr_event(&format!("{event}>>1,DP-1")));
        }
        assert!(!is_relevant_hypr_event("windowtitle>>workspace"));
    }

    #[test]
    fn parses_anr_option_and_config_reload_event() {
        assert_eq!(
            parse_anr_enabled(r#"{"option": "misc:enable_anr_dialog", "bool": true, "set": false }"#),
            Some(true)
        );
        assert_eq!(
            parse_anr_enabled(r#"{"option":"misc:enable_anr_dialog","bool":false,"set":true}"#),
            Some(false)
        );
        assert_eq!(parse_anr_enabled(r#"{"option":"misc:enable_anr_dialog"}"#), None);
        assert!(is_relevant_hypr_event("configreloaded>>\n"));
    }
}
