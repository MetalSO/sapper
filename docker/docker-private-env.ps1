function Assert-WritableDataDirectory {
    param([string]$Directory)
    $folder = [IO.Directory]::CreateDirectory($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Directory))
    $probe = [IO.Path]::Combine($folder.FullName, [IO.Path]::GetRandomFileName())
    $stream = [IO.FileStream]::new($probe, [IO.FileMode]::CreateNew,
        [IO.FileAccess]::Write, [IO.FileShare]::None, 4096, [IO.FileOptions]::DeleteOnClose)
    try {
        $stream.WriteByte(0)
        $stream.Flush($true)
    } finally {
        $stream.Dispose()
    }
    return $folder.FullName
}

# Keep credential values out of docker.exe arguments. Docker still stores
# container environment variables, so this does not isolate same-host users.
function Invoke-PrivateDockerRun {
    param([string[]]$DockerArgs, [hashtable]$PrivateEnv)
    $previous = @{}
    try {
        foreach ($key in $PrivateEnv.Keys) {
            $previous[$key] = [Environment]::GetEnvironmentVariable($key)
            [Environment]::SetEnvironmentVariable($key, $PrivateEnv[$key])
        }
        & docker @DockerArgs
    } finally {
        foreach ($key in $previous.Keys) {
            [Environment]::SetEnvironmentVariable($key, $previous[$key])
        }
    }
}
