[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string]$OutputDirectory,
    [string]$WorkDirectory = (Join-Path ([IO.Path]::GetTempPath()) 'auto-mas-local-rdp'),
    [string]$RdpRuntimeBundle = '',
    [string]$RdpRuntimeSha256 = '',
    [string]$RdpRuntimeTool = ''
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
$manifest = Join-Path $source 'yomori/native-deps'
$nativeLock = Get-Content -LiteralPath (Join-Path $manifest 'native-deps.lock.json') -Raw | ConvertFrom-Json
$work = [IO.Path]::GetFullPath($WorkDirectory)
$out = [IO.Path]::GetFullPath($OutputDirectory)
$vcpkgRoot = Join-Path $work 'vcpkg'
$vcpkg = Join-Path $vcpkgRoot 'vcpkg.exe'
$install = Join-Path $work 'installed'
$build = Join-Path $work 'build'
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

# Experimental consumer: reuse the x64 C ABI, not Yomori's C# or its RDP server.
# No switches supplied still builds the original vendored copy.
if ($RdpRuntimeBundle -or $RdpRuntimeSha256 -or $RdpRuntimeTool) {
    if (-not $RdpRuntimeBundle -or -not $RdpRuntimeSha256 -or -not $RdpRuntimeTool) {
        throw '实验运行时要求完整的 ZIP、SHA256 和包装工具'
    }
    if ($env:GITHUB_ACTIONS -ne 'true') { throw '共享运行时实验只在 GitHub Actions CI 构建' }
    if ((Get-Item -LiteralPath $out).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw '不允许向链接目录写入实验产物'
    }
    if (Get-ChildItem -LiteralPath $out -Force | Select-Object -First 1) { throw '实验输出必须为空' }
    $isolated = Join-Path $work ('shared-' + [guid]::NewGuid().ToString('N'))
    $bundle = Join-Path $isolated 'package'
    $hostBuild = Join-Path $isolated 'host'
    $product = Join-Path $isolated 'product'
    Invoke-NativeCommand $python @(
        '-B', $RdpRuntimeTool, 'stage', '--bundle', $RdpRuntimeBundle, '--sha256', $RdpRuntimeSha256,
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
    @"
# 共享 RDP 原生运行时（试验）
原生桥接来自 https://github.com/AITNR/Yomori/tree/f25b29810bbb0a1f63aba0550e485e8d408ffe1e ，保留 GPL-3.0。
FreeRDP / WinPR、FFmpeg、OpenSSL、cJSON 和 zlib 的许可与来源见 licenses/、build-origin.json 和 native-deps.lock.json。
这不是 AUTO-MAS 历史 vendored 快照；AUTO-MAS 宿主仍保留 AGPL-3.0。
"@ | Set-Content -LiteralPath (Join-Path $product 'THIRD-PARTY.md') -Encoding UTF8
    if (Get-ChildItem -LiteralPath $out -Force | Select-Object -First 1) { throw '实验输出发生并发写入' }
    Copy-Item -Path (Join-Path $product '*') -Destination $out -Recurse
    return
}

if (-not (Test-Path -LiteralPath (Join-Path $vcpkgRoot '.git'))) {
    Invoke-NativeCommand git @('init', $vcpkgRoot)
    Invoke-NativeCommand git @('-C', $vcpkgRoot, 'remote', 'add', 'origin', 'https://github.com/microsoft/vcpkg.git')
}
Invoke-NativeCommand git @('-C', $vcpkgRoot, 'fetch', '--depth=1', 'origin', $nativeLock.vcpkg_commit)
Invoke-NativeCommand git @('-C', $vcpkgRoot, 'checkout', '--detach', $nativeLock.vcpkg_commit)
Invoke-NativeCommand (Join-Path $vcpkgRoot 'bootstrap-vcpkg.bat') @('-disableMetrics')

Invoke-NativeCommand $vcpkg @(
    'install', '--triplet', $nativeLock.triplet,
    "--x-manifest-root=$manifest", "--x-install-root=$install",
    "--overlay-ports=$(Join-Path $manifest 'ports')", '--clean-after-build'
)

$vcpkgInstall = Join-Path $install $nativeLock.triplet
Invoke-NativeCommand cmake @(
    '-S', $source, '-B', $build, '-G', $generator, '-A', 'x64',
    "-DVCPKG_INST=$vcpkgInstall", "-DYCN_PYTHON_EXECUTABLE=$python",
    "-DYCN_VCPKG_COMMIT=$($nativeLock.vcpkg_commit)", "-DYCN_VCPKG_TRIPLET=$($nativeLock.triplet)",
    "-DYCN_EXPECTED_FREERDP_VERSION=$($nativeLock.freerdp.version)",
    "-DYCN_EXPECTED_FFMPEG_VERSION=$($nativeLock.ffmpeg.version)",
    "-DCMAKE_RUNTIME_OUTPUT_DIRECTORY_RELEASE=$out",
    "-DCMAKE_PDB_OUTPUT_DIRECTORY_RELEASE=$(Join-Path $build 'symbols')"
)
Invoke-NativeCommand cmake @('--build', $build, '--config', 'Release', '--parallel')
$patchDirectory = Join-Path $manifest 'patches'
$capabilitiesFile = Join-Path $out 'ycn_rdp.capabilities.json'
$capabilities = Get-Content -LiteralPath $capabilitiesFile -Raw | ConvertFrom-Json
$capabilities.patches = @(Get-ChildItem -LiteralPath $patchDirectory -File -Filter '*.patch' | Sort-Object Name | ForEach-Object {
    @{
        name = $_.Name
        sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    }
})
$fingerprint = @($nativeLock.triplet, $generator, $vsVersion) + @(
    Get-ChildItem -LiteralPath $source -File -Recurse | Sort-Object FullName | ForEach-Object {
        $relative = ([IO.Path]::GetRelativePath($source, $_.FullName)) -replace '\\', '/'
        $digest = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$relative=$digest"
    }
)
$digestBytes = [Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($fingerprint -join "`n"))
$capabilities.cache_key = [Convert]::ToHexString($digestBytes).ToLowerInvariant()
$capabilities | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $capabilitiesFile -Encoding utf8
Invoke-NativeCommand $python @(
    (Join-Path $source 'yomori/verify_native_runtime.py'), '--dir', $out,
    '--require-ffmpeg', '--expect-hwaccel', '--forbid-system-gpu',
    '--allow-vc-runtime-external', '--expect-ycn-h264-api', '--clean-load',
    '--capabilities', $capabilitiesFile, '--patches-dir', $patchDirectory,
    '--lock', (Join-Path $manifest 'native-deps.lock.json'),
    '--json-out', (Join-Path $out 'runtime-verification.json')
)

Copy-Item -LiteralPath (Join-Path $source 'THIRD-PARTY.md'), (Join-Path $manifest 'native-deps.lock.json') -Destination $out
$licenseDirectory = Join-Path $out 'licenses'
New-Item -ItemType Directory -Path $licenseDirectory -Force | Out-Null
Copy-Item -Path (Join-Path $source 'licenses/*') -Destination $licenseDirectory
