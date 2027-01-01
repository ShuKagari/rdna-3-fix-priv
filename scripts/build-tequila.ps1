param(
    [Parameter(Mandatory = $true)] [string]$Commit,
    [Parameter(Mandatory = $true)] [string]$OfficialTag,
    [Parameter(Mandatory = $true)] [string]$OfficialZipUrl,
    [Parameter(Mandatory = $true)] [string]$AgilityDir,
    [Parameter(Mandatory = $true)] [string]$WorkDir,
    [Parameter(Mandatory = $true)] [string]$OutDir,
    [Parameter(Mandatory = $true)] [string]$PatchSummaryOut,
    [string]$UpstreamSumsUrl = ''
)

$ErrorActionPreference = 'Stop'
$scriptsDir = $PSScriptRoot
$repoUrl = 'https://github.com/recompdev/tequila.git'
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
        "--remap-path-prefix=$RepoPath=tequila",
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

$repoDir = Join-Path $WorkDir 'tequila'
$officialZip = Join-Path $WorkDir 'official-tequila.zip'
$upstreamSums = Join-Path $WorkDir 'upstream-SHA256SUMS.txt'
$payload = Join-Path $WorkDir 'payload'

if (Test-Path -LiteralPath $repoDir) { Remove-Item -LiteralPath $repoDir -Recurse -Force }
if (Test-Path -LiteralPath $payload) { Remove-Item -LiteralPath $payload -Recurse -Force }

Write-Host "Ensuring DirectX 12 Agility SDK 1.620.2..."
& (Join-Path $scriptsDir 'get-agility-sdk.ps1') -Dest $AgilityDir
$d3d12Core = Join-Path $AgilityDir 'D3D12Core.dll'
$d3d12License = Join-Path $AgilityDir 'LICENSE.txt'

Write-Host "Cloning Tequila ($repoUrl, branch main)..."
Invoke-Native $WorkDir @{} { git clone --depth=1 --branch main $repoUrl $repoDir }
$head = (Invoke-Native $repoDir @{} { git rev-parse HEAD } | Out-String).Trim()
if ($head -ne $Commit) {
    Write-Host "HEAD ($head) differs from requested commit ($Commit); fetching exact commit..."
    Invoke-Native $repoDir @{} { git fetch --depth=1 origin $Commit }
    Invoke-Native $repoDir @{} { git checkout --detach $Commit }
    $head = (Invoke-Native $repoDir @{} { git rev-parse HEAD } | Out-String).Trim()
    if ($head -ne $Commit) { throw "Failed to checkout exact Tequila commit $Commit (got $head)." }
}

Write-Host "Applying RDNA 3 patches to Tequila..."
Invoke-Native $repoDir @{} { python (Join-Path $scriptsDir 'patch_tequila.py') $repoDir --summary-out $PatchSummaryOut }

Write-Host "Ensuring Rust toolchain from rust-toolchain.toml..."
Invoke-Native $repoDir @{} { rustup show active-toolchain }

Write-Host "Running fast post-patch larp-shader unit tests..."
$lowerText = Get-Content -Raw -LiteralPath (Join-Path $repoDir 'crates\larp-shader\src\emit\lower.rs')
if ($lowerText -match 'mod\s+rez_depth_patch_tests\b') {
    Invoke-Native $repoDir @{} { cargo test --locked -p larp-shader --lib rez_depth_patch_tests }
}
Invoke-Native $repoDir @{} { cargo test --locked -p larp-shader --lib emit::key::tests }

Write-Host "Downloading official release package ($OfficialZipUrl)..."
Download-WithRetry $OfficialZipUrl $officialZip
if ($UpstreamSumsUrl) {
    Write-Host "Verifying official zip against upstream SHA256SUMS.txt..."
    Download-WithRetry $UpstreamSumsUrl $upstreamSums
    Assert-UpstreamSha256 $upstreamSums 'tequila-win64.zip' $officialZip
}
Expand-Archive -LiteralPath $officialZip -DestinationPath $payload -Force

$launcherFound = Get-ChildItem -LiteralPath $payload -Recurse -Filter 'tequila-launcher.exe' -File | Select-Object -First 1
if (-not $launcherFound) {
    throw "Official Tequila zip did not contain tequila-launcher.exe."
}
$payloadRoot = $launcherFound.Directory.FullName

$buildId = Get-EmbeddedBuildId $launcherFound.FullName 'TEQUILA-BUILD-ID:'
if (-not $buildId) {
    $buildId = $Commit.Substring(0, 12) + '-' + (Get-Date).ToUniversalTime().ToString('yyyyMMddHHmmss')
    Write-Warning "Could not read TEQUILA-BUILD-ID from official launcher; using $buildId."
} else {
    Write-Host "Using official launcher TEQUILA-BUILD-ID: $buildId"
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
    $now = [DateTime]::UtcNow
    Get-ChildItem -LiteralPath $targetShaderDir -Recurse -File | ForEach-Object { $_.LastWriteTimeUtc = $now }
} else {
    Write-Host "shaders/ changed or tag unavailable; apps/larp/build.rs will compile fresh DXIL with DXC."
}

