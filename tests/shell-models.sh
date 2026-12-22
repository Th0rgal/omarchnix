#!/usr/bin/env bash
# Run upstream model tests against the actual patched package.
set -euo pipefail
share=$(realpath "$1")
suite=$(realpath "$2/test/shell.d")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
export HOME=$tmp
mkdir test
cp -r "$suite" test/
chmod -R u+w test
ln -s "$share/shell" shell
ln -s "$share/bin" bin
test ! -e shell/plugins/agents
test -d "$share/model-icons"
! compgen -G 'bin/omarchy-agent-usage-*' >/dev/null || exit 1
node test/shell.d/notifications/logic.cjs
for name in audio media monitor network battery power; do
  # Only the pure model block, without the host-specific Arch fixtures.
  src="test/shell.d/$name-test.sh"
  grep -q '^run_node_test ' "$src"
  sed -n '1,/^JS$/p' "$src" >test/shell.d/model.sh
  grep -q '^JS$' test/shell.d/model.sh
  bash test/shell.d/model.sh
done
# Exercise macsmc through a temporary sysfs tree, never the host battery.
export OMARCHY_POWER_SUPPLY_PATH="$tmp/supply" OMARCHY_BATTERY_STATE_DIR="$tmp/state"
export OMARCHY_DAILY_CHARGE_LIMIT_FILE="$tmp/daily"
mkdir -p supply/macsmc-battery
file=supply/macsmc-battery/charge_control_end_threshold
echo 90 >daily
echo 90 >"$file"
ln -s "$(type -P true)" omarchy-shell
export PATH="$tmp:$tmp/bin:$PATH"
[[ $(omarchy-battery-limit status) == on ]]
omarchy-battery-limit once
[[ $(cat "$file") == 100 && $(omarchy-battery-limit status) == once ]]
omarchy-battery-limit on
[[ $(cat "$file") == 90 && $(omarchy-battery-limit status) == on ]]
omarchy-battery-limit off
[[ $(cat "$file") == 100 && $(omarchy-battery-limit status) == off ]]
echo 'ok - macsmc daily limit and top-up'
