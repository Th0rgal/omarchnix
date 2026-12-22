{
  description = "Public Orb desktop inputs for Omarchnix ARM64 prebuilds";
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    orb = {
      url = "github:Th0rgal/orb";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };
  outputs = { orb, ... }: {
    packages.aarch64-linux = {
      inherit (orb.packages.aarch64-linux) orb-desktop orb-desktop-bins;
    };
  };
}
