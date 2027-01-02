# M2 Air energy history

Enable `omarchnix.hardware.m2air.telemetry.enable` on an M2 host.
Each user manager starts a private, unprivileged sampler. The battery panel
shows watts and a discharge estimate when available. Choose **Energy history**
to regenerate a local static dashboard. The closed panel has no refresh timer.

```sh
systemctl --user status m2air-telemetry
m2air-power status
m2air-power top
m2air-power history --since 24h
m2air-power energy --since 7d
m2air-power apps --since 1h
m2air-power incidents --since 24h
m2air-power sleep --since 7d
m2air-power diagnose --duration 60
m2air-power compare --kernels --since 7d
m2air-power report --since 7d --json
m2air-power dashboard --open
```

The DB lives at `~/.local/state/m2air-power/power.db` by default. Keep
the directory private, including the WAL and dashboard. Raw rows expire
after seven days or earlier under storage pressure. Hourly energy survives
for a year. Reports integrate observed SMC power only, excluding gaps and
sleep. Battery loss during sleep uses adjacent samples and is approximate.
A wake IRQ is a clue, not proof of the cause. The two-second diagnostic
burst captures extra application and device counters for 30 seconds when
high power persists at low CPU utilization. It does not record command lines,
window contents, URLs or full traces. CPU shares and GPU estimates cannot
attribute measured system watts to individual processes.

Compare only matched conditions. Repeat full workloads with equal brightness,
thermal conditions, display topology, peripherals, power source and profile.
Record completion time as well as Wh. AC measurements do not establish battery life.

## Policy and rollback

`omarchnix-m2-profile status` verifies live controls. Use
`omarchy-powerprofiles-set autodetect balanced` to return to Balanced.
Performance on battery is temporary. Power Saver and Endurance use frequency
caps when full CPU hotplug controls are unavailable. Disabled GPU runtime
PM is left alone. App Nap hard freeze requires explicit opt-in.
Launch discretionary work with `systemd-run --user --scope --slice=utility.slice`
or `--slice=maintenance.slice` before the command. Interactive workloads
remain unrestricted. Do not layer TLP over the existing policy.

Disable the telemetry option and rebuild to stop collection persistently.
For a temporary stop, run `systemctl --user stop m2air-telemetry`.
A rollback leaves recorded history in place. If a hardware test regresses,
return to the known-good boot generation before continuing.

### Collector identity during a switch

A user service can keep its old executable across activation. Each sample
compares the device and inode of the running collector with the binary under
`/run/current-system/sw/bin`. Only the match result is stored. The timeline
shows changes even within a single system generation.

All readings contribute to observed energy. Matched comparisons exclude a
different collector, a failed identity lookup and intervals crossing a change.
Historical records that predate the check can match only other historical
records. A matching collector does not establish the version of other services.

Application CPU snapshots describe time *ending* at the scan. Comparison
buckets use only fully covered intervals from the same uninterrupted context.
A scan spanning a generation, power-source or peripheral change is excluded.
For older snapshots without a measured duration, only the ending sample is
eligible. The observed energy total remains independent of application data.
