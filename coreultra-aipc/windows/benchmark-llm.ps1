# Benchmark Gemma 2 9B Instruct on OpenVINO Model Server (GPU) on this Windows 11 AI PC and record
# CPU/RAM (system + ovms.exe) while it runs. Start the LLM first (start-all.cmd or start-llm.ps1).
#
#   powershell -ExecutionPolicy Bypass -File .\windows\benchmark-llm.ps1                 # concurrency 1,2,4
#   powershell -ExecutionPolicy Bypass -File .\windows\benchmark-llm.ps1 --quick
#   powershell -ExecutionPolicy Bypass -File .\windows\benchmark-llm.ps1 --concurrency 1,2 --max-tokens 512 --ignore-eos
# Any option of xeon6-server\tools\llm_benchmark.py can be added (see --help).
# Results: coreultra-aipc\bench_results\gemma_windows_<time>\ (report.md, CSV, JSON, PNG charts)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "_common.ps1")
if (-not (Test-Path $VenvPython)) { throw "Python environment missing - run windows\setup.ps1 first" }

# (Windows PowerShell turns stderr of a native command into an error under "Stop", so relax it here)
$ErrorActionPreference = "Continue"
& $VenvPython -c "import psutil, matplotlib" 2>$null
$haveDeps = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = "Stop"
if (-not $haveDeps) {
    Write-Host "Installing psutil + matplotlib into .venv-win (one-time) ..."
    Invoke-Checked $VenvPython @("-m", "pip", "install", "-q", "-r", (Join-Path $RepoDir "xeon6-server\tools\requirements-bench.txt"))
}
$out = Join-Path $AipcDir ("bench_results\gemma_windows_" + (Get-Date -Format "yyyyMMdd_HHmmss"))
$bench = @((Join-Path $RepoDir "xeon6-server\tools\llm_benchmark.py"),
           "--base-url", "http://127.0.0.1:$LlmPort/v3",
           "--proc-match", "ovms",
           "--concurrency", "1,2,4",
           "--out-dir", $out)
& $VenvPython @bench @args
