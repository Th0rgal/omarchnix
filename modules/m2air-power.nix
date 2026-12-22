{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.omarchnix.hardware.m2air;
  power = pkgs.callPackage ../pkgs/m2air-power { };
in
{
  options.omarchnix.hardware.m2air.telemetry.enable =
    lib.mkEnableOption "private per-user M2 energy history";
  config = lib.mkIf (cfg.enable && cfg.telemetry.enable) {
    environment.systemPackages = [ power ];
    environment.sessionVariables.M2AIR_TELEMETRY = "1";
    systemd.user.services.m2air-telemetry = {
      description = "Record local Apple Silicon energy and activity counters";
      conflicts = [ "m2air-power-preview.service" ];
      after = [ "m2air-power-preview.service" ];
      wantedBy = [ "default.target" ];
      serviceConfig = {
        ExecStart = "${power}/bin/m2air-telemetry %S/m2air-power/power.db 10";
        StateDirectory = "m2air-power";
        StateDirectoryMode = "0700";
        UMask = "0077";
        NoNewPrivileges = true;
        RestrictAddressFamilies = [ "AF_UNIX" ];
        Restart = "on-failure";
        RestartSec = 30;
        Nice = 15;
        CPUWeight = 10;
        IOWeight = 10;
        TimerSlackNSec = "100ms";
      };
    };
  };
}
