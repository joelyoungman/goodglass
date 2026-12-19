# Sets up Python and the libraries for GoodGlass on Windows. Run by the installer (GoodGlassSetup.exe) after it
# has copied the app to %LOCALAPPDATA%\GoodGlass\app and uv to ...\uv. Everything stays in that folder; no admin.
# An NVIDIA card gets the CUDA build of torch (a ~2.5 GB download the first time), any other PC the CPU build.
# Everything it prints also goes in setup-log.txt in the install folder; if it fails, the reason (one line) is in
# setup-failed.txt too, which the installer shows (or writes to its own log in a quiet install).
param([string]$AppHome = (Join-Path $env:LOCALAPPDATA "GoodGlass"), [switch]$Quiet)
# Continue, not Stop: Windows PowerShell 5.1 turns a native tool's stderr into errors. Exit codes are checked instead.
$ErrorActionPreference = "Continue"
$Host.UI.RawUI.WindowTitle = "Installing GoodGlass"

$log = Join-Path $AppHome "setup-log.txt"
$failed = Join-Path $AppHome "setup-failed.txt"
Remove-Item -LiteralPath $failed -ErrorAction SilentlyContinue
Set-Content -LiteralPath $log -Value "GoodGlass setup, $(Get-Date -Format 'yyyy-MM-dd HH:mm')" -Encoding UTF8

function Note($text) { Add-Content -LiteralPath $log -Value $text -Encoding UTF8 -ErrorAction SilentlyContinue }
function Say($text) { Write-Host ""; Write-Host $text -ForegroundColor Cyan; Note $text }
function Fail($text) {
    Write-Host ""; Write-Host "Install failed: $text" -ForegroundColor Red
    Note "Install failed: $text"
    Set-Content -LiteralPath $failed -Value $text -Encoding UTF8 -ErrorAction SilentlyContinue
    if (-not $Quiet) {
        Write-Host "Take a screenshot of this window to ask for help."
        Read-Host "Press Enter to close" | Out-Null
    }
    exit 1
}

$uv = Join-Path $AppHome "uv\uv.exe"
$app = Join-Path $AppHome "app"
if (-not (Test-Path $uv)) { Fail "uv.exe is missing from $AppHome\uv" }

$pythons = Join-Path $AppHome "python"
$env:UV_PYTHON_INSTALL_DIR = $pythons
$env:UV_CACHE_DIR = Join-Path $AppHome "cache"
$env:UV_PROJECT_ENVIRONMENT = Join-Path $AppHome "venv"

$extra = "cpu"
$smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if (-not $smi) { $smi = Get-Item "$env:SystemRoot\System32\nvidia-smi.exe" -ErrorAction SilentlyContinue }
if ($smi) {
    & $smi.Source -L 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) {
        # the CUDA build of torch needs a GTX 16 / RTX 20 series card or newer (compute capability 7.5)
        $caps = & $smi.Source --query-gpu=compute_cap --format=csv,noheader 2>$null |
            ForEach-Object { $v = $null; if ([version]::TryParse("$_".Trim(), [ref]$v)) { $v } }
        if ($caps -and ($caps | Sort-Object | Select-Object -Last 1) -ge [version]"7.5") { $extra = "cuda" }
    }
}
if ($env:MEDIA_INDEX_TORCH -in @("cpu", "cuda")) { $extra = $env:MEDIA_INDEX_TORCH }  # for testing
if ($extra -eq "cuda") { Say "NVIDIA graphics card found: setting up GPU support (a large download the first time)..." }
else { Say "No recent NVIDIA graphics card: indexing will use the processor (slower, but it works)." }

# uv links python\cpython-3.12-windows-x86_64-none to the full version's folder (a junction; uv has no setting to skip it).
# A junction made by a program running inside another app's sandbox (an MSIX app such as Claude) can't be followed
# by anything else: Windows refuses with os error 448, "untrusted mount point". So before uv runs, remove any link
# here that doesn't lead to a python.exe. rmdir without /s removes only the link itself, never the folder it points to.
if (Test-Path -LiteralPath $pythons) {
    $links = Get-ChildItem -LiteralPath $pythons -Force -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }
    foreach ($link in $links) {
        $works = $false
        try { $works = Test-Path -LiteralPath (Join-Path $link.FullName "python.exe") -ErrorAction Stop } catch { }
        if (-not $works) {
            Say "Removing a broken folder link left by an earlier attempt: $($link.Name)"
            cmd /c rmdir "$($link.FullName)"
            if (Test-Path -LiteralPath $link.FullName) { Fail "couldn't remove the broken folder link $($link.FullName)" }
        }
    }
}

Say "Setting up Python and libraries (a few minutes the first time)..."
$said = New-Object System.Collections.Generic.List[string]
& $uv sync --frozen --no-dev --extra $extra --python 3.12 --managed-python --project $app 2>&1 |
    ForEach-Object { $line = "$_"; $said.Add($line); Note $line; $line }
if ($LASTEXITCODE -ne 0) {
    $text = $said -join "`n"
    if ($text -match "os error 448|untrusted mount point") {
        Fail ("Windows blocked a folder link (error 448). That happens when the installer is started from inside " +
              "another app that sandboxes the programs it runs. Close this window and run GoodGlassSetup.exe again " +
              "by double-clicking it in File Explorer.")
    }
    if ($text -match "os error 112|not enough space|No space left") { Fail "the disk is full: free some space and run the installer again." }
    if ($text -match "error sending request|dns error|tcp connect|timed out|os error 1006\d|os error 1100[14]|Failed to (fetch|download)|connection (reset|refused|closed)|certificate") {
        Fail "couldn't download the libraries: is the PC online? (details in $log)"
    }
    $last = $said | Where-Object { $_ -match "error" } | Select-Object -Last 1
    if (-not $last) { $last = $said | Where-Object { $_.Trim() } | Select-Object -Last 1 }
    Fail "couldn't set up the libraries. uv said: $last (details in $log)"
}
& $uv cache prune --ci *> $null

Say "Getting ffmpeg, for videos..."
& (Join-Path $AppHome "venv\Scripts\python.exe") (Join-Path $app "getffmpeg.py") (Join-Path $AppHome "ffmpeg") 2>&1 |
    ForEach-Object { $line = "$_"; Note $line; $line }  # photos work without it, so a failure here isn't one

Say "Checking it works..."
Push-Location $app
& (Join-Path $AppHome "venv\Scripts\python.exe") -c "import desktop, mediaindex, webui; print('ok')" 2>&1 |
    ForEach-Object { $line = "$_"; Note $line; $line }
$ok = $LASTEXITCODE
Pop-Location
if ($ok -ne 0) { Fail "GoodGlass didn't pass its self-check" }
Say "Done."
exit 0
