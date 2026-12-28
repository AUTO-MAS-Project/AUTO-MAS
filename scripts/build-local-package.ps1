#Requires -Version 7.0

[CmdletBinding()]
param(
    [switch]$SkipInstall,
    [string]$LocalRuntimePath,
    [switch]$VerifyRuntimeOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Invoke-NativeCommand {
    param(
        [Parameter(Mandatory)]
        [string]$Command,

        [Parameter()]
        [string[]]$Arguments = @()
    )

    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "命令执行失败（退出码 $LASTEXITCODE）：$Command $($Arguments -join ' ')"
    }
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$frontendRoot = Join-Path $repoRoot "frontend"
$versionFile = Join-Path $repoRoot "res\version.json"
$frontendPackageFile = Join-Path $frontendRoot "package.json"
$backendConfigFile = Join-Path $repoRoot "app\core\config\manager.py"
$pyprojectFile = Join-Path $repoRoot "pyproject.toml"
$uvLockFile = Join-Path $repoRoot "uv.lock"
$runtimeVersionFile = Join-Path $repoRoot "res\runtime-version.txt"

foreach ($requiredFile in @(
        $versionFile,
        $frontendPackageFile,
        $backendConfigFile,
        $pyprojectFile,
        $uvLockFile,
        $runtimeVersionFile
    )) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw "缺少打包所需文件：$requiredFile"
    }
}

if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    throw "未找到 Node.js，请先安装项目要求的 Node.js 环境。"
}
if (-not (Get-Command yarn -ErrorAction SilentlyContinue)) {
    throw "未找到 Yarn，请先执行：corepack prepare yarn@4.18.1 --activate"
}

# 版本一致性由 scripts/changelog.py 判定，这里需要一个可用的 Python。
$venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
$pythonExe = if (Test-Path -LiteralPath $venvPython) { $venvPython } else { "python" }
if (-not (Get-Command $pythonExe -ErrorAction SilentlyContinue)) {
    throw "未找到 Python，请先安装项目要求的 Python 3.12 环境，或在仓库根创建 .venv。"
}

# 第一步：确认版本信息与 res/version.json 一致，避免打出版本信息互相冲突的安装包。
# 发行版本号的唯一静态来源是 res/version.json，其余生成物由 scripts/changelog.py
# 同步并核对；这里只调用它，不重复实现规则。
& $pythonExe (Join-Path $repoRoot "scripts\changelog.py") check
if ($LASTEXITCODE -ne 0) {
    throw "版本信息与 res/version.json 不一致，请先运行：python scripts/changelog.py sync"
}

$versionConfig = Get-Content -LiteralPath $versionFile -Raw | ConvertFrom-Json
$appVersion = [string]$versionConfig.version
$pythonVersion = $appVersion.Substring(1)

$runtimeVersion = (Get-Content -LiteralPath $runtimeVersionFile -Raw).Trim()
if ($runtimeVersion -notmatch '^v\d+(\.\d+)*([-+][0-9A-Za-z.-]+)?$') {
    throw "Runtime 版本格式无效：$runtimeVersion"
}

Write-Host "应用版本：$appVersion"
Write-Host "Runtime 版本：$runtimeVersion"

# 第二步：使用指定的本地 Runtime，或下载并校验官方 Release。
$temporaryRoot = Join-Path (
    [System.IO.Path]::GetTempPath()
) "auto-mas-local-package-$([guid]::NewGuid().ToString('N'))"
$runtimeAssetName = "auto-mas-runtime-$runtimeVersion.exe"
$runtimePath = Join-Path $temporaryRoot $runtimeAssetName
$checksumPath = Join-Path $temporaryRoot "SHA256SUMS.txt"
$releaseBaseUrl = "https://github.com/AUTO-MAS-Project/AUTO-MAS-Runtime/releases/download/$runtimeVersion"

New-Item -ItemType Directory -Path $temporaryRoot | Out-Null

$savedEnvironment = @{}
foreach ($name in @(
        "SENTRY_AUTH_TOKEN",
        "SENTRY_ORG",
        "SENTRY_PROJECT",
        "CSC_IDENTITY_AUTO_DISCOVERY"
    )) {
    $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}

