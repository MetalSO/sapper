# run-ltsec.ps1 - start sapper against an LTSec theory or Jeopardy competition (X-Token auth).
#
#   powershell -ExecutionPolicy Bypass -File docker\run-ltsec.ps1 -Mode jeopardy -Token "..." -MatchUrl "https://jdxab.ltsec.com/#/jeopardy/task-<uuid>.event" -AuthToken "sk-..."
#
# -MatchUrl accepts the competition page link; its UUID is used as the match
# hash. -MatchHash (a bare UUID) is still accepted; do not pass both.
param(
    [string]$Token = $env:LTSEC_TOKEN,
    [string]$MatchHash = "",
    [string]$MatchUrl = "",
    [string]$AuthToken = $env:ANTHROPIC_AUTH_TOKEN,
    [ValidateSet("theory", "jeopardy")][string]$Mode = "theory",
    [string]$Cookie = $env:LTSEC_COOKIE,
    [string]$BaseUrl = "https://jdxab.ltsec.com",
    [string]$Gateway = "http://host.docker.internal:7863",
    # Empty = the image default glm-5.3[1m]. SAPPER_MODEL drives the commander
    # and is the default for the solving workers (SAPPER_MODEL_DS overrides the
    # worker default; SAPPER_MODEL_FLASH is only the watchdog fallback).
    [string]$Model = "",
    [string]$DataDir = "",
    [int]$Minutes = 470,
    [int]$MaxWorkers = 8,
    [string]$Name = "sapper",
    [string]$Image = "sapper:latest"
)

$ErrorActionPreference = "Stop"

# See run-ctfd.ps1: native stderr + $ErrorActionPreference=Stop makes "2>$null"
# a terminating error, so probe with the preference lowered.
function Get-DockerExitCode {
    param([string[]]$Arguments)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    & docker @Arguments 2>&1 | Out-Null
    $code = $LASTEXITCODE
    $ErrorActionPreference = $previous
    return $code
}

if ((Get-DockerExitCode @("info")) -ne 0) {
    Write-Host "run-ltsec: Docker is not running (start Docker Desktop first)" -ForegroundColor Red
    exit 1
}
if ((Get-DockerExitCode @("image", "inspect", $Image)) -ne 0) {
    Write-Host "run-ltsec: image $Image not found - build it first: powershell -ExecutionPolicy Bypass -File docker\build-all.ps1" -ForegroundColor Red
    exit 1
}

. "$PSScriptRoot/docker-private-env.ps1"

$platform = if ($Mode -eq "jeopardy") { "ltsec-jeopardy" } else { "ltsec" }
if ($MatchHash -eq "" -and $MatchUrl -eq "") {
    Write-Host "run-ltsec: pass -MatchUrl (the competition page link) or -MatchHash (the match UUID)" -ForegroundColor Red
    exit 1
}
if ($MatchHash -eq "") {
    $uuid = [regex]::Match($MatchUrl, '[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}')
    if (-not $uuid.Success) {
        Write-Host "run-ltsec: no match UUID found in -MatchUrl; expected a link like https://jdxab.ltsec.com/#/jeopardy/task-<uuid>.event" -ForegroundColor Red
        exit 1
    }
    $MatchHash = $uuid.Value.ToLower()
}
$privateEnv = @{ ANTHROPIC_AUTH_TOKEN = $AuthToken; LTSEC_TOKEN = $Token }
if ($privateEnv.Values -contains $null -or $privateEnv.Values -contains "") { throw "Missing required credential" }
if ($Cookie) { $privateEnv["LTSEC_COOKIE"] = $Cookie }
$runArgs = @("run", "-d", "--name", $Name)
if ($DataDir -ne "") {
    $DataDir = Assert-WritableDataDirectory -Directory $DataDir
    $runArgs += @("-v", "$($DataDir):/work/runs")
}
$runArgs += @(
    "-e", "SAPPER_PLATFORM=$platform",
    "-e", "LTSEC_BASE_URL=$BaseUrl",
    "-e", "LTSEC_TOKEN",
    "-e", "LTSEC_MATCH_HASH=$MatchHash",
    "-e", "ANTHROPIC_BASE_URL=$Gateway",
    "-e", "ANTHROPIC_AUTH_TOKEN",
    "-e", "SAPPER_TOTAL_MINUTES=$Minutes",
    "-e", "SAPPER_MAX_WORKERS=$MaxWorkers"
)
if ($Cookie) { $runArgs += @("-e", "LTSEC_COOKIE") }
if ($Model -ne "") { $runArgs += @("-e", "SAPPER_MODEL=$Model") }
foreach ($key in @("LTSEC_PATH_TASK", "LTSEC_PATH_COMMIT", "LTSEC_PATH_SUBMIT", "LTSEC_PATH_INFO", "LTSEC_JEOPARDY_PATH_TASK", "LTSEC_JEOPARDY_PATH_DETAIL", "LTSEC_JEOPARDY_PATH_CREATE", "LTSEC_JEOPARDY_PATH_DESTROY", "LTSEC_JEOPARDY_PATH_DELAY", "LTSEC_JEOPARDY_PATH_INFO", "LTSEC_JEOPARDY_PATH_ATTACHMENT", "LTSEC_JEOPARDY_PATH_SUBMIT", "LTSEC_JEOPARDY_INSTANCE_WAIT_S", "SAPPER_ATTACHMENT_DOWNLOAD", "SAPPER_PAN_DOWNLOADER", "SAPPER_PAN_DOWNLOAD_CMD", "SAPPER_PAN_TIMEOUT_S", "SAPPER_PAN_DOWNLOAD_LIB", "BAIDUPCS_COOKIES", "BAIDUPCS_CONFIG_HOME", "YOUGET_COOKIES", "YTDLP_COOKIES")) {
    $value = [Environment]::GetEnvironmentVariable($key)
    if ($value) { $runArgs += @("-e", $key) }
}
$runArgs += $Image
Invoke-PrivateDockerRun -DockerArgs $runArgs -PrivateEnv $privateEnv
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> started container '$Name'"
$effectiveModel = $Model
if ($effectiveModel -eq "") { $effectiveModel = "glm-5.3[1m] (image default)" }
Write-Host "    platform = $BaseUrl ($Mode)   match = $MatchHash"
Write-Host "    gateway  = $Gateway   model = $effectiveModel   budget = ${Minutes}m"
Write-Host "    follow the logs : docker logs -f $Name"
Write-Host "    watch the panes : docker exec -it $Name tmux attach -t sapper-cmd   (detach: Ctrl-b d)"
