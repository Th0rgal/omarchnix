# Use the same pinned CLI on the Mac and its x86 test guest.
{
  lib,
  stdenv,
  callPackage,
  fetchFromGitHub,
  opencode,
  ripgrep,
  wayland,
}:
let
  inherit (stdenv.hostPlatform) system;
  nodeModulesHashes = {
    aarch64-linux = "sha256-kMJT+JS4PHtnV42JpjNrNETRMwcJhG7f2U4n7jb0Nyc=";
    x86_64-linux = lib.fakeHash;
  };
in
if builtins.hasAttr system nodeModulesHashes then
  let
    opencodeVersion = "2.5.1";
    opencodeSrc = fetchFromGitHub {
      owner = "anomalyco";
      repo = "opencode";
      tag = "v${opencodeVersion}";
      hash = "sha256-X+eH+8sXI22E69d5zDWLtISmPag/T/32Q8qt7euEM2c=";
    };
    opencodeNodeModules = callPackage "${opencodeSrc}/nix/node_modules.nix" {
      rev = "v${opencodeVersion}";
      hash = nodeModulesHashes.${system};
    };
  in
  (callPackage "${opencodeSrc}/nix/opencode.nix" {
    node_modules = opencodeNodeModules;
  }).overrideAttrs
    {
      version = opencodeVersion;
      __intentionallyOverridingVersion = true;
      installPhase = ''
        runHook preInstall

        install -Dm755 dist/cli-*/bin/opencode "$out/bin/opencode"

        wrapProgram "$out/bin/opencode" \
          --set OPENCODE_DISABLE_AUTOUPDATE true \
          --suffix PATH : ${lib.makeBinPath [ ripgrep ]} \
          --prefix LD_LIBRARY_PATH : ${
            lib.makeLibraryPath [
              stdenv.cc.cc
              wayland
            ]
          }

        ln -s opencode "$out/bin/opencode2"

        runHook postInstall
      '';
    }
else
  opencode
