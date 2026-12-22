# ARM64 Orb prebuild

Run `scripts/prebuild-orb` with an enrolled remote builder. The script resolves
Orb master once and follows the root Omarchnix nixpkgs revision. The child
flake preserves the Orb commit stamp. Overriding nixpkgs on the top-level
Orb flake directly can lose that stamp and produce a different UI derivation.

This uses the local Nix store as the cache. It never switches profiles,
publishes outputs, changes the root lock or evaluates personal inventory.
Native binaries use remote builders. The UI and final packaging run locally
with one job and two cores to avoid uploading Node and pnpm to cold workers.
The latest native binaries stay rooted as `orb-native` alongside the desktop.
The latest successful upstream desktop output stays rooted under
`$XDG_STATE_HOME/omarchnix-prebuild/orb-next` (default `~/.local/state`).
Omarchnix adds its workstation-specific wrapper during the normal rebuild.

For an opt-in timer with this repository checked out in `~/work/nixos/omarchnix`,
copy the service and timer into `~/.config/systemd/user`, run
`systemctl --user daemon-reload` and
`systemctl --user enable --now omarchnix-orb-prebuild.timer`.
It can incur remote compute charges. Stop scheduling with
`systemctl --user disable --now omarchnix-orb-prebuild.timer`.
A remote build failure leaves the prior link intact. Standard Nix signature
checks apply. Only reviewed clean-room outputs may enter the public cache.
