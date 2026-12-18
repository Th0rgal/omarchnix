# Both destinations must accept arm64 with a restricted builder key and
# present a host certificate for nix.lean.ci signed by the configured CA.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.omarchnix.leanciBuilder;
  inherit (lib) mkOption types;
in
{
  options.omarchnix.leanciBuilder = {
    enable = lib.mkEnableOption "the lean.ci ARM64 builder";
    identityFile = mkOption {
      type = types.strMatching "/.*";
      description = "Absolute runtime path to the dedicated builder identity outside the Nix store.";
    };
    hostCA = mkOption {
      type = types.strMatching "ssh-ed25519 [A-Za-z0-9+/=]+";
      description = "Verified host CA public key shared by the gateway and Spark.";
    };
    cacheKey = mkOption {
      type = types.nullOr (types.strMatching "leanci-nix-cache-1:[A-Za-z0-9+/]{43}=");
      default = null;
      description = "Verified controller cache signing public key.";
    };
  };

  config = lib.mkMerge [
    (lib.mkIf (cfg.cacheKey != null) {
      nix.settings = {
        extra-substituters = [ "https://cas.lean.ci/nix" ];
        extra-trusted-public-keys = [ cfg.cacheKey ];
      };
    })
    (lib.mkIf cfg.enable {
      assertions = [
        {
          assertion = !(lib.hasPrefix "/nix/store/" cfg.identityFile);
          message = "Use a runtime file for the lean.ci SSH identity.";
        }
      ];
      nix = {
        distributedBuilds = true;
        buildMachines = [
          {
            hostName = "nix.lean.ci";
            systems = [ "aarch64-linux" ];
            protocol = "ssh-ng";
            sshUser = "arm64";
            sshKey = cfg.identityFile;
            maxJobs = 1;
            supportedFeatures = [ "big-parallel" ];
          }
        ];
        settings = {
          builders-use-substitutes = true;
          fallback = true;
        };
      };
      environment.etc."ssh/leanci-host-ca".text = "@cert-authority nix.lean.ci ${cfg.hostCA}\n";
      programs.ssh.extraConfig = lib.mkBefore ''
        Host nix.lean.ci
          Port 2223
          HostKeyAlias nix.lean.ci
          HostKeyAlgorithms ssh-ed25519-cert-v01@openssh.com
          StrictHostKeyChecking yes
          UserKnownHostsFile /dev/null
          GlobalKnownHostsFile /etc/ssh/leanci-host-ca
          IdentitiesOnly yes
          BatchMode yes
          ConnectTimeout 3
          ProxyUseFdpass yes
          ProxyCommand ${pkgs.python3}/bin/python3 -I -S ${../scripts/leanci-or-spark-proxy.py}
        Host *
      '';
    })
  ];
}
