{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.omarchnix.sparkCompute;
  inherit (lib) mkOption types;
  worker = name: w: {
    description = "Orb worker ${name}";
    wantedBy = [ "multi-user.target" ];
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    unitConfig = {
      ConditionPathExists = w.environmentFile;
      RequiresMountsFor = w.home;
    };
    path = [
      cfg.tools
      pkgs.elan
      pkgs.git
      pkgs.openssh
      pkgs.python3
      pkgs.nodejs
      pkgs.ripgrep
      pkgs.gnumake
      pkgs.clang
      pkgs.lld
      pkgs.pkg-config
    ];
    environment.HOME = w.home;
    serviceConfig = {
      User = w.user;
      EnvironmentFile = w.environmentFile;
      ExecStart = "${cfg.node}/bin/sandboxed-node";
      Restart = "on-failure";
      RestartSec = 10;
      Slice = "orb.slice";
      LimitNOFILE = 1048576;
      UMask = "0077";
    };
  };
in
{
  options.omarchnix.sparkCompute = {
    enable = lib.mkEnableOption "headless DGX Spark compute";
    tools = mkOption { type = types.package; };
    node = mkOption { type = types.package; };
    workers = mkOption {
      default = { };
      type = types.attrsOf (
        types.submodule {
          options = {
            user = mkOption { type = types.str; };
            home = mkOption { type = types.str; };
            environmentFile = mkOption { type = types.str; };
          };
        }
      );
    };
  };
  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = config.omarchnix.profile == "spark" && pkgs.stdenv.hostPlatform.isAarch64;
        message = "sparkCompute requires the ARM64 Spark profile.";
      }
    ];
    omarchnix.desktop.enable = lib.mkDefault false;
    environment.systemPackages = [
      cfg.tools
      pkgs.elan
      pkgs.git
      pkgs.tmux
      pkgs.btop
    ];
    nix.settings = {
      max-jobs = lib.mkDefault 2;
      cores = lib.mkDefault 4;
    };
    systemd.services = lib.mapAttrs worker cfg.workers // {
      nix-daemon.serviceConfig = {
        CPUWeight = 20;
        IOWeight = 20;
      };
    };
    systemd.slices = {
      orb.sliceConfig = {
        CPUWeight = 70;
        IOWeight = 60;
        MemoryHigh = "48G";
        MemoryMax = "72G";
      };
      training.sliceConfig = {
        CPUWeight = 80;
        IOWeight = 60;
      };
      inference.sliceConfig = {
        CPUWeight = 200;
        IOWeight = 200;
      };
    };
  };
}
