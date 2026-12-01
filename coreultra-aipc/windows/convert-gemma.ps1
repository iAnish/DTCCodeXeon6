# Windows version of scripts/convert_gemma_openvino.sh: converts Gemma 2 9B (base, or your merged
# fine-tuned model) to OpenVINO IR with INT4 weights for the Core Ultra GPU (optimum-intel + NNCF).
#
#   powershell -ExecutionPolicy Bypass -File .\windows\convert-gemma.ps1
#   powershell -ExecutionPolicy Bypass -File .\windows\convert-gemma.ps1 -Source C:\work\gemma2-9b-dtc-merged -Name gemma2-9b-dtc-int4-ov
#
# Runs on the CPU. Needs about 40 GB of RAM + page file (the BF16 weights are loaded once) and 25 GB of disk.
param(
    [string]$Source = "google/gemma-2-9b-it",   # Hugging Face id or a local folder
    [string]$Name   = "gemma-2-9b-it-int4-ov",  # output folder under coreultra-aipc\models
    [switch]$Test                               # run a short generation on the GPU afterwards
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "_common.ps1")

$cvDir = Join-Path $AipcDir ".venv-convert"
$cvPy  = Join-Path $cvDir "Scripts\python.exe"
if (-not (Test-Path $cvPy)) {
    $py = Find-Python
    if (-not $py) { throw "Python 3.12 not found (winget install Python.Python.3.12)" }
    Invoke-Checked $py @("-m", "venv", $cvDir)
    Invoke-Checked $cvPy @("-m", "pip", "install", "--upgrade", "pip")
    Invoke-Checked $cvPy @("-m", "pip", "install", "optimum-intel[openvino]", "nncf", "openvino-genai")
}
if ($HF_TOKEN) { $env:HF_TOKEN = $HF_TOKEN }
$out = Join-Path $ModelsDir $Name

# INT4 symmetric, group size 128, all layers compressed: the usual setting for LLMs on Intel GPUs.
Invoke-Checked (Join-Path $cvDir "Scripts\optimum-cli.exe") @(
    "export", "openvino",
    "--model", $Source,
    "--task", "text-generation-with-past",
    "--weight-format", "int4", "--sym", "--group-size", "128", "--ratio", "1.0",
    "--trust-remote-code",
    $out)
Get-ChildItem $out | Format-Table Name, Length

if ($Test) {
    $code = "import openvino_genai as g, sys; p = g.LLMPipeline(sys.argv[1], 'GPU'); print(p.generate('What does OBD-II code P0171 mean?', max_new_tokens=80))"
    Invoke-Checked $cvPy @("-c", $code, $out)
}
Write-Host "`nTo serve it: set `$LocalModelDir = `"$Name`" in windows\config.ps1 and restart start-llm.ps1" -ForegroundColor Green
