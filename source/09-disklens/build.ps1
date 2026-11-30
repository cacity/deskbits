param([switch]$Checks, [string]$OutputDirectory = $PSScriptRoot)
$ErrorActionPreference = 'Stop'
$framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$wpf = Join-Path $framework 'WPF'
$refs = @('PresentationCore.dll','PresentationFramework.dll','WindowsBase.dll') | ForEach-Object { '/reference:' + (Join-Path $wpf $_) }
$refs += '/reference:System.Xaml.dll','/reference:System.IO.Compression.dll','/reference:System.Windows.Forms.dll','/reference:System.Drawing.dll'
$sources = @('DiskLens.Core.cs','DiskLens.Map.cs','DiskLens.App.cs','DiskLens.Checks.cs') | ForEach-Object { Join-Path $PSScriptRoot $_ }
New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$iconArg = @()
if (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'disklens.ico')) { $iconArg = @('/win32icon:' + (Join-Path $PSScriptRoot 'disklens.ico')) }
& (Join-Path $framework 'csc.exe') /nologo /target:winexe /platform:x64 /optimize+ /utf8output ('/out:' + (Join-Path $OutputDirectory 'DiskLens.exe')) ('/win32manifest:' + (Join-Path $PSScriptRoot 'app.manifest')) @iconArg @refs @sources
if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
if ([IO.Path]::GetFullPath($OutputDirectory) -ne [IO.Path]::GetFullPath($PSScriptRoot)) { Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'DiskLens.exe.config'),(Join-Path $PSScriptRoot 'disklens.ico') -Destination $OutputDirectory -Force }
if ($Checks) { $checkProcess = Start-Process -FilePath (Join-Path $OutputDirectory 'DiskLens.exe') -ArgumentList '--self-test' -WindowStyle Hidden -Wait -PassThru; if ($checkProcess.ExitCode -ne 0) { throw 'Self-tests failed; see verification/checks.txt' } }
