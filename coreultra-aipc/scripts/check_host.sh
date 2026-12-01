#!/usr/bin/env bash
# Checks that this Core Ultra machine can run the Fleet Insight AI PC stack.
set -u
ok()   { printf "  \e[32m✓\e[0m %s\n" "$*"; }
bad()  { printf "  \e[31m✗\e[0m %s\n" "$*"; FAIL=1; }
warn() { printf "  \e[33m!\e[0m %s\n" "$*"; }
FAIL=0
echo "CPU";  grep -m1 "model name" /proc/cpuinfo | sed 's/.*: /  /'
grep -qi "ultra" /proc/cpuinfo && ok "Intel Core Ultra detected" || warn "CPU name does not contain 'Ultra'"
echo "OS";   . /etc/os-release; echo "  $PRETTY_NAME, kernel $(uname -r)"
[ "${VERSION_ID:-}" = "24.04" ] && ok "Ubuntu 24.04" || warn "tested on Ubuntu 24.04"
grep -qi microsoft /proc/version && bad "WSL2 detected: the NPU is not exposed to WSL2/Docker Desktop – use native Linux"
echo "GPU";  ls /dev/dri/renderD* >/dev/null 2>&1 && ok "$(ls /dev/dri/renderD* | tr '\n' ' ')" || bad "no /dev/dri/renderD* – install the Intel GPU driver"
echo "NPU";  [ -e /dev/accel/accel0 ] && ok "/dev/accel/accel0 ($(stat -c '%U:%G %a' /dev/accel/accel0))" || bad "no /dev/accel/accel0 – install the NPU driver (README step 2)"
lsmod | grep -q intel_vpu && ok "intel_vpu kernel module loaded" || warn "intel_vpu module not loaded"
dpkg -l 2>/dev/null | grep -q intel-level-zero-npu && ok "NPU user-mode driver: $(dpkg -l | awk '/intel-level-zero-npu/{print $3}')" || warn "host NPU user-mode driver not installed (needed for native tests; the container has its own)"
echo "Groups"
RG=$(stat -c "%g" /dev/dri/renderD128 2>/dev/null || echo "?"); echo "  render GID = $RG  (set RENDER_GID=$RG in .env)"
id -nG | grep -qw render && ok "user $(id -un) is in group render" || warn "add yourself: sudo usermod -aG render $USER"
echo "Docker"
command -v docker >/dev/null && ok "$(docker --version)" || bad "docker not installed"
docker compose version >/dev/null 2>&1 && ok "$(docker compose version)" || bad "docker compose v2 missing"
echo "Memory"; free -g | awk '/Mem:/{print "  " $2 " GB total"; if ($2 < 30) print "  ! 32 GB+ recommended for Gemma 2 9B INT4 on the iGPU"}'
[ "$FAIL" = 0 ] && echo -e "\nReady." || { echo -e "\nFix the ✗ items first."; exit 1; }
