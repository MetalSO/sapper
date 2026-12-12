# run-ltsec.ps1 - start sapper against an LTSec theory competition (X-Token auth).
#
#   powershell -ExecutionPolicy Bypass -File docker\run-ltsec.ps1 -Token "..." -MatchHash "..." -AuthToken "sk-..."
param(
    [Parameter(Mandatory = $true)][string]$Token,
    [Parameter(Mandatory = $true)][string]$MatchHash,
    [Parameter(Mandatory = $true)][string]$AuthToken,
    [string]$Cookie = "",
    [string]$BaseUrl = "https://jdxab.ltsec.com",
    [string]$Gateway = "http://host.docker.internal:7863",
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

$null = Get-DockerExitCode @("rm", "-f", $Name)

$runArgs = @("run", "-d", "--name", $Name)
if ($DataDir -ne "") {
    if (-not (Test-Path -LiteralPath $DataDir)) { New-Item -ItemType Directory -Path $DataDir | Out-Null }
    $runArgs += @("-v", "$($DataDir):/work/runs")
}
$runArgs += @(
    "-e", "SAPPER_PLATFORM=ltsec",
    "-e", "LTSEC_BASE_URL=$BaseUrl",
    "-e", "LTSEC_TOKEN=$Token",
    "-e", "LTSEC_MATCH_HASH=$MatchHash",
    "-e", "ANTHROPIC_BASE_URL=$Gateway",
    "-e", "ANTHROPIC_AUTH_TOKEN=$AuthToken",
    "-e", "SAPPER_TOTAL_MINUTES=$Minutes",
    "-e", "SAPPER_MAX_WORKERS=$MaxWorkers"
)
if ($Cookie -ne "") { $runArgs += @("-e", "LTSEC_COOKIE=$Cookie") }
if ($Model -ne "") { $runArgs += @("-e", "SAPPER_MODEL=$Model") }
foreach ($key in @("LTSEC_PATH_TASK", "LTSEC_PATH_COMMIT", "LTSEC_PATH_SUBMIT", "LTSEC_PATH_INFO")) {
    $value = [Environment]::GetEnvironmentVariable($key)
    if ($value) { $runArgs += @("-e", "$key=$value") }
}
$runArgs += $Image
docker @runArgs
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> started container '$Name'"
Write-Host "    platform = $BaseUrl   gateway = $Gateway   budget = ${Minutes}m"
Write-Host "    follow the logs : docker logs -f $Name"
Write-Host "    watch the panes : docker exec -it $Name tmux attach -t sapper-cmd   (detach: Ctrl-b d)"
