[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Python,
    [Parameter(Mandatory)][string]$Wheel,
    [Parameter(Mandatory)][string]$DependencyWheel
)

$ErrorActionPreference = 'Stop'
$pythonExe = (Resolve-Path -LiteralPath $Python).Path
$adapter = (Resolve-Path -LiteralPath $Wheel).Path
$interface = (Resolve-Path -LiteralPath $DependencyWheel).Path
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../../..')).Path
$sample = Join-Path $PSScriptRoot 'check_maaend_lifecycle.py'

& $pythonExe $sample --check-wheels --wheel $adapter --dependency-wheel $interface
if ($LASTEXITCODE -ne 0) { throw 'T05 wheel 核验失败。' }

$profile = Join-Path ([IO.Path]::GetTempPath()) ('automas-t05-' + [guid]::NewGuid().ToString('N'))
& $pythonExe $sample --seed-only $profile
if ($LASTEXITCODE -ne 0) { throw 'T05 隔离档案准备失败。' }
Write-Host "T05 隔离数据根 $profile"

$pluginRoot = Join-Path $profile 'plugins/pypi'
uv pip install --python $pythonExe --target (Join-Path $pluginRoot 'site-packages') --offline --no-index --no-deps $adapter $interface
if ($LASTEXITCODE -ne 0) { throw 'T05 隔离档案装包失败。' }

$overrides = Join-Path $pluginRoot 'wheel-overrides.txt'
@(
    'auto-mas-maaend-adapter @ ' + ([Uri]$adapter).AbsoluteUri
    'auto-mas-maafw-interface @ ' + ([Uri]$interface).AbsoluteUri
) | Set-Content -LiteralPath $overrides -Encoding ascii

$testEnvironment = @{
    AUTO_MAS_DEV_CORE_VERSION = $null
    AUTO_MAS_E2E_BACKEND_PORT = '36244'
    AUTO_MAS_E2E_DATA_ROOT = $profile
    AUTO_MAS_E2E_FRONTEND_PORT = '53244'
    AUTO_MAS_E2E_REAL = '0'
    AUTO_MAS_E2E_T05 = '1'
    UV_NO_SYNC = '1'
    UV_OFFLINE = $null
    UV_OVERRIDE = ([Uri]$overrides).AbsoluteUri
    UV_PROJECT_ENVIRONMENT = Split-Path -Parent (Split-Path -Parent $pythonExe)
}

function Set-ProcessEnvironmentValue($Name, $Value) {
    if ($null -eq $Value) {
        Remove-Item -LiteralPath "Env:$Name" -ErrorAction SilentlyContinue
    } else {
        Set-Item -LiteralPath "Env:$Name" -Value $Value
    }
}

$previous = @{}
Push-Location (Join-Path $repo 'frontend')
try {
    foreach ($name in $testEnvironment.Keys) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        Set-ProcessEnvironmentValue $name $testEnvironment[$name]
    }
    yarn e2e --in-place --grep '@t05-maaend'
    if ($LASTEXITCODE -ne 0) { throw 'T05 面板复现失败。' }
} finally {
    foreach ($name in $previous.Keys) {
        Set-ProcessEnvironmentValue $name $previous[$name]
    }
    Pop-Location
}
