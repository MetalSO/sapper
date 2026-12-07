# build-all.ps1 - build the sapper images in dependency order.
#
#   powershell -ExecutionPolicy Bypass -File docker\build-all.ps1
#   powershell -ExecutionPolicy Bypass -File docker\build-all.ps1 -NoCache
#
# Layer 1  docker\Dockerfile            -> sapper-agent:latest  (Kali + tools + sapper)
# Layer 2  docker\Dockerfile.tmux       -> sapper-agent:tmux    (+ tmux runtime)
# Layer 3  docker\Dockerfile.commander  -> sapper:latest        (+ commander, worker, watchdog)
#
# Only the last image (sapper:latest) is run; the first two are build cache layers.
param(
    [switch]$NoCache
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

docker info 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Error "build-all: Docker is not running (start Docker Desktop first)"
    exit 1
}

$extra = @()
if ($NoCache) { $extra = @("--no-cache") }

$layers = @(
    @{ File = "docker\Dockerfile";           Tag = "sapper-agent:latest" },
    @{ File = "docker\Dockerfile.tmux";     Tag = "sapper-agent:tmux" },
    @{ File = "docker\Dockerfile.commander"; Tag = "sapper:latest" }
)

foreach ($layer in $layers) {
    Write-Host "==> building $($layer.Tag) from $($layer.File)"
    $buildArgs = @("build", "-f", $layer.File) + $extra + @("-t", $layer.Tag, ".")
    docker @buildArgs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host "==> done. Start it with:"
Write-Host "      powershell -ExecutionPolicy Bypass -File docker\run-ctfd.ps1 -CtfCookie 'session=...' -AuthToken 'sk-...'"
Write-Host "    or see the 'Quick Start' section of README.md for the full docker run command."
