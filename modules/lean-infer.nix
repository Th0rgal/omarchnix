{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.lean-infer;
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
        // cfg.environment;
      serviceConfig = {
        ExecStart = lib.escapeShellArgs (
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
          ++ lib.optional cfg.cdspPassthrough "--cdsp"
          ++ cfg.extraArgs
        );
        Restart = "on-failure";
        RestartSec = "2s";
        DynamicUser = true;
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
        DevicePolicy = "closed";
        # systemd expands globs on kernel device groups, never on /dev paths.
        # Include common misc-device paths for drivers sharing major 10.
        DeviceAllow = [
          "char-adsprpc-smd* rw"
          "char-fastrpc* rw"
          "char-dma_heap* rw"
          "char-dma-heap* rw"
          "/dev/adsprpc-smd rw"
          "/dev/adsprpc-smd-secure rw"
          "/dev/fastrpc-cdsp rw"
          "/dev/fastrpc-cdsp-secure rw"
          "/dev/dma_heap/system rw"
          "/dev/dma_heap/system-uncached rw"
          "/dev/dma_heap/qcom,system rw"
          "/dev/dma_heap/qcom,system-uncached rw"
        ]
        ++ lib.optionals cfg.vulkanPassthrough [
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
