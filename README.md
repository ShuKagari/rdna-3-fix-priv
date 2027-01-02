# Automated RDNA 3 Builds

Daily GitHub Actions workflow that checks upstream updates for three ports, applies two native Windows RDNA 3 hang fixes idempotently (skipping any fix already merged upstream), bundles each port's matching official launcher, and publishes archives with `SHA256SUMS.txt` to GitHub Releases.

## Tracked Ports

| Port | Upstream Source | Official Launcher Bundled | Output Archive |
| --- | --- | --- | --- |
| **Vodka Continued** | `https://git.gtahub.st/ClemEsBot1/vodka-continued.git` (`main` + PR `#798`/`#799` head SHAs) | `vodka-continued-launcher.exe` | `vodka-continued-win64.zip` |
| **Tequila** | `https://github.com/recompdev/tequila.git` (`main`) | `tequila-launcher.exe` | `tequila-win64.zip` |
| **Suspect Native** | `https://github.com/DKSus17/Suspect/releases/latest` (`Suspect-Native-*-source.zip`) | `Suspect-Launcher.exe` | `suspect-native-win64.zip` |

## Applied RDNA 3 Fixes

1. **Export `SV_Depth = SV_Position.z` on discarding re-Z pixel shaders (+ `0xa565_0efa_ef27_41c6`)**
   - Vodka Continued: open PR `#798` (`pulls/798.diff`), switch `LARP_REZ_DEPTH`.
   - Tequila: `crates/larp-shader/src/emit/{mod.rs,lower.rs}` (`LARP_REZ_DEPTH` in `LATER_SWITCHES`, explicit `rdna3` PCI ID detection in `TranslatorFacts`, `OWN_DEPTH`, `export_own_depth`, plus unit tests).
   - Suspect Native: `crates/suspect-shader/src/lib.rs` (registers `LARP_REZ_DEPTH` and `SUSPECT_NATIVE_REZ_DEPTH` in `SWITCHES`) and `crates/suspect-shader/src/emit/lower.rs` (default `matches!(super::radeon(), Some(super::Radeon::Later))`, plus unit tests).
2. **Disable conservative rasterization on cable mesh `0x38ad_582f_523f_d7cf`**
   - Vodka Continued: open PR `#799` (`pulls/799.diff`), switch `LARP_PLAIN_RASTER_CABLES`.
   - Tequila: `native/crates/tequila-pc/src/render/pipelines.rs` (`plain_raster_cables` in `state_of` and PSO cache key) and `crates/larp-gpu/src/pipeline/host.rs` (`plain_raster` in `HostPipeline::new`, using explicit `TranslatorFacts::rdna3`).
   - Suspect Native: `native/crates/suspect-pc/src/render/pipelines.rs` (`SUSPECT_NATIVE_PLAIN_RASTER_CABLES` / `LARP_PLAIN_RASTER_CABLES`).

### Environment Switches

- `LARP_REZ_DEPTH` / `SUSPECT_NATIVE_REZ_DEPTH`: unset/empty uses the native RDNA 3 default; `0`/`off`/`false`/`no`/`none` disables; `1`/`on` forces on.
- `LARP_PLAIN_RASTER_CABLES` / `SUSPECT_NATIVE_PLAIN_RASTER_CABLES`: unset/empty uses the native RDNA 3 default; `0`/`off`/`false`/`no` keeps conservative rasterization; `1`/`on`/`true`/`yes` forces off.

## Efficiency, Verification & Reliability

- **Low-cost upstream checks**: `check` and `notify-failure` run on `ubuntu-latest`; only the build jobs run on `windows-latest`.
- **Caching**: per-port `sccache` (`mozilla-actions/sccache-action@v0.0.11` + `actions/cache@v4`), Cargo registry/git cache, DirectX 12 Agility SDK `1.620.2` cache, and Vodka Continued FidelityFX SDK v2.4.0 cache (`LARP_FFX_DIR`).
- **Per-port fault isolation**: `check_upstream.py` queries only selected ports and isolates temporary upstream outages so healthy ports can still build while flagging `had_errors`.
- **Upstream integrity verification**: downloaded official release archives and `Suspect-Launcher.exe` are checked against upstream `SHA256SUMS.txt` before repackaging.
- **Fast post-patch shader unit tests**: each build runs focused `larp-shader` / `suspect-shader` unit tests right after patching, before the long fat-LTO release build.
- **Path remapping**: all three builds apply `--remap-path-prefix` (and `/d1trimfile` where applicable) so runner paths are stripped from panic messages.
- **Automated release pruning**: after publishing a new release for a port, superseded releases and tags with the same port prefix (`vodka-continued-*`, `tequila-*`, `suspect-native-*`) are automatically deleted.
- **Automated failure alerts**: `notify-failure` opens/updates an `[Automated] Daily RDNA 3 Build Failure` GitHub Issue on any failure or degraded upstream check, and closes it automatically once a full run recovers.

