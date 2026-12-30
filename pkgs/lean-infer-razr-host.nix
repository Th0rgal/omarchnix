{
  stdenv,
  lean-infer,
  mesa-razr-kgsl,
  vulkan-loader,
  glibc,
  patchelf,
  python3,
  gnutar,
  zstd,
}:
stdenv.mkDerivation {
  pname = "lean-infer-razr-host";
  inherit (lean-infer) version;

  dontUnpack = true;
  dontPatchELF = true;
  dontPatchShebangs = true;
  dontStrip = true;

  nativeBuildInputs = [
    patchelf
    python3
    gnutar
    zstd
  ];

  buildPhase = ''
    runHook preBuild

    BUNDLE="$TMPDIR/linfer"
    mkdir -p "$BUNDLE/bin" "$BUNDLE/lib/linfer" "$BUNDLE/libexec" "$BUNDLE/share/vulkan/icd.d"

    install -m 0755 "${lean-infer}/bin/linfer-serve" "$BUNDLE/libexec/linfer-serve.elf"
    install -m 0755 "${lean-infer}/bin/linfer-pack" "$BUNDLE/libexec/linfer-pack.elf"
    if [ -f "${lean-infer}/libexec/linfer-cdsp-bionic" ]; then
      install -m 0755 "${lean-infer}/libexec/linfer-cdsp-bionic" "$BUNDLE/libexec/linfer-cdsp-bionic"
    fi
    if [ -f "${lean-infer}/lib/linfer/liblinfer_cdsp_skel.so" ]; then
      install -m 0644 "${lean-infer}/lib/linfer/liblinfer_cdsp_skel.so" "$BUNDLE/lib/linfer/liblinfer_cdsp_skel.so"
    fi

    # Bundle Mesa Turnip KGSL Adreno 830 Vulkan driver (required for LINFER_VULKAN_QUEUE_AHEAD=1) + Vulkan loader
    install -m 0755 "${mesa-razr-kgsl}/lib/libvulkan_freedreno.so" "$BUNDLE/lib/libvulkan_freedreno.so"
    cp -P "${vulkan-loader}/lib/"libvulkan.so* "$BUNDLE/lib/"
    for f in "$BUNDLE/lib/"libvulkan.so*; do
      if [ ! -L "$f" ]; then chmod 0755 "$f"; fi
    done

    # Copy dynamic loader (ld-linux-aarch64.so.1 / ld-linux-x86-64.so.2) and full transitive glibc/Mesa .so closure
    INTERP="$(patchelf --print-interpreter "$BUNDLE/libexec/linfer-serve.elf")"
    INTERP_NAME="$(basename "$INTERP")"
    cp -L "$INTERP" "$BUNDLE/lib/$INTERP_NAME"
    chmod 0755 "$BUNDLE/lib/$INTERP_NAME"
    ln -sf "$INTERP_NAME" "$BUNDLE/lib/ld-linux.so"

    python3 - "$BUNDLE" "${glibc}/lib" "${mesa-razr-kgsl}/lib" "${vulkan-loader}/lib" <<'PY'
    import os
    import pathlib
    import shutil
    import subprocess
    import sys

    bundle = pathlib.Path(sys.argv[1])
    extra_dirs = [pathlib.Path(p) for p in sys.argv[2:]]
    lib_dir = bundle / "lib"

    queue = [
        bundle / "libexec" / "linfer-serve.elf",
        bundle / "libexec" / "linfer-pack.elf",
        lib_dir / "libvulkan_freedreno.so",
    ] + [p for p in lib_dir.glob("libvulkan.so*") if not p.is_symlink()]

    seen = {p.name for p in lib_dir.iterdir()}

    def rpath_dirs(elf: pathlib.Path) -> list[pathlib.Path]:
        out = subprocess.check_output(["patchelf", "--print-rpath", str(elf)], text=True).strip()
        dirs = []
        for entry in out.split(":"):
            if not entry:
                continue
            resolved = entry.replace("$ORIGIN", str(elf.parent))
            p = pathlib.Path(resolved)
            if p.is_dir():
                dirs.append(p)
        return dirs

    def needed_libs(elf: pathlib.Path) -> list[str]:
        out = subprocess.check_output(["patchelf", "--print-needed", str(elf)], text=True)
        return [ln.strip() for ln in out.splitlines() if ln.strip()]

    while queue:
        cur = queue.pop(0)
        search = rpath_dirs(cur) + extra_dirs
        for soname in needed_libs(cur):
            if soname in seen:
                continue
            found = None
            for d in search:
                cand = d / soname
                if cand.exists():
                    found = cand.resolve()
                    break
            assert found is not None, f"unresolved shared library {soname} needed by {cur}"
            dst = lib_dir / soname
            shutil.copyfile(found, dst)
            os.chmod(dst, 0o755)
            seen.add(soname)
            queue.append(dst)

    # Relocate all copied libraries and host binaries to bundle-relative $ORIGIN RPATHs (zero /nix/store runtime paths)
    for elf in [bundle / "libexec" / "linfer-serve.elf", bundle / "libexec" / "linfer-pack.elf"]:
        subprocess.run(["patchelf", "--set-rpath", "$ORIGIN/../lib", str(elf)], check=True)

    for so in lib_dir.iterdir():
        if so.is_dir() or so.is_symlink():
            continue
        if so.name.startswith("ld-linux"):
            continue
        subprocess.run(["patchelf", "--set-rpath", "$ORIGIN", str(so)], check=True)
    PY

    cat > "$BUNDLE/share/vulkan/icd.d/freedreno_icd.json" <<'EOF'
    {
      "file_format_version": "1.0.0",
      "ICD": {
        "library_path": "/data/local/linfer/lib/libvulkan_freedreno.so",
        "api_version": "1.3.0"
      }
    }
    EOF

    cat > "$BUNDLE/bin/linfer-power-hook" <<'EOF'
    #!/system/bin/sh
    # Optional KGSL Adreno 830 active/idle power hint invoked by linfer-serve on wake/unload.
    MODE="''${1:-idle}"
    KGSL="/sys/class/kgsl/kgsl-3d0"
    [ -d "$KGSL" ] || exit 0
    if [ "$MODE" = "active" ]; then
      if [ -w "$KGSL/max_pwrlevel" ]; then echo 0 > "$KGSL/max_pwrlevel" 2>/dev/null || true; fi
    else
      if [ -r "$KGSL/num_pwrlevels" ] && [ -w "$KGSL/max_pwrlevel" ]; then
        echo 0 > "$KGSL/max_pwrlevel" 2>/dev/null || true
      fi
    fi
    exit 0
    EOF
    chmod 0755 "$BUNDLE/bin/linfer-power-hook"

    cat > "$BUNDLE/bin/linfer-serve" <<'EOF'
    #!/bin/sh
    SELF_DIR="$(CDPATH="" cd -- "$(dirname -- "$0")/.." && pwd -P)"
    exec "$SELF_DIR/lib/@INTERP_NAME@" --library-path "$SELF_DIR/lib" "$SELF_DIR/libexec/linfer-serve.elf" "$@"
    EOF
    substituteInPlace "$BUNDLE/bin/linfer-serve" --replace-fail "@INTERP_NAME@" "$INTERP_NAME"
    chmod 0755 "$BUNDLE/bin/linfer-serve"

    cat > "$BUNDLE/bin/linfer-pack" <<'EOF'
    #!/bin/sh
    SELF_DIR="$(CDPATH="" cd -- "$(dirname -- "$0")/.." && pwd -P)"
    exec "$SELF_DIR/lib/@INTERP_NAME@" --library-path "$SELF_DIR/lib" "$SELF_DIR/libexec/linfer-pack.elf" "$@"
    EOF
    substituteInPlace "$BUNDLE/bin/linfer-pack" --replace-fail "@INTERP_NAME@" "$INTERP_NAME"
    chmod 0755 "$BUNDLE/bin/linfer-pack"

    cat > "$BUNDLE/bin/linfer-razrd" <<'EOF'
    #!/system/bin/sh
    set -eu
    LINFER_ROOT="''${LINFER_ROOT:-/data/local/linfer}"
    if [ ! -d "$LINFER_ROOT/libexec" ]; then
      LINFER_ROOT="$(CDPATH="" cd -- "$(dirname -- "$0")/.." && pwd -P)"
    fi
    MODELS_DIR="''${LINFER_MODELS_DIR:-/data/local/models/linfer}"
    RUN_DIR="''${LINFER_RUN_DIR:-/data/local/tmp/linfer}"
    mkdir -p "$RUN_DIR" "$RUN_DIR/cache"

    THERMAL_FILE="''${LINFER_VULKAN_GUARD:-$RUN_DIR/thermal}"
    write_thermal() {
      bt=280
      if [ -r /sys/class/power_supply/battery/temp ]; then
        raw="$(cat /sys/class/power_supply/battery/temp 2>/dev/null || echo 280)"
        case "$raw" in [0-9]*) bt="$raw" ;; esac
      fi
      st=0
      if [ "$bt" -ge 465 ]; then st=3
      elif [ "$bt" -ge 450 ]; then st=2
      elif [ "$bt" -ge 430 ]; then st=1
      fi
      printf '%d %d.%d00\n' "$st" "$((bt / 10))" "$((bt % 10))" > "''${THERMAL_FILE}.tmp"
      mv "''${THERMAL_FILE}.tmp" "$THERMAL_FILE"
    }

    if [ "$THERMAL_FILE" != "off" ]; then
      write_thermal
      (
        while true; do
          sleep 5
          write_thermal || true
        done
      ) &
      GUARD_PID=$!
      trap 'kill "$GUARD_PID" 2>/dev/null || true' EXIT INT TERM
    fi

    export HOME="$RUN_DIR/cache"
    export XDG_CACHE_HOME="$RUN_DIR/cache"
    export VK_ICD_FILENAMES="$LINFER_ROOT/share/vulkan/icd.d/freedreno_icd.json"
    export LINFER_RESIDENT="''${LINFER_RESIDENT:-vulkan}"
    export LINFER_VULKAN_DRIVER="''${LINFER_VULKAN_DRIVER:-$LINFER_ROOT/lib/libvulkan_freedreno.so}"
    export LINFER_VULKAN_GUARD="$THERMAL_FILE"
    export LINFER_VULKAN_QUEUE_AHEAD="''${LINFER_VULKAN_QUEUE_AHEAD:-1}"
    export LINFER_VULKAN_PREFETCH="''${LINFER_VULKAN_PREFETCH:-1}"
    export LINFER_VULKAN_CACHE_MIB="''${LINFER_VULKAN_CACHE_MIB:-1536}"
    export LINFER_CDSP_BIONIC="''${LINFER_CDSP_BIONIC:-$LINFER_ROOT/libexec/linfer-cdsp-bionic}"
    export ADSP_LIBRARY_PATH="''${ADSP_LIBRARY_PATH:-$LINFER_ROOT/lib/linfer;/vendor/dsp/cdsp;/vendor/lib/rfsa/adsp;/vendor/dsp}"
    if [ -x "$LINFER_ROOT/bin/linfer-power-hook" ] && [ -z "''${LINFER_ACTIVE_POWER_HOOK:-}" ]; then
      SH_BIN="/system/bin/sh"
      [ -x "$SH_BIN" ] || SH_BIN="/bin/sh"
      export LINFER_ACTIVE_POWER_HOOK="$SH_BIN $LINFER_ROOT/bin/linfer-power-hook"
    fi

    if [ "$#" -gt 0 ]; then
      exec "$LINFER_ROOT/lib/@INTERP_NAME@" --library-path "$LINFER_ROOT/lib" "$LINFER_ROOT/libexec/linfer-serve.elf" "$@"
    fi

    exec "$LINFER_ROOT/lib/@INTERP_NAME@" --library-path "$LINFER_ROOT/lib" "$LINFER_ROOT/libexec/linfer-serve.elf" \
      --host "''${LINFER_HOST:-127.0.0.1}" \
      --port "''${LINFER_PORT:-8090}" \
      --served-model-name "''${LINFER_SERVED_MODEL:-qwen4-35b-a3b-heretic-v3}" \
      --model "''${LINFER_MODEL:-$MODELS_DIR/heretic-v3-razr-hq23-had64.linfer}" \
      --engram "''${LINFER_ENGRAM:-$MODELS_DIR/heretic-v3.engram}" \
      --tokenizer "''${LINFER_TOKENIZER:-$MODELS_DIR/tiktoken.model}" \
      --mtp-width "''${LINFER_MTP_WIDTH:-4}" \
      --prefix-entries "''${LINFER_PREFIX_ENTRIES:-32}" \
      --lazy-load \
      --idle-unload-sec "''${LINFER_IDLE_UNLOAD_SEC:-180}"
    EOF
    substituteInPlace "$BUNDLE/bin/linfer-razrd" --replace-fail "@INTERP_NAME@" "$INTERP_NAME"
    chmod 0755 "$BUNDLE/bin/linfer-razrd"

    # Self-test relocatable bundle via bundled dynamic linker with empty LD_LIBRARY_PATH
    env -i HOME="$TMPDIR" "$BUNDLE/lib/$INTERP_NAME" --library-path "$BUNDLE/lib" \
      "$BUNDLE/libexec/linfer-serve.elf" --self-check
    env -i HOME="$TMPDIR" "$BUNDLE/lib/$INTERP_NAME" --library-path "$BUNDLE/lib" --list \
      "$BUNDLE/lib/libvulkan_freedreno.so" | (! grep -F "not found")

    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/linfer"
    cp -a "$TMPDIR/linfer/." "$out/linfer/"
    tar --sort=name --mtime='@1' --owner=0 --group=0 --numeric-owner \
      -C "$out" -cf - linfer | zstd -19 -T0 -o "$out/linfer-razr-host.tar.zst"
    runHook postInstall
  '';

  meta = {
    description = "Relocatable Android-host /data/local/linfer bundle (linfer-serve + Turnip KGSL Adreno 830 + CDSP v79)";
    platforms = [
      "aarch64-linux"
      "x86_64-linux"
    ];
  };
}
