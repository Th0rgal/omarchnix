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
  # Per system: the Mac (aarch64) runs 2.5.1 for the Google AI Ultra plan sign-in. The x86 test
  # guest keeps 2.2.7 until its 2.5.1 node_modules hash is computed on an x86 builder (CI only
  # evaluates x86 hosts, so a placeholder hash would break its next build unnoticed).
  pins = {
    aarch64-linux = {
      version = "2.5.1";
      src = "sha256-X+eH+8sXI22E69d5zDWLtISmPag/T/32Q8qt7euEM2c=";
      nodeModules = "sha256-kMJT+JS4PHtnV42JpjNrNETRMwcJhG7f2U4n7jb0Nyc=";
    };
    x86_64-linux = {
      version = "2.2.7";
      src = "sha256-JPCR867ZoMbYNrCvAa3OnilsxVcktD3mHCGpR6o/nlw=";
      nodeModules = "sha256-N/VSSutmwwP1S7P0miONCyIXGKBpv9lrIIW9u+4dqnk=";
    };
  };
in
if builtins.hasAttr system pins then
  let
    pin = pins.${system};
    opencodeVersion = pin.version;
    opencodeSrc = fetchFromGitHub {
      owner = "anomalyco";
      repo = "opencode";
      tag = "v${opencodeVersion}";
      hash = pin.src;
    };
    opencodeNodeModules = callPackage "${opencodeSrc}/nix/node_modules.nix" {
      rev = "v${opencodeVersion}";
      hash = pin.nodeModules;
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
