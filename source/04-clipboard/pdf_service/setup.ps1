$ErrorActionPreference = 'Stop'
$pdfInstallRoot = $PSScriptRoot
$pdfInstallPython = Join-Path $pdfInstallRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pdfInstallPython)) {
    python -m venv (Join-Path $pdfInstallRoot '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Failed to create PDF service environment.' }
}
& $pdfInstallPython -m pip install 'mineru[core]==2.6.5' fastapi==0.115.6 uvicorn==0.34.0 httpx==0.27.2 python-multipart PyMuPDF pywin32 keyring
if ($LASTEXITCODE -ne 0) { throw 'Failed to install PDF dependencies.' }
& $pdfInstallPython (Join-Path $pdfInstallRoot 'setup_models.py')
if ($LASTEXITCODE -ne 0) { throw 'Official model download failed.' }
Write-Output 'PDF service installed. Run start.ps1 to launch the local API.'
