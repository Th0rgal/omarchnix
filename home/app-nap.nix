# Event-driven Linux "App Nap" daemon for Hyprland + systemd cgroup v2 (`omarchnix-app-napd`).
# Soft-naps hidden Electron/Chromium scopes on Balanced battery (`uclamp.max = 25%`, `weight = 10`)
# and hard-freezes (`cgroup.freeze = 1`) hidden heavy scopes in Power-Saver with <1 ms thaw on focus.
{
  config,
  lib,
  pkgs,
  osConfig ? { },
  ...
}:
let
  cfg = config.programs.omarchnix;
  aCfg = cfg.appNap;
  defaultEnable = (osConfig.omarchnix.hardware.m2air.enable or false);
  appNapPkg = pkgs.callPackage ../pkgs/app-nap.nix { };
in
{
  options.programs.omarchnix.appNap = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default = defaultEnable;
      description = ''
        Run `omarchnix-app-napd`, an event-driven Rust daemon that soft-naps hidden
        browser/Electron cgroups on Balanced battery and hard-freezes them in
        Power-Saver (`cgroup.freeze = 1`) with instant <1 ms thaw on workspace switch.
      '';
    };

    softDelaySeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 120;
      description = "Hidden workspace grace period (seconds) before Soft Nap on Balanced battery.";
    };

    freezeDelaySeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 30;
      description = "Hidden workspace grace period (seconds) before cgroup.freeze in Power-Saver.";
    };
  };

  config = lib.mkIf (cfg.enable && aCfg.enable) {
    home.packages = [ appNapPkg ];

    # Ensure systemd enables the cgroup v2 `cpu` controller down through `app.slice`
    # and `app-graphical.slice` so `cpu.uclamp.max` and `cpu.weight` exist on leaf app scopes.
    xdg.configFile."systemd/user/app.slice.d/10-app-nap-cpu.conf".text = ''
      [Slice]
      CPUAccounting=yes
    '';
    xdg.configFile."systemd/user/app-graphical.slice.d/10-app-nap-cpu.conf".text = ''
      [Slice]
      CPUAccounting=yes
    '';

    systemd.user.services.omarchnix-app-napd = {
      Unit = {
        Description = "Omarchnix Event-Driven App Nap Daemon (Hyprland + cgroup v2)";
        PartOf = [ "graphical-session.target" ];
        After = [ "graphical-session.target" ];
      };
      Service = {
        Type = "simple";
        ExecStart = "${appNapPkg}/bin/omarchnix-app-napd";
        Environment = [
          "PATH=${
            lib.makeBinPath [
              pkgs.pipewire
              pkgs.coreutils
            ]
          }:/run/current-system/sw/bin"
          "OMARCHNIX_APPNAP_SOFT_SECS=${toString aCfg.softDelaySeconds}"
          "OMARCHNIX_APPNAP_FREEZE_SECS=${toString aCfg.freezeDelaySeconds}"
        ];
        Restart = "on-failure";
        RestartSec = 3;
        TimerSlackNSec = "50ms";
      }
      // lib.optionalAttrs (osConfig.omarchnix.hardware.m2air.efficiencyCoreSteering or false) {
        CPUAffinity = "0-3";
      };
      Install.WantedBy = [ "graphical-session.target" ];
    };
  };
}
