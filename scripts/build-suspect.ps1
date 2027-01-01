param(
    [Parameter(Mandatory = $true)] [string]$OfficialTag,
    [Parameter(Mandatory = $true)] [string]$NativeVersion,
    [Parameter(Mandatory = $true)] [string]$SourceZipUrl,
    [Parameter(Mandatory = $true)] [string]$LauncherUrl,
    [Parameter(Mandatory = $true)] [string]$AgilityDir,
    [Parameter(Mandatory = $true)] [string]$WorkDir,
    [Parameter(Mandatory = $true)] [string]$OutDir,
    [Parameter(Mandatory = $true)] [string]$PatchSummaryOut,
    [string]$UpstreamSumsUrl = ''
)

$ErrorActionPreference = 'Stop'
$scriptsDir = $PSScriptRoot
$targetTriple = 'x86_64-pc-windows-msvc'
$userAgent = 'rdna3-auto-builds/1.0 (curl-compatible)'

function Invoke-Native([string]$Dir, [hashtable]$EnvVars, [scriptblock]$Cmd) {
    $saved = @{}
    foreach ($k in $EnvVars.Keys) {
        $saved[$k] = [Environment]::GetEnvironmentVariable($k, 'Process')
        $val = $EnvVars[$k]
        if ($null -eq $val) {
            Remove-Item -LiteralPath "Env:$k" -ErrorAction SilentlyContinue
        } else {
            [Environment]::SetEnvironmentVariable($k, [string]$val, 'Process')
        }
    }
    Push-Location -LiteralPath $Dir
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $global:LASTEXITCODE = 0
        & $Cmd
        if ($LASTEXITCODE -ne 0) {
            throw "Command in '$Dir' failed with exit code $LASTEXITCODE."
        }
    } finally {
        $ErrorActionPreference = $prevPref
        Pop-Location
        foreach ($k in $saved.Keys) {
            if ($null -eq $saved[$k]) {
                Remove-Item -LiteralPath "Env:$k" -ErrorAction SilentlyContinue
            } else {
                [Environment]::SetEnvironmentVariable($k, $saved[$k], 'Process')
            }
        }
    }
}

function Find-Dxc {
    if ($env:DXC) {
        $cmd = Get-Command -Name $env:DXC -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $cmd) { throw "DXC points to '$env:DXC', which could not be found." }
        return $cmd.Source
    }
    $kits = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin'
    foreach ($root in @($kits, 'C:\VulkanSDK')) {
        $rel = if ($root -eq $kits) { 'x64\dxc.exe' } else { 'Bin\dxc.exe' }
        $versions = Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue |
            Where-Object Name -Match '^\d+\.\d+(\.\d+){0,2}$' |
            Sort-Object { [version]$_.Name } -Descending
        foreach ($v in $versions) {
            $cand = Join-Path $v.FullName $rel
            if (Test-Path -LiteralPath $cand -PathType Leaf) { return $cand }
        }
    }
    $cmd = Get-Command -Name dxc.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    throw 'DXC (dxc.exe) could not be found.'
}

function Download-WithRetry([string]$Uri, [string]$OutFile) {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $Uri -OutFile $OutFile -Headers @{ 'User-Agent' = $userAgent }
            return
        } catch {
            if ($attempt -eq 3) { throw }
            Write-Warning "Download attempt $attempt failed for $Uri`: $_"
            Start-Sleep -Seconds (5 * $attempt)
        }
    }
}

function Assert-UpstreamSha256([string]$SumsFile, [string]$AssetName, [string]$LocalFile) {
    $expected = $null
    foreach ($line in Get-Content -LiteralPath $SumsFile) {
        if ($line -match '^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$') {
            $name = $Matches[2].Trim()
            if ($name -eq $AssetName -or ($name -replace '\\', '/').EndsWith('/' + $AssetName)) {
                $expected = $Matches[1].ToLowerInvariant()
                break
            }
        }
    }
    if (-not $expected) {
        throw "Could not find SHA-256 entry for '$AssetName' in '$SumsFile'."
    }
    $actual = (Get-FileHash -LiteralPath $LocalFile -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $expected) {
        throw "SHA-256 mismatch for '$AssetName': expected $expected, got $actual."
    }
    Write-Host "Verified upstream SHA-256 for $AssetName ($actual)."
}

function Join-RustFlags([string]$RepoPath, [string[]]$BaseFlags) {
    $user = [Environment]::GetFolderPath('UserProfile')
    $cargo = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $user '.cargo' }
    $rustup = if ($env:RUSTUP_HOME) { $env:RUSTUP_HOME } else { Join-Path $user '.rustup' }
    $remap = @(
        "--remap-path-prefix=$user=~",
        "--remap-path-prefix=$RepoPath=suspect-native",
        "--remap-path-prefix=$rustup=rustup",
        "--remap-path-prefix=$cargo=cargo"
    )
    (@($BaseFlags) + $remap | Where-Object { $_ }) -join [string][char]0x1F
}

