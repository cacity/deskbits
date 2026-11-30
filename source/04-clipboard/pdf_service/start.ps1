$ErrorActionPreference = 'Stop'
$serviceRoot = Split-Path -Parent $PSScriptRoot
$servicePython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $servicePython)) { throw 'PDF service environment is missing.' }
try {
    $serviceHealth = Invoke-RestMethod 'http://127.0.0.1:18876/health' -TimeoutSec 2
    if ($serviceHealth.service -eq 'lighttools-pdf') { Write-Output 'PDF API is already running on 127.0.0.1:18876'; exit 0 }
} catch { }
$serviceLogDirectory = Join-Path $env:LOCALAPPDATA 'LightShare\pdf_service'
New-Item -ItemType Directory -Path $serviceLogDirectory -Force | Out-Null
Start-Process -FilePath $servicePython -ArgumentList '-m','pdf_service.server' -WorkingDirectory $serviceRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $serviceLogDirectory 'server-out.log') -RedirectStandardError (Join-Path $serviceLogDirectory 'server-error.log') | Out-Null
for ($serviceAttempt=0; $serviceAttempt -lt 20; $serviceAttempt++) {
    Start-Sleep -Milliseconds 500
    try {
        $serviceHealth = Invoke-RestMethod 'http://127.0.0.1:18876/health' -TimeoutSec 1
        if ($serviceHealth.service -eq 'lighttools-pdf') { Write-Output 'PDF API ready on 127.0.0.1:18876'; exit 0 }
    } catch { }
}
throw 'PDF API did not become ready; inspect LocalAppData/LightShare/pdf_service/server-error.log'
