function Get-AutoMasFullPath([string]$path) {
    if ($path.StartsWith('\\?\UNC\', [StringComparison]::OrdinalIgnoreCase)) {
        $path = '\\' + $path.Substring(8)
    } elseif ($path.StartsWith('\\?\', [StringComparison]::Ordinal)) {
        $path = $path.Substring(4)
    }
    return [IO.Path]::GetFullPath($path)
}

function Assert-AutoMasPlainRootAttributes([IO.FileAttributes]$attributes) {
    if ($attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Refusing to uninstall through a link or reparse-point directory.'
    }
    if (-not ($attributes -band [IO.FileAttributes]::Directory)) {
        throw 'The uninstall path is not a directory.'
    }
}

function Assert-AutoMasPlainInstallRoot([string]$target, [switch]$AllowMissing) {
    try {
        # Read attributes of the leaf itself. Directory.Exists only says that
        # the path resolves to a directory and does not expose junctions.
        $attributes = [IO.File]::GetAttributes($target)
    } catch {
        $cause = $_.Exception
        while ($cause.InnerException) { $cause = $cause.InnerException }
        if ($AllowMissing -and ($cause -is [IO.FileNotFoundException] -or $cause -is [IO.DirectoryNotFoundException])) {
            return
        }
        throw
    }
    Assert-AutoMasPlainRootAttributes $attributes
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

function Assert-AutoMasRegisteredTarget([string]$entry, [string]$target) {
    $registered = Get-ItemPropertyValue -LiteralPath $entry -Name 'InstallLocation'
    if (-not [string]::Equals((Get-AutoMasFullPath $registered).TrimEnd('\'), $target, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The uninstall registration no longer points to this installation.'
    }
}

function Open-AutoMasDirectoryLock([string]$path) {
    $share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
    $handle = [IO.File]::Open($path, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, $share)
    try {
        # Overlaps the whole-file exclusive LockFileEx used by the Rust setup.
        $handle.Lock(0, 1)
        return $handle
    } catch {
        $handle.Dispose()
        throw 'Another setup is using this installation directory.'
    }
}

function Assert-AutoMasNoInstallMarker([string]$marker) {
    if (Test-Path -LiteralPath $marker) {
        throw 'An installation marker already exists. Finish or repair the previous installation before uninstalling.'
    }
}

function Open-AutoMasUninstallMarker([string]$marker) {
    $share = [IO.FileShare]::Read -bor [IO.FileShare]::Delete
    # CreateNew leaves any existing installer journal intact. Windows removes
    # this temporary marker when the handle closes, even if PowerShell crashes.
    return [IO.FileStream]::new($marker, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write,
        $share, 4096, [IO.FileOptions]::DeleteOnClose)
}