function Write-NormalizedZip([string]$SourceDir, [string]$ZipPath) {
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    if (Test-Path -LiteralPath $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }
    $root = (Resolve-Path -LiteralPath $SourceDir).ProviderPath.TrimEnd('\', '/')
    $archive = [IO.Compression.ZipFile]::Open($ZipPath, [IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($file in Get-ChildItem -LiteralPath $root -Recurse -File | Sort-Object FullName) {
            $rel = $file.FullName.Substring($root.Length + 1).Replace('\', '/')
            [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $archive, $file.FullName, $rel, [IO.Compression.CompressionLevel]::Optimal
            )
        }
    } finally {
        $archive.Dispose()
    }
}

$WorkDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($WorkDir)
$OutDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutDir)
$AgilityDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($AgilityDir)
$PatchSummaryOut = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PatchSummaryOut)
New-Item -ItemType Directory -Force -Path $WorkDir, $OutDir | Out-Null

$sourceZip = Join-Path $WorkDir 'suspect-native-source.zip'
$upstreamSums = Join-Path $WorkDir 'upstream-SHA256SUMS.txt'
$extractDir = Join-Path $WorkDir 'source'
$launcherExe = Join-Path $WorkDir 'Suspect-Launcher.exe'
$payload = Join-Path $WorkDir 'payload'

foreach ($p in @($extractDir, $payload)) {
    if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force }
}

Write-Host "Ensuring DirectX 12 Agility SDK 1.620.2..."
& (Join-Path $scriptsDir 'get-agility-sdk.ps1') -Dest $AgilityDir

Write-Host "Downloading Suspect Native source ($SourceZipUrl)..."
Download-WithRetry $SourceZipUrl $sourceZip
Write-Host "Downloading matching official Suspect-Launcher.exe ($LauncherUrl)..."
Download-WithRetry $LauncherUrl $launcherExe

if ($UpstreamSumsUrl) {
    Write-Host "Verifying downloaded source zip and launcher against upstream SHA256SUMS.txt..."
    Download-WithRetry $UpstreamSumsUrl $upstreamSums
    Assert-UpstreamSha256 $upstreamSums "Suspect-Native-$NativeVersion-source.zip" $sourceZip
    Assert-UpstreamSha256 $upstreamSums 'Suspect-Launcher.exe' $launcherExe
}

Expand-Archive -LiteralPath $sourceZip -DestinationPath $extractDir -Force

$cargoHit = Get-ChildItem -LiteralPath $extractDir -Recurse -Filter 'Cargo.toml' -File |
    Where-Object {
        Test-Path -LiteralPath (Join-Path $_.Directory.FullName 'native\Cargo.toml') -PathType Leaf
    } | Select-Object -First 1
if (-not $cargoHit) {
    throw "Could not find Suspect Native workspace root (Cargo.toml + native\Cargo.toml) in $sourceZip."
}
$sourceRoot = $cargoHit.Directory.FullName
Write-Host "Suspect Native source root: $sourceRoot"

Write-Host "Applying RDNA 3 patches to Suspect Native..."
Invoke-Native $sourceRoot @{} { python (Join-Path $scriptsDir 'patch_suspect.py') $sourceRoot --summary-out $PatchSummaryOut }

Write-Host "Ensuring Rust toolchain from rust-toolchain.toml..."
Invoke-Native $sourceRoot @{} { rustup show active-toolchain }

Write-Host "Running fast post-patch suspect-shader unit tests..."
$lowerText = Get-Content -Raw -LiteralPath (Join-Path $sourceRoot 'crates\suspect-shader\src\emit\lower.rs')
if ($lowerText -match 'mod\s+rez_depth_patch_tests\b') {
    Invoke-Native $sourceRoot @{} { cargo test --locked -p suspect-shader --lib rez_depth_patch_tests }
}

$dxc = Find-Dxc
Write-Host "Using DXC: $dxc"

$plainPaths = @{
    CC_SHELL_ESCAPED_FLAGS = '1'
    CFLAGS = "'/d1trimfile:$sourceRoot\'"
}
$nativeDir = Join-Path $sourceRoot 'native'
$nativeOut = Join-Path $nativeDir "target\$targetTriple\release"

