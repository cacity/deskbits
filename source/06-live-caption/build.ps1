param([string]$Python='python')
$ErrorActionPreference='Stop'
$root=Resolve-Path (Join-Path $PSScriptRoot '../..')
$envRoot=Join-Path $root '.build/caption-env'
if(-not(Test-Path (Join-Path $envRoot 'Scripts/python.exe'))){
    & $Python -m venv $envRoot
    if($LASTEXITCODE -ne 0){throw 'Could not create isolated caption build environment'}
}
$captionPython=Join-Path $envRoot 'Scripts/python.exe'
& $captionPython -m pip install -r (Join-Path $PSScriptRoot 'requirements.txt') pyinstaller
if($LASTEXITCODE -ne 0){throw 'Caption dependencies failed'}
Push-Location $root
try {
    & $captionPython -m PyInstaller --noconfirm --workpath .build/caption --distpath .build/caption-dist scripts/caption.spec
    if($LASTEXITCODE -ne 0){throw 'Caption build failed'}
    Write-Output 'Copy the built folder and public models to packages/windows-x64/06-live-caption.'
} finally {Pop-Location}
