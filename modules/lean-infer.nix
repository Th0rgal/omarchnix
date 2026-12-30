{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.lean-infer;

  serverArgs = lib.escapeShellArgs (
    [
      (lib.getExe cfg.package)
      "--host"
      cfg.host
      "--port"
      (toString cfg.port)
      "--mtp-width"
      (toString cfg.mtpWidth)
      "--prefix-entries"
      (toString cfg.prefixEntries)
    ]
    ++ lib.optionals (cfg.servedModelName != null) [
      "--served-model-name"
      cfg.servedModelName
    ]
    ++ lib.optional cfg.lazyLoad "--lazy-load"
    ++ lib.optionals (cfg.idleUnloadSec > 0) [
      "--idle-unload-sec"
      (toString cfg.idleUnloadSec)
    ]
    ++ lib.optional cfg.cdspPassthrough "--cdsp"
    ++ cfg.extraArgs
  );

  residentStart = pkgs.writeShellScript "lean-infer-resident-start" ''
    set -eu
    THERMAL_FILE="''${LINFER_VULKAN_GUARD:-''${RUNTIME_DIRECTORY:-/run/lean-infer}/thermal}"
    write_thermal() {
      bt=280
      if [ -r /sys/class/power_supply/battery/temp ]; then
        raw="$(cat /sys/class/power_supply/battery/temp 2>/dev/null || echo 280)"
        case "$raw" in [0-9]*) bt="$raw" ;; esac
      fi
      st=0
      if [ "$bt" -ge 465 ]; then st=3
      elif [ "$bt" -ge 450 ]; then st=2
      elif [ "$bt" -ge 430 ]; then st=1
      fi
      printf '%d %d.%d00\n' "$st" "$((bt / 10))" "$((bt % 10))" > "''${THERMAL_FILE}.tmp"
      mv "''${THERMAL_FILE}.tmp" "$THERMAL_FILE"
    }
    if [ "$THERMAL_FILE" != "off" ]; then
      write_thermal
      (
        while true; do
          sleep 5
          write_thermal || true
        done
      ) &
    fi
    export LINFER_VULKAN_GUARD="$THERMAL_FILE"
    exec ${serverArgs}
  '';
