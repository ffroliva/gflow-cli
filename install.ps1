[CmdletBinding()]
param([switch]$NonInteractive)

$ErrorActionPreference = 'Stop'
# Native commands report diagnostic and interrupt statuses through LASTEXITCODE.
$PSNativeCommandUseErrorActionPreference = $false
$architecture = $env:PROCESSOR_ARCHITECTURE
if ($env:PROCESSOR_ARCHITEW6432) { $architecture = $env:PROCESSOR_ARCHITEW6432 }
switch ($architecture) {
    'ARM64' { $uvArch = 'aarch64'; $uvHash = '8499027486706f43a068b484e8ff22cc2eafe84d9207da46de848832544ff404' }
    'AMD64' { $uvArch = 'x86_64'; $uvHash = '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f' }
    default { [Console]::Error.WriteLine("Unsupported architecture: $architecture"); exit 11 }
}
$UvSha256 = $uvHash
$UvUrl = "https://github.com/astral-sh/uv/releases/download/0.14.0/uv-$uvArch-pc-windows-msvc.zip"
$tempDir = $null
$oldLocation = Get-Location
$oldPath = $env:PATH
$oldEncoding = [Console]::OutputEncoding
$interactive = !$NonInteractive -and !$env:CI -and ![Console]::IsInputRedirected -and ![Console]::IsOutputRedirected

