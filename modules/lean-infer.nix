{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.lean-infer;
in
{
  options.services.lean-infer = {
    enable = lib.mkEnableOption "lean-infer local NPU OpenAI-compatible inference server";

    package = lib.mkPackageOption pkgs "lean-infer" { };

    host = lib.mkOption {
      type = lib.types.str;
      default = "127.0.0.1";
      description = "Address `linfer-serve` binds. Defaults to loopback so the server is not exposed on the network.";
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 8090;
      description = "TCP port for the OpenAI-compatible HTTP API.";
    };

    mtpWidth = lib.mkOption {
      type = lib.types.ints.between 1 8;
      default = 8;
      description = "MTP draft-tree width passed to `--mtp-width` (1..8).";
    };

    prefixEntries = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 0;
      description = "UFS prefix-cache entries passed to `--prefix-entries`.";
    };

    extraArgs = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "--max-requests" "0" ];
      description = "Extra arguments appended to `linfer-serve`.";
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.services.lean-infer = {
      description = "lean-infer OpenAI-compatible local inference server";
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" ];
      serviceConfig = {
        ExecStart = lib.escapeShellArgs (
          [
            "${cfg.package}/bin/linfer-serve"
            "--host"
            cfg.host
            "--port"
            (toString cfg.port)
            "--mtp-width"
            (toString cfg.mtpWidth)
            "--prefix-entries"
            (toString cfg.prefixEntries)
          ]
          ++ cfg.extraArgs
        );
        Restart = "on-failure";
        DynamicUser = true;
        PrivateTmp = true;
        NoNewPrivileges = true;
        ProtectSystem = "strict";
        ProtectHome = true;
      };
    };
  };
}
