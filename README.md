# Automated RDNA 3 Builds

Daily GitHub Actions workflow (`windows-latest`) that checks upstream updates for three ports, applies two native Windows RDNA 3 hang fixes idempotently (skipping any fix already merged upstream), bundles each port's matching official launcher, and publishes archives with `SHA256SUMS.txt` to GitHub Releases.

## Tracked Ports

| Port | Upstream Source | Official Launcher Bundled | Output Archive |
| --- | --- | --- | --- |
| **Vodka Continued** | `https://git.gtahub.st/ClemEsBot1/vodka-continued.git` (`main`) | `vodka-continued-launcher.exe` | `vodka-continued-win64.zip` |
| **Tequila** | `https://github.com/recompdev/tequila.git` (`main`) | `tequila-launcher.exe` | `tequila-win64.zip` |
| **Suspect Native** | `https://github.com/DKSus17/Suspect/releases/latest` (`Suspect-Native-*-source.zip`) | `Suspect-Launcher.exe` | `suspect-native-win64.zip` |

## Applied RDNA 3 Fixes

1. **Export `SV_Depth = SV_Position.z` on discarding re-Z pixel shaders (+ `0xa565_0efa_ef27_41c6`)**
   - Vodka Continued: open PR `#798` (`pulls/798.diff`), switch `LARP_REZ_DEPTH`.
   - Tequila: `crates/larp-shader/src/emit/{mod.rs,lower.rs}` (`LARP_REZ_DEPTH` in `LATER_SWITCHES`, `OWN_DEPTH`, `export_own_depth`).
   - Suspect Native: `crates/suspect-shader/src/emit/lower.rs` (`SUSPECT_NATIVE_REZ_DEPTH` / `LARP_REZ_DEPTH`, default `matches!(super::radeon(), Some(super::Radeon::Later))`).
2. **Disable conservative rasterization on cable mesh `0x38ad_582f_523f_d7cf`**
   - Vodka Continued: open PR `#799` (`pulls/799.diff`), switch `LARP_PLAIN_RASTER_CABLES`.
   - Tequila: `native/crates/tequila-pc/src/render/pipelines.rs` (`plain_raster_cables` in `state_of` and PSO cache key) and `crates/larp-gpu/src/pipeline/host.rs` (`plain_raster` in `HostPipeline::new`).
   - Suspect Native: `native/crates/suspect-pc/src/render/pipelines.rs` (`SUSPECT_NATIVE_PLAIN_RASTER_CABLES` / `LARP_PLAIN_RASTER_CABLES`).

### Environment Switches

- `LARP_REZ_DEPTH` / `SUSPECT_NATIVE_REZ_DEPTH`: unset/empty uses the native RDNA 3 default; `0`/`off`/`false`/`no`/`none` disables; `1`/`on` forces on.
- `LARP_PLAIN_RASTER_CABLES` / `SUSPECT_NATIVE_PLAIN_RASTER_CABLES`: unset/empty uses the native RDNA 3 default; `0`/`off`/`false`/`no` keeps conservative rasterization; `1`/`on`/`true`/`yes` forces off.

## SDK & Launcher Handling

- **Vodka Continued**: runs `scripts/fetch-ffx.ps1` before `cargo build`, reuses the official launcher's `VODKA-BUILD-ID` so `vodka-continued-launcher.exe` accepts the rebuilt `vodka-continued.exe`, and reuses official `shader-replace/` assets when `shaders/` is unchanged since the official release tag.
- **Tequila**: downloads and SHA-256-verifies DirectX 12 Agility SDK `1.620.2` (`D3D12Core.dll` + `LICENSE.txt`), preserves the official launcher's `TEQUILA-BUILD-ID`, builds `native/` (`tequila_native.dll`, `tequila-native.exe`) sequentially, then builds `tequila.exe` with `--features native-pack`.
- **Suspect Native**: downloads and SHA-256-verifies DirectX 12 Agility SDK `1.620.2` (`D3D12Core.dll` + `microsoft-d3d12-license.txt`), builds `native/` (`suspect_native.dll`, `suspect-native-maker.exe`) sequentially, then builds `suspect-native.exe` embedding the native parts and `D3D12Core.dll`, packaged alongside the matching official `Suspect-Launcher.exe`.

## Upstream Update Tracking

The workflow runs daily at **06:00 UTC** via `.github/workflows/daily-rdna3-builds.yml`.

Before building, `scripts/check_upstream.py` queries existing published GitHub Releases in this repository and checks both:
1. Release tag name (`vodka-continued-<ver>-<sha7>`, `tequila-<tag>-<sha7>`, `suspect-native-<tag>`)
2. Embedded `<!-- upstream-state: {...} -->` JSON marker in release notes

A port is skipped when its current upstream commit/release is already published.

## Manual Runs (`workflow_dispatch`)

Available inputs:
- `ports`: `all` (default), `vodka`, `tequila`, or `suspect`
- `force_rebuild`: `true`/`false` (default `false`) — rebuild even if already released
- `skip_publish`: `true`/`false` (default `false`) — upload workflow artifacts only, without creating a GitHub Release

## Scripts

- `scripts/check_upstream.py` — upstream commit/release detection and GitHub Release state comparison
- `scripts/patch_vodka.py` — idempotent PR `#798` / `#799` patcher for Vodka Continued
- `scripts/patch_tequila.py` — idempotent RDNA 3 patcher for Tequila
- `scripts/patch_suspect.py` — idempotent RDNA 3 patcher for Suspect Native
- `scripts/get-agility-sdk.ps1` — downloads and verifies DirectX 12 Agility SDK `1.620.2`
- `scripts/build-vodka.ps1` — builds and packages Vodka Continued
- `scripts/build-tequila.ps1` — builds and packages Tequila (classic + native)
- `scripts/build-suspect.ps1` — builds and packages Suspect Native

## Publishing This Repo to GitHub

```bash
git remote add origin https://github.com/<you>/<repo>.git
git push -u origin main
```

Once pushed, enable Actions read/write workflow permissions if needed (**Settings → Actions → General → Workflow permissions**).
