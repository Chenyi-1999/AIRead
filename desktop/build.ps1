param(
    [Parameter(Mandatory)] [string]$Python,
    [Parameter(Mandatory)] [string]$Iscc,
    [Parameter(Mandatory)] [string]$WebviewSetup,
    [Parameter(Mandatory)] [string]$BuildRoot,
    [string]$OutputDir,
    [string]$ArchiveVault
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot/..").Path
if (-not $OutputDir) { $OutputDir = Join-Path $root 'dist' }
$OutputDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDir)
$payload = "$PSScriptRoot/runtime/payload/qwen"
if (-not (Test-Path "$payload/ggml-cuda.dll")) { throw 'Prepare the native Qwen payload first.' }
& $Python "$PSScriptRoot/runtime/fetch_native.py" --verify-only
if ($LASTEXITCODE -ne 0) { throw 'Native runtime integrity check failed.' }
$signer = Get-AuthenticodeSignature -LiteralPath $WebviewSetup
if ($signer.Status -ne 'Valid' -or $signer.SignerCertificate.Subject -notlike '*CN=Microsoft Corporation*') {
    throw 'Microsoft WebView2 bootstrapper signature could not be verified.'
}
$ffmpeg = & $Python -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())'
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $ffmpeg)) { throw 'FFmpeg for Windows missing.' }
$dist = Join-Path $BuildRoot 'frozen'
& $Python -m PyInstaller --noconfirm --distpath $dist --workpath "$BuildRoot/work" "$PSScriptRoot/AIReadStudio.spec"
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }
& $Iscc "/DBundle=$dist/AIReadStudio" "/DNative=$payload" "/DMedia=$ffmpeg" "/DWebviewSetup=$WebviewSetup" "/DOutput=$OutputDir" "$PSScriptRoot/installer.iss"
if ($LASTEXITCODE -ne 0) { throw 'Installation EXE build failed.' }
$outputSetting = Select-String -LiteralPath "$PSScriptRoot/installer.iss" -Encoding UTF8 -Pattern '^OutputBaseFilename=(.+)$'
$versionSetting = Select-String -LiteralPath "$PSScriptRoot/installer.iss" -Encoding UTF8 -Pattern '^#define AppVersion "([^"]+)"$'
$setupName = $outputSetting.Matches[0].Groups[1].Value.Trim().Replace('{#AppVersion}', $versionSetting.Matches[0].Groups[1].Value) + '.exe'
$setup = Get-Item -LiteralPath (Join-Path $OutputDir $setupName)
$releaseVersion = $setup.VersionInfo.ProductVersion.Trim()
$archiveOptions = @()
if ($ArchiveVault) { $archiveOptions = @('--vault', $ArchiveVault) }
& $Python "$PSScriptRoot/archive_release.py" --release $setup.FullName --version $releaseVersion @archiveOptions
if ($LASTEXITCODE -ne 0) {
    throw "Installer built at $($setup.FullName). Archiving or catalog registration failed; use archive_release.py to recover."
}
