# Fleet Insight - Intel Core Ultra AI PC - native Windows 11 settings (no Docker).
# Edit the values below, then run setup.ps1 once and start-all.cmd every time.
# This file is the Windows equivalent of ..\.env (used by the Docker/Linux install).

# --- Hugging Face ------------------------------------------------------------------------------
# Gemma is gated: accept the licence at https://huggingface.co/google/gemma-2-9b-it with the
# account that owns this token. Leave empty to use the HF_TOKEN environment variable instead.
$HF_TOKEN = ""

# --- OpenVINO Model Server (runs Gemma 2 9B on the GPU) ------------------------------------------
$OvmsVersion     = "2026.4.1"                          # Windows package downloaded by setup.ps1 -InstallOvms
$OvmsSourceModel = "OpenVINO/gemma-2-9b-it-int4-ov"    # pre-converted INT4 IR pulled on first start
$LocalModelDir   = ""      # e.g. "gemma2-9b-dtc-int4-ov": serve models\<this folder> instead (section 10.6)
$LlmTargetDevice = "GPU"   # GPU (default) | CPU to compare
$OvmsKvCacheGB   = 2       # KV-cache GB; the iGPU shares system RAM

# --- Classical ML (OpenVINO: NPU first, then GPU, then CPU) ---------------------------------------
$OvMlDevices = "NPU,GPU,CPU"
$OvBatch     = 32
$RfTrees     = 64
$RfMaxDepth  = 8

# --- Ports ---------------------------------------------------------------------------------------
$ApiPort       = 8080
$DashboardPort = 3000
$LlmPort       = 8000

# --- Security (set both outside a closed lab network) --------------------------------------------
$IngestApiKey = ""
$ReadApiKey   = ""

# --- Folders (defaults are inside coreultra-aipc; change only if you need to) ---------------------
$AipcDir   = Split-Path -Parent $PSScriptRoot           # ...\dtc-fleet-insight\coreultra-aipc
$RepoDir   = Split-Path -Parent $AipcDir                # ...\dtc-fleet-insight
$OvmsDir   = Join-Path $AipcDir "ovms"                  # contains ovms.exe and setupvars.ps1
$ModelsDir = Join-Path $AipcDir "models"                # Gemma IR + OVMS compiled-model cache
$DataDir   = Join-Path $AipcDir "data"                  # SQLite database, trained models, OpenVINO cache
$VenvDir   = Join-Path $AipcDir ".venv-win"             # Python environment for the API and dashboard
$ApiDir    = Join-Path $RepoDir "xeon6-server\api"      # the same API code as the Xeon 6 build
$DashDir   = Join-Path $RepoDir "fleet-dashboard"