Write-Host "Building Suspect Native library and maker tool sequentially..."
$nativeEnv = @{
    DXC = $dxc
    RUSTFLAGS = $null
    CARGO_ENCODED_RUSTFLAGS = Join-RustFlags $sourceRoot @()
    SUSPECT_NATIVE_BUILD_ID = $NativeVersion
    SUSPECT_NATIVE_COMMIT = $OfficialTag
    CARGO_PROFILE_RELEASE_LTO = 'fat'
    CARGO_PROFILE_RELEASE_CODEGEN_UNITS = '1'
} + $plainPaths
Invoke-Native $nativeDir $nativeEnv { cargo build --release --locked -p suspect-native-maker --lib --target $targetTriple }
Invoke-Native $nativeDir $nativeEnv { cargo build --release --locked -p suspect-native-maker --bin suspect-native-maker --target $targetTriple }

foreach ($name in @('suspect_native.dll', 'suspect-native-maker.exe')) {
    $builtNative = Join-Path $nativeOut $name
    if (-not (Test-Path -LiteralPath $builtNative -PathType Leaf)) {
        throw "Missing built native artifact: $builtNative"
    }
}

Write-Host "Building suspect-native.exe with embedded native parts and D3D12Core.dll..."
$appEnv = @{
    DXC = $dxc
    RUSTFLAGS = $null
    CARGO_ENCODED_RUSTFLAGS = Join-RustFlags $sourceRoot @()
    SUSPECT_NATIVE_NATIVE_DIR = $nativeOut
    SUSPECT_NATIVE_D3D12_DIR = $AgilityDir
    SUSPECT_NATIVE_BUILD = $NativeVersion
    SUSPECT_NATIVE_BUILD_ID = $NativeVersion
    SUSPECT_NATIVE_COMMIT = $OfficialTag
    SUSPECT_NATIVE_NATIVE_LIST = $null
    SUSPECT_NATIVE_EMBED_DLSS5 = $null
    SUSPECT_NATIVE_EMBED_LATEWARP = $null
    CARGO_PROFILE_RELEASE_LTO = 'fat'
    CARGO_PROFILE_RELEASE_CODEGEN_UNITS = '1'
} + $plainPaths
Invoke-Native $sourceRoot $appEnv { cargo build --release --locked -p suspect-native --target $targetTriple }

$builtExe = Join-Path $sourceRoot "target\$targetTriple\release\suspect-native.exe"
if (-not (Test-Path -LiteralPath $builtExe -PathType Leaf)) {
    throw "Missing built binary: $builtExe"
}
$builtSize = (Get-Item -LiteralPath $builtExe).Length
if ($builtSize -lt 20MB) {
    throw "Built suspect-native.exe is unexpectedly small ($builtSize bytes); native parts or D3D12Core.dll may not be embedded."
}

$exeName = "Suspect-Native-$NativeVersion.exe"
New-Item -ItemType Directory -Force -Path $payload, (Join-Path $payload 'licenses') | Out-Null
Copy-Item -LiteralPath $builtExe -Destination (Join-Path $payload $exeName) -Force
Copy-Item -LiteralPath $launcherExe -Destination (Join-Path $payload 'Suspect-Launcher.exe') -Force

foreach ($doc in @('LICENSE', 'NOTICE.md', 'CREDITS.md', 'THIRD-PARTY-NOTICES.md')) {
    $srcDoc = Join-Path $sourceRoot $doc
    if (Test-Path -LiteralPath $srcDoc -PathType Leaf) {
        Copy-Item -LiteralPath $srcDoc -Destination (Join-Path $payload $doc) -Force
    }
}
$d3d12License = Join-Path $AgilityDir 'microsoft-d3d12-license.txt'
if (Test-Path -LiteralPath $d3d12License -PathType Leaf) {
    Copy-Item -LiteralPath $d3d12License -Destination (Join-Path $payload 'licenses\microsoft-d3d12-license.txt') -Force
}

$zipName = 'suspect-native-win64.zip'
$zipPath = Join-Path $OutDir $zipName
Write-Host "Packaging $zipPath..."
Write-NormalizedZip $payload $zipPath

Add-Type -AssemblyName System.IO.Compression.FileSystem
$checkZip = [IO.Compression.ZipFile]::OpenRead($zipPath)
try {
    $entries = @($checkZip.Entries | ForEach-Object { $_.FullName })
    foreach ($req in @($exeName, 'Suspect-Launcher.exe')) {
        if ($entries -notcontains $req) {
            throw "Packaged zip $zipName is missing required file: $req"
        }
    }
} finally {
    $checkZip.Dispose()
}

$sha = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
$sumsPath = Join-Path $OutDir 'SHA256SUMS.txt'
Set-Content -LiteralPath $sumsPath -Value "$sha  $zipName" -Encoding ascii
Write-Host "Wrote $zipPath ($sha) and $sumsPath"
