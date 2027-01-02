{
  config,
  lib,
  options,
  pkgs,
  ...
}:
let
  cfg = config.omarchnix.hardware.m2air;
  # A daemon-reload adds WantedBy links without pulling new dependencies
  # into a target that is already active. NixOS runs user activation after
  # reloading each user manager. Leave login and logout jobs undisturbed.
  reconcile = target: service: ''
    if ${pkgs.systemd}/bin/systemctl --user is-active --quiet ${target}.target; then
      ${pkgs.systemd}/bin/systemctl --user --job-mode=fail start ${service}.service
    fi
  '';
  displayCutoutsJson = pkgs.writeText "m2air-display-cutouts.json" (
    builtins.toJSON {
      panels = [
        # MacBook Air 13.6" M2/M3/M4 (J413 / J613 / J713): 2560x1664 native;
        # physical camera housing is 56px tall (35px logical at 1.6x).
        {
          connector = "eDP";
          width = 2560;
          height = 1664;
          top = 56;
          cutoutWidth = 304;
        }
        # MacBook Air 15.3" M2/M3/M4 (J415 / J615 / J715): 2880x1864 native
        {
          connector = "eDP";
          width = 2880;
          height = 1864;
          top = 56;
          cutoutWidth = 304;
        }
      ];
    }
  );
  platformAudioJson = pkgs.writeText "m2air-platform-audio.json" (
    builtins.toJSON {
      hidden = [
        "alsa_output\\.platform-sound\\.RawSpeakers"
        "alsa_input\\.platform-sound\\.RawMics"
        "sgv2\\.speaker\\..+"
        "sgv2\\.sense\\..+"
        "sgv2\\.hold\\..+"
        "sgv2\\.protect\\..+\\.out"
        "sgv2\\.voicing\\..+\\.out"
        "sgv2\\.mic\\..+\\.in"
        "effect_input\\..+"
        "effect_output\\..+-convolver"
      ];
      replaced = [
        {
          node = "sgv2\\.mic\\.raw\\..+";
          by = "sgv2\\.mic\\..+";
        }
      ];
    }
  );
