# Pure public redistributable package projection for https://nix.lean.ci (Gate 3B).
# Enforces zero private inputs, zero personal inventory, and zero unfree packages.
{ nixpkgs, system }:
let
  pkgs = import nixpkgs {
    inherit system;
    config = {
      allowUnfree = false;
      allowNonSource = true;
    };
  };
  touchid-monitor = import ../../pkgs/touchid-monitor.nix {
    inherit (pkgs) lib;
    inherit pkgs;
  };
  app-nap = import ../../pkgs/app-nap.nix {
    inherit (pkgs) lib;
    inherit pkgs;
  };
  omarchnix-reaper = import ../../pkgs/omarchnix-reaper.nix {
    inherit (pkgs) lib;
    inherit pkgs;
  };
  orb-dev = pkgs.callPackage ../../pkgs/orb-dev.nix { };
  orb-agent-sync = pkgs.callPackage ../../pkgs/orb-agent-sync.nix { };
  bundle = pkgs.symlinkJoin {
    name = "omarchnix-public-prebuild";
    paths = [
      touchid-monitor
      omarchnix-reaper
      orb-agent-sync
    ];
    meta = {
      description = "Redistributable first-party Omarchnix utilities prebuilt for https://nix.lean.ci";
      license = pkgs.lib.licenses.mit;
      platforms = pkgs.lib.platforms.linux;
    };
  };
in
{
  inherit
    touchid-monitor
    app-nap
    omarchnix-reaper
    orb-dev
    orb-agent-sync
    ;
  default = bundle;
}