in
{
  options.services.lean-infer = {
    enable = lib.mkEnableOption "lean-infer local NPU OpenAI-compatible inference server";

    cdspPassthrough = lib.mkEnableOption ''
      Android FastRPC via the Bionic helper. The container must already expose
      /system, /vendor, /apex and the CDSP and DMA heap device nodes. Set
      supplementaryGroups to the groups owning those nodes on the device
    '';

    vulkanPassthrough = lib.mkEnableOption ''
      Vulkan 1.1 compute acceleration (e.g. Adreno 830 Turnip KGSL /dev/kgsl-3d0
      or DRM render nodes) for large dense projections such as lm_head.
    '';

    residentVulkan = lib.mkEnableOption ''
      Unified-memory resident Vulkan Qwen4 engine (`LINFER_RESIDENT=vulkan`) with
      direct `io_uring` expert paging and sysfs battery thermal guard.
    '';

    package = lib.mkPackageOption pkgs "lean-infer" { };

    host = lib.mkOption {
      type = lib.types.str;
      default = "127.0.0.1";
      description = "Address `linfer-serve` binds. Defaults to loopback so the server is not exposed on the network.";
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 8090;
      description = "TCP port for the OpenAI-compatible HTTP API.";
    };

    mtpWidth = lib.mkOption {
      type = lib.types.ints.between 1 8;
      default = 8;
      description = "MTP draft-tree width passed to `--mtp-width` (1..8).";
    };

    prefixEntries = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 0;
      description = "UFS prefix-cache entries passed to `--prefix-entries`.";
    };

    servedModelName = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Optional canonical model ID passed to `--served-model-name` (e.g. `qwen4-35b-a3b-heretic-v3`).";
    };

    lazyLoad = lib.mkEnableOption ''
      lazy model loading (`--lazy-load`): bind `host:port` immediately with 0 MiB
      resident model RAM and open `--model` transparently on the first inference request
    '';

    idleUnloadSec = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 0;
      description = "Idle timeout in seconds (`--idle-unload-sec`) after which the resident model session is unloaded (0 disables).";
    };

    extraArgs = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [
        "--max-requests"
        "0"
      ];
      description = "Extra arguments appended to `linfer-serve`.";
    };

    environment = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      example = {
        ADSP_LIBRARY_PATH = "/vendor/dsp/cdsp";
      };
      description = "Environment variables passed to the `lean-infer` systemd service.";
    };

    supplementaryGroups = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [
        "render"
        "video"
      ];
      description = "Supplementary groups for the service (for example `render` and `video` for device access).";
    };

    readOnlyPaths = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Extra paths mounted read-only into the service (`ProtectSystem = strict` hides the rest).";
    };

    readWritePaths = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Extra paths the service may write (`ProtectSystem = strict` otherwise denies writes outside state/cache).";
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.services.lean-infer = {
      description = "lean-infer OpenAI-compatible local inference server";
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" ];
      environment =
        lib.optionalAttrs cfg.cdspPassthrough {
          LINFER_CDSP_BIONIC = "${cfg.package}/libexec/linfer-cdsp-bionic";
          ADSP_LIBRARY_PATH = "${cfg.package}/lib/linfer;/vendor/dsp/cdsp;/vendor/lib/rfsa/adsp;/vendor/dsp";
        }
        // lib.optionalAttrs cfg.vulkanPassthrough {
          LINFER_VULKAN = "1";
          LD_LIBRARY_PATH = lib.makeLibraryPath [ pkgs.vulkan-loader ];
        }
        // lib.optionalAttrs cfg.residentVulkan {
          LINFER_RESIDENT = "vulkan";
          HOME = "/var/cache/lean-infer";
          XDG_CACHE_HOME = "/var/cache/lean-infer";
          LD_LIBRARY_PATH = lib.makeLibraryPath [ pkgs.vulkan-loader ];
        }
        // cfg.environment;
      serviceConfig = {
        ExecStart = if cfg.residentVulkan then "${residentStart}" else serverArgs;
        Restart = "on-failure";
        RestartSec = "2s";
        DynamicUser = true;
        RuntimeDirectory = "lean-infer";
        StateDirectory = "lean-infer";
        CacheDirectory = "lean-infer";
        LimitMEMLOCK = "infinity";
        PrivateTmp = true;
        NoNewPrivileges = true;
        ProtectSystem = "strict";
        ProtectHome = true;
      }
      // lib.optionalAttrs cfg.cdspPassthrough {
        BindReadOnlyPaths = [
          "/system"
          "/vendor"
          "/apex"
        ];
      }
      // lib.optionalAttrs (cfg.cdspPassthrough || cfg.vulkanPassthrough || cfg.residentVulkan) {
        DevicePolicy = "closed";
        # systemd expands globs on kernel device groups, never on /dev paths.
        # Include common misc-device paths for drivers sharing major 10.
        DeviceAllow =
          lib.optionals (cfg.cdspPassthrough || cfg.residentVulkan) [
            "char-dma_heap* rw"
            "char-dma-heap* rw"
            "/dev/dma_heap/system rw"
            "/dev/dma_heap/system-uncached rw"
            "/dev/dma_heap/qcom,system rw"
            "/dev/dma_heap/qcom,system-uncached rw"
          ]
          ++ lib.optionals cfg.cdspPassthrough [
            "char-adsprpc-smd* rw"
            "char-fastrpc* rw"
            "/dev/adsprpc-smd rw"
            "/dev/adsprpc-smd-secure rw"
            "/dev/fastrpc-cdsp rw"
            "/dev/fastrpc-cdsp-secure rw"
          ]
          ++ lib.optionals (cfg.vulkanPassthrough || cfg.residentVulkan) [
            "char-kgsl* rw"
            "/dev/kgsl-3d0 rw"
            "char-drm rw"
            "/dev/dri/renderD128 rw"
          ];
      }
      // lib.optionalAttrs (cfg.supplementaryGroups != [ ]) {
        SupplementaryGroups = cfg.supplementaryGroups;
      }
      // lib.optionalAttrs (cfg.readOnlyPaths != [ ]) {
        ReadOnlyPaths = cfg.readOnlyPaths;
      }
      // lib.optionalAttrs (cfg.readWritePaths != [ ]) {
        ReadWritePaths = cfg.readWritePaths;
      };
    };
  };
}
