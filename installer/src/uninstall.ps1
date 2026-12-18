$ErrorActionPreference = 'Stop'
try {
    $target = (Get-AutoMasFullPath $target).TrimEnd('\')
    $prefix = $target + '\'
    if ($target -eq [IO.Path]::GetPathRoot($prefix).TrimEnd('\')) { throw 'Refusing to uninstall a volume root.' }
    Assert-AutoMasPlainInstallRoot $target -AllowMissing
    $created = $false
    $lock = [Threading.Mutex]::new($false, 'AUTO_MAS_Installer_Mutex', [ref]$created)
    try {
        if (-not $created) { throw 'AUTO-MAS setup is already running.' }
        $hive = if ($machine) { 'HKLM:' } else { 'HKCU:' }
        $entry = "$hive\Software\Microsoft\Windows\CurrentVersion\Uninstall\AUTO-MAS"
        Assert-AutoMasRegisteredTarget $entry $target
        Assert-AutoMasInstallationIdle $prefix
        if (-not [IO.Directory]::Exists([IO.Path]::GetDirectoryName($target))) {
            throw 'Cannot protect uninstallation because the parent directory is missing or inaccessible.'
        }
        [void][IO.Directory]::CreateDirectory($target)
        Assert-AutoMasPlainInstallRoot $target
        $lockName = '.auto-mas-install.lock'
        $lockPath = Join-Path $target $lockName
        $directoryLock = Open-AutoMasDirectoryLock $lockPath -Retire
        try {
            Assert-AutoMasPlainInstallRoot $target
            Assert-AutoMasRegisteredTarget $entry $target
            $markerName = '.auto-mas-installing'
            $marker = Join-Path $target $markerName
            Assert-AutoMasNoInstallMarker $marker
            $launcher = Join-Path $target 'AUTO-MAS.exe'
            if (Test-Path -LiteralPath $launcher) {
                $markerHandle = Open-AutoMasUninstallMarker $marker
                try {
                    Assert-AutoMasInstallationIdle $prefix
                    Assert-AutoMasPlainInstallRoot $target
                    [IO.File]::Delete($launcher)
                } finally { $markerHandle.Dispose() }
                Assert-AutoMasNoInstallMarker $marker
            } else {
                # Retry after the launcher was already removed, still under the directory lock.
                Assert-AutoMasInstallationIdle $prefix
            }

            $shell = New-Object -ComObject WScript.Shell
            $folders = if ($machine) { @('CommonPrograms', 'CommonDesktopDirectory') } else { @('Programs', 'DesktopDirectory') }
            $links = foreach ($folder in $folders) {
                $path = [Environment]::GetFolderPath($folder)
                if ($path) {
                    $link = Join-Path $path 'AUTO-MAS.lnk'
                    if ((Test-Path -LiteralPath $link -PathType Leaf) -and
                        ($shell.CreateShortcut($link).TargetPath -eq $launcher)) {
                        $link
                    }
                }
            }
            Assert-AutoMasPlainInstallRoot $target
            foreach ($item in (Get-ChildItem -LiteralPath $target -Force)) {
                if ($item.Name -eq $lockName) { continue }
                if ($item.Name -eq $markerName) { throw 'Installation marker changed; stopping cleanup.' }
                if ($item.PSIsContainer) { [IO.Directory]::Delete($item.FullName, $true) }
                else { [IO.File]::Delete($item.FullName) }
            }
            foreach ($link in $links) { Remove-Item -LiteralPath $link -Force }
            # Keep the registration for a retry if files or shortcuts could not be removed.
            Complete-AutoMasLockedUninstall $directoryLock {
                Remove-Item -LiteralPath $entry -Recurse -Force
            }
        } finally { $directoryLock.Dispose() }
        # Never delete recursively after the lock has been released.
        try { [IO.Directory]::Delete($target, $false) }
        catch {
            $failure = $_.Exception
            while ($failure.InnerException) { $failure = $failure.InnerException }
            # A new setup may already have started, or removed the empty root.
            if (($failure.HResult -band 0xffff) -notin @(2, 3, 145)) {
                throw "AUTO-MAS was uninstalled, but its empty installation directory was not removed. $($failure.Message)"
            }
        }
    } finally { $lock.Dispose() }
    exit 0
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    if (-not $quiet) {
        try {
            $ui = New-Object -ComObject WScript.Shell
            [void]$ui.Popup($_.Exception.Message, 0, 'AUTO-MAS Uninstall', 16)
        } catch { }
    }
    exit 1
}
