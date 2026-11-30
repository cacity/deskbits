param([string]$OutputDirectory = $PSScriptRoot)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$frameworkRoot = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$wpfRoot = Join-Path $frameworkRoot 'WPF'
$references = @('PresentationCore.dll', 'PresentationFramework.dll', 'WindowsBase.dll') | ForEach-Object { '/reference:' + (Join-Path $wpfRoot $_) }
$references += '/reference:System.Xaml.dll', '/reference:System.Runtime.Serialization.dll'
New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$compilerArgs = @('/nologo', '/target:winexe', '/platform:anycpu', '/optimize+', '/utf8output', ('/out:' + (Join-Path $OutputDirectory 'DesktopFlipClock.exe')), ('/win32manifest:' + (Join-Path $projectRoot 'app.manifest')))
$compilerArgs += '/resource:' + (Join-Path $projectRoot 'hotspot_topics.json') + ',DesktopFlipClock.hotspot_topics.json'
if (Test-Path (Join-Path $projectRoot 'clock.ico')) { $compilerArgs += '/win32icon:' + (Join-Path $projectRoot 'clock.ico') }
& (Join-Path $frameworkRoot 'csc.exe') @compilerArgs @references (Join-Path $projectRoot 'DesktopFlipClock.cs') (Join-Path $projectRoot 'Agenda.cs') (Join-Path $projectRoot 'AgendaChecks.cs') (Join-Path $projectRoot 'Hotspots.cs') (Join-Path $projectRoot 'HotspotChecks.cs')
if ($LASTEXITCODE -ne 0) { throw 'Build failed.' }
if ([IO.Path]::GetFullPath($OutputDirectory) -ne [IO.Path]::GetFullPath($projectRoot)) {
    Copy-Item -LiteralPath (Join-Path $projectRoot 'DesktopFlipClock.exe.config'),(Join-Path $projectRoot 'clock.ico') -Destination $OutputDirectory -Force
}
Write-Output (Join-Path $OutputDirectory 'DesktopFlipClock.exe')
