{
  description = "Pure public cache projection for Th0rgal/omarchnix -> https://nix.lean.ci (zero private/unfree inputs)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs =
    { nixpkgs, ... }:
    let
      systems = [
        "aarch64-linux"
        "x86_64-linux"
      ];
      forAllSystems = nixpkgs.lib.genAttrs systems;
    in
    {
      packages = forAllSystems (
        system:
        import ./packages.nix {
          inherit nixpkgs system;
        }
      );
    };
}
