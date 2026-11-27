param(
    [string]$Python = 'python',
    [string]$Output = (Join-Path $PSScriptRoot 'dist')
)
$ErrorActionPreference = 'Stop'
$desktop = $PSScriptRoot
$work = Join-Path $desktop 'build'
$env:PYTHONDONTWRITEBYTECODE = '1'
$buildArgs = @('-m','PyInstaller','--noconfirm','--onedir','--windowed','--exclude-module','pytest','--name','RailDataTool',
    '--distpath',$Output,'--workpath',$work,'--specpath',$work,(Join-Path $desktop 'source/app.py'))
& $Python @buildArgs
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$target = Join-Path $Output 'RailDataTool'
foreach ($entry in 'protocols','signal-presets','header-presets.json','使用说明.md','licenses') {
    Copy-Item -LiteralPath (Join-Path $desktop $entry) -Destination $target -Recurse -Force
}


$agentZip = Join-Path $desktop '../release/车辆原始数据-Agent-2.1.0.zip'
if (-not (Test-Path -LiteralPath $agentZip)) { throw '请先构建 Agent 部署包' }
Copy-Item -LiteralPath $agentZip -Destination (Join-Path $target 'agent-package.zip') -Force
