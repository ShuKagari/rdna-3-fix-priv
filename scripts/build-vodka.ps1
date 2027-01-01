param(
    [Parameter(Mandatory = $true)] [string]$Commit,
    [Parameter(Mandatory = $true)] [string]$OfficialTag,
    [Parameter(Mandatory = $true)] [string]$OfficialZipUrl,
    [Parameter(Mandatory = $true)] [string]$Version,
    [Parameter(Mandatory = $true)] [string]$WorkDir,
    [Parameter(Mandatory = $true)] [string]$OutDir,
    [Parameter(Mandatory = $true)] [string]$PatchSummaryOut,
    [string]$UpstreamSumsUrl = '',
    [string]$FfxDir = ''
)

$ErrorActionPreference = 'Stop'
$scriptsDir = $PSScriptRoot
$repoUrl = 'https://git.gtahub.st/ClemEsBot1/vodka-continued.git'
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

function Get-EmbeddedBuildId([string]$ExePath, [string]$Prefix) {
    $text = [Text.Encoding]::GetEncoding(28591).GetString([IO.File]::ReadAllBytes($ExePath))
    $m = [regex]::Match($text, [regex]::Escape($Prefix) + '([0-9A-Za-z._-]+);')
    if ($m.Success) { return $m.Groups[1].Value }
    return $null
}

function Join-RustFlags([string]$RepoPath, [string[]]$BaseFlags) {
    $user = [Environment]::GetFolderPath('UserProfile')
    $cargo = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $user '.cargo' }
    $rustup = if ($env:RUSTUP_HOME) { $env:RUSTUP_HOME } else { Join-Path $user '.rustup' }
    $remap = @(
        "--remap-path-prefix=$user=~",
        "--remap-path-prefix=$RepoPath=vodka-continued",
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
$PatchSummaryOut = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PatchSummaryOut)
New-Item -ItemType Directory -Force -Path $WorkDir, $OutDir | Out-Null

$repoDir = Join-Path $WorkDir 'vodka-continued'
$officialZip = Join-Path $WorkDir 'official-vodka.zip'
$upstreamSums = Join-Path $WorkDir 'upstream-SHA256SUMS.txt'
$payload = Join-Path $WorkDir 'payload'

if (Test-Path -LiteralPath $repoDir) { Remove-Item -LiteralPath $repoDir -Recurse -Force }
if (Test-Path -LiteralPath $payload) { Remove-Item -LiteralPath $payload -Recurse -Force }

Write-Host "Cloning Vodka Continued ($repoUrl, branch main)..."
Invoke-Native $WorkDir @{} { git clone --depth=1 --branch main $repoUrl $repoDir }
$head = (Invoke-Native $repoDir @{} { git rev-parse HEAD } | Out-String).Trim()
if ($head -ne $Commit) {
    Write-Host "HEAD ($head) differs from requested commit ($Commit); fetching exact commit..."
    Invoke-Native $repoDir @{} { git fetch --depth=1 origin $Commit }
    Invoke-Native $repoDir @{} { git checkout --detach $Commit }
    $head = (Invoke-Native $repoDir @{} { git rev-parse HEAD } | Out-String).Trim()
    if ($head -ne $Commit) { throw "Failed to checkout exact Vodka Continued commit $Commit (got $head)." }
}

Write-Host "Applying Vodka Continued PR #798 and PR #799 (skipping any already upstream)..."
Invoke-Native $repoDir @{} { python (Join-Path $scriptsDir 'patch_vodka.py') $repoDir --summary-out $PatchSummaryOut }

Write-Host "Ensuring Rust toolchain from rust-toolchain.toml..."
Invoke-Native $repoDir @{} { rustup show active-toolchain }

Write-Host "Running fast post-patch larp-shader unit tests..."
$lowerText = Get-Content -Raw -LiteralPath (Join-Path $repoDir 'crates\larp-shader\src\emit\lower.rs')
if ($lowerText -match 'fn\s+(only_killing_color_programs_with_re_z_export_their_own_depth)\s*\(') {
    Invoke-Native $repoDir @{} { cargo test --locked -p larp-shader --lib only_killing_color_programs_with_re_z_export_their_own_depth }
} else {
    Invoke-Native $repoDir @{} { cargo test --locked -p larp-shader --lib }
}

Write-Host "Downloading official release package ($OfficialZipUrl)..."
Download-WithRetry $OfficialZipUrl $officialZip
if ($UpstreamSumsUrl) {
    Write-Host "Verifying official zip against upstream SHA256SUMS.txt..."
    Download-WithRetry $UpstreamSumsUrl $upstreamSums
    Assert-UpstreamSha256 $upstreamSums 'vodka-continued-win64.zip' $officialZip
}
Expand-Archive -LiteralPath $officialZip -DestinationPath $payload -Force

# Handle zips that wrap contents in a single top-level directory.
$launcherFound = Get-ChildItem -LiteralPath $payload -Recurse -Filter 'vodka-continued-launcher.exe' -File | Select-Object -First 1
if (-not $launcherFound) {
    throw "Official Vodka Continued zip did not contain vodka-continued-launcher.exe."
}
$payloadRoot = $launcherFound.Directory.FullName

$buildId = Get-EmbeddedBuildId $launcherFound.FullName 'VODKA-BUILD-ID:'
if (-not $buildId) {
    $buildId = $Commit.Substring(0, 12) + '-' + (Get-Date).ToUniversalTime().ToString('yyyyMMddHHmmss')
    Write-Warning "Could not read VODKA-BUILD-ID from official launcher; using $buildId."
} else {
    Write-Host "Using official launcher VODKA-BUILD-ID: $buildId"
}

