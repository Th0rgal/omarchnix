{
  lib,
  pkgs,
}:
pkgs.runCommandCC "omarchnix-app-napd"
  {
    nativeBuildInputs = [ pkgs.rustc ];
    meta = {
      description = "Event-driven Linux App Nap daemon for Hyprland + systemd cgroup v2";
      license = lib.licenses.mit;
      mainProgram = "omarchnix-app-napd";
      platforms = lib.platforms.linux;
    };
  }
  ''
    mkdir -p "$out/bin"
    rustc --edition 2021 -O -C strip=symbols \
      "${./app-nap/omarchnix-app-napd.rs}" \
      -o "$out/bin/omarchnix-app-napd"
  ''