try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $tempDir = Join-Path ([IO.Path]::GetTempPath()) ('gflow-installer-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $tempDir | Out-Null
    Set-Location -LiteralPath $tempDir

    $env:PATH = ($oldPath.Split(';') | Where-Object { $_ -match '^(?:[a-z]:[\\/]|\\\\)' }) -join ';'
    $uvCommand = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $uvDir = Join-Path $env:USERPROFILE '.local\bin'
    $uv = Join-Path $uvDir 'uv.exe'
    if ($uvCommand) {
        $uv = $uvCommand.Source
    } elseif (-not (Test-Path -LiteralPath $uv -PathType Leaf)) {
        if (Get-Command gflow -ErrorAction SilentlyContinue) { throw 'Existing gflow on PATH. Use its original package manager.' }
        $archive = Join-Path $tempDir 'uv.zip'
        $extract = Join-Path $tempDir 'uv'
        Invoke-WebRequest -Uri $UvUrl -OutFile $archive -UseBasicParsing -TimeoutSec 30
        if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) { throw 'uv archive download failed' }
        $actualHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -ne $UvSha256) { throw 'uv archive checksum did not match' }
        Expand-Archive -LiteralPath $archive -DestinationPath $extract
        [IO.Directory]::CreateDirectory($uvDir) | Out-Null
        [IO.File]::Copy((Join-Path $extract 'uv.exe'), $uv)
    }

    # Windows PowerShell 5.1 turns redirected stderr of a native command into an error under 'Stop'.
    function Invoke-Native { param([scriptblock]$Command) $ErrorActionPreference = 'Continue'; & $Command }
    $toolList = (Invoke-Native { & $uv tool list --show-version-specifiers --show-extras } | Out-String)
    $extrasNote = ''
    if ($LASTEXITCODE -ne 0) {
        # Older uv has no --show-extras, and uv 0.4.0 has neither flag.
        $extrasNote = ' - this uv cannot list extras, so if you use any, run: uv tool install --upgrade "gflow-cli[tts]"'
        $toolList = (Invoke-Native { & $uv tool list --show-version-specifiers } | Out-String)
        if ($LASTEXITCODE -ne 0) { $toolList = (Invoke-Native { & $uv tool list } | Out-String) }
    }
    if ($LASTEXITCODE -ne 0) { throw 'uv could not inspect its installed tools' }
    $toolBin = (Invoke-Native { & $uv tool dir --bin } | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $toolBin -notmatch '^(?:[a-z]:[\\/]|\\\\)') { throw 'uv could not locate its tool launchers' }
    $gflow = Get-Command (Join-Path $toolBin 'gflow') -CommandType Application -ErrorAction SilentlyContinue
    $hasUvTool = $toolList -match '(?im)^gflow-cli(?:\s|$)'
    $existingGflow = Get-Command gflow -ErrorAction SilentlyContinue | Select-Object -First 1
    if (($existingGflow -and $existingGflow.Source -ne $gflow.Source) -or (!$hasUvTool -and ($existingGflow -or $gflow))) {
        throw 'gflow is already installed outside this uv tool. Use pipx upgrade gflow-cli or python -m pip install --upgrade gflow-cli in its original environment.'
    }
    if (-not $hasUvTool) {
        Invoke-Native { & $uv tool install gflow-cli }
        if ($LASTEXITCODE -ne 0) { throw 'uv tool install gflow-cli failed' }
        $gflow = Get-Command (Join-Path $toolBin 'gflow') -CommandType Application -ErrorAction SilentlyContinue
        $toolList = (Invoke-Native { & $uv tool list } | Out-String)
        if ($LASTEXITCODE -ne 0) { throw 'Could not verify uv tool installation' }
    }
    if (!$gflow -or $toolList -notmatch '(?im)^gflow-cli\s+v(\S+)') { throw 'Broken uv installation. Repair with uv tool install --reinstall gflow-cli' }
    $version = $Matches[1]
    $gflow = $gflow.Source
    $gflowSpec = ''
    $gflowExtras = ''
    if ($toolList -match '(?im)^gflow-cli\s+v\S+(.*)$') {
        $specLine = $Matches[1]
        if ($specLine -match '\[required: ([^\]]+)\]') { $gflowSpec = $Matches[1] }
        if ($specLine -match '\[extras: ([^\]]+)\]') { $gflowExtras = ($Matches[1] -replace '\s*,\s*', ',') }
    }
    # Only an exact `==` pin rules every upgrade out; a range can still admit a newer release.
    $gflowPinned = $gflowSpec -match '^==[^,*<>=~!\s]+$'
    # uv keeps a version constraint on upgrade. '@latest' drops it, along with any extra it does not name.
    $unpin = "uv tool install gflow-cli@latest$extrasNote"
    if ($gflowExtras) { $unpin = 'uv tool install "gflow-cli[' + $gflowExtras + ']@latest"' }
    $unpinHint = ''
    if ($gflowSpec) { $unpinHint = " (if the version constraint $gflowSpec blocks it, run: $unpin)" }

    $uvDir = Split-Path -Parent $uv
    foreach ($dir in @($uvDir, $toolBin) | Select-Object -Unique) {
        if ($dir -notin $env:PATH.Split(';')) { Write-Host "Add $dir to your user PATH and reopen the terminal." }
    }
    $env:PATH = "$toolBin;$uvDir;$env:PATH"
    function Assert-GflowVersion([string]$expected) {
        $reported = (Invoke-Native { & $gflow --version } | Out-String).Trim()
        if ($LASTEXITCODE -ne 0 -or $reported.Split(' ')[-1] -ne $expected) { throw 'gflow version disagrees with uv tool list' }
    }
    function Invoke-SetupCheck { Invoke-Native { & $gflow setup --help *> $null } }
    Assert-GflowVersion $version
    Invoke-SetupCheck
    if ($LASTEXITCODE -ne 0) {
        if ($LASTEXITCODE -ne 2) { throw 'Setup check failed. Inspect gflow config list --show-origin before retrying.' }
        if ($gflowPinned) { throw "gflow-cli is pinned to $gflowSpec, so 'gflow setup' is unavailable. Remove the pin and reinstall: $unpin" }
        if (!$hasUvTool -or !$interactive -or (Read-Host 'Upgrade with uv tool upgrade gflow-cli? [y/N]') -notmatch '^(y|yes)$') {
            throw "Setup unavailable. Run uv tool upgrade gflow-cli and retry$unpinHint."
        }
        Invoke-Native { & $uv tool upgrade gflow-cli }
        if ($LASTEXITCODE -ne 0) { throw 'Upgrade failed' }
        $toolList = (Invoke-Native { & $uv tool list } | Out-String)
        if ($LASTEXITCODE -ne 0 -or $toolList -notmatch '(?im)^gflow-cli\s+v(\S+)') { throw 'Upgrade could not be verified' }
        Assert-GflowVersion $Matches[1]
        Invoke-SetupCheck
        if ($LASTEXITCODE -ne 0) { throw "Setup unavailable after upgrade$unpinHint" }
    } elseif ($hasUvTool) { Write-Host 'Keeping your existing installation. To upgrade, run gflow update.' }
    if ($interactive) { Invoke-Native { & $gflow setup } } else { Invoke-Native { & $gflow setup --non-interactive } }
    exit $LASTEXITCODE
} catch {
    [Console]::Error.WriteLine("gflow-cli bootstrap failed: $($_.Exception.Message)")
    exit 11
} finally {
    [Console]::OutputEncoding = $oldEncoding
    $env:PATH = $oldPath
    Set-Location -LiteralPath $oldLocation
    if ($tempDir -and (Test-Path -LiteralPath $tempDir)) { Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue }
}
