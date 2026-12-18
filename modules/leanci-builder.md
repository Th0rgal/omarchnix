# Optional lean.ci cache and ARM builder

Import `nixosModules.leanciBuilder` and set
`omarchnix.leanciBuilder.cacheKey` to the independently verified
`leanci-nix-cache-1` public key. This adds `https://nix.lean.ci` to
the existing signed substituters. Leave the key unset before launch.
Cache use requires neither an SSH account nor a remote builder.

After builder qualification, set `enable = true`, `identityFile` to
a dedicated runtime key outside the store, and `hostCA` to the verified
Ed25519 gateway CA. Nix connects to `ssh-ng://arm64@build.nix.lean.ci`
on standard port 22. Host certificates must match that exact hostname.

The module adds one machine with speed factor 16. Keep existing builders
in `nix.buildMachines`. Nix can schedule work on Spark independently when
the gateway is unavailable or busy. Spark retains its own user and host
key. There is no socket forwarding or automatic replay of a failed build.
Disable the builder independently to return to the original machine list.
