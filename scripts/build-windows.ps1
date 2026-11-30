param([string]$Python='python')
$ErrorActionPreference='Stop'
$toolkitRoot=Split-Path -Parent $PSScriptRoot
Push-Location $toolkitRoot
try {
    & $Python -m PyInstaller --noconfirm --workpath .build/lighttools --distpath .build/dist scripts/lighttools.spec
    if($LASTEXITCODE -ne 0){throw 'Light tools build failed'}
    & $Python -m PyInstaller --noconfirm --workpath .build/video --distpath .build/video-dist source/01-vlc-video/video_service/VLC视频服务.spec
    if($LASTEXITCODE -ne 0){throw 'Video service build failed'}
    & ./source/02-flip-clock/build.ps1 -OutputDirectory ./packages/windows-x64/02-flip-clock
    & ./source/09-disklens/build.ps1 -Checks -OutputDirectory ./packages/windows-x64/09-disklens
    Write-Output 'Caption and print/secure-link have separate dependency environments; see docs/BUILD.md.'
} finally {Pop-Location}