$reuseShaders = $false
$officialShaderDir = Join-Path $payloadRoot 'shader-replace'
if (Test-Path -LiteralPath $officialShaderDir -PathType Container) {
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        git -C $repoDir fetch --depth=1 origin "refs/tags/${OfficialTag}:refs/tags/${OfficialTag}" *> $null
        if ($LASTEXITCODE -eq 0) {
            git -C $repoDir diff --quiet "refs/tags/${OfficialTag}" HEAD -- shaders
            if ($LASTEXITCODE -eq 0) {
                $reuseShaders = $true
            }
        }
    } finally {
        $ErrorActionPreference = $prevPref
    }
}

if ($reuseShaders) {
    Write-Host "shaders/ matches $OfficialTag; reusing official shader-replace/ files."
    $targetShaderDir = Join-Path $repoDir 'target\shader-replace'
    New-Item -ItemType Directory -Force -Path $targetShaderDir | Out-Null
    Copy-Item -Path (Join-Path $officialShaderDir '*') -Destination $targetShaderDir -Recurse -Force
    $now = Get-Date
    Get-ChildItem -LiteralPath $targetShaderDir -Recurse -File | ForEach-Object { $_.LastWriteTime = $now }
} else {
    Write-Host "shaders/ changed or tag unavailable; apps/larp/build.rs will compile fresh DXIL with DXC."
}

$dxc = Find-Dxc
Write-Host "Using DXC: $dxc"

$runtimeEnv = @{
    DXC = $dxc
    RUSTFLAGS = $null
    CARGO_ENCODED_RUSTFLAGS = Join-RustFlags $repoDir @('-C', 'target-cpu=x86-64-v3')
    CARGO_PROFILE_RELEASE_LTO = 'fat'
    CARGO_PROFILE_RELEASE_CODEGEN_UNITS = '1'
    VODKA_BUILD_ID = $buildId
}

if ($FfxDir) {
    $FfxDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($FfxDir)
    $buildRs = Get-Content -Raw -LiteralPath (Join-Path $repoDir 'crates\larp-gpu\build.rs')
    $ffxFiles = [regex]::Matches($buildRs, '// sha256: [0-9a-f]{64}\s*\(\s*"([^"]+)"') | ForEach-Object { $_.Groups[1].Value }
    $missing = @($ffxFiles | Where-Object {
        -not (Test-Path -LiteralPath (Join-Path $FfxDir ($_ -replace '/', '\')) -PathType Leaf)
    })
    if ($ffxFiles.Count -eq 0 -or $missing.Count -gt 0) {
        Write-Host "Fetching FidelityFX SDK v2.4.0 files into $FfxDir ($($missing.Count) missing)..."
        New-Item -ItemType Directory -Force -Path $FfxDir | Out-Null
        Invoke-Native $repoDir @{} { pwsh -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repoDir 'scripts\fetch-ffx.ps1') -Dest $FfxDir }
    } else {
        Write-Host "All $($ffxFiles.Count) FidelityFX SDK v2.4.0 files already cached in $FfxDir."
    }
    $runtimeEnv['LARP_FFX_DIR'] = $FfxDir
} else {
    Write-Host "Running Vodka Continued scripts/fetch-ffx.ps1..."
    Invoke-Native $repoDir @{} { pwsh -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repoDir 'scripts\fetch-ffx.ps1') }
}

Write-Host "Building vodka.exe (release, fat LTO, cgu=1)..."
Invoke-Native $repoDir $runtimeEnv { cargo build --release --locked -p larp --target $targetTriple }

$builtExe = Join-Path $repoDir "target\$targetTriple\release\vodka.exe"
if (-not (Test-Path -LiteralPath $builtExe -PathType Leaf)) {
    throw "Missing built binary: $builtExe"
}

Copy-Item -LiteralPath $builtExe -Destination (Join-Path $payloadRoot 'vodka-continued.exe') -Force
foreach ($doc in @('LICENSE', 'README.md', 'CHANGELOG.md')) {
    $srcDoc = Join-Path $repoDir $doc
    if (Test-Path -LiteralPath $srcDoc -PathType Leaf) {
        Copy-Item -LiteralPath $srcDoc -Destination (Join-Path $payloadRoot $doc) -Force
    }
}

if (-not $reuseShaders) {
    $builtShaderDir = Join-Path $repoDir 'target\shader-replace'
    if (Test-Path -LiteralPath $builtShaderDir -PathType Container) {
        if (Test-Path -LiteralPath $officialShaderDir) { Remove-Item -LiteralPath $officialShaderDir -Recurse -Force }
        Copy-Item -LiteralPath $builtShaderDir -Destination $officialShaderDir -Recurse -Force
    }
}

$zipName = 'vodka-continued-win64.zip'
$zipPath = Join-Path $OutDir $zipName
Write-Host "Packaging $zipPath..."
Write-NormalizedZip $payloadRoot $zipPath

# Verify required executables are inside the final archive.
Add-Type -AssemblyName System.IO.Compression.FileSystem
$checkZip = [IO.Compression.ZipFile]::OpenRead($zipPath)
try {
    $entries = @($checkZip.Entries | ForEach-Object { $_.FullName })
    foreach ($req in @('vodka-continued.exe', 'vodka-continued-launcher.exe')) {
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