try {
    if ($LocalRuntimePath) {
        $localRuntime = (Resolve-Path -LiteralPath $LocalRuntimePath -ErrorAction Stop).Path
        $expectedRuntimeHash = (Get-FileHash -LiteralPath $localRuntime -Algorithm SHA256).Hash
        Copy-Item -LiteralPath $localRuntime -Destination $runtimePath
        # 桌面端在完整初始化时会解析线上最新 Runtime 并替换 exe；本地构建的 Runtime 自报 dev，
        # 不设置 AUTO_MAS_RUNTIME_EXE 就会被线上最新版覆盖（安装包内置的 pin 只决定兜底版本），
        # 运行打出来的包之前必须设置它。
        Write-Warning "正在使用本地构建的 Runtime（自报 dev，与内置的 $runtimeVersion 无关）：运行打出来的包之前必须设置 AUTO_MAS_RUNTIME_EXE=$localRuntime，否则桌面端会在下次完整初始化时把它换成线上最新版（见 scripts/README.md）。"
    } else {
        Write-Host "正在下载 Runtime……"
        Invoke-WebRequest -Uri "$releaseBaseUrl/$runtimeAssetName" -OutFile $runtimePath
        Invoke-WebRequest -Uri "$releaseBaseUrl/SHA256SUMS.txt" -OutFile $checksumPath

        $checksumLine = Select-String `
            -LiteralPath $checksumPath `
            -Pattern ([regex]::Escape($runtimeAssetName)) |
            Select-Object -First 1
        if (-not $checksumLine) {
            throw "SHA256SUMS.txt 中找不到 $runtimeAssetName。"
        }

        $expectedRuntimeHash = ($checksumLine.Line -split '\s+')[0].ToUpperInvariant()
    }
    $actualRuntimeHash = (Get-FileHash -LiteralPath $runtimePath -Algorithm SHA256).Hash.ToUpperInvariant()
    if ($actualRuntimeHash -ne $expectedRuntimeHash) {
        throw "Runtime SHA-256 校验失败，文件可能下载损坏。"
    }

    $runtimeVersionOutput = @(& $runtimePath --output ndjson --protocol 1 version)
    if ($LASTEXITCODE -ne 0) {
        throw "Runtime 版本检查失败（退出码 $LASTEXITCODE）。"
    }
    $runtimeVersionOutput | ForEach-Object { Write-Host $_ }

    $runtimeVersionEvents = @($runtimeVersionOutput | ForEach-Object { $_ | ConvertFrom-Json -AsHashtable })
    $runtimeHello = $runtimeVersionEvents |
        Where-Object { $_.type -eq "hello" } |
        Select-Object -First 1
    if (-not $runtimeHello -or (-not $LocalRuntimePath -and $runtimeHello.runtimeVersion -ne $runtimeVersion)) {
        throw "Runtime 实际版本与 $runtimeVersion 不一致。"
    }

    $runtimeDetails = $runtimeVersionEvents |
        Where-Object { $_.type -eq 'result' } |
        ForEach-Object { $_.details } |
        Select-Object -Last 1
    if (-not $runtimeDetails -or $runtimeDetails['alphaBackend'] -ne 'dev') {
        throw 'Runtime 不支持从 dev 更新后端，请使用支持 alpha 后端的 Runtime。'
    }

    # 用非法版本做只读协议探测，避免旧 Runtime 与新桌面包组合后无法启动。
    foreach ($probe in @(
        @{ Arguments = @('workspace', 'stage', '--version', 'invalid') },
        @{ Arguments = @('bootstrap', '--version', 'invalid', '--if-needed') }
    )) {
        $probeArguments = $probe.Arguments
        $probeOutput = @(& $runtimePath --app-root $temporaryRoot --output ndjson --protocol 1 @probeArguments)
        $probeExit = $LASTEXITCODE
        $probeResult = $probeOutput | ForEach-Object { $_ | ConvertFrom-Json } |
            Where-Object { $_.type -eq 'result' } | Select-Object -Last 1
        if ($probeExit -ne 2 -or -not $probeResult -or $probeResult.code -ne 'INVALID_VERSION') {
            throw 'Runtime 不支持后台更新启动协议，请用 -LocalRuntimePath 指定本次源码构建的 Runtime，或先更新发布版本。'
        }
    }
    if ($VerifyRuntimeOnly) {
        Write-Host "Runtime 后台更新协议与 SHA-256 已验证：$expectedRuntimeHash"
        exit 0
    }

    # 第三步：正常构建 Electron，再把 Runtime 注入解压包并重建安装程序。
    Push-Location $frontendRoot
    try {
        if (-not $SkipInstall) {
            Invoke-NativeCommand -Command "yarn" -Arguments @("install", "--immutable")
        }

        [Environment]::SetEnvironmentVariable("SENTRY_AUTH_TOKEN", $null, "Process")
        [Environment]::SetEnvironmentVariable("SENTRY_ORG", $null, "Process")
        [Environment]::SetEnvironmentVariable("SENTRY_PROJECT", $null, "Process")
        [Environment]::SetEnvironmentVariable("CSC_IDENTITY_AUTO_DISCOVERY", "false", "Process")

        Invoke-NativeCommand -Command "yarn" -Arguments @("build")

        $unpackedDirectory = Join-Path $frontendRoot "dist\win-unpacked"
        $runtimeTarget = Join-Path $unpackedDirectory "resources\auto-mas-runtime.exe"
        if (-not (Test-Path -LiteralPath $unpackedDirectory -PathType Container)) {
            throw "Electron 未生成 win-unpacked：$unpackedDirectory"
        }

        New-Item -ItemType Directory -Path (Split-Path -Parent $runtimeTarget) -Force | Out-Null
        Copy-Item -LiteralPath $runtimePath -Destination $runtimeTarget -Force
        # 本地测试包由 Electron 将 alpha 目标交给 Runtime，跟踪主仓库 dev。
        New-Item -ItemType File -Path (Join-Path $unpackedDirectory "resources\auto-mas-backend-dev") -Force |
            Out-Null

        $packagedRuntimeHash = (Get-FileHash -LiteralPath $runtimeTarget -Algorithm SHA256).Hash
        if ($packagedRuntimeHash -ne $expectedRuntimeHash) {
            throw "注入后的 Runtime SHA-256 校验失败。"
        }

        Invoke-NativeCommand `
            -Command "yarn" `
            -Arguments @(
                "electron-builder",
                "--prepackaged",
                "dist/win-unpacked",
                "--win",
                "nsis",
                "--publish",
                "never"
            )
    } finally {
        Pop-Location
    }

    # 第四步：复制到全新的时间戳目录，避免旧包运行数据或 ACL 影响下次打包。
    $installerName = "AUTO-MAS Setup $pythonVersion.exe"
    $installerPath = Join-Path $frontendRoot "dist\$installerName"
    $unpackedDirectory = Join-Path $frontendRoot "dist\win-unpacked"
    $sevenZipPath = Join-Path $frontendRoot "node_modules\7zip-bin\win\x64\7za.exe"

    foreach ($artifact in @($installerPath, $unpackedDirectory, $sevenZipPath)) {
        if (-not (Test-Path -LiteralPath $artifact)) {
            throw "缺少打包产物：$artifact"
        }
    }

    $installerListing = @(& $sevenZipPath l -slt $installerPath)
    if ($LASTEXITCODE -ne 0) {
        throw "无法检查安装程序内容（退出码 $LASTEXITCODE）。"
    }
    foreach ($resource in @('auto-mas-runtime.exe', 'auto-mas-backend-dev')) {
        if ($installerListing -notcontains "Path = resources\$resource") {
            throw "安装程序中未找到 resources\$resource。"
        }
    }

    $timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $outputRoot = Join-Path $repoRoot "dist\AUTO-MAS-$appVersion-local-$timestamp"
    $outputUnpacked = Join-Path $outputRoot "win-unpacked"
    $outputInstaller = Join-Path $outputRoot $installerName

    New-Item -ItemType Directory -Path $outputRoot | Out-Null
    Copy-Item -LiteralPath $unpackedDirectory -Destination $outputUnpacked -Recurse
    Copy-Item -LiteralPath $installerPath -Destination $outputInstaller

    $blockmapPath = "$installerPath.blockmap"
    if (Test-Path -LiteralPath $blockmapPath -PathType Leaf) {
        Copy-Item -LiteralPath $blockmapPath -Destination $outputRoot
    }

    $outputRuntime = Join-Path $outputUnpacked "resources\auto-mas-runtime.exe"
    $outputApp = Get-Item -LiteralPath (Join-Path $outputUnpacked "AUTO-MAS.exe")
    if ($outputApp.VersionInfo.FileVersion -ne $pythonVersion) {
        throw "AUTO-MAS.exe 文件版本不正确：$($outputApp.VersionInfo.FileVersion)"
    }
    if ((Get-FileHash -LiteralPath $outputRuntime -Algorithm SHA256).Hash -ne $expectedRuntimeHash) {
        throw "最终测试目录中的 Runtime SHA-256 校验失败。"
    }

    $installerHash = (Get-FileHash -LiteralPath $outputInstaller -Algorithm SHA256).Hash

    Write-Host ""
    Write-Host "本地测试包已生成：" -ForegroundColor Green
    Write-Host "输出目录：$outputRoot"
    Write-Host "安装程序：$outputInstaller"
    Write-Host "解压运行：$(Join-Path $outputUnpacked 'AUTO-MAS.exe')"
    Write-Host "安装包 SHA-256：$installerHash"
    Write-Host "Runtime SHA-256：$expectedRuntimeHash"
    if ($LocalRuntimePath) {
        Write-Warning "运行前请先设置 AUTO_MAS_RUNTIME_EXE=$localRuntime，否则本地 Runtime 会在下次完整初始化时被换成线上最新版。"
    }
} finally {
    foreach ($name in $savedEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], "Process")
    }

    if (Test-Path -LiteralPath $temporaryRoot) {
        Remove-Item -LiteralPath $temporaryRoot -Recurse -Force
    }
}
