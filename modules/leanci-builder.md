# lean.ci cache and ARM builder

Import `nixosModules.leanciBuilder` to enable the signed `https://nix.lean.ci`
binary cache by default using the verified `leanci-nix-cache-1` public key
(`docs/leanci-nix-cache-1.pub`). Set `omarchnix.leanciBuilder.cacheKey = null;`
to opt out of `https://nix.lean.ci` while keeping existing signed substituters.
Cache use requires neither an SSH account nor a remote builder.

To enable remote ARM64 builds over the SSH gateway, set `enable = true`,
`identityFile` to a dedicated runtime key outside the store, and `hostCA` to the
verified Ed25519 gateway CA. Nix connects to `ssh-ng://arm64@build.nix.lean.ci`
on standard port 22. Host certificates must match that exact hostname.

The module adds one machine with four jobs and speed factor 16. Keep existing builders
in `nix.buildMachines`. Nix can schedule work on Spark independently when
the gateway is unavailable or busy. Spark retains its own user and host
key. There is no socket forwarding or automatic replay of a failed build.
Disable the builder independently to return to the original machine list.