in
{
  imports = [
    ./aurora-sep.nix
    ./m2air-power.nix
    ./m2air-sleep.nix
    ./m2air-light.nix
  ];

  options.omarchnix.hardware.m2air = {
    enable = lib.mkEnableOption "MacBook Air M2 (J413 / J415) hardware polish: Asahi DSP audio, Liquid Retina HiDPI + notch metadata, SMC power/battery charge thresholds, and s2idle sleep tuning";

    displayScale = lib.mkOption {
      type = lib.types.str;
      default = "1.6";
      description = "Fractional Wayland scale for the 2560x1664 Liquid Retina eDP-1 panel (1.6 -> 1600x1040 logical).";
    };

    showNotch = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Pass `appledrm.show_notch=1` so the internal Liquid Retina panel exposes
        its full native resolution including the 64px top camera-notch strip
        (2560x1664 on 13.6", 2880x1864 on 15.3"), letting the top status bar sit
        flush with the notch instead of blacking out the top rows.
      '';
    };

    chargeControlEndThreshold = lib.mkOption {
      type = lib.types.nullOr (lib.types.ints.between 50 100);
      default = 100;
      description = "Apple SMC battery charge upper threshold (%) written to macsmc-battery when present (100 charges to full, 80 caps at 80%).";
    };

    chargeControlStartThreshold = lib.mkOption {
      type = lib.types.nullOr (lib.types.ints.between 40 100);
      default = null;
      description = "Apple SMC battery charge start threshold (%) written to macsmc-battery when present.";
    };

    experiments = {
      lazyRcu = lib.mkEnableOption "experimental lazy RCU callbacks (rebuilds the kernel)";
      normalTicks = lib.mkEnableOption "standard idle tick suppression without isolating P cores";
      menuIdle = lib.mkEnableOption "compare the menu idle governor against TEO";
    };

    efficiencyCoreSteering = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Steer background daemons, real-time audio DSP (`PipeWire`, `WirePlumber`,
        `speakerguardd-v2`), cloud FUSE mounts, and routine `nix-daemon` builds
        toward the 4 Blizzard efficiency cores (`cpu0..3`) on MacBook Air M2 so
        periodic wakeups leave the 4 Avalanche performance cores (`cpu4..7`) in
        deep cluster power-down (`CPU PD`).
      '';
    };

    keyboardBacklight = {
      defaultBrightness = lib.mkOption {
        type = lib.types.nullOr (lib.types.ints.between 0 100);
        default = 50;
        description = ''
          Default keyboard backlight brightness (%) seeded on MacBook Air M2
          (`/sys/class/leds/kbd_backlight`) when uninitialized or when this
          declarative value changes. Runtime adjustments persist across normal
          reboots via `systemd-backlight`, unless `enforceOnBoot = true`.
          Set to `null` to leave keyboard backlight boot state untouched.
        '';
      };

      enforceOnBoot = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = ''
          When `true`, always set `/sys/class/leds/kbd_backlight` to
          `defaultBrightness` on every boot instead of preserving the previous
          session's `systemd-backlight` level.
        '';
      };
    };

    isoLayout = lib.mkOption {
      type = lib.types.nullOr (
        lib.types.enum [
          (-1)
          0
          1
        ]
      );
      default = 0;
      description = ''
        Value written to `/sys/module/hid_apple/parameters/iso_layout` in Stage-2.
        Apple Silicon International English ISO keyboards (`apple_layout_id = 4`, HID `country = 0x0d`)
        already map the physical `` ` ``/`~` key next to Left Shift to `<TLDE>` in MTP firmware;
        setting `0` prevents `hid_apple` from swapping `<TLDE>` and `<LSGT>`, while leaving Stage-1
        initrd LUKS passphrase entry untouched.
      '';
    };

    bootloader = {
      enable = lib.mkEnableOption "removable ARM64 UEFI GRUB on the Asahi ESP (/boot/EFI/BOOT/BOOTAA64.EFI) without touching Apple NVRAM, m1n1/boot.bin, or vendorfw";

      efiSysMountPoint = lib.mkOption {
        type = lib.types.str;
        default = "/boot";
        description = "Mount point of the Asahi EFI System Partition.";
      };

      configurationLimit = lib.mkOption {
        type = lib.types.int;
        default = 2;
        description = "Maximum GRUB generations kept on the ~500 MB Asahi ESP.";
      };
    };

    fileSystems = {
      enable = lib.mkEnableOption "UUID-mounted LUKS2 cryptroot (/) and FAT32 Asahi ESP (/boot) for MacBook Air M2";

      luksUuid = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        example = "aa0403dd-9917-49e1-85b1-46b21b39f2d9";
        description = "UUID of the LUKS2 root partition (/dev/disk/by-uuid/<luksUuid>).";
      };

      espUuid = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        example = "C650-1003";
        description = "UUID of the FAT32 Asahi EFI System Partition (/dev/disk/by-uuid/<espUuid>).";
      };
    };
  };

  config = lib.mkMerge [
    (lib.optionalAttrs (options ? hardware && options.hardware ? asahi) (
      lib.mkIf cfg.enable {
        hardware.asahi = {
          enable = true;
          setupAsahiSound = true;
          extractPeripheralFirmware = true;
          avd = {
            enable = true;
            vaapi-support = true;
          };
        };

        # The AVD VA-API driver dropped the memory Chromium exports before the
        # first decode and freed frames on vaDestroyContext(), so Helium showed
        # green video. Patch `libva-v4l2_request-sofus13` when the Asahi overlay
        # provides it (newer nixos-apple-silicon switched to `asahi-va-driver`).
        # mkAfter: runs after the overlay that defines the package.
        nixpkgs.overlays = lib.mkAfter [
          (
            _final: prev:
            lib.optionalAttrs (prev ? libva-v4l2_request-sofus13) {
              libva-v4l2_request-sofus13 = prev.libva-v4l2_request-sofus13.overrideAttrs (old: {
                patches = (old.patches or [ ]) ++ [
                  ../pkgs/patches/libva-v4l2-request-avd-exported-surfaces.patch
                ];
              });
            }
          )
        ];

        services.pipewire.wireplumber.configPackages = [
          (pkgs.writeTextDir "share/wireplumber/scripts/linking/asahi-relink-rawmics.lua" ''
            -- Ensure the Apple Silicon HPAI beamforming mic filter (`sgv2.mic.*.in` on
            -- speakerguardd-v2 or `audio_effect.*-mic` on legacy asahi-audio) always
            -- links to its raw HPAI array (`sgv2.mic.raw.*` / `alsa_input.platform-sound.RawMics`)
            -- after lid close/open (`Internal Mic Jack`) or `s2idle` resume.
            local lutils = require("linking-utils")
            local log = Log.open_topic("s-linking")

            local pending_timer = nil

            local function is_raw_mic_name(name)
              return name == "alsa_input.platform-sound.RawMics"
                or (name ~= nil and name:find("^sgv2%.mic%.raw%.") ~= nil)
            end

            local function check_and_relink()
              pending_timer = nil
              local source = Plugin.find("standard-event-source")
              if not source then
                return
              end
              local om = source:call("get-object-manager", "session-item")
              if not om then
                return
              end

              local raw_by_name = {}
              local filters = {}

              for si in om:iterate({ type = "SiLinkable" }) do
                local p = si.properties
                local name = p["node.name"]
                local target = p["target.object"]
                if is_raw_mic_name(name) then
                  raw_by_name[name] = si
                elseif is_raw_mic_name(target) then
                  table.insert(filters, si)
                end
              end

              local links_om = source:call("get-object-manager", "link")
              local need_rescan = false

              for _, filter_si in ipairs(filters) do
                local raw_si = raw_by_name[filter_si.properties["target.object"]]
                if raw_si then
                  local existing_si_link = lutils.lookupLink(filter_si.id, raw_si.id)
                  local pw_linked = false
                  local filter_node_id = tonumber(filter_si.properties["node.id"])
                  local raw_node_id = tonumber(raw_si.properties["node.id"])
                  if links_om and filter_node_id and raw_node_id then
                    for l in links_om:iterate() do
                      local lp = l.properties
                      if tonumber(lp["link.output.node"]) == raw_node_id
                          and tonumber(lp["link.input.node"]) == filter_node_id then
                        pw_linked = true
                        break
                      end
                    end
                  end

                  if not (existing_si_link and pw_linked) then
                    if existing_si_link then
                      existing_si_link:remove()
                    end
                    log:notice(filter_si, "Apple HPAI mic filter unlinked; pushing select-target + rescan")
                    local flags = lutils:get_flags(filter_si.id)
                    flags.peer_id = nil
                    flags.failed_peer_id = nil
                    flags.failed_count = 0
                    source:call("push-event", "select-target", filter_si, nil)
                    need_rescan = true
                  end
                end
              end

              if need_rescan then
                source:call("schedule-rescan", "linking")
              end
            end

            local function schedule_relink(delay_ms)
              if pending_timer then
                pending_timer:destroy()
                pending_timer = nil
              end
              pending_timer = Core.timeout_add(delay_ms or 350, function()
                check_and_relink()
                return false
              end)
            end

            SimpleEventHook({
              name = "linking/asahi-relink-rawmics",
              interests = {
                EventInterest({
                  Constraint({ "event.type", "=", "session-item-added" }),
                  Constraint({ "event.session-item.interface", "=", "linkable" }),
                }),
                EventInterest({
                  Constraint({ "event.type", "=", "device-params-changed" }),
                  Constraint({ "event.subject.param-id", "c", "Route", "EnumRoute", "Profile" }),
                }),
              },
              execute = function(event)
                local eprops = event:get_properties()
                if eprops["event.type"] == "session-item-added" then
                  local si = event:get_subject()
                  local p = si and si.properties
                  if p then
                    local name = p["node.name"]
                    if is_raw_mic_name(name)
                        or is_raw_mic_name(p["target.object"])
                        or (name and name:find("^pw%-cat"))
                        or (name and name:find("^pw%-record")) then
                      schedule_relink(250)
                    end
                  end
                else
                  schedule_relink(350)
                end
              end,
            }):register()

            schedule_relink(600)
          '')
          (
            let
              conf = pkgs.writeTextDir "share/wireplumber/wireplumber.conf.d/99-zz-asahi-mic.conf" ''
                monitor.alsa.rules = [
                  {
                    matches = [
                      { device.name = "~alsa_card.*", api.alsa.card.name = "~^Mac.* HPAI$" }
                      { device.name = "~alsa_card.*", api.alsa.card.name = "MacBook Neo J700 AOP" }
                    ]
                    actions = {
                      update-props = {
                        api.acp.disable-pro-audio = true
                      }
                    }
                  }
                ]

                wireplumber.components = [
                  {
                    name = linking/asahi-relink-rawmics.lua, type = script/lua
                    provides = custom.asahi-relink-rawmics
                  }
                ]

                wireplumber.profiles = {
                  main = {
                    custom.asahi-relink-rawmics = required
                  }
                }
              '';
            in
            conf
            // {
              passthru = (conf.passthru or { }) // {
                onlyConfigs = false;
              };
            }
          )
        ];
      }
    ))

    (lib.mkIf cfg.enable {
      system.userActivationScripts.m2airPower =
        lib.optionalString cfg.adaptiveBrightness.enable (reconcile "graphical-session" "m2air-light")
        + lib.optionalString cfg.telemetry.enable (reconcile "default" "m2air-telemetry");

      assertions = [
        {
          assertion = options ? hardware && options.hardware ? asahi;
          message = "omarchnix.hardware.m2air requires apple-silicon-support.nixosModules.apple-silicon-support to be imported.";
        }
        {
          assertion =
            cfg.chargeControlEndThreshold == null
            || cfg.chargeControlStartThreshold == null
            || cfg.chargeControlStartThreshold < cfg.chargeControlEndThreshold;
          message = "omarchnix.hardware.m2air: chargeControlStartThreshold must be strictly less than chargeControlEndThreshold.";
        }
      ];

      hardware.graphics.enable = true;

      # Ensure Apple SPI/DockChannel/USB keyboard HID support is always present in
      # stage-1 initrd for LUKS2 passphrase entry, even when includeDefaultModules = false.
      boot.initrd.availableKernelModules = [ "hid_apple" ];

      hardware.bluetooth = {
        enable = true;
        powerOnBoot = true;
      };

      networking.networkmanager = {
        enable = true;
        wifi = {
          powersave = true;
          scanRandMacAddress = true;
        };
      };

      services.upower = {
        enable = true;
        percentageLow = 15;
        percentageCritical = 7;
        percentageAction = 4;
        criticalPowerAction = "PowerOff";
      };

      services.power-profiles-daemon.enable = true;

      services.logind.settings.Login = {
        HandleLidSwitch = "suspend";
        HandleLidSwitchExternalPower = "suspend";
        HandleLidSwitchDocked = "ignore";
        HandlePowerKey = "ignore";
        HandlePowerKeyLongPress = "poweroff";
      };

      systemd.sleep.settings.Sleep = {
        AllowSuspend = "yes";
        AllowHibernation = "no";
        AllowHybridSleep = "no";
        AllowSuspendThenHibernate = "no";
        SuspendState = "freeze";
      };

      # Apple Silicon M2 (T8112) power & idle kernel tuning:
      # - `cpuidle.governor=teo`: Blizzard E-cores reliably enter `CPU PD` (10 ms residency).
      # - `rcutree.enable_rcu_lazy=1`: batches RCU callbacks over seconds to cut idle wakeups.
      # - `workqueue.power_efficient=1`: packs unbound workqueues onto active E-cores.
      # - `pcie_aspm.policy=powersupersave`: enables PCIe L1.1/L1.2 substates (BCM4387 Wi-Fi).
      # - `nohz_full=4-7`: suppresses 1000 Hz scheduler ticks on single-task Avalanche P-cores.
      boot.kernelPatches = lib.optional cfg.experiments.lazyRcu {
        name = "m2air-lazy-rcu";
        patch = null;
        structuredExtraConfig = {
          RCU_NOCB_CPU = lib.kernel.yes;
          RCU_LAZY = lib.kernel.yes;
        };
      };
      boot.kernelParams = [
        (if cfg.experiments.menuIdle then "cpuidle.governor=menu" else "cpuidle.governor=teo")
        "workqueue.power_efficient=1"
        "pcie_aspm.policy=powersupersave"
      ]
      ++ lib.optional (!cfg.experiments.normalTicks) "nohz_full=4-7"
      ++ lib.optional cfg.experiments.lazyRcu "rcutree.enable_rcu_lazy=1"
      ++ lib.optional cfg.showNotch "appledrm.show_notch=1";

      # Size zstd ZRAM to 100% of logical RAM (~15 GiB uncompressed -> ~3.8 GiB
      # physical LPDDR5 at ~3.9x compression) so large V8/Electron/agent heaps stay
      # in sub-2us compressed LPDDR5 RAM instead of spilling onto encrypted NVMe swap.
      zramSwap = {
        enable = true;
        algorithm = "zstd";
        memoryPercent = lib.mkDefault 100;
        priority = 100;
      };

      # Bound concurrent Nix sandbox builds on 8-core / 16 GiB unified-memory M2 Air
      # so local fallback evaluations/VMs/compiles cannot spawn simultaneous
      # multi-GiB `qemu` / `lean` / `rustc` derivations and exhaust RAM + swap.
      # Remote builders (e.g. dgx-spark) keep their own `maxJobs` independently.
      nix.settings = {
        max-jobs = lib.mkDefault 1;
        cores = lib.mkDefault 4;
      };

      # Activate systemd-oomd with PSI memory-pressure enforcement on user/app slices
      # so runaway builds or leaking Electron tabs are killed cleanly instead of
      # freezing the desktop compositor in sustained swap thrashing.
      systemd.oomd = {
        enable = lib.mkDefault true;
        enableRootSlice = lib.mkDefault true;
        enableSystemSlice = lib.mkDefault true;
        enableUserSlices = lib.mkDefault true;
        settings.OOM = {
          DefaultMemoryPressureLimit = lib.mkDefault "60%";
          DefaultMemoryPressureDurationSec = lib.mkDefault "20s";
        };
      };

      systemd.services.avahi-daemon.serviceConfig = lib.optionalAttrs cfg.efficiencyCoreSteering {
        CPUAffinity = "0-3";
        TimerSlackNSec = "50ms";
      };
      systemd.services.upower.serviceConfig = lib.optionalAttrs cfg.efficiencyCoreSteering {
        CPUAffinity = "0-3";
        TimerSlackNSec = "50ms";
      };
      systemd.services.bluetooth.serviceConfig = lib.optionalAttrs cfg.efficiencyCoreSteering {
        CPUAffinity = "0-3";
        TimerSlackNSec = "50ms";
      };
      systemd.services.power-profiles-daemon.serviceConfig =
        lib.optionalAttrs cfg.efficiencyCoreSteering
          {
            CPUAffinity = "0-3";
            TimerSlackNSec = "50ms";
          };
      systemd.services."container@".serviceConfig = lib.optionalAttrs cfg.efficiencyCoreSteering {
        CPUAffinity = "0-3";
      };

      systemd.user.services = lib.optionalAttrs cfg.efficiencyCoreSteering (
        lib.genAttrs
          [
            "pipewire"
            "pipewire-pulse"
            "wireplumber"
            "speakerguardd-v2-session"
            "murmure"
            "rclone-apple"
            "rclone-google"
            "omarchy-quickshare"
            "omarchnix-nearby"
            "kdeconnect"
            "kdeconnectd"
            "kdeconnect-indicator"
            "opencode"
            "ourad"
            "omarchy-shell"
            "omarchnix-reaper"
            "smartconnectd"
            "rencal-notifierd"
          ]
          (name: {
            serviceConfig = {
              CPUAffinity = "0-3";
            }
            //
              lib.optionalAttrs
                (
                  !(builtins.elem name [
                    "pipewire"
                    "pipewire-pulse"
                    "wireplumber"
                    "speakerguardd-v2-session"
                    "omarchy-shell"
                  ])
                )
                {
                  TimerSlackNSec = "50ms";
                };
          })
      );

      systemd.services.nix-daemon.serviceConfig = {
        MemoryHigh = lib.mkDefault "6G";
        MemoryMax = lib.mkDefault "8G";
        CPUQuota = lib.mkDefault "350%";
        CPUWeight = lib.mkDefault 25;
        IOWeight = lib.mkDefault 25;
      }
      // lib.optionalAttrs cfg.efficiencyCoreSteering {
        # Clamp nix-daemon utilization hint (`50% < 571/1024` Blizzard capacity)
        # so Linux EAS packs routine background evaluations/builds onto E-cores
        # (`cpu0..3`) first while still allowing spillover if all E-cores are full,
        # and grant `wheel` write access so `performance` mode can unclamp it live.
        ExecStartPost = [
          "+${pkgs.runtimeShell} -c 'u=/sys/fs/cgroup/system.slice/nix-daemon.service/cpu.uclamp.max; if [ -e \"$u\" ]; then echo 50.00 > \"$u\" 2>/dev/null || true; ${pkgs.coreutils}/bin/chgrp wheel \"$u\" 2>/dev/null || true; ${pkgs.coreutils}/bin/chmod 0664 \"$u\" 2>/dev/null || true; fi'"
        ];
      };

      # Pause uncorked PulseAudio/Electron playback streams after 5 seconds of
      # underrun (`pulse.idle.timeout = 5`) so silent background Electron apps
      # (Antigravity, Codex, Claude) cannot hold the 4-channel FIR voicing
      # convolver and 4x `tas2764` speaker amplifiers active indefinitely.
      services.pipewire.extraConfig.pipewire-pulse = lib.mkIf config.services.pipewire.enable {
        "10-idle-timeout.conf" = {
          "pulse.properties" = {
            "pulse.idle.timeout" = 5;
          };
        };
      };

      # Tune VM & zstd ZRAM reclaim for Apple Silicon 16 KiB pages and unified memory:
      # - page-cluster = 0 avoids 128 KiB (8x 16 KiB) read-ahead decompression per fault
      # - swappiness = 100 balances fast in-RAM zstd ZRAM compression against keeping
      #   warm V8/Electron anonymous heaps resident without excessive kswapd0 thrashing
      boot.kernel.sysctl = {
        "vm.swappiness" = lib.mkDefault 100;
        "vm.page-cluster" = lib.mkDefault 0;
        "vm.watermark_boost_factor" = lib.mkDefault 0;
        "vm.watermark_scale_factor" = lib.mkDefault 125;
        # Bound writeback bursts during builds, independent of installed RAM.
        "vm.dirty_background_bytes" = lib.mkDefault (64 * 1024 * 1024);
        "vm.dirty_bytes" = lib.mkDefault (256 * 1024 * 1024);
        # Coalesce background ext4/NVMe dirty page writebacks (15s instead of 5s)
        # to reduce periodic ANS2 NVMe + E-core wakeups at idle.
        "vm.dirty_writeback_centisecs" = lib.mkDefault 1500;
        "vm.dirty_expire_centisecs" = lib.mkDefault 3000;
      };

      environment.sessionVariables = {
        NIXOS_OZONE_WL = "1";
        MOZ_ENABLE_WAYLAND = "1";
        QT_QPA_PLATFORM = "wayland;xcb";
        GDK_BACKEND = "wayland,x11,*";
        SDL_VIDEODRIVER = "wayland";
      };

      environment.systemPackages =
        with pkgs;
        [
          exfatprogs
          wf-recorder
          wiremix
          bluetui
          impala
          brightnessctl
          pamixer
        ]
        ++ lib.optionals (pkgs.stdenv.hostPlatform.system == "aarch64-linux" && pkgs ? asahi-bless) [
          pkgs.asahi-bless
        ];

      # Protect interactive workloads through the cgroup hierarchy without
      # prohibiting swap for clients that share the compositor's cgroup.
      systemd.slices.user.sliceConfig.MemoryLow = "1G";
      systemd.slices."user-" = {
        overrideStrategy = "asDropin";
        sliceConfig.MemoryLow = "1G";
      };
      systemd.services."user@".serviceConfig.MemoryLow = "1G";
      systemd.user.slices.session.sliceConfig = {
        CPUWeight = 500;
        MemoryLow = "1G";
      };

      environment.etc =
        let
          dailyLimit =
            if cfg.chargeControlEndThreshold != null && cfg.chargeControlEndThreshold < 100 then
              cfg.chargeControlEndThreshold
            else
              90;
        in
        {
          "omarchnix/daily-charge-limit".text = "${toString dailyLimit}\n";
        };

      systemd.tmpfiles.rules = [
        "d /usr/share/omarchy-platform 0755 root root - -"
        "L+ /usr/share/omarchy-platform/display-cutouts.json - - - - ${displayCutoutsJson}"
        "L+ /usr/share/omarchy-platform/audio.json - - - - ${platformAudioJson}"
        "z /sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq 0664 root wheel - -"
        "z /sys/devices/system/cpu/cpufreq/policy4/scaling_max_freq 0664 root wheel - -"
        "z /sys/devices/system/cpu/cpufreq/boost 0664 root wheel - -"
        "z /sys/devices/system/cpu/cpu4/online 0664 root wheel - -"
        "z /sys/devices/system/cpu/cpu5/online 0664 root wheel - -"
        "z /sys/devices/system/cpu/cpu6/online 0664 root wheel - -"
        "z /sys/devices/system/cpu/cpu7/online 0664 root wheel - -"
        "z /sys/fs/cgroup/system.slice/nix-daemon.service/cpu.uclamp.max 0664 root wheel - -"
      ]
      ++ lib.optional (
        cfg.isoLayout != null
      ) "w /sys/module/hid_apple/parameters/iso_layout - - - - ${toString cfg.isoLayout}";

      services.udev.extraRules = ''
        SUBSYSTEM=="power_supply", KERNEL=="macsmc-battery", RUN+="${pkgs.coreutils}/bin/chgrp wheel /sys%p/charge_control_end_threshold /sys%p/charge_control_start_threshold", RUN+="${pkgs.coreutils}/bin/chmod 0664 /sys%p/charge_control_end_threshold /sys%p/charge_control_start_threshold"
        SUBSYSTEM=="leds", KERNEL=="*kbd_backlight*", RUN+="${pkgs.coreutils}/bin/chgrp wheel /sys%p/brightness", RUN+="${pkgs.coreutils}/bin/chmod 0664 /sys%p/brightness"
        SUBSYSTEM=="cpu", KERNEL=="cpu0|cpu4|cpu5|cpu6|cpu7", RUN+="${pkgs.runtimeShell} -c '${pkgs.coreutils}/bin/chgrp wheel /sys/devices/system/cpu/cpufreq/policy*/scaling_max_freq /sys/devices/system/cpu/cpufreq/boost /sys/devices/system/cpu/cpu[4-7]/online 2>/dev/null || true; ${pkgs.coreutils}/bin/chmod 0664 /sys/devices/system/cpu/cpufreq/policy*/scaling_max_freq /sys/devices/system/cpu/cpufreq/boost /sys/devices/system/cpu/cpu[4-7]/online 2>/dev/null || true'"
        # Enable PCIe/USB/GPU Runtime PM autosuspend on Apple Silicon M2 (T8112)
        ACTION=="add", SUBSYSTEM=="pci", TEST=="power/control", ATTR{power/control}="auto"
        ACTION=="add", SUBSYSTEM=="platform", DRIVER=="asahi|aurora|aurora-agx", ATTR{power/runtime_status}=="active|suspended", TEST=="power/autosuspend_delay_ms", RUN+="${pkgs.coreutils}/bin/chgrp wheel /sys%p/power/autosuspend_delay_ms", RUN+="${pkgs.coreutils}/bin/chmod 0664 /sys%p/power/autosuspend_delay_ms"
        # Keep the kernel scheduler on ANS2. Its namespaces share a tag set.
        # Hide internal Apple Silicon iBoot, RecoveryOS, and SEP-encrypted APFS container partitions from desktop volume managers.
        SUBSYSTEM=="block", KERNEL=="nvme0n*", ENV{ID_PART_ENTRY_TYPE}=="69646961-6700-11aa-aa11-00306543ecac|52637672-7900-11aa-aa11-00306543ecac|7c3457ef-0000-11aa-aa11-00306543ecac", ENV{UDISKS_IGNORE}="1"
      '';

      systemd.services.m2air-kbd-backlight = lib.mkIf (cfg.keyboardBacklight.defaultBrightness != null) {
        description = "Seed or enforce MacBook Air M2 keyboard backlight brightness";
        wantedBy = [ "multi-user.target" ];
        after = [
          "multi-user.target"
          "systemd-backlight@leds:kbd_backlight.service"
        ];
        unitConfig.ConditionPathExistsGlob = "/sys/class/leds/*kbd_backlight*/brightness";
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
        };
        script =
          let
            desiredPct = cfg.keyboardBacklight.defaultBrightness;
            enforce = if cfg.keyboardBacklight.enforceOnBoot then "1" else "0";
          in
          ''
            state_dir="/var/lib/omarchnix"
            stamp="$state_dir/configured-kbd-backlight"
            desired="${toString desiredPct}"
            prev=""
            if [ -f "$stamp" ]; then
              prev="$(cat "$stamp" 2>/dev/null || true)"
            fi

            if [ "${enforce}" = "1" ] || [ ! -f "$stamp" ] || [ "$prev" != "$desired" ]; then
              for led in /sys/class/leds/*kbd_backlight*; do
                [ -f "$led/brightness" ] && [ -f "$led/max_brightness" ] || continue
                max_b="$(cat "$led/max_brightness" 2>/dev/null || echo 255)"
                case "$max_b" in
                  ""|*[!0-9]*) max_b=255 ;;
                esac
                raw=$(( (desired * max_b + 50) / 100 ))
                [ "$raw" -gt "$max_b" ] && raw="$max_b"
                [ "$raw" -lt 0 ] && raw=0
                echo "$raw" > "$led/brightness" || true
                for saved in /var/lib/systemd/backlight/*:"$(basename "$led")"; do
                  [ -f "$saved" ] && echo "$raw" > "$saved" || true
                done
              done
              mkdir -p "$state_dir"
              printf '%s\n' "$desired" > "$stamp"
            fi
          '';
      };

      systemd.services.macsmc-battery-thresholds = {
        description = "Configure Apple SMC battery charge thresholds on MacBook Air M2";
        wantedBy = [ "multi-user.target" ];
        after = [ "multi-user.target" ];
        unitConfig.ConditionPathExistsGlob = "/sys/class/power_supply/macsmc-battery/charge_control_end_threshold";
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
        };
        script =
          let
            endThreshold = if cfg.chargeControlEndThreshold != null then cfg.chargeControlEndThreshold else 100;
          in
          ''
            bat="/sys/class/power_supply/macsmc-battery"
            if [ -w "$bat/charge_control_end_threshold" ]; then
              echo ${toString endThreshold} > "$bat/charge_control_end_threshold" || true
            fi
            ${lib.optionalString (cfg.chargeControlStartThreshold != null && endThreshold < 100) ''
              if [ -w "$bat/charge_control_start_threshold" ]; then
                echo ${toString cfg.chargeControlStartThreshold} > "$bat/charge_control_start_threshold" || true
              fi
            ''}
          '';
      };
    })

    (lib.mkIf (cfg.enable && cfg.bootloader.enable) {
      boot.loader = {
        systemd-boot.enable = false;
        efi = {
          canTouchEfiVariables = false;
          efiSysMountPoint = cfg.bootloader.efiSysMountPoint;
        };
        grub = {
          enable = true;
          device = "nodev";
          efiSupport = true;
          efiInstallAsRemovable = true;
          enableCryptodisk = false;
          configurationLimit = cfg.bootloader.configurationLimit;
          extraFiles = lib.mkForce { };
        };
      };
    })

    (lib.mkIf (cfg.enable && cfg.fileSystems.enable) {
      assertions = [
        {
          assertion = cfg.fileSystems.luksUuid != null && cfg.fileSystems.espUuid != null;
          message = "omarchnix.hardware.m2air.fileSystems.enable requires both luksUuid and espUuid to be set.";
        }
      ];

      boot.initrd.luks.devices.cryptroot = {
        device = "/dev/disk/by-uuid/${cfg.fileSystems.luksUuid}";
        allowDiscards = true;
        # Inline hardware AES-XTS (~18.3 GB/s per P-core, 95.9 GB/s 8-core on M2)
        # avoids bouncing every 4 KiB read/write across unbound kcryptd workqueues.
        bypassWorkqueues = true;
      };

      fileSystems."/" = {
        device = "/dev/mapper/cryptroot";
        fsType = "ext4";
        options = [
          "defaults"
          "noatime"
        ];
      };

      fileSystems."/boot" = {
        device = "/dev/disk/by-uuid/${cfg.fileSystems.espUuid}";
        fsType = "vfat";
        options = [
          "fmask=0077"
          "dmask=0077"
        ];
      };
    })
  ];
}
