{
  inputs,
  omarchnixOverlay,
  omarchnixModule,
}:
{
  platform ? "workstation",
  system ? (if platform == "workstation" then "x86_64-linux" else "aarch64-linux"),
  extraSpecialArgs ? { },
  includeOmarchnixModule ? true,
  includeHomeManager ? true,
  includeSops ? true,
  modules ? [ ],
}:
let
  inherit (inputs)
    nixpkgs
    apple-silicon-support
    nixos-aurora
    home-manager
    sops-nix
    orb
    ;
  inherit (nixpkgs) lib;

  # The omarchnix profile each platform implies, so hosts no longer set both.
  platformProfile =
    {
      m2air-aurora = "asahi";
      m2air-asahi = "asahi";
      spark = "spark";
      workstation = "workstation";
      vm = "vm";
      container = "container";
    }
    .${platform} or null;

  withAuroraOverlay = platform == "m2air-aurora";
  withAsahiOverlay = platform == "m2air-asahi";

  mergedInputs = inputs // (extraSpecialArgs.inputs or { });
  mergedSpecialArgs = {
    modulesPath = nixpkgs + "/nixos/modules";
  }
  // extraSpecialArgs
  // {
    inputs = mergedInputs;
  };
in
lib.nixosSystem {
  inherit system;
  specialArgs = mergedSpecialArgs;
  modules = [
    {
      nixpkgs.overlays =
        lib.optionals withAuroraOverlay [
          nixos-aurora.inputs.apple-silicon.overlays.default
          nixos-aurora.overlays.default
          (_: _: {
            # Keep Asahi’s kernel override interface and Aurora’s cached toolchain.
            inherit (nixos-aurora.nixosConfigurations.aurora-minimal.pkgs)
              linux-asahi
              mesa
              firefox-unwrapped
              aurora-avd-firmware
              aurora-userpages
              aurora-sep
              aurora-xart
              aurora-fido
              aurora-touchid-rearm
              ;
          })
        ]
        ++ lib.optionals withAsahiOverlay [
          apple-silicon-support.overlays.default
        ]
        ++ [
          orb.overlays.default
          omarchnixOverlay
        ];
      nix.registry.nixpkgs.flake = nixpkgs;
    }
  ]
  ++ lib.optionals withAuroraOverlay [
    nixos-aurora.inputs.apple-silicon.nixosModules.default
    nixos-aurora.nixosModules.hardware
    {
      # Keep the existing M2 firmware handoff, SEP and bootloader ownership.
      aurora.hardware.firmware.enable = false;
      aurora.hardware.platform.enable = false;
      hardware.asahi.setupAsahiSound = lib.mkForce false;
    }
  ]
  ++ lib.optional withAsahiOverlay apple-silicon-support.nixosModules.apple-silicon-support
  ++ lib.optional includeOmarchnixModule omarchnixModule
  # Hosts built with the bundled module get their profile from `platform`.
  ++ lib.optional (includeOmarchnixModule && platformProfile != null) {
    omarchnix.profile = lib.mkDefault platformProfile;
  }
  ++ lib.optional includeHomeManager home-manager.nixosModules.home-manager
  ++ lib.optional includeSops sops-nix.nixosModules.sops
  ++ modules;
}
