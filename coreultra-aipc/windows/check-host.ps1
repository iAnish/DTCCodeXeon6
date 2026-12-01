# Checks a Windows 11 Intel Core Ultra AI PC for the native (no Docker) Fleet Insight install.
#   powershell -ExecutionPolicy Bypass -File .\windows\check-host.ps1
. (Join-Path $PSScriptRoot "_common.ps1")

$script:fails = 0
function Report([string]$Label, [bool]$Ok, [string]$Detail, [string]$Fix = "") {
    if ($Ok) { Write-Host ("  [ OK ] {0,-26} {1}" -f $Label, $Detail) -ForegroundColor Green }
    else {
        $script:fails++
        Write-Host ("  [FAIL] {0,-26} {1}" -f $Label, $Detail) -ForegroundColor Red
        if ($Fix) { Write-Host ("         -> {0}" -f $Fix) -ForegroundColor Yellow }
    }
}

Write-Host "Fleet Insight - Windows 11 AI PC check" -ForegroundColor Cyan

$os  = Get-CimInstance Win32_OperatingSystem
$cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1).Name.Trim()
$ram = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)          # KB -> GB
Report "Windows 11" ([int]$os.BuildNumber -ge 22000) "$($os.Caption) build $($os.BuildNumber)" "Windows 11 23H2 or newer is required for the NPU"
Report "Intel Core Ultra CPU" ($cpu -match "Ultra") $cpu "An Intel Core Ultra processor (with Arc GPU + AI Boost NPU) is required"
Report "Memory" ($ram -ge 15) "$ram GB (32 GB recommended)" "16 GB minimum; Gemma 2 9B INT4 + KV cache share RAM with the iGPU"

# Drivers: Device Manager -> Display adapters (Intel Arc) and Neural processors (Intel AI Boost)
$drivers = Get-CimInstance Win32_PnPSignedDriver -ErrorAction SilentlyContinue
$gpu = $drivers | Where-Object { $_.DeviceClass -eq "DISPLAY" -and $_.DeviceName -match "Intel" } | Select-Object -First 1
$npu = $drivers | Where-Object { $_.DeviceName -match "AI Boost" } | Select-Object -First 1
Report "Intel GPU driver" ([bool]$gpu) $(if ($gpu) { "$($gpu.DeviceName)  driver $($gpu.DriverVersion)" } else { "not found" }) `
    "Install the latest Intel Arc & Iris Xe Graphics driver (intel.com/arc-drivers or Intel Driver & Support Assistant)"
Report "Intel NPU driver" ([bool]$npu) $(if ($npu) { "$($npu.DeviceName)  driver $($npu.DriverVersion)" } else { "Intel(R) AI Boost not in Device Manager" }) `
    "Install the Intel NPU Driver - Windows (intel.com, download 794734) or get it from Windows Update; enable the NPU in BIOS"

# Microsoft Visual C++ Redistributable (needed by OpenVINO Model Server)
$vc = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" -ErrorAction SilentlyContinue
Report "VC++ Redistributable x64" ([bool]($vc -and $vc.Installed -eq 1)) $(if ($vc) { "v$($vc.Version)" } else { "not installed" }) `
    "winget install Microsoft.VCRedist.2015+.x64"

$py = Find-Python
Report "Python 3.11-3.13" ([bool]$py) $(if ($py) { $py } else { "not found" }) "winget install Python.Python.3.12"
Report "Python environment" (Test-Path $VenvPython) $VenvDir "Run .\windows\setup.ps1"
Report "OpenVINO Model Server" (Test-Path (Join-Path $OvmsDir "ovms.exe")) $OvmsDir "Run .\windows\setup.ps1 -InstallOvms (or unzip the OVMS Windows package there)"
Report "Hugging Face token" ([bool]$HF_TOKEN -or [bool]$LocalModelDir) $(if ($HF_TOKEN) { "set" } elseif ($LocalModelDir) { "not needed (local model)" } else { "empty" }) `
    "Set `$HF_TOKEN in windows\config.ps1 or the HF_TOKEN environment variable"

$drive = Get-PSDrive -Name ($AipcDir.Substring(0, 1))
$free  = [math]::Round($drive.Free / 1GB, 1)
Report "Free disk" ($free -ge 15) "$free GB on $($drive.Name):" "About 15 GB is needed (Python packages, Gemma INT4, caches)"

foreach ($p in @($ApiPort, $DashboardPort, $LlmPort)) {
    $busy = Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue
    Report "Port $p" (-not $busy) $(if ($busy) { "in use by PID $($busy[0].OwningProcess)" } else { "free" }) "Stop that program or change the port in windows\config.ps1"
}

if (Test-Path $VenvPython) {
    Write-Host "`nOpenVINO devices seen from Python (a small MatMul on each):" -ForegroundColor Cyan
    Push-Location $ApiDir
    & $VenvPython "scripts\ov_device_check.py"
    Pop-Location
}

Write-Host ""
if ($script:fails -eq 0) { Write-Host "All checks passed." -ForegroundColor Green }
else { Write-Host "$($script:fails) check(s) need attention (see the -> lines)." -ForegroundColor Yellow }
