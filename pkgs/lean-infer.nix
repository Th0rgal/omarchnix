{
  lib,
  stdenv,
  fetchurl,
  fetchFromGitHub,
  autoPatchelfHook,
  clang,
  glslang,
  llvmPackages,
  gnutar,
  lld,
  python3,
  vulkan-headers,
  zstd,
  withHexagon ? true,
}:
let
  version = "0.1.0-727365e";

  # Pinned to lfglabs-dev/lean-infer (resident unified-memory Vulkan + lazy-load/idle-unload + mobile /health + mixed HQ2/3).
  src = fetchFromGitHub {
    owner = "lfglabs-dev";
    repo = "lean-infer";
    rev = "727365e64e7b7d4c5fcbd96bd4931b8eb16a56e3";
    hash = "sha256-ZoXev1XqYkHyZgANFvT3VuO+NWlPIUqfr3omotpn7rs=";
  };

  # Require revs from lakefile.lean / lake-manifest.json at that commit
  # (also pinned in wt/w2-spec/lakefile.lean).
  leanSysSrc = fetchFromGitHub {
    owner = "Th0rgal";
    repo = "lean-sys";
    rev = "077775ba387f1eeb2976cb8763b4633b8d5ce313";
    hash = "sha256-ZR9yVxTaImW0z7NzlRPrNLlNiOZF77u6q76A7CBka70=";
  };

  leanNativeSrc = fetchFromGitHub {
    owner = "Th0rgal";
    repo = "lean-native";
    rev = "6a5159a4c3d9dae8f3fe15fe5afdb06c58863f23";
    hash = "sha256-j0j+/X8Du3LZmPdJQxxoTjPFxZWva+zdQ5B2WNHy1Ns=";
  };

  # lean-infer lean-toolchain: leanprover/lean4:v4.37.1
  leanVersion = "4.37.1";
  leanArchiveSpec =
    {
      x86_64-linux = {
        artifact = "lean-${leanVersion}-linux.tar.zst";
        sha256 = "dd354d8f12414de3ca9c53290c70c38f4272bd6d6c9b659da24fd3438873bea1";
      };
      aarch64-linux = {
        artifact = "lean-${leanVersion}-linux_aarch64.tar.zst";
        sha256 = "58a922df91f3ffb084639f0cacc2cf370716c520a41d26c2a4da7e22fc31078f";
      };
    }
    .${stdenv.hostPlatform.system}
      or (throw "Unsupported system for Lean ${leanVersion}: ${stdenv.hostPlatform.system}");

  leanToolchain = stdenv.mkDerivation {
    pname = "lean4-bin";
    version = leanVersion;
    src = fetchurl {
      url = "https://github.com/leanprover/lean4/releases/download/v${leanVersion}/${leanArchiveSpec.artifact}";
      inherit (leanArchiveSpec) sha256;
    };
    nativeBuildInputs = [
      gnutar
      zstd
      autoPatchelfHook
    ];
    buildInputs = [ stdenv.cc.cc.lib ];
    dontConfigure = true;
    dontBuild = true;
    dontUnpack = true;
    installPhase = ''
      runHook preInstall
      mkdir -p "$out"
      tar --zstd -xf "$src" --strip-components=1 -C "$out"
      test -x "$out/bin/lean"
      test -x "$out/bin/lake"
      runHook postInstall
    '';
  };

  bins = [
    "linfer"
    "linfer-serve"
    "linfer-pack"
    "linfer-cpu-test"
    "linfer-host-test"
  ];
