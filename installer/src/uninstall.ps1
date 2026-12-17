$ErrorActionPreference = 'Stop'
try {
    $target = [IO.Path]::GetFullPath($target).TrimEnd('\')
    $prefix = $target + '\'
    if ($prefix -eq [IO.Path]::GetPathRoot($prefix)) { throw 'Refusing to uninstall a volume root.' }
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
    # Reuse the installer's lock, including when started from Windows Settings.
    $created = $false
    $lock = [Threading.Mutex]::new($false, 'AUTO_MAS_Installer_Mutex', [ref]$created)
    if (-not $created) { throw 'AUTO-MAS setup is already running.' }
    try {
        $processes = @(Get-Process | Where-Object { $_.Id -ne $PID -and $_.Path -and $_.Path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) })
        foreach ($process in $processes) {
            if ($process.HasExited) { continue }
            Stop-Process -InputObject $process -Force
            if (-not $process.WaitForExit(5000)) { throw "Process did not exit: $($process.Id)" }
        }
        if (Test-Path -LiteralPath $target) {
            [IO.Directory]::Delete($target, $true)
        }
        foreach ($link in $links) { Remove-Item -LiteralPath $link -Force }
        # Keep the entry available for a retry if deleting files or shortcuts failed.
        $hive = if ($machine) { 'HKLM:' } else { 'HKCU:' }
        $entry = "$hive\Software\Microsoft\Windows\CurrentVersion\Uninstall\AUTO-MAS"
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
