# Event-driven Linux "App Nap" daemon for Hyprland + systemd cgroup v2 (`omarchnix-app-napd`).
# Soft-throttle eligible hidden browser scopes. Hard freezing requires explicit opt-in.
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
        browser/Electron cgroups on Balanced battery and in the two saver modes.
      '';
    };

    allowFreeze = lib.mkEnableOption ''
      hard freezing eligible hidden scopes in power-saver and endurance modes.
      This can pause downloads or background tasks
    '';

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

    # app.slice remains unrestricted. Explicitly launched utility and
    # maintenance work can use systemd-run --user --scope --slice=...
    # These are relative weights, so unused capacity stays available.
    xdg.configFile."systemd/user/utility.slice".text = ''
      [Slice]
      CPUWeight=75
      IOWeight=75
    '';
    xdg.configFile."systemd/user/maintenance.slice".text = ''
      [Slice]
      CPUWeight=10
      IOWeight=10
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
          "OMARCHNIX_APPNAP_ALLOW_FREEZE=${if aCfg.allowFreeze then "1" else "0"}"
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
