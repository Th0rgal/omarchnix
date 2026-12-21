{
  lib,
  pkgs,
}:
pkgs.runCommandCC "omarchnix-touchid-monitor"
  {
    nativeBuildInputs = [ pkgs.pkg-config ];
    buildInputs = [
      pkgs.glib
      pkgs.json-glib
    ];
    meta = {
      description = "Native GIO D-Bus subscriber for net.reactivated.Fprint Touch ID prompts";
      license = lib.licenses.mit;
      mainProgram = "touchid-monitor";
      platforms = lib.platforms.linux;
    };
  }
  ''
    mkdir -p "$out/bin"
    $CC -O2 -Wall -Wextra \
      "${./plugins/touchid/touchid-monitor.c}" \
      $(pkg-config --cflags --libs gio-2.0 gio-unix-2.0 json-glib-1.0) \
      -o "$out/bin/touchid-monitor"
  ''
