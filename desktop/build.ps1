param(
    [string]$Python,
    [string]$Output = (Join-Path $PSScriptRoot 'dist'),
    [string]$Release = (Join-Path $PSScriptRoot '../release'),
    [switch]$PackageRelease
)
$ErrorActionPreference = 'Stop'
$desktop = $PSScriptRoot
$work = Join-Path $desktop 'build'
$versionResource = Join-Path $work 'windows-version.txt'
$stagedDist = Join-Path $work 'staged-dist'
$env:PYTHONDONTWRITEBYTECODE = '1'

if (-not $Python) {
    $localPython = Join-Path $desktop '../.venv/Scripts/python.exe'
    $Python = if (Test-Path -LiteralPath $localPython -PathType Leaf) { $localPython } else { 'python' }
}
& $Python -c "import PyInstaller, pyarrow, paramiko, psycopg"
if ($LASTEXITCODE -ne 0) {
    $requirements = Join-Path $desktop 'requirements-build.txt'
    throw ('当前 Python 缺少桌面构建依赖。执行 & "{0}" -m pip install -r "{1}" 后重试。' -f $Python, $requirements)
}

$version = & $Python (Join-Path $desktop 'source/app_version.py') (Join-Path $desktop '../agent/pom.xml') $versionResource
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

[xml]$agentProject = Get-Content -LiteralPath (Join-Path $desktop '../agent/pom.xml') -Raw
$agentVersion = [string]$agentProject.project.version
$agentName = "车辆原始数据-Agent-$agentVersion.zip"
$agentZip = Join-Path $Release $agentName
if (-not (Test-Path -LiteralPath $agentZip -PathType Leaf)) {
    $agentOutput = if ($PackageRelease) { $Release } else { Join-Path $work 'agent-package' }
    $agentZip = Join-Path $agentOutput $agentName
    if (-not (Test-Path -LiteralPath $agentZip -PathType Leaf)) {
        Write-Host "正在构建 Agent $agentVersion"
        & (Join-Path $desktop '../agent/build.ps1') -Release $agentOutput | Out-Host
    }
}

$buildArgs = @('-m','PyInstaller','--noconfirm','--onedir','--windowed','--exclude-module','pytest','--name','RailDataTool',
    '--distpath',$stagedDist,'--workpath',$work,'--specpath',$work,
    '--add-data',((Join-Path $desktop 'pyproject.toml') + ':.'),
    '--version-file',$versionResource,(Join-Path $desktop 'source/app.py'))
# Some Python distributions load companion trust policy data in SSLContext.__new__.
# ssl.py is frozen into _internal, so preserve its adjacent PEM file there.
$sslPolicy = & $Python -c "import ssl; from pathlib import Path; p=Path(ssl.__file__).with_name('codex-rejected-cas.pem'); print(p if p.is_file() else '')"
if ($LASTEXITCODE -ne 0) { throw 'Failed to inspect Python SSL companion data.' }
if ($sslPolicy) { $buildArgs += @('--add-data',($sslPolicy + ':.')) }
& $Python @buildArgs
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$staged = Join-Path $stagedDist 'RailDataTool'
$target = Join-Path $Output 'RailDataTool'
foreach ($entry in 'protocols','signal-presets','header-presets.json','使用说明.md','licenses') {
    Copy-Item -LiteralPath (Join-Path $desktop $entry) -Destination $staged -Recurse -Force
}
Copy-Item -LiteralPath $agentZip -Destination (Join-Path $staged 'agent-package.zip') -Force

$managerJar = & $Python (Join-Path $desktop 'component_build.py') $desktop $target $agentVersion
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Copy-Item -LiteralPath $managerJar -Destination (Join-Path $staged 'agent-manager.jar') -Force
& $Python -c "import json,tomllib; from pathlib import Path; d=Path(r'$desktop'); v=tomllib.loads((d/'manager.toml').read_text('utf8'))['manager']['version']; Path(r'$staged/component-versions.json').write_text(json.dumps(dict(desktop='$version',agent='$agentVersion',manager=v)),encoding='utf8')"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Python (Join-Path $desktop 'publish_build.py') $staged $target
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if ($PackageRelease) {
    $archive = Join-Path $Release "Windows-车辆原始数据工具-$version.zip"
    Compress-Archive -Path (Join-Path $staged '*') -DestinationPath $archive -Force
    Write-Host ("发布包：" + (Get-Item -LiteralPath $archive).FullName)
}
Write-Output (Get-Item -LiteralPath (Join-Path $target 'RailDataTool.exe')).FullName
