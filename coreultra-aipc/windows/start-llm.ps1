# Gemma 2 9B Instruct on the Intel Arc GPU with OpenVINO Model Server (OpenAI-compatible API on :8000/v3).
# The first start downloads OpenVINO/gemma-2-9b-it-int4-ov (about 5.5 GB) into coreultra-aipc\models.
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "_common.ps1")
$Host.UI.RawUI.WindowTitle = "Fleet Insight - LLM (OpenVINO Model Server, $LlmTargetDevice)"

$ovms = Join-Path $OvmsDir "ovms.exe"
if (-not (Test-Path $ovms)) { throw "ovms.exe not found in $OvmsDir - run windows\setup.ps1 -InstallOvms" }
if ($HF_TOKEN) { $env:HF_TOKEN = $HF_TOKEN }
New-Item -ItemType Directory -Force -Path $ModelsDir | Out-Null

# Sets PATH and the OVMS-bundled Python for this window only (keep the API in its own window).
& (Join-Path $OvmsDir "setupvars.ps1")

$common = @("--model_name", "gemma-2-9b-it",
            "--task", "text_generation",
            "--target_device", $LlmTargetDevice,
            "--rest_port", "$LlmPort",
            "--cache_size", "$OvmsKvCacheGB",
            "--cache_dir", (Join-Path $ModelsDir ".ov_cache"))
if ($LocalModelDir) {
    # A model you converted yourself (section 10.6), e.g. your fine-tuned diagnostics model
    $ovmsArgs = @("--model_path", (Join-Path $ModelsDir $LocalModelDir)) + $common
} else {
    # Pre-converted INT4 IR from Hugging Face, pulled on first start
    $ovmsArgs = @("--source_model", $OvmsSourceModel, "--model_repository_path", $ModelsDir) + $common
}
Write-Host "ovms.exe $($ovmsArgs -join ' ')" -ForegroundColor Cyan
& $ovms @ovmsArgs
