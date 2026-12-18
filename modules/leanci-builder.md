# Optional m2air builder

The m2air import defaults to disabled. To enable it, provision a dedicated
runtime identity for the Nix daemon, verify both SSH host certificates and
the controller cache public key, then set the following options under
`omarchnix.leanciBuilder`.

| Option | Value |
| --- | --- |
| identityFile | Absolute runtime path to the restricted builder key |
| hostCA | Verified Ed25519 SSH host CA public key without comment |
| cacheKey | Verified public key named leanci-nix-cache-1 |
| enable | true after qualification |

The gateway on TCP 2223 and Spark on TCP 22 must both accept the arm64 user
with the same isolated builder restrictions and an Ed25519 host certificate
valid for nix.lean.ci. An existing nixbuild account alone is insufficient.
Never grant the remote user unrestricted daemon trust on the fallback host.

The OpenSSH helper passes one connected socket to SSH. It retries Spark only
if the primary TCP connect fails. Authentication failures, host certificate
failures and broken sessions do not trigger replay. A one-second connect
timeout per address bounds a dropped TCP handshake. Failover below 20 ms
requires immediate refusal and must be measured from m2air. The Nix fallback
setting alone does not establish a local-build deadline.

Run `python3 scripts/test_leanci_proxy.py` for loopback selection tests.

Consumers of `lib.mkHost` can import `nixosModules.leanciBuilder` separately.
A verified `cacheKey` alone adds the public substituter and key. The SSH
builder stays disabled until `enable` is set. Keep a single remote builder
entry when switching and leave existing substituters in place.
