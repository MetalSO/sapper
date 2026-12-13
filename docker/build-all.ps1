# build-all.ps1 - build the sapper images in dependency order, layer by layer.
#
#   powershell -ExecutionPolicy Bypass -File docker\build-all.ps1
#   powershell -ExecutionPolicy Bypass -File docker\build-all.ps1 -Layer base
#   powershell -ExecutionPolicy Bypass -File docker\build-all.ps1 -Layer tmux,commander
#   powershell -ExecutionPolicy Bypass -File docker\build-all.ps1 -Layer base -Mirror aliyun -DirectApt
#   powershell -ExecutionPolicy Bypass -File docker\build-all.ps1 -Layer commander -NoCache
#
# Layer 1  docker\Dockerfile           -> sapper-agent:latest  (Kali + tools + sapper)
# Layer 2  docker\Dockerfile.tmux      -> sapper-agent:tmux    (+ tmux runtime)
# Layer 3  docker\Dockerfile.commander -> sapper:latest        (+ commander, worker, watchdog)
#
# Only the last image (sapper:latest) is run; the first two are build cache layers.
#
# Why this script looks like this (build failure of 2026-12-12):
#   * -NoCache used to hit all three layers, so one dead apt mirror threw away
#     the whole Kali toolchain. -Layer now builds ONE layer, -NoCache rebuilds
#     only the layers you asked for.
#   * "docker info 2>$null" under $ErrorActionPreference=Stop turns native stderr
#     into a terminating error before the exit code is read, so the real apt
#     failure was reported as a PowerShell error. Exit codes are checked
#     explicitly now and nothing else is redirected.
#   * the failing layer is retried (-Retry, default 2) and every attempt is
#     logged to docker\build-logs\ : apt downloads are cached by BuildKit, so a
#     retry continues from the .deb files instead of re-downloading everything.
#   * the apt mirror is probed inside the image (docker/apt-net.sh). If the log
#     shows a dead mirror, rerun with -Mirror aliyun|ustc|kali.
param(
    [ValidateSet("all", "base", "tmux", "commander")]
    [string[]]$Layer = @("all"),

    [switch]$NoCache,

    # auto = probe aliyun -> ustc -> tuna -> kali.download inside the build
    [ValidateSet("auto", "aliyun", "ustc", "tuna", "kali")]
    [string]$Mirror = "auto",

    # route the chosen apt mirror DIRECT (bypass the Docker Desktop proxy)
    [switch]$DirectApt,

    [int]$Retry = 2,

    # after a successful build: start the image once and check the toolchain
    [switch]$Verify,

    # print the docker commands instead of running them
    [switch]$DryRun
)

# Native commands write progress to stderr on purpose; with EAP=Stop that is a
# terminating error (the trap described above), so keep it at Continue and judge
# every command by $LASTEXITCODE instead.
$ErrorActionPreference = "Continue"

$repo = Split-Path -Parent $PSScriptRoot
if (-not $repo) { $repo = (Get-Location).Path }
Set-Location -LiteralPath $repo

$logDir = Join-Path $repo "docker\build-logs"

$LAYERS = @(
    [pscustomobject]@{
        Name  = "base"
        File  = "docker/Dockerfile"
        Tag   = "sapper-agent:latest"
        Needs = @()
        Files = @("docker/Dockerfile", "docker/apt-net.sh", "docker/fetch-resume.py",
                  "docker/nuclei.zip", "docker/baidupcs-go.zip",
                  "docker/entrypoint.sh", "lib/sapper.py", "templates", "kb",
                  "README.md", "LICENSE", "SKILL.md")
        Hint  = "Kali + pentest toolchain + sapper (the slow layer: ~1.4 GB of debs)"
    },
    [pscustomobject]@{
        Name  = "tmux"
        File  = "docker/Dockerfile.tmux"
        Tag   = "sapper-agent:tmux"
        Needs = @("sapper-agent:latest")
        Files = @("docker/Dockerfile.tmux", "docker/apt-net.sh",
                  "docker/tmux-drive.sh", "docker/entrypoint-tmux.sh")
        Hint  = "tmux runtime (small; apt only)"
    },
    [pscustomobject]@{
        Name  = "commander"
        File  = "docker/Dockerfile.commander"
        Tag   = "sapper:latest"
        Needs = @("sapper-agent:tmux")
        Files = @("docker/Dockerfile.commander", "docker/apt-net.sh",
                  "docker/commander/worker.sh", "docker/commander/watchdog.sh",
                  "docker/commander/entrypoint.sh",
                  "docker/commander/codex-home/config.toml")
        Hint  = "commander + worker + watchdog + fresh kb (this is the image you run)"
    }
)