in
stdenv.mkDerivation {
  pname = "lean-infer";
  inherit version src;

  nativeBuildInputs = [
    leanToolchain
    stdenv.cc
    clang
    glslang
    lld
    python3
    zstd
    autoPatchelfHook
  ];

  buildInputs = [
    stdenv.cc.cc.lib
    vulkan-headers
  ];

  dontConfigure = true;

  buildPhase = ''
    runHook preBuild

    export HOME="$TMPDIR/home"
    mkdir -p "$HOME"
    # stdenv.cc's bin/cc must win: lakefile.lean's linfer_host_shim_o target invokes "cc".
    export PATH="${stdenv.cc}/bin:${clang}/bin:${lld}/bin:${leanToolchain}/bin:$PATH"
    export LEAN_BIN_DIR="${leanToolchain}/bin"
    export CC="${stdenv.cc}/bin/cc"
    export LEAN_CC="${stdenv.cc}/bin/cc"
    # autoPatchelf breaks the bundled x86_64 llvm-ar (it segfaults), so archive with binutils.
    export LEAN_AR="${stdenv.cc.bintools}/bin/ar"
    export LEAN_NUM_THREADS=1

    rm -rf vendor
    mkdir -p vendor
    cp -R ${leanSysSrc} vendor/lean-sys
    cp -R ${leanNativeSrc} vendor/lean-native
    chmod -R u+w vendor

    python3 - <<'PY'
    import json
    import pathlib
    import re

    root = pathlib.Path(".")

    def rewrite_require(path, pattern, replacement):
        text = path.read_text()
        text, count = re.subn(pattern, replacement, text, count=1, flags=re.DOTALL)
        assert count == 1, f"expected exactly one match of {pattern!r} in {path}, got {count}"
        path.write_text(text)

    rewrite_require(
        root / "lakefile.lean",
        r'require\s+«lean-sys»\s+from\s+git\s+"[^"]+"\s*@\s*"[^"]+"',
        'require «lean-sys» from "vendor/lean-sys"',
    )
    rewrite_require(
        root / "lakefile.lean",
        r'require\s+«lean-native»\s+from\s+git\s+"[^"]+"\s*@\s*"[^"]+"',
        'require «lean-native» from "vendor/lean-native"',
    )
    rewrite_require(
        root / "vendor/lean-native/lakefile.lean",
        r'require\s+«lean-sys»\s+from\s+git\s+"[^"]+"\s*@\s*"[^"]+"',
        'require «lean-sys» from "../lean-sys"',
    )

    def path_entry(entry, directory):
        return {
            "type": "path",
            "scope": entry.get("scope", ""),
            "name": entry["name"],
            "manifestFile": entry.get("manifestFile", "lake-manifest.json"),
            "inherited": entry.get("inherited", False),
            "dir": directory,
            "copy": False,
            "configFile": entry.get("configFile", "lakefile.lean"),
        }

    infer_manifest = root / "lake-manifest.json"
    data = json.loads(infer_manifest.read_text())
    rewritten = []
    for entry in data.get("packages", []):
        name = entry.get("name")
        if name in ("«lean-native»", "lean-native"):
            rewritten.append(path_entry(entry, "vendor/lean-native"))
        elif name in ("«lean-sys»", "lean-sys"):
            rewritten.append(path_entry(entry, "vendor/lean-sys"))
        else:
            rewritten.append(entry)
    data["packages"] = rewritten
    infer_manifest.write_text(json.dumps(data, indent=1) + "\n")

    native_manifest = root / "vendor/lean-native/lake-manifest.json"
    native = json.loads(native_manifest.read_text())
    native_pkgs = []
    for entry in native.get("packages", []):
        if entry.get("name") in ("«lean-sys»", "lean-sys"):
            native_pkgs.append(path_entry(entry, "../lean-sys"))
        else:
            native_pkgs.append(entry)
    native["packages"] = native_pkgs
    native_manifest.write_text(json.dumps(native, indent=1) + "\n")

    for manifest_path in (
        root / "lake-manifest.json",
        root / "vendor/lean-native/lake-manifest.json",
        root / "vendor/lean-sys/lake-manifest.json",
    ):
        if not manifest_path.is_file():
            continue
        manifest = json.loads(manifest_path.read_text())
        git_left = [
            entry.get("name")
            for entry in manifest.get("packages", [])
            if entry.get("type") == "git"
        ]
        assert git_left == [], f"{manifest_path} still has git packages: {git_left}"
    PY

    GLSLANG=${glslang}/bin/glslangValidator python3 -B vulkan/embed.py .lake/build/vulkan

    lake build -KlinferVulkan=1 LeanInfer LeanInferCpu LeanInferPacker LeanInferHost \
      linfer linfer-serve linfer-pack linfer-cpu-test linfer-host-test ${lib.optionalString withHexagon "linfer-hexagon-emit"}

    ${lib.optionalString withHexagon ''
      CLANG=${llvmPackages.clang-unwrapped}/bin/clang LLD=${llvmPackages.lld}/bin/ld.lld \
        bash scripts/build-cdsp.sh
      readelf -h .lake/build/cdsp/liblinfer_cdsp_skel.so | grep -Eq 'Flags: +0x79'
      readelf -l .lake/build/cdsp/linfer-cdsp-bionic | grep -F '/system/bin/linker64'
      test "$(readelf -d .lake/build/cdsp/linfer-cdsp-bionic | grep -c NEEDED)" = 2

    ''}
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/bin"
    for bin in ${lib.concatStringsSep " " bins}; do
      install -m 0755 ".lake/build/bin/$bin" "$out/bin/$bin"
    done
    runHook postInstall
  '';

  # Keep the Android interpreter and QuRT layout intact. Neither foreign ELF
  # belongs in the host strip or autoPatchelf passes.
  preFixup = lib.optionalString withHexagon ''
    installCdsp() {
      install -Dm755 .lake/build/cdsp/linfer-cdsp-bionic "$out/libexec/linfer-cdsp-bionic"
      install -Dm644 .lake/build/cdsp/liblinfer_cdsp_skel.so "$out/lib/linfer/liblinfer_cdsp_skel.so"
    }
    postFixupHooks+=(installCdsp)
  '';

  meta = {
    description = "Lean 4 local NPU inference compiler and OpenAI-compatible host server (lean-infer)";
    mainProgram = "linfer-serve";
    platforms = [
      "x86_64-linux"
      "aarch64-linux"
    ];
  };
}
