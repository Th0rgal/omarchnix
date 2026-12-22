#!/usr/bin/env bash
# Run with sway, quickshell, dbus, inotify-tools and coreutils on PATH.
set -euo pipefail
pkg=$(realpath "${1:?pass the built omarchy-shell package}")
tmp=$(mktemp -d)
trap 'rc=$?; if (( rc )); then tail -40 "$tmp/out"; fi; rm -rf "$tmp"' EXIT
ln -s "$(type -P false)" "$tmp/secret-tool"
ln -s "$(type -P true)" "$tmp/omarchy-orb-agent"
dbus_bin=$(realpath "$(command -v dbus-run-session)")
env -i HOME="$tmp" XDG_RUNTIME_DIR="$tmp" PATH="$tmp:$pkg/bin:$PATH" \
  DBUS_SYSTEM_BUS_ADDRESS="unix:path=$tmp/no-bus" OMARCHY_PATH="$(realpath "$pkg/share/omarchy")" \
  WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 \
  QT_QUICK_BACKEND=software QS_DISABLE_CRASH_HANDLER=1 dbus-run-session --config-file="${dbus_bin%/bin/*}/share/dbus-1/session.conf" -- bash -eu <<'PROBE'
echo "output HEADLESS-1 resolution 1600x1000" >"$HOME/config"
sway -c "$HOME/config" >"$HOME/server" 2>&1 & compositor=$!
trap 'kill "$compositor" 2>/dev/null || true' EXIT
for i in {1..100}; do [[ -S "$HOME/wayland-1" ]] && break; sleep .05; done
[[ -S "$HOME/wayland-1" ]] || { cat "$HOME/server"; exit 1; }
export WAYLAND_DISPLAY=wayland-1
start=$(date +%s%N)
: >"$HOME/out"
quickshell -n -p "$OMARCHY_PATH/shell" >"$HOME/out" 2>&1 & pid=$!
trap 'kill "$pid" "$compositor" 2>/dev/null || true' EXIT
for i in {1..400}; do grep -q 'Configuration Loaded' "$HOME/out" && break; sleep .025; done
grep -q 'Configuration Loaded' "$HOME/out" || { tail -50 "$HOME/out"; exit 1; }
echo startup_ms=$((($(date +%s%N)-start)/1000000))
sleep 3
ticks() { awk '{print $14+$15}' "/proc/$pid/stat"; }
before=$(ticks)
sleep 10
echo cpu_ticks_10s=$(($(ticks)-before))
grep VmRSS "/proc/$pid/status"
shell() { "$OMARCHY_PATH/bin/omarchy-shell" "$@"; }
[[ $(shell shell ping) == ok ]]
[[ $(shell notifications ping) == ok ]]
[[ $(shell notifications approvalsAllowed) == yes ]]
items='[{"id":"probe","kind":"needs_you","question":"Test notification"}]'
[[ $(shell notifications syncApprovals "$items") == ok ]]
[[ $(shell notifications syncApprovals "$items") == ok ]]
sleep .5
[[ $(shell notifications count) == 1 ]]
shell notifications notify "Test one" "Message" normal
shell notifications notify "Test two" "Message" normal
sleep .5
[[ $(shell notifications count) == 3 ]]
shell notifications dismissAll
[[ $(shell notifications count) == 1 ]]
shell notifications syncApprovals '[]'
[[ $(shell notifications count) == 0 ]]
if grep -Ei 'plugin load failed|failed to load configuration|ReferenceError|TypeError|is not a type' "$HOME/out"; then exit 1; fi
PROBE
