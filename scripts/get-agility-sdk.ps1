param(
    [Parameter(Mandatory = $true)]
    [string]$Dest
)

$ErrorActionPreference = 'Stop'
$expectedSha256 = '70A6D47D335B4A15180544C01A35B84474522A369DC582D85FE057313A3AEAA0'
$nupkgUrl = 'https://www.nuget.org/api/v2/package/Microsoft.Direct3D.D3D12/1.620.2'

$Dest = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Dest)
$corePath = Join-Path $Dest 'D3D12Core.dll'
$licensePath = Join-Path $Dest 'LICENSE.txt'
$suspectLicensePath = Join-Path $Dest 'microsoft-d3d12-license.txt'

if ((Test-Path -LiteralPath $corePath -PathType Leaf) -and
    (Test-Path -LiteralPath $licensePath -PathType Leaf) -and
    (Test-Path -LiteralPath $suspectLicensePath -PathType Leaf)) {
    $existingHash = (Get-FileHash -LiteralPath $corePath -Algorithm SHA256).Hash.ToUpperInvariant()
    if ($existingHash -eq $expectedSha256) {
        Write-Host "Agility SDK 1.620.2 already cached at $Dest (SHA256 verified)."
        return
    }
    Write-Warning "Cached D3D12Core.dll hash mismatch ($existingHash); re-downloading."
}

New-Item -ItemType Directory -Force -Path $Dest | Out-Null
$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('agility-1.620.2-' + [guid]::NewGuid().ToString('N'))
$nupkg = Join-Path $tempRoot 'agility.zip'
$extract = Join-Path $tempRoot 'extracted'
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    Write-Host "Downloading DirectX 12 Agility SDK 1.620.2 from NuGet..."
    Invoke-WebRequest -UseBasicParsing -Uri $nupkgUrl -OutFile $nupkg
    Expand-Archive -LiteralPath $nupkg -DestinationPath $extract -Force

    Copy-Item -LiteralPath (Join-Path $extract 'build\native\bin\x64\D3D12Core.dll') -Destination $corePath -Force
    Copy-Item -LiteralPath (Join-Path $extract 'LICENSE.txt') -Destination $licensePath -Force
    Copy-Item -LiteralPath (Join-Path $extract 'LICENSE.txt') -Destination $suspectLicensePath -Force

    $actualHash = (Get-FileHash -LiteralPath $corePath -Algorithm SHA256).Hash.ToUpperInvariant()
    if ($actualHash -ne $expectedSha256) {
        throw "Unexpected D3D12Core.dll SHA256: $actualHash (expected $expectedSha256)."
    }
    Write-Host "Downloaded and verified Agility SDK 1.620.2 at $Dest."
} finally {
    if (Test-Path -LiteralPath $tempRoot) {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