$pipelineList = $null
$packedList = Join-Path $repoDir '.github\native-pipelines.gz'
if (Test-Path -LiteralPath $packedList -PathType Leaf) {
    $pipelineList = Join-Path $WorkDir 'render.pipelines'
    $inStream = [IO.File]::OpenRead($packedList)
    try {
        $gz = [IO.Compression.GZipStream]::new($inStream, [IO.Compression.CompressionMode]::Decompress)
        $outStream = [IO.File]::Create($pipelineList)
        try {
            $gz.CopyTo($outStream)
        } finally {
            $outStream.Dispose()
            $gz.Dispose()
        }
    } finally {
        $inStream.Dispose()
    }
    Write-Host "Unpacked native pipeline list to $pipelineList"
}

$dxc = Find-Dxc
Write-Host "Using DXC: $dxc"

$plainPaths = @{
    CC_SHELL_ESCAPED_FLAGS = '1'
    CFLAGS = "'/d1trimfile:$repoDir\'"
}
$nativeTargetDir = Join-Path $repoDir 'native\target'
$nativeOutput = Join-Path $nativeTargetDir "$targetTriple\release"

Write-Host "Building Tequila native library and tool sequentially..."
$nativeEnv = @{
    DXC = $dxc
    RUSTFLAGS = $null
    CARGO_ENCODED_RUSTFLAGS = Join-RustFlags $repoDir @('-C', 'target-cpu=x86-64-v3')
    CARGO_TARGET_DIR = $nativeTargetDir
    CARGO_PROFILE_RELEASE_LTO = 'fat'
    CARGO_PROFILE_RELEASE_CODEGEN_UNITS = '1'
    TEQUILA_BUILD_ID = $buildId
} + $plainPaths
Invoke-Native (Join-Path $repoDir 'native') $nativeEnv { cargo build --release --locked -p tequila-game --lib --target $targetTriple }
Invoke-Native (Join-Path $repoDir 'native') $nativeEnv { cargo build --release --locked -p tequila-game --bin tequila-native --target $targetTriple }

foreach ($name in @('tequila_native.dll', 'tequila-native.exe')) {
    $builtNative = Join-Path $nativeOutput $name
    if (-not (Test-Path -LiteralPath $builtNative -PathType Leaf)) {
        throw "Missing built native artifact: $builtNative"
    }
}

Write-Host "Building Tequila classic exe with embedded native parts and D3D12Core.dll..."
$classicEnv = @{
    TEQUILA_NATIVE_DIR = $nativeOutput
    TEQUILA_NATIVE_D3D12 = $d3d12Core
    DXC = $dxc
    RUSTFLAGS = $null
    CARGO_ENCODED_RUSTFLAGS = Join-RustFlags $repoDir @('-C', 'target-cpu=x86-64-v3')
    CARGO_PROFILE_RELEASE_LTO = 'fat'
    CARGO_PROFILE_RELEASE_CODEGEN_UNITS = '1'
    TEQUILA_BUILD_ID = $buildId
} + $plainPaths
if ($pipelineList) {
    $classicEnv['TEQUILA_NATIVE_LIST'] = $pipelineList
}
Invoke-Native $repoDir $classicEnv { cargo build --release --locked -p larp --features native-pack --target $targetTriple }

$builtExe = Join-Path $repoDir "target\$targetTriple\release\tequila.exe"
if (-not (Test-Path -LiteralPath $builtExe -PathType Leaf)) {
    throw "Missing built binary: $builtExe"
}

Copy-Item -LiteralPath $builtExe -Destination (Join-Path $payloadRoot 'tequila.exe') -Force
New-Item -ItemType Directory -Force -Path (Join-Path $payloadRoot 'native\D3D12'), (Join-Path $payloadRoot 'licenses') | Out-Null
Copy-Item -LiteralPath (Join-Path $nativeOutput 'tequila_native.dll') -Destination (Join-Path $payloadRoot 'native\tequila_native.dll') -Force
Copy-Item -LiteralPath (Join-Path $nativeOutput 'tequila-native.exe') -Destination (Join-Path $payloadRoot 'native\tequila-native.exe') -Force
Copy-Item -LiteralPath $d3d12Core -Destination (Join-Path $payloadRoot 'native\D3D12\D3D12Core.dll') -Force
Copy-Item -LiteralPath $d3d12License -Destination (Join-Path $payloadRoot 'licenses\D3D12-LICENSE.txt') -Force

if (-not $reuseShaders) {
    $builtShaderDir = Join-Path $repoDir 'target\shader-replace'
    if (Test-Path -LiteralPath $builtShaderDir -PathType Container) {
        if (Test-Path -LiteralPath $officialShaderDir) { Remove-Item -LiteralPath $officialShaderDir -Recurse -Force }
        Copy-Item -LiteralPath $builtShaderDir -Destination $officialShaderDir -Recurse -Force
    }
}

$zipName = 'tequila-win64.zip'
$zipPath = Join-Path $OutDir $zipName
Write-Host "Packaging $zipPath..."
Write-NormalizedZip $payloadRoot $zipPath

Add-Type -AssemblyName System.IO.Compression.FileSystem
$checkZip = [IO.Compression.ZipFile]::OpenRead($zipPath)
try {
    $entries = @($checkZip.Entries | ForEach-Object { $_.FullName })
    foreach ($req in @('tequila.exe', 'tequila-launcher.exe', 'native/tequila_native.dll', 'native/tequila-native.exe', 'native/D3D12/D3D12Core.dll')) {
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
