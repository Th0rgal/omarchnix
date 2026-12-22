{
  stdenv,
  sqlite,
  python3,
  makeWrapper,
  lib,
  xdg-utils,
}:
stdenv.mkDerivation {
  pname = "m2air-power";
  version = "1.0";
  src = ./.;
  buildInputs = [ sqlite ];
  nativeBuildInputs = [
    makeWrapper
    python3
  ];
  buildPhase = ''
    $CC -std=gnu11 -Wall -Wextra -O2 collector.c -lsqlite3 -lm -o m2air-telemetry
  '';
  doCheck = true;
  checkPhase = ''
    export HOME="$TMPDIR"
    bash test-collector.sh ./m2air-telemetry
    python3 -B test-cli.py
  '';
  installPhase = ''
    install -Dm755 m2air-telemetry "$out/bin/m2air-telemetry"
    install -Dm644 cli.py "$out/libexec/m2air-power.py"
    makeWrapper ${python3}/bin/python3 "$out/bin/m2air-power" \
      --add-flags "-I $out/libexec/m2air-power.py" \
      --suffix PATH : ${lib.makeBinPath [ xdg-utils ]}
  '';
  meta.platforms = lib.platforms.linux;
}
