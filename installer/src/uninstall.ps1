$ErrorActionPreference = 'Stop'
try {
    $target = (Get-AutoMasFullPath $target).TrimEnd('\')
    $prefix = $target + '\'
    if ($target -eq [IO.Path]::GetPathRoot($prefix).TrimEnd('\')) { throw 'Refusing to uninstall a volume root.' }
    # Reuse the installer's lock, including when started from Windows Settings.
    $created = $false
    $lock = [Threading.Mutex]::new($false, 'AUTO_MAS_Installer_Mutex', [ref]$created)
    try {
        if (-not $created) { throw 'AUTO-MAS setup is already running.' }
        $hive = if ($machine) { 'HKLM:' } else { 'HKCU:' }
        $entry = "$hive\Software\Microsoft\Windows\CurrentVersion\Uninstall\AUTO-MAS"
        $registered = Get-ItemPropertyValue -LiteralPath $entry -Name 'InstallLocation'
        if (-not [string]::Equals((Get-AutoMasFullPath $registered).TrimEnd('\'), $target, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'The uninstall registration no longer points to this installation.'
        }

        Assert-AutoMasInstallationIdle $prefix
        if (Test-Path -LiteralPath $target) {
            $marker = Join-Path $target '.auto-mas-installing'
            $owner = New-AutoMasUninstallMarker $marker
            try {
                # The mutex and marker block the normal packaged startup before
                # we confirm idle again, then remove only its exact launcher.
                Assert-AutoMasInstallationIdle $prefix
                Assert-AutoMasUninstallMarkerOwned $marker $owner
                [IO.File]::Delete((Join-Path $target 'AUTO-MAS.exe'))
            } finally { Remove-AutoMasUninstallMarker $marker $owner }
        }

        $shell = New-Object -ComObject WScript.Shell
        $folders = if ($machine) { @('CommonPrograms', 'CommonDesktopDirectory') } else { @('Programs', 'DesktopDirectory') }
        $links = foreach ($folder in $folders) {
            $path = [Environment]::GetFolderPath($folder)
            if ($path) {
                $link = Join-Path $path 'AUTO-MAS.lnk'
                if ((Test-Path -LiteralPath $link -PathType Leaf) -and
                    ($shell.CreateShortcut($link).TargetPath -eq (Join-Path $target 'AUTO-MAS.exe'))) {
                    $link
                }
            }
        }
        if (Test-Path -LiteralPath $target) {
            [IO.Directory]::Delete($target, $true)
        }
        foreach ($link in $links) { Remove-Item -LiteralPath $link -Force }
        # Keep the entry available for a retry if deleting files or shortcuts failed.
        if (Test-Path -LiteralPath $entry) { Remove-Item -LiteralPath $entry -Recurse -Force }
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
