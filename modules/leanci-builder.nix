{
  config,
  lib,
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
      description = "Verified host CA public key for the gateway.";
    };
    cacheKey = mkOption {
      type = types.nullOr (types.strMatching "leanci-nix-cache-1:[A-Za-z0-9+/]{43}=");
      default = "leanci-nix-cache-1:unRQ3lEgZ1yNY/AkuLHIY+pRi1pRTnrV9us8PF+N9YQ=";
      description = "Verified controller cache signing public key (set null to disable https://nix.lean.ci).";
    };
  };

  config = lib.mkMerge [
    (lib.mkIf (cfg.cacheKey != null) {
      nix.settings = {
        extra-substituters = [ "https://nix.lean.ci" ];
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
            hostName = "build.nix.lean.ci";
            systems = [ "aarch64-linux" ];
            protocol = "ssh-ng";
            sshUser = "arm64";
            sshKey = cfg.identityFile;
            maxJobs = 4; # sessions that the gateway lets share one worker
            speedFactor = 16;
            supportedFeatures = [ "big-parallel" ];
          }
        ];
        settings = {
          builders-use-substitutes = true;
          fallback = true;
        };
      };
      environment.etc."ssh/leanci-host-ca".text = "@cert-authority build.nix.lean.ci ${cfg.hostCA}\n";
      programs.ssh.extraConfig = lib.mkBefore ''
        Host build.nix.lean.ci
          Port 22
          HostKeyAlias build.nix.lean.ci
          HostKeyAlgorithms ssh-ed25519-cert-v01@openssh.com
          StrictHostKeyChecking yes
          UserKnownHostsFile /dev/null
          GlobalKnownHostsFile /etc/ssh/leanci-host-ca
          IdentitiesOnly yes
          BatchMode yes
          ConnectTimeout 3
        Host *
      '';
    })
  ];
}
