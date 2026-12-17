# run-ctfd.ps1 - start the sapper legion against a CTFd-style platform (cookie auth).
#
#   powershell -ExecutionPolicy Bypass -File docker\run-ctfd.ps1 -CtfCookie "session=..." -AuthToken "sk-..."
#
# -CtfCookie    the Cookie header of a logged-in browser session, e.g. "session=..."
# -AuthToken    the API key of your model gateway
# -BaseUrl      platform base URL (default https://ctf.show)
# -Gateway      model gateway URL. It is used INSIDE the container: a gateway running on your
#               own machine must be addressed as http://host.docker.internal:PORT, never 127.0.0.1
# -Model        model id, e.g. "glm-5.3[1m]" or "cn:deepseek-v4-flash" (default: the image default)
# -DataDir      host directory mapped to /work/runs (keeps graphs and logs after the container is removed)
# -Minutes      total time budget in minutes (default 470)
# -MaxWorkers   max concurrent AI worker panes (default 8)
param(
    [string]$CtfCookie = $env:CTF_COOKIE,
    [string]$AuthToken = $env:ANTHROPIC_AUTH_TOKEN,
    [string]$BaseUrl = "https://ctf.show",
    [string]$Gateway = "http://host.docker.internal:7863",
    [string]$Model = "",
    [string]$DataDir = "",
    [int]$Minutes = 470,
    [int]$MaxWorkers = 8,
    [string]$Name = "sapper",
    [string]$Image = "sapper:latest"
)

$ErrorActionPreference = "Stop"

# docker writes to stderr on purpose; with $ErrorActionPreference=Stop a plain
# "2>$null" turns that into a terminating RemoteException and the checks below
# never report what actually failed (the image-missing branch was unreachable).
# Run those probes with the preference lowered, and judge $LASTEXITCODE instead.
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
    Write-Host "run-ctfd: Docker is not running (start Docker Desktop first)" -ForegroundColor Red
    exit 1
}
if ((Get-DockerExitCode @("image", "inspect", $Image)) -ne 0) {
    Write-Host "run-ctfd: image $Image not found - build it first: powershell -ExecutionPolicy Bypass -File docker\build-all.ps1" -ForegroundColor Red
    exit 1
}

. "$PSScriptRoot/docker-private-env.ps1"

$privateEnv = @{ ANTHROPIC_AUTH_TOKEN = $AuthToken; CTF_COOKIE = $CtfCookie }
if ($privateEnv.Values -contains $null -or $privateEnv.Values -contains "") { throw "Missing required credential" }
$runArgs = @("run", "-d", "--name", $Name)
if ($DataDir -ne "") {
    $DataDir = Assert-WritableDataDirectory -Directory $DataDir
    $runArgs += @("-v", "$($DataDir):/work/runs")
}
$runArgs += @(
    "-e", "SAPPER_PLATFORM=ctfd",
    "-e", "CTF_BASE_URL=$BaseUrl",
    "-e", "CTF_COOKIE",
    "-e", "ANTHROPIC_BASE_URL=$Gateway",
    "-e", "ANTHROPIC_AUTH_TOKEN",
    "-e", "SAPPER_TOTAL_MINUTES=$Minutes",
    "-e", "SAPPER_MAX_WORKERS=$MaxWorkers"
)
if ($Model -ne "") { $runArgs += @("-e", "SAPPER_MODEL=$Model") }
$runArgs += $Image

Invoke-PrivateDockerRun -DockerArgs $runArgs -PrivateEnv $privateEnv
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> started container '$Name'"
Write-Host "    platform = $BaseUrl   gateway = $Gateway   budget = ${Minutes}m"
Write-Host "    follow the logs : docker logs -f $Name"
Write-Host "    watch the panes : docker exec -it $Name tmux attach -t sapper-cmd   (detach: Ctrl-b d)"
Write-Host "    war board       : docker exec -it $Name /opt/sapper/docker/commander/worker.sh board"
Write-Host "    stop            : docker stop $Name        (data kept; docker start $Name resumes)"
Write-Host "    remove          : docker rm -f $Name      (data lost unless -DataDir was given)"
