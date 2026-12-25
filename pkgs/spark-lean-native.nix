{
  lib,
  stdenv,
  src,
  fetchurl,
  fetchFromGitHub,
  autoPatchelfHook,
  zstd,
  git,
  clang,
  lld,
  makeWrapper,
  bash,
  binutils,
  coreutils,
}:
let
  version = "4.36.0";
  sys = fetchFromGitHub {
    owner = "Th0rgal";
    repo = "lean-sys";
    rev = "077775ba387f1eeb2976cb8763b4633b8d5ce313";
    hash = "sha256-ZR9yVxTaImW0z7NzlRPrNLlNiOZF77u6q76A7CBka70=";
  };
  lean = stdenv.mkDerivation {
    pname = "lean4-bin";
    inherit version;
    src = fetchurl {
      url = "https://github.com/leanprover/lean4/releases/download/v${version}/lean-${version}-linux_aarch64.tar.zst";
      sha256 = "35471998152191ef809418ce5bf61f8fc5f209e5e3be05b48bdc4949fdb3e726";
    };
    nativeBuildInputs = [
      autoPatchelfHook
      zstd
    ];
    buildInputs = [ stdenv.cc.cc.lib ];
    dontUnpack = true;
    installPhase = ''
      mkdir -p "$out"
      tar --zstd -xf "$src" --strip-components=1 -C "$out"
    '';
  };
in
stdenv.mkDerivation {
  pname = "lean-native";
  version = src.shortRev;
  inherit src;
  nativeBuildInputs = [
    lean
    git
    clang
    lld
    makeWrapper
  ];
  buildPhase = ''
    export HOME="$TMPDIR"
    export LEAN_AR="${stdenv.cc.bintools}/bin/ar"
    export CC="${stdenv.cc}/bin/cc"
    export LEAN_CC="$CC"
    export LEAN_NUM_THREADS=2
    test "$(cat lean-toolchain)" = "leanprover/lean4:v${version}"
    grep -q '${sys.rev}' lakefile.lean
    sed -i '/^require «lean-sys» from git/{N;s|.*|require «lean-sys» from "./vendor/lean-sys"|;}' lakefile.lean
    mkdir vendor
    cp -R ${sys} vendor/lean-sys
    chmod -R u+w vendor
    rm lake-manifest.json
    lake update
    lake build lean-native
  '';
  installPhase = ''
    mkdir -p "$out/bin" "$out/lib"
    cp .lake/build/bin/lean-native "$out/bin/"
    cp -r .lake/build/lib/lean "$out/lib/"
    cp -r vendor/lean-sys/.lake/build/lib/lean/. "$out/lib/lean/"
    mkdir -p "$out/share/lean-native"
    cp -r runtime "$out/share/lean-native/"
    # The release clang assumes /usr/include. Give the driver its Lean
    # headers and libraries but let it resolve clang via the Nix wrapper.
    mkdir "$out/share/lean-native/sysroot"
    ln -s ${lean}/{lib,include} "$out/share/lean-native/sysroot/"
    wrapProgram "$out/bin/lean-native" \
      --set LEAN_NATIVE_RUNTIME_DIR "$out/share/lean-native/runtime" \
      --set LEAN_SYSROOT "$out/share/lean-native/sysroot" --prefix LEAN_PATH : "$out/lib/lean" \
      --prefix PATH : ${
        lib.makeBinPath [
          clang
          lld
          bash
          binutils
          coreutils
          lean
        ]
      } \
      --prefix LD_LIBRARY_PATH : "${lean}/lib/lean:${lean}/lib"
  '';
  doInstallCheck = true;
  installCheckPhase = ''
    # A version check cannot detect a missing runtime or broken hybrid link.
    cd "$TMPDIR"
    "$out/bin/lean-native" self-test
  '';
  meta.platforms = [ "aarch64-linux" ];
}
