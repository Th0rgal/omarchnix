#!/usr/bin/env bash
# orb-dev: fast local Orb UI/desktop iteration outside NixOS rebuilds.
#
# Modeled on orb/scripts/orb_desktop_dev.sh, but with no Nix evaluation: it builds
# the UI with `pnpm build` from a local Orb checkout into ~/.local/opt/orb-dev and
# launches the packaged `orb` shell against that UI root. Native Lean binaries are
# built through the persistent TURBO_LEAN_HOME content-addressed cache, so repeat
# builds only recompile what changed.
#
#   orb-dev                 build UI (if stale) and launch   (same as `orb-dev run`)
#   orb-dev build [--force] pnpm build -> $ORB_DEV_PREFIX/share/orb (atomic swap)
#   orb-dev run [args...]   launch the desktop shell on the staged UI (no build)
#   orb-dev hmr [args...]   Vite HMR dev server + shell (delegates to `orb dev`)
#   orb-dev bins            build orb-desktop-native via build_orb_bins.sh + turbo-lean CAS
#   orb-dev status          show resolved paths and staged build info
#
# Environment:
#   ORB_DEV_DIR      Orb checkout            (default ~/work/orb)
#   ORB_DEV_PREFIX   staging prefix          (default ~/.local/opt/orb-dev)
#   ORB_BIN          packaged shell wrapper  (default `orb` from PATH)
#   TURBO_LEAN_HOME  persistent turbo-lean CAS (default ~/.cache/orb-dev/turbo-lean)
set -euo pipefail

ORB_DEV_DIR="${ORB_DEV_DIR:-$HOME/work/orb}"
ORB_DEV_PREFIX="${ORB_DEV_PREFIX:-$HOME/.local/opt/orb-dev}"
ORB_BIN="${ORB_BIN:-orb}"
export TURBO_LEAN_HOME="${TURBO_LEAN_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/orb-dev/turbo-lean}"

UI_DIR="$ORB_DEV_DIR/orb"
UI_OUT="$ORB_DEV_PREFIX/share/orb"
STAMP="$ORB_DEV_PREFIX/.build-stamp"

die() { echo "orb-dev: $*" >&2; exit 1; }

need_checkout() {
  [[ -f "$UI_DIR/package.json" ]] || die "no Orb checkout at $ORB_DEV_DIR (set ORB_DEV_DIR)"
}

git_rev() {
  git -C "$ORB_DEV_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown
}

# Fingerprint of everything that affects the UI bundle: HEAD plus uncommitted changes.
ui_fingerprint() {
  {
    git -C "$ORB_DEV_DIR" rev-parse HEAD 2>/dev/null || true
    git -C "$ORB_DEV_DIR" diff HEAD -- orb 2>/dev/null || true
    git -C "$ORB_DEV_DIR" ls-files --others --exclude-standard -- orb 2>/dev/null |
      while IFS= read -r f; do printf '%s\n' "$f"; cat "$ORB_DEV_DIR/$f" 2>/dev/null || true; done
  } | sha256sum | cut -d' ' -f1
}

cmd_build() {
  local force=0
  [[ "${1:-}" == "--force" ]] && force=1
  need_checkout
  local fp
  fp="$(ui_fingerprint)"
  if [[ "$force" == 0 && -f "$UI_OUT/index.html" && -f "$STAMP" && "$(cat "$STAMP")" == "$fp" ]]; then
    echo "orb-dev: UI up to date ($(git_rev))"
    return 0
  fi
  (
    cd "$UI_DIR"
    if [[ ! -d node_modules || pnpm-lock.yaml -nt node_modules ]]; then
      pnpm install --frozen-lockfile
    fi
    pnpm build
  )
  [[ -f "$UI_DIR/dist/index.html" ]] || die "pnpm build produced no dist/index.html"
  mkdir -p "$ORB_DEV_PREFIX/share"
  # Stage beside the target, then swap, so a running shell never sees a half-copied tree.
  local tmp
  tmp="$(mktemp -d "$ORB_DEV_PREFIX/share/.orb.XXXXXX")"
  cp -r "$UI_DIR/dist/." "$tmp/"
  rm -rf "$UI_OUT.old"
  [[ -e "$UI_OUT" ]] && mv "$UI_OUT" "$UI_OUT.old"
  mv "$tmp" "$UI_OUT"
  rm -rf "$UI_OUT.old"
  printf '%s\n' "$fp" > "$STAMP"
  echo "orb-dev: staged UI $(git_rev) -> $UI_OUT"
}

cmd_run() {
  [[ -f "$UI_OUT/index.html" ]] || die "nothing staged at $UI_OUT; run \`orb-dev build\`"
  command -v "$ORB_BIN" >/dev/null 2>&1 || die "shell binary '$ORB_BIN' not found (set ORB_BIN)"
  # The packaged wrapper hard-sets ORB_UI_ROOT, but the shell reads ORB_DIST_DIR first.
  ORB_DIST_DIR="$UI_OUT" exec "$ORB_BIN" "$@"
}

cmd_hmr() {
  need_checkout
  ORB_DEV_DIR="$ORB_DEV_DIR" exec "$ORB_BIN" dev "$@"
}

cmd_bins() {
  need_checkout
  mkdir -p "$TURBO_LEAN_HOME" "$ORB_DEV_PREFIX/bin"
  echo "orb-dev: turbo-lean CAS at $TURBO_LEAN_HOME"
  (cd "$ORB_DEV_DIR" && ./scripts/build_orb_bins.sh --only orb-desktop-native --out-dir "$ORB_DEV_PREFIX/bin")
}

cmd_status() {
  echo "checkout : $ORB_DEV_DIR ($( [[ -d $ORB_DEV_DIR/.git ]] && git_rev || echo missing ))"
  echo "prefix   : $ORB_DEV_PREFIX"
  echo "ui       : $( [[ -f $UI_OUT/index.html ]] && echo staged || echo not-staged )"
  echo "cas      : $TURBO_LEAN_HOME"
  echo "shell    : $(command -v "$ORB_BIN" || echo "$ORB_BIN (not found)")"
}

case "${1:-}" in
  "") cmd_build; cmd_run ;;
  build) shift; cmd_build "$@" ;;
  run) shift; cmd_run "$@" ;;
  hmr) shift; cmd_hmr "$@" ;;
  bins) shift; cmd_bins ;;
  status) cmd_status ;;
  -h|--help|help) sed -n '2,23p' "$0" | sed 's/^# \{0,1\}//' ;;
  *) die "unknown command '$1' (build|run|hmr|bins|status)" ;;
esac
