param(
    [string]$Release = (Join-Path $PSScriptRoot '../release')
)
$ErrorActionPreference = 'Stop'
$agent = $PSScriptRoot
$pom = Join-Path $agent 'pom.xml'
[xml]$project = Get-Content -LiteralPath $pom -Raw
$version = [string]$project.project.version
$jarName = "$($project.project.artifactId)-$version.jar"

$maven = Get-Command mvn -ErrorAction SilentlyContinue
if (-not $maven) { throw 'Maven (mvn) is required to build the Agent package.' }
& $maven -B -f $pom package | Out-Host
if ($LASTEXITCODE -ne 0) { throw "Agent Maven build failed with exit code $LASTEXITCODE." }

$target = Join-Path $agent 'target'
$jar = Get-Item -LiteralPath (Join-Path $target $jarName)
$dependencies = @(Get-ChildItem -LiteralPath (Join-Path $target 'lib') -File -Filter '*.jar')
if ($dependencies.Count -eq 0) { throw 'Agent runtime dependencies are missing from target/lib.' }

$releaseDir = [System.IO.Directory]::CreateDirectory($Release).FullName
$archive = Join-Path $releaseDir "车辆原始数据-Agent-$version.zip"
$temporary = Join-Path $releaseDir ('.agent-' + [guid]::NewGuid().ToString('N') + '.zip')
try {
    $zip = [System.IO.Compression.ZipFile]::Open($temporary, [System.IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($name in 'config.example.properties','README.md','start.sh','raw-data-download.service') {
            if ($name -eq 'start.sh') {
                $entry = $zip.CreateEntry($name)
                $stream = $entry.Open()
                try {
                    $script = [System.IO.File]::ReadAllText((Join-Path $agent $name)).Replace("`r`n","`n").Replace("`r","`n")
                    $bytes = [System.Text.UTF8Encoding]::new($false).GetBytes($script)
                    $stream.Write($bytes,0,$bytes.Length)
                } finally { $stream.Dispose() }
            } else {
                [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, (Join-Path $agent $name), $name)
            }
        }
        [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $jar.FullName, $jarName)
        foreach ($dependency in $dependencies) {
            [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $zip, $dependency.FullName, "lib/$($dependency.Name)")
        }
    } finally {
        $zip.Dispose()
    }
    [System.IO.File]::Move($temporary, $archive, $true)
} finally {
    if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
}
Write-Output $archive