function Test-DockerEngine {
    & docker info *> $null
    return ($LASTEXITCODE -eq 0)
}

function Test-Image([string]$tag) {
    & docker image inspect $tag *> $null
    return ($LASTEXITCODE -eq 0)
}

function Invoke-Docker {
    param(
        [string[]]$Arguments,
        [string]$LogPath
    )
    & docker @Arguments 2>&1 | ForEach-Object {
        $line = $_.ToString()
        Write-Host $line
        [void][System.IO.File]::AppendAllText($LogPath, $line + "`r`n")
    }
    return $LASTEXITCODE
}

function Show-LogTail([string]$path, [int]$count) {
    if (-not (Test-Path -LiteralPath $path)) { return }
    Write-Host ""
    Write-Host "--- last $count lines of $path ---"
    Get-Content -LiteralPath $path -Tail $count | ForEach-Object { Write-Host $_ }
    Write-Host "--- end of log ---"
}

function Get-MirrorHint([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return }
    $text = Get-Content -LiteralPath $path -Raw
    if ($text -match "Unable to connect|Failed to fetch|403  Forbidden|Temporary failure resolving") {
        Write-Host ""
        Write-Host "apt could not finish downloading. The build now keeps its .deb cache, so the fix is cheap:"
        Write-Host "    powershell -ExecutionPolicy Bypass -File docker\build-all.ps1 -Layer $($script:currentLayer) -Mirror aliyun"
        Write-Host "  or pick a mirror that answers from this network: -Mirror ustc | -Mirror kali | -DirectApt"
    }
}

# --- preflight --------------------------------------------------------------
if (-not (Test-DockerEngine)) {
    Write-Host "build-all: Docker is not running (start Docker Desktop first)" -ForegroundColor Red
    exit 1
}

if (-not $DryRun) {
    if (-not (Test-Path -LiteralPath $logDir)) {
        New-Item -ItemType Directory -Path $logDir -Force | Out-Null
    }
}

$selected = @()
foreach ($spec in $LAYERS) {
    if (($Layer -contains "all") -or ($Layer -contains $spec.Name)) { $selected += $spec }
}
if ($selected.Count -eq 0) {
    Write-Host "build-all: nothing selected (use -Layer all|base|tmux|commander)" -ForegroundColor Red
    exit 1
}

foreach ($spec in $selected) {
    foreach ($relative in $spec.Files) {
        if (-not (Test-Path -LiteralPath (Join-Path $repo $relative))) {
            Write-Host "build-all: missing build input '$relative' (needed by $($spec.Name))" -ForegroundColor Red
            exit 1
        }
    }
    foreach ($needed in $spec.Needs) {
        $willBuild = $false
        foreach ($other in $selected) { if ($other.Tag -eq $needed) { $willBuild = $true } }
        if (-not $willBuild -and -not (Test-Image $needed)) {
            Write-Host "build-all: layer '$($spec.Name)' needs image $needed, which does not exist yet." -ForegroundColor Red
            Write-Host "           build it first:  -Layer $((($LAYERS | Where-Object { $_.Tag -eq $needed }).Name))" -ForegroundColor Red
            exit 1
        }
    }
}

Write-Host ""
Write-Host "==> sapper image build"
Write-Host "    layers   : $(($selected | ForEach-Object { $_.Name }) -join ', ')"
Write-Host "    mirror   : $Mirror$(if ($DirectApt) { ' (direct, no proxy)' } else { '' })"
Write-Host "    retries  : $Retry per layer"
Write-Host "    logs     : $logDir"
Write-Host ""

# --- build ----------------------------------------------------------------
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$failed = @()

