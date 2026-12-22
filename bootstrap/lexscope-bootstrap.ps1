<#
LexScope bootstrap for Windows (PowerShell 5.1 and 7, x64 and arm64). Part of the LexScope source ZIP.

Prepares the private Python environment of an unpacked LexScope folder:
  1. detects Windows, architecture, free space and an existing uv (>= MIN_UV),
  2. otherwise downloads the pinned portable uv archive from the official
     astral-sh/uv GitHub release, checks its SHA-256 and unpacks it with .NET
     (Expand-Archive as fallback) into data\bootstrap\uv\<version>\ inside the LexScope folder,
  3. uses an existing Python >= 3.11 with SQLite FTS5, otherwise lets uv put a
     managed Python into data\bootstrap\python\ (no bin links, no registry entries),
  4. runs `uv sync --locked --no-dev` (basic profile: no extras),
  5. prints the next command (the setup plan) without running it.

No admin rights, no PATH, profile, registry or execution policy changes.
Run it for this process only:
  powershell -NoProfile -ExecutionPolicy Bypass -File "C:\path\lexscope\bootstrap\lexscope-bootstrap.ps1"
Network: github.com (uv archive, redirected to GitHub's asset host), and through
uv only: PyPI (packages) and the python-build-standalone mirror used by uv
(releases.astral.sh). System proxy settings are used as they are. No telemetry.

Options: -Check (read-only plan), -Offline (no network, UV_OFFLINE=1), -Uv PATH,
  -UvArchive FILE (already downloaded pinned archive, SHA-256 checked),
  -Python PATH (>= 3.11 with FTS5), -ReleaseTag TAG, -DevTrustKey HEX,
  -Target DIR (data directory for the next command; default: data beside an
  unpacked lexscope-<version> folder, else data inside it), -Semantic (also the
  optional extra qwen, numpy, for setup --semantic small; about 17 MB more; without
  it, DIR\lexscope-config.json of an existing installation that chose semantic small
  turns it on, so a new code folder of an update keeps numpy; semantic_source in the
  output says which).

Output: exactly one JSON object on stdout (schema lexscope-bootstrap-1, ASCII,
non-ASCII characters as \uXXXX); short progress lines on stderr; full tool output
in data\bootstrap\bootstrap.log.
Exit codes: 0 ok, 1 error (network, uv, I/O; see error.hint), 2 usage,
  3 blocked (unsupported platform, no space, missing tool, no Python offline),
  5 integrity (SHA-256 mismatch), 6 interrupted (run the same command again).
Re-runnable: finished steps are reused, an interrupted download resumes.

Created only inside the LexScope folder (uninstall: delete these two):
  data\bootstrap\   uv binary, managed Python, uv cache, log, last.json
  .venv\            project environment
#>
param(
    [switch]$Check,
    [switch]$Offline,
    [string]$Uv = '',
    [string]$UvArchive = '',
    [string]$Python = '',
    [string]$ReleaseTag = 'v0.1.0-beta.4',
    [string]$DevTrustKey = '',
    [string]$Target = '',
    [switch]$Semantic
)
# A simple script (no CmdletBinding): unknown arguments land in $args and get exit code 2.
$Rest = @($args)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$UV_VERSION = '0.13.7'
$MIN_UV = '0.13.0'
$PYTHON_REQUEST = '3.12'
$UV_BASE_URL = 'https://github.com/astral-sh/uv/releases/download'
# SHA-256 from https://github.com/astral-sh/uv/releases/download/0.13.7/sha256.sum
$UV_PINS = @{
    'x86_64-pc-windows-msvc'  = @{ Sha = '0cdc5b38fe5a8168ed6a25814f5ba43c21d313dd3187314fccb37b7cec46e021'; Size = 15236317 }
    'aarch64-pc-windows-msvc' = @{ Sha = '505d9e65e7692bac3ddf98c66754aa26c5050c409c184af30a881a0a72cc85e3'; Size = 15538425 }
}
# Estimates for the plan (python-build-standalone 3.12 install_only_stripped,
# basic wheels from uv.lock incl. pywin32); measured 2026-12-18.
$EST_PYTHON_BYTES = 22000000
$EST_PACKAGES_BYTES = 16000000
$MIN_FREE_BYTES = 600000000
$RECOMMENDED_FREE_BYTES = 2500000000

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $ScriptDir
if (-not $Target) {
    # B06: an unpacked release ZIP (lexscope-<version>) keeps its data beside it, so a
    # later version reuses the same installation; a checkout keeps data inside
    if ((Split-Path -Leaf $Root) -like 'lexscope-*') { $Target = Join-Path (Split-Path -Parent $Root) 'data' }
    else { $Target = Join-Path $Root 'data' }
}
# U07: an existing installation that chose semantic small keeps the qwen extra
$SemanticSource = $null
if ($Semantic) { $SemanticSource = 'flag' }
else {
    $CfgPath = Join-Path $Target 'lexscope-config.json'
    if (Test-Path -LiteralPath $CfgPath -PathType Leaf) {
        try {
            $Cfg = [System.IO.File]::ReadAllText($CfgPath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
            if ($Cfg.semantic -and $Cfg.semantic.choice -eq 'small') { $Semantic = $true; $SemanticSource = 'config' }
        } catch { $SemanticSource = $null }
    }
}
$Boot = Join-Path $Root 'data\bootstrap'
$Log = Join-Path $Boot 'bootstrap.log'
$VenvPy = Join-Path $Root '.venv\Scripts\python.exe'

$S = @{
    Stage = 'start'; Os = $null; Arch = $null
    UvPath = $null; UvVersion = $null; UvSource = $null
    PyPath = $null; PyVersion = $null; PySource = $null
    Free = $null; Downloaded = [long]0; ArchiveBytes = [long]0
    Actions = New-Object System.Collections.ArrayList
    ErrCode = $null; ErrMsg = $null; ErrHint = $null
    Child = $null; Done = $false
}
$FtsCode = "import sqlite3, sys; sqlite3.connect(':memory:').execute('create virtual table t using fts5(x)'); print('%d.%d.%d' % sys.version_info[:3])"

function Say([string]$m) { [Console]::Error.WriteLine("lexscope-bootstrap: $m") }

function Add-Log([string]$m) {
    if (Test-Path -LiteralPath $Boot) {
        [System.IO.File]::AppendAllText($Log, $m + [Environment]::NewLine, [System.Text.Encoding]::UTF8)
    }
}

function J($v) {
    if ($null -eq $v) { return 'null' }
    if ($v -is [bool]) { if ($v) { return 'true' } else { return 'false' } }
    if ($v -is [int] -or $v -is [long] -or $v -is [double]) { return [string]$v }
    $s = [string]$v
    if ($s -eq '') { return 'null' }
    $b = New-Object System.Text.StringBuilder
    [void]$b.Append('"')
    foreach ($c in $s.ToCharArray()) {
        $n = [int]$c
        if ($c -eq '"') { [void]$b.Append('\"') }
        elseif ($c -eq '\') { [void]$b.Append('\\') }
        elseif ($n -lt 32 -or $n -gt 126) { [void]$b.Append(('\u{0:x4}' -f $n)) }
        else { [void]$b.Append($c) }
    }
    [void]$b.Append('"')
    return $b.ToString()
}

function Get-DirBytes([string]$p) {
    if (-not (Test-Path -LiteralPath $p)) { return $null }
    try {
        $sum = (Get-ChildItem -LiteralPath $p -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
        if ($null -eq $sum) { return [long]0 }
        return [long]$sum
    } catch { return $null }
}

function Emit([string]$status, [int]$code) {
    $next = $null
    $argv = ''
    $haveVenv = Test-Path -LiteralPath $VenvPy
    if ($haveVenv -and $status -eq 'ok') {
        $key = 'KLUCZ'
        if ($DevTrustKey) { $key = $DevTrustKey }
        $qroot = $Root.Replace("'", "''")
        $qtarget = $Target.Replace("'", "''")
        $next = "`$env:PYTHONUTF8 = '1'; Set-Location -LiteralPath '$qroot'; & .\.venv\Scripts\python.exe lexscope.py setup --dry-run --target '$qtarget' --profile basic --release-tag $ReleaseTag --dev --dev-trust-key $key --non-interactive --json"
        $parts = @($VenvPy, 'lexscope.py', 'setup', '--dry-run', '--target', $Target, '--profile', 'basic', '--release-tag', $ReleaseTag, '--dev', '--dev-trust-key', $key, '--non-interactive', '--json')
        $argv = ($parts | ForEach-Object { J $_ }) -join ', '
    }
    $err = 'null'
    if ($S.ErrCode) { $err = '{"code": ' + (J $S.ErrCode) + ', "message": ' + (J $S.ErrMsg) + ', "hint": ' + (J $S.ErrHint) + '}' }
    $fts = 'null'
    if ($S.PyPath) { $fts = 'true' }
    $mode = 'install'
    if ($Check) { $mode = 'check' }
    $venvOut = $null
    if ($haveVenv) { $venvOut = $VenvPy }
    $actions = ($S.Actions | ForEach-Object { J $_ }) -join ', '
    $json = '{"schema": "lexscope-bootstrap-1", "status": ' + (J $status) + ', "exit_code": ' + $code +
        ', "stage": ' + (J $S.Stage) + ', "mode": ' + (J $mode) + ', "offline": ' + (J ([bool]$Offline)) + ', "semantic": ' + (J ([bool]$Semantic)) + ', "semantic_source": ' + (J $SemanticSource) +
        ', "os": ' + (J $S.Os) + ', "arch": ' + (J $S.Arch) + ', "libc": null' +
        ', "root": ' + (J $Root) + ', "target": ' + (J $Target) + ', "bootstrap_dir": ' + (J $Boot) +
        ', "uv": {"path": ' + (J $S.UvPath) + ', "version": ' + (J $S.UvVersion) + ', "source": ' + (J $S.UvSource) +
        ', "pinned_version": ' + (J $UV_VERSION) + ', "min_version": ' + (J $MIN_UV) + '}' +
        ', "python": {"path": ' + (J $S.PyPath) + ', "version": ' + (J $S.PyVersion) + ', "source": ' + (J $S.PySource) +
        ', "fts5": ' + $fts + ', "venv_python": ' + (J $venvOut) + '}' +
        ', "sizes": {"downloaded_bytes": ' + (J $S.Downloaded) + ', "uv_archive_bytes": ' + (J $S.ArchiveBytes) +
        ', "estimated_python_bytes": ' + $EST_PYTHON_BYTES + ', "estimated_packages_bytes": ' + $EST_PACKAGES_BYTES +
        ', "free_bytes": ' + (J $S.Free) + ', "recommended_free_bytes": ' + $RECOMMENDED_FREE_BYTES +
        ', "bootstrap_dir_bytes": ' + (J (Get-DirBytes $Boot)) + ', "venv_bytes": ' + (J (Get-DirBytes (Join-Path $Root '.venv'))) + '}' +
        ', "actions": [' + $actions + ']' +
        ', "created_paths": [' + (J $Boot) + ', ' + (J (Join-Path $Root '.venv')) + ']' +
        ', "next_command": ' + (J $next) + ', "next_argv": [' + $argv + '], "next_cwd": ' + (J $Root) +
        ', "next_command_complete": ' + (J ([bool]$DevTrustKey)) +
        ', "next_note": "Shows the setup plan only. Replace KLUCZ with the dev public key of the release; ask the user before running setup without --dry-run."' +
        ', "log": ' + (J $Log) + ', "error": ' + $err + '}'
    [Console]::Out.WriteLine($json)
    if (-not $Check -and (Test-Path -LiteralPath $Boot)) {
        try { [System.IO.File]::WriteAllText((Join-Path $Boot 'last.json'), $json + "`n", [System.Text.Encoding]::ASCII) } catch { }
    }
}

function Fail([int]$exit, [string]$code, [string]$msg, [string]$hint) {
    $S.ErrCode = $code; $S.ErrMsg = $msg; $S.ErrHint = $hint
    Say "error: $msg"
    Say "hint: $hint"
    Add-Log "error: $code $msg"
    $S.Done = $true
    if ($exit -eq 6) { Emit 'interrupted' $exit } else { Emit 'error' $exit }
    exit $exit
}

function Invoke-Native([string]$exe, [string[]]$arguments) {
    # Runs a short native command; returns its stdout lines, ignores stderr.
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $exe @arguments 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        return $out
    } catch { return $null } finally { $ErrorActionPreference = $old }
}

function Quote-Arg([string]$a) {
    if ($a -ne '' -and $a -notmatch '[\s"]') { return $a }
    $a = $a -replace '(\\*)"', '$1$1\"'
    $a = $a -replace '(\\+)$', '$1$1'
    return '"' + $a + '"'
}

function Log-Tail {
    try { return ((Get-Content -LiteralPath $Log -Tail 5 -ErrorAction Stop) -join ' ') } catch { return '' }
}

function Run-Logged([string]$label, [string]$exe, [string[]]$arguments) {
    $out = Join-Path $Boot 'run-stdout.txt'
    $errf = Join-Path $Boot 'run-stderr.txt'
    $line = ($arguments | ForEach-Object { Quote-Arg $_ }) -join ' '
    Add-Log "== ${label}: $exe $line"
    $p = Start-Process -FilePath $exe -ArgumentList $line -NoNewWindow -PassThru -WorkingDirectory $Root -RedirectStandardOutput $out -RedirectStandardError $errf
    $null = $p.Handle
    $S.Child = $p
    $waited = 0
    while (-not $p.WaitForExit(1000)) {
        $waited++
        if ($waited % 15 -eq 0) { Say "  ... $label still running ($waited s)" }
    }
    $p.WaitForExit()
    $S.Child = $null
    foreach ($f in @($out, $errf)) {
        if (Test-Path -LiteralPath $f) {
            Add-Log ([System.IO.File]::ReadAllText($f))
            Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue
        }
    }
    return [int]$p.ExitCode
}

function Get-UvVersion([string]$exe) {
    if (-not $exe -or -not (Test-Path -LiteralPath $exe)) { return $null }
    $o = Invoke-Native $exe @('--version')
    if ($o -and ([string]($o | Select-Object -First 1)) -match '^uv (\d+\.\d+\.\d+)') { return $Matches[1] }
    return $null
}

function Pick-Uv([string[]]$candidates) {
    foreach ($c in $candidates) {
        if (-not $c) { continue }
        $v = Get-UvVersion $c
        if ($v -and ([version]$v -ge [version]$MIN_UV)) {
            $S.UvPath = $c; $S.UvVersion = $v
            return $true
        }
    }
    return $false
}

function Test-Python([string]$exe) {
    if (-not $exe -or -not (Test-Path -LiteralPath $exe)) { return $false }
    $o = Invoke-Native $exe @('-I', '-c', $FtsCode)
    if (-not $o) { return $false }
    $v = [string]($o | Select-Object -Last 1)
    if ($v -notmatch '^\d+\.\d+\.\d+$') { return $false }
    if ([version]$v -lt [version]'3.11.0') { return $false }
    $S.PyPath = $exe; $S.PyVersion = $v
    return $true
}

function Find-Python([string[]]$flags) {
    if (-not $S.UvPath) { return $null }
    Push-Location -LiteralPath $ScriptDir
    try {
        $o = Invoke-Native $S.UvPath (@('python', 'find', '--no-project', '--no-python-downloads') + $flags + @('>=3.11'))
    } finally { Pop-Location }
    if ($o) { return [string]($o | Select-Object -First 1) }
    return $null
}

function Get-File([string]$url, [string]$out, [long]$total) {
    # Downloads url into out, resuming a partial file. Returns bytes received.
    $got = [long]0
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $have = [long]0
        if (Test-Path -LiteralPath $out) { $have = (Get-Item -LiteralPath $out).Length }
        if ($have -ge $total) { return $got }
        $resp = $null; $in = $null; $fs = $null
        try {
            $req = [System.Net.HttpWebRequest][System.Net.WebRequest]::Create($url)
            $req.UserAgent = 'lexscope-bootstrap'
            $req.AllowAutoRedirect = $true
            $req.Timeout = 30000
            $req.ReadWriteTimeout = 60000
            if ($have -gt 0) { $req.AddRange([long]$have) }
            $resp = $req.GetResponse()
            $mode = [System.IO.FileMode]::Append
            if ($have -gt 0 -and [int]$resp.StatusCode -ne 206) { $mode = [System.IO.FileMode]::Create; $have = 0 }
            if ($have -eq 0) { $mode = [System.IO.FileMode]::Create }
            $in = $resp.GetResponseStream()
            $fs = [System.IO.File]::Open($out, $mode, [System.IO.FileAccess]::Write)
            $buf = New-Object byte[] 1048576
            $watch = [System.Diagnostics.Stopwatch]::StartNew()
            while (($n = $in.Read($buf, 0, $buf.Length)) -gt 0) {
                $fs.Write($buf, 0, $n)
                $got += $n
                $have += $n
                if ($watch.ElapsedMilliseconds -ge 3000) {
                    Say ("  downloaded {0} of {1} MB" -f [int]($have / 1000000), [int]($total / 1000000))
                    $watch.Reset(); $watch.Start()
                }
            }
            return $got
        } catch {
            Add-Log "download attempt ${attempt}: $($_.Exception.Message)"
            if ($attempt -eq 3) { throw }
            Start-Sleep -Seconds 2
        } finally {
            if ($fs) { $fs.Dispose() }
            if ($in) { $in.Dispose() }
            if ($resp) { $resp.Close() }
        }
    }
    return $got
}

function Install-Managed {
    if ($Offline) {
        Fail 3 'python_missing_offline' 'No Python 3.11+ with FTS5 and -Offline forbids downloading one.' 'Run without -Offline, or give an interpreter with -Python PATH.'
    }
    Say ("  installing a private Python {0} (about {1} MB) into data\bootstrap\python" -f $PYTHON_REQUEST, [int]($EST_PYTHON_BYTES / 1000000))
    $rc = Run-Logged 'python install' $S.UvPath @('python', 'install', $PYTHON_REQUEST, '--no-bin', '--no-registry', '--install-dir', $env:UV_PYTHON_INSTALL_DIR)
    if ($rc -ne 0) {
        Fail 1 'python_install_failed' "uv could not install Python ${PYTHON_REQUEST}: $(Log-Tail)" 'Check the internet connection or proxy and run the same command again.'
    }
    $S.PyPath = $null
    if (-not (Test-Python (Find-Python @('--managed-python')))) {
        Fail 1 'python_unusable' 'The private Python does not provide SQLite FTS5.' "Report this together with $Log."
    }
    $S.PySource = 'managed'
    [void]$S.Actions.Add('install_python')
}

function Sync-With([string]$py) {
    $a = @('sync', '--project', $Root, '--locked', '--no-dev', '--no-build', '--no-python-downloads', '--python', $py)
    if ($Semantic) { $a += @('--extra', 'qwen') }
    return Run-Logged 'uv sync' $S.UvPath $a
}

try {
    # ------------------------------------------------------------ 1. detect
    $S.Stage = 'detect'
    if ($Rest.Count -gt 0) {
        Fail 2 'usage' ("Unknown argument: " + ($Rest -join ' ')) 'Options: -Check -Offline -Uv PATH -UvArchive FILE -Python PATH -ReleaseTag TAG -DevTrustKey HEX -Target DIR -Semantic.'
    }
    if ($DevTrustKey -and $DevTrustKey -notmatch '^[0-9a-fA-F]{64}$') {
        Fail 2 'usage' '-DevTrustKey must be 64 hex characters.' 'Copy the key from the release description.'
    }
    if ($Uv -and -not (Test-Path -LiteralPath $Uv -PathType Leaf)) { Fail 2 'usage' "-Uv does not point to a file: $Uv" 'Give the full path of uv.exe or leave the option out.' }
    if ($UvArchive -and -not (Test-Path -LiteralPath $UvArchive -PathType Leaf)) { Fail 2 'usage' "-UvArchive does not point to a file: $UvArchive" 'Give the full path of the downloaded uv zip or leave the option out.' }
    if ($Python -and -not (Test-Path -LiteralPath $Python -PathType Leaf)) { Fail 2 'usage' "-Python does not point to a file: $Python" 'Give the full path of python.exe or leave the option out.' }

    Say 'stage 1/5: checking this computer'
    foreach ($f in @('lexscope.py', 'pyproject.toml', 'uv.lock')) {
        if (-not (Test-Path -LiteralPath (Join-Path $Root $f))) {
            Fail 3 'not_lexscope_folder' "The script is not inside an unpacked LexScope folder: $Root" 'Unpack the whole LexScope ZIP and run bootstrap\lexscope-bootstrap.ps1 from it.'
        }
    }
    $isWin = $true
    if (Test-Path variable:IsWindows) { $isWin = [bool]$IsWindows }
    if (-not $isWin) { Fail 3 'unsupported_os' 'This script is for Windows.' 'On Linux and macOS run: sh bootstrap/lexscope-bootstrap.sh' }
    $S.Os = 'windows'
    $a = $null
    try { $a = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString() } catch { $a = $null }
    if (-not $a) { if ($env:PROCESSOR_ARCHITEW6432) { $a = $env:PROCESSOR_ARCHITEW6432 } else { $a = $env:PROCESSOR_ARCHITECTURE } }
    switch ($a.ToUpperInvariant()) {
        'X64' { $S.Arch = 'x86_64' }
        'AMD64' { $S.Arch = 'x86_64' }
        'ARM64' { $S.Arch = 'aarch64' }
        default { Fail 3 'unsupported_arch' "Unsupported processor: $a" 'LexScope bootstrap supports x64 and arm64 Windows.' }
    }
    $triple = "$($S.Arch)-pc-windows-msvc"
    $pin = $UV_PINS[$triple]
    try { $S.Free = [long]([System.IO.DriveInfo]::new([System.IO.Path]::GetPathRoot($Root)).AvailableFreeSpace) } catch { $S.Free = $null }
    $freeMb = 'unknown'
    if ($null -ne $S.Free) { $freeMb = [string][int]($S.Free / 1000000) }
    Say "  system windows $($S.Arch), free space $freeMb MB"
    if ($null -ne $S.Free -and $S.Free -lt $MIN_FREE_BYTES) {
        Fail 3 'no_space' "Only $freeMb MB free, the environment needs about $([int]($MIN_FREE_BYTES / 1000000)) MB." 'Free disk space or unpack LexScope on another disk, then run again.'
    }

    $UvDir = Join-Path $Boot "uv\$UV_VERSION"
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $Boot 'python'
    $env:UV_PYTHON_BIN_DIR = Join-Path $Boot 'python-bin'
    if (-not $env:UV_CACHE_DIR) { $env:UV_CACHE_DIR = Join-Path $Boot 'cache' }
    $env:UV_NO_MODIFY_PATH = '1'
    $env:UV_PYTHON_INSTALL_REGISTRY = '0'
    Remove-Item Env:VIRTUAL_ENV, Env:UV_PROJECT_ENVIRONMENT, Env:CONDA_PREFIX -ErrorAction SilentlyContinue
    if ($Offline) { $env:UV_OFFLINE = '1'; $env:UV_PYTHON_DOWNLOADS = 'never' }
    if (-not $Check) {
        New-Item -ItemType Directory -Force -Path $Boot | Out-Null
        [System.IO.File]::WriteAllText($Log, "== lexscope-bootstrap $([DateTime]::UtcNow.ToString('s'))Z`n", [System.Text.Encoding]::UTF8)
    }

    # ------------------------------------------------------------ 2. uv
    $S.Stage = 'uv'
    Say 'stage 2/5: looking for uv'
    if ($Uv) {
        if (-not (Pick-Uv @($Uv))) { Fail 3 'uv_too_old' "uv at $Uv is older than $MIN_UV or does not run." 'Give a newer uv or leave -Uv out.' }
        $S.UvSource = 'given'
    } elseif (Pick-Uv @((Join-Path $UvDir 'uv.exe'))) {
        $S.UvSource = 'bootstrap'
    } elseif (-not $UvArchive) {
        $onPath = $null
        $cmd = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd) { $onPath = $cmd.Source }
        $cands = @($onPath, (Join-Path $env:USERPROFILE '.local\bin\uv.exe'), (Join-Path $env:USERPROFILE '.cargo\bin\uv.exe'))
        if ($env:LOCALAPPDATA) { $cands += (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links\uv.exe') }
        if (Pick-Uv $cands) { $S.UvSource = 'existing' }
    }

    if (-not $S.UvPath) {
        if (-not $pin) { Fail 3 'unsupported_platform' "No pinned uv archive for $triple." 'Install uv yourself and run again with -Uv PATH.' }
        $archive = "uv-$triple.zip"
        $url = "$UV_BASE_URL/$UV_VERSION/$archive"
        $S.ArchiveBytes = [long]$pin.Size
        if ($Check) {
            [void]$S.Actions.Add('download_uv')
            $S.UvSource = 'planned_download'
        } elseif ($Offline -and -not $UvArchive) {
            Fail 3 'uv_missing_offline' "No usable uv (>= $MIN_UV) and -Offline forbids the download." "Run without -Offline, or give -Uv PATH or -UvArchive FILE ($archive)."
        } else {
            $dl = Join-Path $Boot 'downloads'
            New-Item -ItemType Directory -Force -Path $dl | Out-Null
            $part = Join-Path $dl "$archive.part"
            if ((Test-Path -LiteralPath $part) -and (Get-Item -LiteralPath $part).Length -gt $pin.Size) { Remove-Item -LiteralPath $part -Force }
            if ($UvArchive) {
                Say "  using the local uv archive $UvArchive"
                Copy-Item -LiteralPath $UvArchive -Destination $part -Force
            } else {
                Say ("  downloading uv {0} ({1} MB) from github.com" -f $UV_VERSION, [int]($pin.Size / 1000000))
                [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
                try {
                    $S.Downloaded = [long](Get-File $url $part ([long]$pin.Size))
                } catch {
                    Fail 1 'download_failed' "Downloading $url failed: $($_.Exception.Message)" 'Check the internet connection or proxy and run the same command again; the download resumes.'
                }
            }
            $got = (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($got -ne $pin.Sha) {
                Remove-Item -LiteralPath $part -Force
                Fail 5 'sha256_mismatch' "SHA-256 of $archive is $got, expected $($pin.Sha). The file was deleted." 'Run again once; if it repeats, stop and report it (the download may be tampered with).'
            }
            Say '  SHA-256 ok'
            $zip = Join-Path $dl $archive
            Move-Item -LiteralPath $part -Destination $zip -Force
            $tmp = Join-Path $Boot "uv\.tmp-$PID"
            if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
            New-Item -ItemType Directory -Force -Path $tmp | Out-Null
            try {
                Add-Type -AssemblyName System.IO.Compression.FileSystem
                [System.IO.Compression.ZipFile]::ExtractToDirectory($zip, $tmp)
            } catch {
                try { Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force } catch {
                    Fail 1 'unpack_failed' "Could not unpack ${archive}: $($_.Exception.Message)" 'Run again; if it repeats, check free space.'
                }
            }
            $found = Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter 'uv.exe' | Select-Object -First 1
            if (-not $found) { Fail 1 'unpack_failed' 'The archive does not contain uv.exe.' 'Report this; the pinned archive layout changed.' }
            $new = "$UvDir.new"
            if (Test-Path -LiteralPath $new) { Remove-Item -LiteralPath $new -Recurse -Force }
            New-Item -ItemType Directory -Force -Path $new | Out-Null
            foreach ($n in @('uv.exe', 'uvx.exe', 'uvw.exe')) {
                $src = Join-Path $found.DirectoryName $n
                if (Test-Path -LiteralPath $src) { Copy-Item -LiteralPath $src -Destination (Join-Path $new $n) }
            }
            if (Test-Path -LiteralPath $UvDir) { Remove-Item -LiteralPath $UvDir -Recurse -Force }
            Move-Item -LiteralPath $new -Destination $UvDir
            Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
            Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
            if (-not (Pick-Uv @((Join-Path $UvDir 'uv.exe')))) {
                Fail 1 'uv_broken' 'The downloaded uv does not run.' 'Antivirus software may block it; allow data\bootstrap\uv or give another uv with -Uv PATH.'
            }
            if ($UvArchive) { $S.UvSource = 'archive'; [void]$S.Actions.Add('unpack_uv') } else { $S.UvSource = 'downloaded'; [void]$S.Actions.Add('download_uv') }
        }
    } else {
        Say "  using uv $($S.UvVersion) ($($S.UvSource)): $($S.UvPath)"
    }

    # ------------------------------------------------------------ 3. Python
    $S.Stage = 'python'
    Say 'stage 3/5: looking for Python 3.11+ with SQLite FTS5'
    if ($Python) {
        if (-not (Test-Python $Python)) { Fail 3 'python_unusable' "$Python is not Python 3.11+ with SQLite FTS5." 'Leave -Python out to let uv provide a private Python.' }
        $S.PySource = 'given'
    } elseif ($Check -and -not $S.UvPath) {
        foreach ($n in @('python', 'python3')) {
            $c = Get-Command $n -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($c -and $c.Source -notmatch 'WindowsApps' -and (Test-Python $c.Source)) { $S.PySource = 'system'; break }
        }
    } elseif (Test-Python (Find-Python @('--managed-python'))) {
        $S.PySource = 'managed'
    } elseif (Test-Python (Find-Python @('--no-managed-python', '--system'))) {
        $S.PySource = 'system'
    }
    if (-not $S.PyPath) {
        if ($Check) {
            [void]$S.Actions.Add('install_python')
            $S.PySource = 'planned_managed'
        } else {
            Install-Managed
        }
    }
    if ($S.PyPath) { Say "  using Python $($S.PyVersion) ($($S.PySource)): $($S.PyPath)" }

    if ($Check) {
        $S.Stage = 'check'
        [void]$S.Actions.Add('sync_environment')
        Say 'check only: nothing was changed'
        $S.Done = $true
        Emit 'check' 0
        exit 0
    }

    # ------------------------------------------------------------ 4. sync
    $S.Stage = 'sync'
    Say 'stage 4/5: installing Python packages into .venv (basic profile, from uv.lock)'
    if ((Sync-With $S.PyPath) -ne 0) {
        if ($S.PySource -eq 'system' -and -not $Offline) {
            Say '  the system Python did not work with the lock file, switching to a private Python'
            Install-Managed
            if ((Sync-With $S.PyPath) -ne 0) { Fail 1 'sync_failed' "uv sync failed: $(Log-Tail)" "Run the same command again; if it repeats, send $Log." }
        } elseif ($Offline) {
            Fail 1 'sync_failed' "uv sync failed offline: $(Log-Tail)" 'Packages are missing from the uv cache; run without -Offline.'
        } else {
            Fail 1 'sync_failed' "uv sync failed: $(Log-Tail)" "Check the internet connection or proxy and run the same command again; if it repeats, send $Log."
        }
    }
    [void]$S.Actions.Add('sync_environment')

    # ------------------------------------------------------------ 5. verify
    $S.Stage = 'verify'
    Say 'stage 5/5: checking the environment'
    if (-not (Test-Path -LiteralPath $VenvPy)) { Fail 1 'venv_missing' 'uv sync finished but .venv\Scripts\python.exe is missing.' 'Run the same command again.' }
    if (-not (Invoke-Native $VenvPy @('-I', '-c', $FtsCode))) { Fail 1 'venv_no_fts5' 'The environment Python has no SQLite FTS5.' 'Delete .venv and run again; uv then uses the private Python.' }
    Push-Location -LiteralPath $Root
    try { $ok = Invoke-Native $VenvPy @('-c', 'import mcp, cryptography; print(1)') } finally { Pop-Location }
    if (-not $ok) { Fail 1 'venv_incomplete' 'Packages mcp and cryptography do not import in .venv.' "Run the same command again; if it repeats, send $Log." }
    if ($Semantic) {
        Push-Location -LiteralPath $Root
        try { $ok = Invoke-Native $VenvPy @('-c', 'import numpy; print(1)') } finally { Pop-Location }
        if (-not $ok) { Fail 1 'venv_incomplete' 'Package numpy (extra qwen) does not import in .venv.' "Run the same command again; if it repeats, send $Log." }
    }
    $S.Stage = 'done'
    Say 'ready. Next: show the setup plan (lexscope.py setup --dry-run), then ask the user.'
    $S.Done = $true
    Emit 'ok' 0
    exit 0
} catch {
    if (-not $S.Done) {
        Fail 1 'unexpected' "Unexpected error in stage $($S.Stage): $($_.Exception.Message)" "Run the same command again; if it repeats, send $Log."
    }
} finally {
    if (-not $S.Done) {
        # Ctrl+C or a terminated host: stop our child and report.
        if ($S.Child) { try { $S.Child.Kill() } catch { } }
        $S.ErrCode = 'interrupted'
        $S.ErrMsg = "Interrupted during stage $($S.Stage)."
        $S.ErrHint = 'Run the same command again; finished steps are reused and the download resumes.'
        $S.Done = $true
        Emit 'interrupted' 6
        exit 6
    }
}
