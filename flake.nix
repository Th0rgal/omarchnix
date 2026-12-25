{
  description = "omarchnix — Declarative Omarchy-compatible NixOS & Home Manager workstation stack for Apple Silicon (Asahi), DGX Spark (aarch64-linux), and x86_64-linux";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    nixpkgs-toolchains.url = "github:NixOS/nixpkgs/nixos-unstable";

    apple-silicon-support = {
      url = "github:nix-community/nixos-apple-silicon";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    nixos-aurora = {
      url = "github:aurora-silicon/nixos-aurora/b855776c10c676a6f4b62c505011a2c0943070a3";
    };

    home-manager = {
      url = "github:nix-community/home-manager";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    sops-nix = {
      url = "github:Mic92/sops-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Live systemd job tree on the boot console (`omarchnix.boot.bootvine`). Used as a
    # plain source: its NixOS module builds from its own package.nix.
    bootvine = {
      url = "git+https://codeberg.org/wvhulle/bootvine?ref=refs/tags/v0.1.4";
      flake = false;
    };

    omarchy = {
      url = "github:omacom/omarchy/06c4b7aeb1ec90ba05de04a92393fb48a7006331";
      flake = false;
    };

    omarchy-plugin-marketplace = {
      url = "github:omacom/omarchy-plugin-marketplace/c8b363c229f3ad8110b2570a3d1f88e26a68d4fb";
      flake = false;
    };

    omarchy-plugin-opencode-usage = {
      url = "github:JJDizz1L/dizziee.opencode-model-usage/95a0f856d704e12915888dca7ec093e5df3009d9";
      flake = false;
    };

    orb = {
      url = "github:Th0rgal/orb";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    orb-mesh = {
      url = "github:Th0rgal/orb/07032deb643dd0c167effb8987a397e02ff07df9";
      flake = false;
    };

    scribe = {
      url = "github:Th0rgal/scribe";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    turbo-lean = {
      url = "github:Th0rgal/turbo-lean/f240450af444a302a0e02d5a5f8af00351089386";
      flake = false;
    };

    omdrop-awdl = {
      url = "github:netmojo-systems/omdrop-awdl/09752e5f95aa11db041b7ca071b6d673254d0dfe";
      flake = false;
    };

    omdrop-plugin = {
      url = "github:netmojo-systems/omdrop-plugin/517afeba331188de6d199a47810b58836019363a";
      flake = false;
    };

    omarchy-quickshare = {
      url = "github:PuroDelphi/omarchy-quickshare/d124909620a37699f081e7415e8c6644ec22657c";
      flake = false;
    };

    omarchy-nearby = {
      url = "github:jfg96/omarchy-nearby/b26b5dc22a5c5f1d1c26edb80a7676c932f6afaa";
      flake = false;
    };

    open-oura = {
      url = "github:Th0rgal/open_oura/e57c43ce5fe0cf9a646afa790bda3731be767507";
      flake = false;
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      apple-silicon-support,
      orb,
      ...
    }@inputs:
    let
      systems = [
        "aarch64-linux"
        "x86_64-linux"
      ];
      forAllSystems = nixpkgs.lib.genAttrs systems;

      omarchyLib = import ./lib/omarchy.nix {
        inherit (nixpkgs) lib;
        omarchySrc = inputs.omarchy;
      };

      omarchnixOverlay = import ./overlays/default.nix {
        inherit inputs omarchyLib;
      };

      omarchnixModule = {
        imports = [
          ./modules/omarchnix.nix
          (import ./modules/bootvine.nix { bootvineSrc = inputs.bootvine; })
        ];
      };

      mkHost = import ./lib/mkHost.nix {
        inherit inputs omarchnixOverlay omarchnixModule;
      };

      mkInternalHost =
        args:
        mkHost (
          {
            includeOmarchnixModule = false;
            includeHomeManager = false;
            includeSops = false;
          }
          // args
        );
    in
    {
      lib = {
        omarchy = omarchyLib;
        inherit mkHost;
      };

      overlays = {
        omarchnix = omarchnixOverlay;
        default = omarchnixOverlay;
      };

      nixosModules = {
        leanciBuilder = ./modules/leanci-builder.nix;
        sparkCompute = ./modules/spark-compute.nix;
        omarchnix = omarchnixModule;
        default = self.nixosModules.omarchnix;
        # Opt-in. Not imported by nixosModules.omarchnix, so existing hosts stay unchanged.
        lean-infer = ./modules/lean-infer.nix;
      };

      homeManagerModules = {
        omarchnix = import ./home;
        default = self.homeManagerModules.omarchnix;
      };

      nixosConfigurations = {
        m2air = mkInternalHost {
          platform = "m2air-asahi";
          modules = [
            ./hosts/common.nix
            ./hosts/m2air.nix
          ];
        };

        m2air-aurora = mkInternalHost {
          platform = "m2air-aurora";
          modules = [
            ./hosts/common.nix
            ./hosts/m2air.nix
            {
              omarchnix.hardware.m2air = {
                ane.enable = true;
                touchId = {
                  enable = true;
                  requirePasswordAfterBoot = true;
                  fido.enable = true;
                };
              };
            }
          ];
        };

        spark = mkInternalHost {
          platform = "spark";
          modules = [
            ./hosts/spark.nix
          ];
        };

        workstation = mkInternalHost {
          platform = "workstation";
          modules = [
            ./hosts/workstation.nix
          ];
        };

        rehearsal = mkInternalHost {
          platform = "m2air-asahi";
          modules = [
            ./hosts/common.nix
            ./hosts/rehearsal.nix
          ];
        };

        vm = mkInternalHost {
          platform = "vm";
          modules = [
            ./hosts/common.nix
            ./hosts/vm.nix
          ];
        };
      };

      publicCachePackages = forAllSystems (
        system:
        import ./nix/public-cache/packages.nix {
          inherit nixpkgs system;
        }
      );

      packages = forAllSystems (
        system:
        let
          pkgs = import nixpkgs {
            inherit system;
            config.allowUnfreePackages = [ "claude-desktop" ];
            overlays = [
              orb.overlays.default
              omarchnixOverlay
            ];
          };
        in
        rec {
          omarchy-shell = pkgs.omarchnix.omarchy-shell;
          omarchnix = pkgs.omarchnix.cli;
          inherit (pkgs) crispasr-cohere;
          inherit (pkgs) murmure;
          inherit (pkgs) omdrop;
          inherit (pkgs) omarchy-quickshare;
          inherit (pkgs) omarchy-nearby;
          inherit (pkgs) orb-approvals;
          m2air-power = pkgs.callPackage ./pkgs/m2air-power { };
          shell-smoke = pkgs.writeShellScriptBin "shell-smoke" ''
            export PATH="${
              pkgs.lib.makeBinPath [
                pkgs.sway-unwrapped
                pkgs.socat
                pkgs.inotify-tools
                pkgs.dbus
                pkgs.coreutils
                pkgs.gnugrep
                pkgs.gawk
                pkgs.bash
                pkgs.quickshell
              ]
            }:$PATH"
            exec ${pkgs.bash}/bin/bash ${./tests/shell-smoke.sh} ${omarchy-shell}
          '';
          inherit (pkgs) flea;
          inherit (pkgs) turbo-lean;
          inherit (pkgs) lean-infer;
          inherit (pkgs) orb-desktop;
          inherit (pkgs) orb-dev;
          inherit (pkgs) scribe-desktop;
          inherit (pkgs) notion-calendar;
          inherit (pkgs) claude-desktop;
          inherit (pkgs) helium;
          inherit (pkgs) michelangelus-font;
          plugin-opencode-model-usage = pkgs.omarchnix.buildPlugin {
            src = inputs.omarchy-plugin-opencode-usage;
          };
          installer-bootstrap = apple-silicon-support.lib.mkInstallerBootstrapCustom { inherit system; };
          default = installer-bootstrap;
        }
      );

      checks = forAllSystems (
        system:
        let
          pkgs = import nixpkgs {
            inherit system;
            overlays = [
              orb.overlays.default
              omarchnixOverlay
            ];
          };
        in
        {
          security = import ./tests/security.nix {
            inherit pkgs inputs;
            inherit (nixpkgs) lib;
            m2airConfig = self.nixosConfigurations.m2air.config;
            m2airAuroraConfig = self.nixosConfigurations.m2air-aurora.config;
            rehearsalConfig = self.nixosConfigurations.rehearsal.config;
          };

          desktop = import ./tests/desktop.nix {
            inherit pkgs inputs;
            inherit (nixpkgs) lib;
            m2airConfig = self.nixosConfigurations.m2air.config;
            rehearsalConfig = self.nixosConfigurations.rehearsal.config;
            vmConfig = self.nixosConfigurations.vm.config;
          };

          m2air-policy =
            pkgs.runCommandCC "m2air-policy-tests"
              {
                nativeBuildInputs = [
                  pkgs.python3
                  pkgs.rustc
                ];
              }
              ''
                mkdir app-nap omarchy-power
                cp ${./pkgs/app-nap/test-power-policy.py} app-nap/test-power-policy.py
                cp ${./pkgs/omarchy-power/omarchnix-m2-profile} omarchy-power/omarchnix-m2-profile
                python3 -B app-nap/test-power-policy.py
                rustc --edition 2021 --test ${./pkgs/app-nap/omarchnix-app-napd.rs} -o test-nap
                ./test-nap
                touch "$out"
              '';

          shell-models =
            pkgs.runCommand "omarchnix-shell-models"
              {
                nativeBuildInputs = [
                  pkgs.nodejs
                  pkgs.bash
                  pkgs.gnugrep
                  pkgs.gnused
                  pkgs.gawk
                ];
              }
              ''
                bash ${./tests/shell-models.sh} ${pkgs.omarchnix.omarchy-shell.sharePath} ${inputs.omarchy}
                touch "$out"
              '';

          omarchy-compat = import ./tests/omarchy-compat.nix {
            inherit pkgs inputs omarchyLib;
            inherit (nixpkgs) lib;
            inherit self;
          };

          aurora-sep = import ./tests/aurora-sep.nix {
            inherit pkgs inputs self;
            inherit (nixpkgs) lib;
            m2airConfig = self.nixosConfigurations.m2air.config;
            m2airAuroraConfig = self.nixosConfigurations.m2air-aurora.config;
          };

          bootvine = import ./tests/bootvine.nix {
            inherit pkgs inputs self;
          };

          modules-eval =
            let
              standaloneNixos = mkHost {
                platform = if system == "aarch64-linux" then "spark" else "workstation";
                modules = [
                  {
                    networking.hostName = "standalone-consumer";
                    omarchnix = {
                      enable = true;
                      profile = if system == "aarch64-linux" then "spark" else "workstation";
                      desktop = {
                        enable = true;
                        user = "alice";
                        theme = "catppuccin";
                        shellBackend = "omarchy-shell";
                        murmure.enable = true;
                        macos = {
                          enable = true;
                          touchIdHud = true;
                          wallpapers = {
                            default = "/tmp/default.webp";
                            workspaces."1" = "/tmp/ws1.webp";
                          };
                        };
                      };
                      services.sharing = {
                        airdrop.enable = true;
                        quickshare.enable = true;
                        nearby.enable = true;
                        kdeconnect.enable = true;
                      };
                    };
                    home-manager.users.alice = {
                      programs.omarchnix.plugins.locked."dizziee.opencode-model-usage" = {
                        package = pkgs.omarchnix.buildPlugin {
                          src = inputs.omarchy-plugin-opencode-usage;
                        };
                        enable = true;
                        section = "right";
                      };
                    };
                    fileSystems."/" = {
                      device = "/dev/vda1";
                      fsType = "ext4";
                    };
                    fileSystems."/boot" = {
                      device = "/dev/vda2";
                      fsType = "vfat";
                    };
                    users.users.alice = {
                      isNormalUser = true;
                      uid = 1000;
                      extraGroups = [ "wheel" ];
                    };
                  }
                ];
              };
              aliceHm = standaloneNixos.config.home-manager.users.alice;
            in
            assert standaloneNixos.config.programs.hyprland.enable == true;
            assert standaloneNixos.config.boot.loader.systemd-boot.enable == true;
            assert aliceHm.wayland.windowManager.hyprland.enable == true;
            assert aliceHm.programs.waybar.enable == false;
            assert aliceHm.systemd.user.services ? omarchy-shell;
            assert !(aliceHm.systemd.user.services ? omarchy-orb-agent-sync);
            assert !(aliceHm.systemd.user.timers ? omarchy-orb-agent-sync);
            assert aliceHm.systemd.user.services ? murmure;
            assert standaloneNixos.config.systemd.services ? awdl0;
            assert standaloneNixos.config.systemd.services ? omdrop-awdl-sleep;
            assert aliceHm.systemd.user.services ? omarchy-quickshare;
            assert aliceHm.systemd.user.services ? kdeconnect;
            assert aliceHm.programs.omarchnix.plugins.locked ? "omarchnix.sharing";
            assert aliceHm.programs.omarchnix.plugins.locked ? "th0rgal.murmure";
            assert aliceHm.programs.omarchnix.plugins.locked ? "io.github.joaovitor2763.mission-control";
            assert aliceHm.programs.omarchnix.plugins.locked ? "th0rgal.macos-dock";
            assert aliceHm.programs.omarchnix.plugins.locked ? "th0rgal.spotlight";
            assert aliceHm.programs.omarchnix.plugins.locked ? "th0rgal.touchid";
            assert aliceHm.programs.omarchnix.plugins.locked ? "th0rgal.workspaces";
            assert aliceHm.programs.omarchnix.plugins.locked ? "th0rgal.workspace-wallpapers";
            assert aliceHm.services.hyprpaper.enable == false;
            assert self.nixosConfigurations.spark.pkgs.stdenv.hostPlatform.system == "aarch64-linux";
            assert self.nixosConfigurations.workstation.pkgs.stdenv.hostPlatform.system == "x86_64-linux";
            pkgs.runCommand "omarchnix-modules-eval" { } ''
              echo "${builtins.unsafeDiscardStringContext standaloneNixos.config.system.build.toplevel.drvPath}" > "$out"
            '';
        }
      );

      formatter = forAllSystems (
        system:
        nixpkgs.legacyPackages.${system}.writeShellScriptBin "nix-fmt" ''
          exec ${nixpkgs.legacyPackages.${system}.nixfmt}/bin/nixfmt \
            $(git ls-files '*.nix' 2>/dev/null || find . -name '*.nix' -not -path './.git/*')
        ''
      );
    };
}