foreach ($spec in $selected) {
    $script:currentLayer = $spec.Name
    $logPath = Join-Path $logDir ("{0}-{1}.log" -f $spec.Name, $stamp)

    $buildArgs = @("build", "-f", $spec.File, "--progress=plain", "-t", $spec.Tag,
                   "--build-arg", "APT_MIRROR=$Mirror")
    if ($DirectApt) { $buildArgs += @("--build-arg", "SAPPER_APT_DIRECT=1") }
    if ($NoCache) { $buildArgs += "--no-cache" }
    $buildArgs += "."

    Write-Host "==> [$($spec.Name)] building $($spec.Tag) from $($spec.File)"
    Write-Host "    $($spec.Hint)"

    if ($DryRun) {
        Write-Host "    docker $($buildArgs -join ' ')"
        continue
    }

    $attempt = 0
    $maxAttempts = 1 + [Math]::Max(0, $Retry)
    $code = 1
    $stopwatch = [System.Diagnostics.Stopwatch]::StartNew()

    while ($attempt -lt $maxAttempts) {
        $attempt++
        if ($attempt -gt 1) {
            Write-Host "==> [$($spec.Name)] retry $($attempt - 1)/$Retry (apt cache is warm: resumes, not restarts)"
            Start-Sleep -Seconds 5
        }
        $code = Invoke-Docker -Arguments $buildArgs -LogPath $logPath
        if ($code -eq 0) { break }
    }

    $stopwatch.Stop()
    $elapsed = "{0:mm\:ss}" -f $stopwatch.Elapsed

    if ($code -ne 0) {
        Write-Host ""
        Write-Host "==> [$($spec.Name)] FAILED after $attempt attempt(s), $elapsed, exit code $code" -ForegroundColor Red
        Write-Host "    log: $logPath"
        $failed += $spec.Name
        Show-LogTail $logPath 30
        Get-MirrorHint $logPath
        Write-Host ""
        Write-Host "Nothing above this layer was built. Resume with:"
        Write-Host "    powershell -ExecutionPolicy Bypass -File docker\build-all.ps1 -Layer $($spec.Name)"
        exit $code
    }

    Write-Host "==> [$($spec.Name)] ok in $elapsed -> $($spec.Tag)" -ForegroundColor Green
    Write-Host ""
}

if ($DryRun) {
    Write-Host "==> dry run only; nothing was built."
    exit 0
}

# --- verify ---------------------------------------------------------------
if ($Verify) {
    $target = "sapper:latest"
    if (-not (Test-Image $target)) {
        Write-Host "==> verify skipped: $target not built in this run" -ForegroundColor Yellow
    } else {
        Write-Host "==> verify: booting $target once to check the toolchain"
        $smoke = 'set -e; nmap --version | head -1; tmux -V; ' +
                 'python3 -c "import requests, pwn, Crypto; print(\"python-extras ok\")"; ' +
                 'claude --version'
        $verifyArgs = @("run", "--rm", "--entrypoint", "sh", $target, "-lc", $smoke)
        if ($DryRun) {
            Write-Host "    docker $($verifyArgs -join ' ')"
        } else {
            & docker @verifyArgs
            if ($LASTEXITCODE -ne 0) {
                Write-Host "==> verify FAILED: the image builds but a core tool is missing" -ForegroundColor Red
                exit $LASTEXITCODE
            }
            Write-Host "==> verify ok" -ForegroundColor Green
        }
    }
    Write-Host ""
}

# --- summary --------------------------------------------------------------
Write-Host "==> images"
& docker images --format "{{.Repository}}:{{.Tag}}|{{.Size}}|{{.CreatedSince}}" |
    Where-Object { $_ -match "^(sapper-agent:|sapper:latest)" } |
    ForEach-Object {
        $parts = $_ -split "\|"
        Write-Host ("    {0,-24} {1,-10} {2}" -f $parts[0], $parts[1], $parts[2])
    }

Write-Host ""
Write-Host "==> done. Start it with:"
Write-Host "      powershell -ExecutionPolicy Bypass -File docker\run-ctfd.ps1 -CtfCookie 'session=...' -AuthToken 'sk-...'"
Write-Host "      powershell -ExecutionPolicy Bypass -File docker\run-ltsec.ps1 -LtsecToken '...' -AuthToken 'sk-...'"
Write-Host "    or see the 'Quick Start' section of README.md for the full docker run command."
