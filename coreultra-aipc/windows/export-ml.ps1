# Writes the classical-ML pipeline (scaler + random forest as GEMMs + KMeans + PCA) to OpenVINO IR,
# compares it with scikit-learn and benchmarks it on every device (NPU, GPU, CPU).
# Uses the same settings and trained models as the API (coreultra-aipc\data\models).
#
#   powershell -ExecutionPolicy Bypass -File .\windows\export-ml.ps1
#   powershell -ExecutionPolicy Bypass -File .\windows\export-ml.ps1 --variant arithmetic
# Output: coreultra-aipc\data\openvino\fleet_classical_ml.xml (+ .bin)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "_common.ps1")
if (-not (Test-Path $VenvPython)) { throw "Python environment missing - run windows\setup.ps1 first" }
Set-ApiEnvironment
Push-Location $ApiDir
try { & $VenvPython "scripts\export_ml_openvino.py" @args } finally { Pop-Location }
