function Get-AutoMasFullPath([string]$path) {
    if ($path.StartsWith('\\?\UNC\', [StringComparison]::OrdinalIgnoreCase)) {
        $path = '\\' + $path.Substring(8)
    } elseif ($path.StartsWith('\\?\', [StringComparison]::Ordinal)) {
        $path = $path.Substring(4)
    }
    return [IO.Path]::GetFullPath($path)
}

# Only the exact installation is relevant. An unreadable generic interpreter
# cannot be attributed to it; an unreadable MAS executable must block cleanup.
function Assert-AutoMasProcessesStopped([string]$prefix, [object[]]$processes) {
    foreach ($process in $processes) {
        if ([string]::IsNullOrWhiteSpace($process.ExecutablePath)) {
            if ($process.Name -in @('AUTO-MAS.exe', 'auto-mas-runtime.exe')) {
                throw 'Cannot verify that AUTO-MAS has closed. Quit AUTO-MAS normally and retry. Uninstall was not started.'
            }
            continue
        }
        $image = Get-AutoMasFullPath $process.ExecutablePath
        if ($image.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'This installation is still running. Quit AUTO-MAS normally and retry. Uninstall was not started.'
        }
    }
}

function Assert-AutoMasInstallationIdle([string]$prefix) {
    # Never bypass the app's graceful quit, even for QuietUninstallString.
    $filter = "Name = 'AUTO-MAS.exe' OR Name = 'auto-mas-runtime.exe' OR Name = 'python.exe' OR Name = 'pythonw.exe' OR Name = 'uv.exe'"
    try {
        $processes = @(Get-CimInstance -ClassName Win32_Process -Filter $filter -ErrorAction Stop)
    } catch {
        throw "Could not check whether AUTO-MAS has closed. Uninstall was not started. $($_.Exception.Message)"
    }
    Assert-AutoMasProcessesStopped $prefix $processes
}

function New-AutoMasUninstallMarker([string]$marker) {
    if (Test-Path -LiteralPath $marker) {
        throw 'An installation marker already exists. Finish or repair the previous installation before uninstalling.'
    }
    $owner = [Guid]::NewGuid().ToString('N')
    $temporary = "$marker.$owner.tmp"
    $stream = [IO.File]::Open($temporary, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    $published = $false
    try {
        try {
            $bytes = [Text.Encoding]::UTF8.GetBytes($owner)
            $stream.Write($bytes, 0, $bytes.Length)
            $stream.Flush($true)
        } finally { $stream.Dispose() }
        # File.Move does not replace a pre-existing marker on Windows PowerShell.
        [IO.File]::Move($temporary, $marker)
        $published = $true
    } finally {
        if (-not $published) { [IO.File]::Delete($temporary) }
    }
    return $owner
}

function Assert-AutoMasUninstallMarkerOwned([string]$marker, [string]$owner) {
    if ([IO.File]::ReadAllText($marker) -cne $owner) {
        throw 'The uninstall start marker changed and was left in place.'
    }
}

function Remove-AutoMasUninstallMarker([string]$marker, [string]$owner) {
    Assert-AutoMasUninstallMarkerOwned $marker $owner
    [IO.File]::Delete($marker)
}
