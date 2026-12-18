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

function Open-AutoMasDirectoryLock([string]$path, [switch]$Retire) {
    Initialize-AutoMasDirectoryLock
    $file = [AutoMasDirectoryLockNative]::OpenPlainFile($path, $Retire.IsPresent)
    try {
        $handle = [IO.FileStream]::new($file, [IO.FileAccess]::ReadWrite)
    } catch {
        $file.Dispose()
        throw
    }
    try {
        # Overlaps the whole-file exclusive LockFileEx used by the Rust setup.
        $handle.Lock(0, 1)
        return $handle
    } catch {
        $handle.Dispose()
        throw 'Another setup is using this installation directory.'
    }
}

function Initialize-AutoMasDirectoryLock {
    if ('AutoMasDirectoryLockNative' -as [type]) { return }
    Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

public static class AutoMasDirectoryLockNative {
    private const uint GenericReadWrite = 0xC0000000, Delete = 0x00010000;
    private const uint ShareReadWriteDelete = 7, OpenAlways = 4;
    private const uint OpenReparsePoint = 0x00200000, NormalAttributes = 0x80;
    private const uint DirectoryAttribute = 0x10, ReparsePointAttribute = 0x400;
    private const int FileDispositionInfo = 4, FileAttributeTagInfo = 9;

    [StructLayout(LayoutKind.Sequential)]
    private struct AttributeTagInfo {
        public uint FileAttributes;
        public uint ReparseTag;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern SafeFileHandle CreateFileW(
        string path, uint access, uint share, IntPtr securityAttributes,
        uint creationDisposition, uint flags, IntPtr templateFile
    );

    [DllImport("kernel32.dll", ExactSpelling = true, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetFileInformationByHandleEx(
        SafeFileHandle handle, int informationClass, out AttributeTagInfo info, uint size
    );

    public static bool IsPlainFile(uint attributes) {
        return (attributes & (DirectoryAttribute | ReparsePointAttribute)) == 0;
    }

    public static SafeFileHandle OpenPlainFile(string path, bool retire) {
        var handle = CreateFileW(path, GenericReadWrite | (retire ? Delete : 0),
            ShareReadWriteDelete, IntPtr.Zero, OpenAlways, OpenReparsePoint | NormalAttributes, IntPtr.Zero);
        try {
            if (handle.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
            AttributeTagInfo info;
            if (!GetFileInformationByHandleEx(handle, FileAttributeTagInfo, out info,
                    (uint)Marshal.SizeOf(typeof(AttributeTagInfo))))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            if (!IsPlainFile(info.FileAttributes))
                throw new IOException("The installation lock is not a plain file.");
            return handle;
        } catch {
            handle.Dispose();
            throw;
        }
    }


    [DllImport("kernel32.dll", ExactSpelling = true, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetFileInformationByHandle(
        SafeFileHandle handle, int informationClass, ref byte information, uint size
    );

    public static void RetireOnClose(SafeFileHandle handle) {
        byte deleteFile = 1; // FILE_DISPOSITION_INFO.DeleteFile is a Win32 BOOLEAN.
        if (!SetFileInformationByHandle(handle, FileDispositionInfo, ref deleteFile, sizeof(byte))) {
            throw new Win32Exception(Marshal.GetLastWin32Error());
        }
    }
}
'@
}

function Complete-AutoMasLockedUninstall([IO.FileStream]$directoryLock, [scriptblock]$unregister) {
    # Leave the locked identity alone until the last shared cleanup succeeds.
    & $unregister
    try {
        [AutoMasDirectoryLockNative]::RetireOnClose($directoryLock.SafeFileHandle)
    } catch {
        throw "AUTO-MAS was uninstalled, but its installation lock was not removed. $($_.Exception.Message)"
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
