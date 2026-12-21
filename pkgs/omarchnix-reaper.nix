{
  lib,
  pkgs,
}:
pkgs.runCommand "omarchnix-reaper"
  {
    meta = {
      description = "Hyprland-aware ghost-app reaper, clipboard-images LRU pruner, and Quickshell memory watchdog";
      license = lib.licenses.mit;
      mainProgram = "omarchnix-reaper";
      platforms = lib.platforms.linux;
    };
  }
  ''
    mkdir -p "$out/bin"
    cp "${./omarchnix-reaper/omarchnix-reaper.py}" "$out/bin/omarchnix-reaper"
    substituteInPlace "$out/bin/omarchnix-reaper" \
      --replace-fail '#!/usr/bin/env python3' '#!${pkgs.python3}/bin/python3'
    chmod +x "$out/bin/omarchnix-reaper"
  ''
