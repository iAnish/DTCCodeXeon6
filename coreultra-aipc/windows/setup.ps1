# One-time setup for the native Windows 11 install (no Docker):
#   * Python virtual environment with the API's packages + OpenVINO (pip)
#   * optionally downloads and unpacks OpenVINO Model Server for Windows (-InstallOvms)
#   * creates the models\ and data\ folders and runs the OpenVINO device check
#
#   powershell -ExecutionPolicy Bypass -File .\windows\setup.ps1 -InstallOvms
param(
    [switch]$InstallOvms,          # download ovms_windows_<version>_python_on.zip into coreultra-aipc\ovms
    [string]$PythonExe = ""        # full path to python.exe if the py launcher is not installed
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "_common.ps1")

Write-Host "== 1/4  Python ==" -ForegroundColor Cyan
if (-not $PythonExe) { $PythonExe = Find-Python }
if (-not $PythonExe) { throw "Python 3.12 not found. Install it (winget install Python.Python.3.12) and run setup again." }
Write-Host "Using $PythonExe"
if (-not (Test-Path $VenvPython)) { Invoke-Checked $PythonExe @("-m", "venv", $VenvDir) }

Write-Host "== 2/4  Python packages (Starlette, Intel Extension for Scikit-learn, OpenVINO) ==" -ForegroundColor Cyan
Invoke-Checked $VenvPython @("-m", "pip", "install", "--upgrade", "pip")
Invoke-Checked $VenvPython @("-m", "pip", "install", "-r", (Join-Path $ApiDir "requirements-coreultra.txt"))

Write-Host "== 3/4  OpenVINO Model Server ==" -ForegroundColor Cyan
if ($InstallOvms) {
    $url = "https://github.com/openvinotoolkit/model_server/releases/download/v$OvmsVersion/ovms_windows_${OvmsVersion}_python_on.zip"
    $zip = Join-Path $env:TEMP "ovms_windows_$OvmsVersion.zip"
    Write-Host "Downloading $url"
    Invoke-Checked "curl.exe" @("-fL", $url, "-o", $zip)
    if (Test-Path $OvmsDir) { Remove-Item -Recurse -Force $OvmsDir }
    Invoke-Checked "tar.exe" @("-xf", $zip, "-C", $AipcDir)          # the archive contains an ovms\ folder
    Remove-Item $zip
}
if (Test-Path (Join-Path $OvmsDir "ovms.exe")) {
    Write-Host "OpenVINO Model Server found in $OvmsDir"
} else {
    Write-Warning "ovms.exe not found in $OvmsDir. Run setup.ps1 -InstallOvms, or unzip the OVMS Windows package so that $OvmsDir\ovms.exe exists."
}

Write-Host "== 4/4  Folders and device check ==" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $ModelsDir, $DataDir | Out-Null
Push-Location $ApiDir
try { & $VenvPython "scripts\ov_device_check.py" } finally { Pop-Location }

Write-Host "`nSetup finished. Next: edit windows\config.ps1 (HF_TOKEN), then double-click windows\start-all.cmd" -ForegroundColor Green
