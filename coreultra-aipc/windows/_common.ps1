# Shared helpers for the Windows scripts. Dot-sourced by every other script; not run directly.
. (Join-Path $PSScriptRoot "config.ps1")

$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (-not $HF_TOKEN -and $env:HF_TOKEN) { $HF_TOKEN = $env:HF_TOKEN }
$env:PYTHONUTF8 = "1"          # UTF-8 console and files for the Python processes

function Find-Python {
    # Prefer the py launcher with 3.12 (the version the Docker images use), then 3.13 / 3.11.
    $hasPy = [bool](Get-Command py -ErrorAction SilentlyContinue)
    foreach ($v in "3.12", "3.13", "3.11") {
        if (-not $hasPy) { break }
        try {
            $exe = & py "-$v" -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe) { return ($exe | Select-Object -First 1).Trim() }
        } catch { }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    # Skip the Microsoft Store "python" stub, which only opens the Store.
    if ($cmd -and $cmd.Source -notmatch "WindowsApps") { return $cmd.Source }
    return $null
}

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed (exit $LASTEXITCODE): $Exe $($Arguments -join ' ')" }
}

function Wait-Http {
    param([string]$Url, [int]$Seconds = 60)
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3
            if ($r.StatusCode -eq 200) { return $true }
        } catch { }
        Start-Sleep -Seconds 2
    }
    return $false
}

function Set-ApiEnvironment {
    # Environment for the Fleet Insight API (same variables as the Docker install's .env / compose file)
    $env:SERVER_PROFILE      = "coreultra"
    $env:SERVER_NAME         = "Fleet Insight - Intel Core Ultra AI PC (Windows 11)"
    $env:DATA_DIR            = $DataDir
    $env:ML_BACKEND          = "openvino"
    $env:OV_ML_DEVICES       = $OvMlDevices
    $env:OV_BATCH            = "$OvBatch"
    $env:RF_TREES            = "$RfTrees"
    $env:RF_MAX_DEPTH        = "$RfMaxDepth"
    $env:LLM_BASE_URL        = "http://127.0.0.1:$LlmPort/v3"
    $env:LLM_MODEL           = "gemma-2-9b-it"
    $env:LLM_DEVICE          = "$LlmTargetDevice (OpenVINO Model Server)"
    $env:LLM_CONCURRENCY     = "1"
    $env:LLM_TIMEOUT_S       = "300"
    $env:INGEST_API_KEY      = $IngestApiKey
    $env:READ_API_KEY        = $ReadApiKey
    # Any other server setting from xeon6-server\README.md can be set here, e.g.:
    # $env:AUTO_DIAGNOSE = "true"; $env:SCORE_INTERVAL_S = "10"
}
