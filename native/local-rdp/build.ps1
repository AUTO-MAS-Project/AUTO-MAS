[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string]$OutputDirectory,
    [string]$WorkDirectory = (Join-Path ([IO.Path]::GetTempPath()) 'auto-mas-local-rdp')
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Invoke-NativeCommand([string]$File, [string[]]$Arguments) {
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$File exited with code $LASTEXITCODE"
    }
}

$source = $PSScriptRoot
$work = [IO.Path]::GetFullPath($WorkDirectory)
$out = [IO.Path]::GetFullPath($OutputDirectory)
$python = (Get-Command python -CommandType Application | Select-Object -First 1).Source
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$vsVersion = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationVersion
if ($LASTEXITCODE -ne 0 -or -not $vsVersion) { throw '找不到带 x64 C++ 工具链的 Visual Studio' }
$generator = switch (([version]$vsVersion).Major) {
    17 { 'Visual Studio 17 2022' }
    18 { 'Visual Studio 18 2026' }
    default { throw "不支持的 Visual Studio 版本：$vsVersion" }
}
$cmakeHelp = cmake --help
if ($LASTEXITCODE -ne 0 -or -not ($cmakeHelp -match [regex]::Escape($generator))) {
    throw "当前 CMake 不支持 $generator"
}
Write-Host "CMake 生成器：$generator"
New-Item -ItemType Directory -Force -Path $work, $out | Out-Null

if ((Get-Item -LiteralPath $out).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw '不允许向链接目录写入预览客户端'
}
if (Get-ChildItem -LiteralPath $out -Force | Select-Object -First 1) { throw '预览客户端输出目录必须为空' }
$isolated = Join-Path $work ('shared-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $isolated | Out-Null
$lock = Get-Content -LiteralPath (Join-Path $source 'rdp-runtime.lock.json') -Raw | ConvertFrom-Json

function Get-VerifiedFile($Spec, [string]$Destination) {
    if ($Spec.sha256 -notmatch '^[0-9a-f]{64}$' -or ([uri]$Spec.url).Scheme -ne 'https') {
        throw 'Invalid shared FreeRDP lock metadata.'
    }
    Invoke-WebRequest -Uri $Spec.url -OutFile $Destination -MaximumRetryCount 3 -TimeoutSec 90
    if ((Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash -ine $Spec.sha256) {
        throw "Shared FreeRDP hash mismatch: $Destination"
    }
}

$RdpRuntimeBundle = Join-Path $isolated 'rdp-runtime.zip'
$RdpRuntimeTool = Join-Path $isolated 'runtime.py'
$abiLock = Join-Path $isolated 'abi-lock.json'
Get-VerifiedFile $lock.bundle $RdpRuntimeBundle
Get-VerifiedFile $lock.tool $RdpRuntimeTool
Get-VerifiedFile $lock.abiLock $abiLock
# 校验过源码 LF 字节后，再匹配 Windows 发布包中的 ABI 锁（CRLF、无 BOM）。
$abiText = ([IO.File]::ReadAllText($abiLock)) -replace '\r?\n', "`r`n"
[IO.File]::WriteAllText($abiLock, $abiText, [Text.UTF8Encoding]::new($false))
if ((Get-FileHash -LiteralPath $abiLock -Algorithm SHA256).Hash -ine $lock.abiLock.releaseSha256) {
    throw 'Shared FreeRDP ABI lock differs from the Windows release bytes.'
}
$bundle = Join-Path $isolated 'package'
$hostBuild = Join-Path $isolated 'host'
$product = Join-Path $isolated 'product'
Invoke-NativeCommand $python @(
    '-B', $RdpRuntimeTool, 'stage', '--bundle', $RdpRuntimeBundle, '--sha256', $lock.bundle.sha256,
    '--layout', 'sdk', '--out', $bundle
)
Invoke-NativeCommand cmake @(
    '-S', $source, '-B', $hostBuild, '-G', $generator, '-A', 'x64',
    "-DRDP_RUNTIME_SDK=$(Join-Path $bundle 'sdk')",
    "-DCMAKE_RUNTIME_OUTPUT_DIRECTORY_RELEASE=$product"
)
Invoke-NativeCommand cmake @('--build', $hostBuild, '--config', 'Release', '--parallel')
if (-not (Test-Path -LiteralPath (Join-Path $product 'auto-mas-local-rdp.exe') -PathType Leaf)) {
    throw '共享运行时宿主未生成'
}
$runtime = Join-Path $bundle 'runtime'
Copy-Item -Path (Join-Path $runtime '*.dll') -Destination $product
Copy-Item -LiteralPath (Join-Path $runtime 'ycn_rdp.capabilities.json') -Destination $product
Copy-Item -LiteralPath (Join-Path $bundle 'native-deps.lock.json'), (Join-Path $bundle 'build-origin.json') -Destination $product
Copy-Item -LiteralPath (Join-Path $bundle 'licenses') -Destination $product -Recurse
Copy-Item -LiteralPath (Join-Path $source 'THIRD-PARTY.md') -Destination $product
if (Get-ChildItem -LiteralPath $out -Force | Select-Object -First 1) { throw '预览客户端输出目录发生并发写入' }
Copy-Item -Path (Join-Path $product '*') -Destination $out -Recurse -ErrorAction Stop
Invoke-NativeCommand $python @(
    '-B', $RdpRuntimeTool, 'verify-stage', '--bundle', $RdpRuntimeBundle,
    '--sha256', $lock.bundle.sha256, '--layout', 'app', '--out', $out
)