## SDK & Launcher Handling

- **Vodka Continued**: caches and runs `scripts/fetch-ffx.ps1` (`LARP_FFX_DIR`) before `cargo build`, reuses the official launcher's `VODKA-BUILD-ID`, reuses official `shader-replace/` assets when `shaders/` is unchanged since the official tag, and bundles `vodka-continued-launcher.exe`.
- **Tequila**: downloads and SHA-256-verifies DirectX 12 Agility SDK `1.620.2` (`D3D12Core.dll` + `LICENSE.txt`), preserves the official launcher's `TEQUILA-BUILD-ID`, builds `native/` sequentially, then builds `tequila.exe` with `--features native-pack`, and bundles `tequila-launcher.exe`.
- **Suspect Native**: downloads and SHA-256-verifies DirectX 12 Agility SDK `1.620.2` (`D3D12Core.dll` + `microsoft-d3d12-license.txt`), builds `native/` sequentially, then builds `suspect-native.exe` embedding the native parts and `D3D12Core.dll`, packaged alongside the matching official `Suspect-Launcher.exe`.

## Vodka Continued: Verifying the Patch & Refreshing Shaders

1. Confirm **Settings → Launcher → Folders → VODKA core** points to the patched `vodka-continued.exe`. Because the patched binary intentionally keeps the official `VODKA-BUILD-ID`, extracting to a new folder can silently leave the launcher pointing at an older stock `vodka-continued.exe`.
2. Manually run **Prepare shaders only** once after updating and confirm the summary reports `newly translated > 0`. The launcher's `"Shaders ready"` indicator is cached per app version/driver/path and does not detect binary or env-var changes within the same release.
3. Check `launcher.log` for:
   - `host device: vendor policy` showing `family=Rdna3` and `quirks=...,plain-raster-cables,rez-depth`
   - `cables: drawn without conservative rasterization`

`scripts/patch_vodka.py` falls back to fetching the git merge-commit diff whenever Forgejo's `pulls/<N>.diff` returns an empty response after a PR merges into `next-release` ahead of `main`. It also idempotently broadens `GpuFamily::Rdna3` in `crates/larp-gpu/src/vendor.rs` to cover Navi 31/32/33 (`0x7440..=0x749F`, `0x73F0`) and RDNA 3/3.5 APUs (`0x15BF`, `0x15C8`, `0x1900`, `0x150E`, `0x1586`, `0x1114`).

## Upstream Update Tracking

The workflow runs daily at **06:00 UTC** via `.github/workflows/daily-rdna3-builds.yml`.

Before building, `scripts/check_upstream.py` queries existing published GitHub Releases and checks:
1. Embedded `<!-- upstream-state: {...} -->` JSON marker (`upstream_key` includes Vodka PR `#798`/`#799` head SHAs, with backward compatibility for the initial release marker)
2. Exact release tag name when no `upstream-state` marker is present (`vodka-continued-<ver>-<sha7>`, `tequila-<tag>-<sha7>`, `suspect-native-<tag>`)

## Manual Runs (`workflow_dispatch`)

Available inputs:
- `ports`: `all` (default), `vodka`, `tequila`, or `suspect`
- `force_rebuild`: `true`/`false` (default `false`) — rebuild even if already released
- `skip_publish`: `true`/`false` (default `false`) — upload workflow artifacts only, without creating a GitHub Release

## Scripts

- `scripts/check_upstream.py` — upstream commit/PR/release detection, fault isolation, step summary, and GitHub Release state comparison
- `scripts/patch_vodka.py` — idempotent PR `#798` / `#799` patcher for Vodka Continued (with git merge-commit diff fallback, broadened `GpuFamily::Rdna3` PCI IDs, and startup quirk logging)
- `scripts/patch_tequila.py` — idempotent RDNA 3 patcher for Tequila (explicit `rdna3` PCI IDs + unit tests)
- `scripts/patch_suspect.py` — idempotent RDNA 3 patcher for Suspect Native (`SWITCHES` + unit tests)
- `scripts/get-agility-sdk.ps1` — downloads and verifies DirectX 12 Agility SDK `1.620.2`
- `scripts/build-vodka.ps1` — builds and packages Vodka Continued
- `scripts/build-tequila.ps1` — builds and packages Tequila (classic + native)
- `scripts/build-suspect.ps1` — builds and packages Suspect Native
