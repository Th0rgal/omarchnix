# orb-dev: fast local Orb UI/desktop iteration outside NixOS rebuilds.
{
  lib,
  writeShellApplication,
  coreutils,
  git,
  nodejs,
  pnpm,
}:
writeShellApplication {
  name = "orb-dev";
  runtimeInputs = [
    coreutils
    git
    nodejs
    pnpm
  ];
  text = builtins.readFile ./orb-dev.sh;
  meta = {
    description = "Build and launch the Orb UI from a local checkout without a NixOS rebuild";
    license = lib.licenses.mit;
    mainProgram = "orb-dev";
    platforms = lib.platforms.linux;
  };
}
