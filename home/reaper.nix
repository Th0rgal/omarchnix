# Lightweight Hyprland-aware ghost-app reaper, clipboard-images LRU pruner,
# zombie speech-dispatcher sweeper, and Quickshell memory watchdog (`omarchnix-reaper`).
{
  config,
  lib,
  pkgs,
  osConfig ? { },
  ...
}:
let
  cfg = config.programs.omarchnix;
  rCfg = cfg.reaper;
  defaultEnable = (osConfig.omarchnix.hardware.m2air.enable or false);
  reaperPkg = pkgs.callPackage ../pkgs/omarchnix-reaper.nix { };

  reaperConfigJson = pkgs.writeText "omarchnix-reaper.json" (
    builtins.toJSON {
      inherit (rCfg)
        intervalSeconds
        clipboardMaxFiles
        clipboardMaxMb
        quickshellMaxAnonMb
        quickshellCooldownSeconds
        reapSpeechDispatcherZombies
        apps
        ;
    }
  );
in
{
  options.programs.omarchnix.reaper = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default = defaultEnable;
      description = ''
        Run `omarchnix-reaper`, a lightweight E-core user daemon that reaps
        windowless ghost Electron/tray apps after a grace period, enforces an
        LRU cap on `~/.local/state/omarchy/clipboard-images`, sweeps defunct
        `speech-dispatcher` subtrees, and restarts `omarchy-shell` if its
        private anonymous+swap memory grows past a threshold.
      '';
    };

    intervalSeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 30;
      description = "Polling interval in seconds.";
    };

    clipboardMaxFiles = lib.mkOption {
      type = lib.types.ints.positive;
      default = 40;
      description = "Maximum number of cached PNGs kept in `~/.local/state/omarchy/clipboard-images`.";
    };

    clipboardMaxMb = lib.mkOption {
      type = lib.types.ints.positive;
      default = 50;
      description = "Maximum total size (MiB) of `~/.local/state/omarchy/clipboard-images`.";
    };

    quickshellMaxAnonMb = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 750;
      description = "Restart `omarchy-shell.service` if `Pss_Anon + SwapPss` exceeds this MiB threshold for 3 consecutive ticks (`0` disables).";
    };

    quickshellCooldownSeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 1800;
      description = "Minimum seconds between automatic `omarchy-shell.service` watchdog restarts.";
    };

    reapSpeechDispatcherZombies = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Terminate `speech-dispatcher` if it accumulates multiple defunct child processes.";
    };

    apps = lib.mkOption {
      type = lib.types.listOf (
        lib.types.submodule {
          options = {
            name = lib.mkOption {
              type = lib.types.str;
              description = "Human-readable name for logs.";
            };
            commPatterns = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              description = "Lowercase substrings matched against `/proc/<pid>/comm`.";
            };
            classPatterns = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              description = "Lowercase substrings matched against mapped Hyprland window classes.";
            };
            excludeCmdlineSubstrings = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              default = [ ];
              description = "Lowercase substrings in `/proc/<pid>/cmdline` that exempt a process (e.g. CLI helpers).";
            };
            windowlessSeconds = lib.mkOption {
              type = lib.types.ints.unsigned;
              description = "Grace period (seconds) with 0 mapped Hyprland windows before sending SIGTERM.";
            };
          };
        }
      );
      default = [
        {
          name = "ChatGPT";
          commPatterns = [ "chatgpt" ];
          classPatterns = [
            "chatgpt"
            "codex"
          ];
          excludeCmdlineSubstrings = [
            "resources/codex"
            "--type="
          ];
          windowlessSeconds = 600;
        }
        {
          name = "Telegram";
          commPatterns = [
            ".telegram-wrapp"
            "telegram"
          ];
          classPatterns = [
            "telegram"
            "org.telegram.desktop"
          ];
          excludeCmdlineSubstrings = [ ];
          windowlessSeconds = 1800;
        }
        {
          name = "Folio Photos";
          commPatterns = [
            ".folio-photos-d"
            "folio-photos-de"
          ];
          classPatterns = [
            "folio-photos"
            "folio"
          ];
          excludeCmdlineSubstrings = [ ];
          windowlessSeconds = 300;
        }
        {
          name = "Scribe";
          commPatterns = [
            ".scribe-shell-u"
            "scribe-shell"
          ];
          classPatterns = [ "scribe" ];
          excludeCmdlineSubstrings = [ ];
          windowlessSeconds = 300;
        }
      ];
      description = "Windowless ghost-app reap rules.";
    };
  };

  config = lib.mkIf (cfg.enable && rCfg.enable) {
    home.packages = [ reaperPkg ];

    systemd.user.services.omarchnix-reaper = {
      Unit = {
        Description = "Omarchnix Ghost-App Reaper, Clipboard LRU Pruner & Quickshell Watchdog";
        PartOf = [ "graphical-session.target" ];
        After = [ "graphical-session.target" ];
      };
      Service = {
        Type = "simple";
        ExecStart = "${reaperPkg}/bin/omarchnix-reaper";
        Environment = [
          "OMARCHNIX_REAPER_CONFIG=${reaperConfigJson}"
          "PATH=${
            lib.makeBinPath [
              pkgs.coreutils
              pkgs.systemd
            ]
          }:/run/current-system/sw/bin"
        ];
        Nice = 15;
        OOMScoreAdjust = 100;
        Restart = "on-failure";
        RestartSec = 5;
        TimerSlackNSec = "50ms";
      }
      // lib.optionalAttrs (osConfig.omarchnix.hardware.m2air.efficiencyCoreSteering or false) {
        CPUAffinity = "0-3";
      };
      Install.WantedBy = [ "graphical-session.target" ];
    };
  };
}
