# Fleet Insight on an Intel® Core™ Ultra AI PC (CPU + GPU + NPU, OpenVINO™)

The edge edition of the Fleet Insight server and dashboard, for a single depot, workshop or small
fleet. It has the **same features and the same APIs** as the Intel® Xeon® 6 build (same Python code,
same dashboard, same Android app). The difference is where each piece of work runs:

| Work | Runs on | How |
|---|---|---|
| **Gemma 2 9B Instruct** (diagnosis LLM) | **GPU** (Intel Arc integrated graphics) | **OpenVINO™ Model Server**, INT4 OpenVINO IR, OpenAI-compatible `/v3` API |
| **Classical-ML inference** (failure-mode random forest, KMeans anomaly, PCA fleet map) | **NPU** (Intel AI Boost) | The trained pipeline is compiled with **OpenVINO** into one model; automatic fallback to GPU, then CPU |
| **Python API**: ingest, storage, scheduling, retrieval, REST/SSE | **CPU** | Starlette/Uvicorn |
| **Classical-ML training** + remaining-life regression | **CPU** | oneDAL through **Intel® Extension for Scikit-learn** |
| **Dashboard** | CPU | nginx (same container as the Xeon 6 build) |

> **Tech talk:** *“From DTC Codes to Actionable Insights for Enterprise Vehicle Health Management with
> oneAPI”*, presented by **Anish Kumar**, Head of AI Practice, Zinier Technologies Pvt Ltd, at the
> **oneAPI DevSummit 2026, hosted by the UXL Foundation**, 1 December 2026 (virtual).
> [Session page](https://uxlfoundation.org/events/oneapi-devsummit-hosted-by-uxl-foundation-2026/#session-from-dtc-codes-to-actionable-insights-for-enterprise-vehicle-health-management-with-oneapi)

```
 Android app / simulator ──HTTP──▶ ┌─────────────────────── Intel Core Ultra AI PC (Ubuntu 24.04) ───────────────────────┐
                                   │  api  (CPU)  fleet-insight-api-coreultra                                            │
                                   │   ├─ ingest, SQLite, scheduler, RAG retrieval, REST + SSE                           │
                                   │   ├─ training: oneDAL (Intel Extension for Scikit-learn) on CPU                     │
                                   │   └─ inference: OpenVINO model ──▶ NPU  /dev/accel/accel0   (fallback GPU → CPU)    │
                                   │                     │ OpenAI-compatible HTTP                                        │
                                   │  llm  openvino/model_server:latest-gpu ── Gemma 2 9B INT4 ──▶ GPU  /dev/dri         │
 Browser ──────────────────────▶   │  dashboard  nginx :3000  (proxies /api to the api container)                        │
                                   └────────────────────────────────────────────────────────────────────────────────────┘
```

**Two ways to install, with the same result:**

| | Option A: Linux + Docker | Option B: Windows 11, no Docker |
|---|---|---|
| Host | Ubuntu 24.04, installed natively | Windows 11 23H2 or newer |
| LLM on the GPU | `openvino/model_server` container | `ovms.exe` (OpenVINO Model Server for Windows) |
| ML on the NPU, API on the CPU | `fleet-api` container | Python virtual environment + Uvicorn |
| Dashboard | nginx container | `fleet-dashboard/dev_server.py` (same HTML/JS) |
| Instructions | Sections 2–4 | **[Section 10](#10-windows-11-native-install-no-docker-no-ubuntu)** |

Sections 1–9 describe Option A; section 4's conversion steps apply to both (section 10.6 gives the
Windows commands).

---

## 1. Requirements

| | |
|---|---|
| Processor | Intel® Core™ Ultra with integrated Arc GPU and NPU (Series 1 *Meteor Lake*, Series 2 *Lunar Lake / Arrow Lake*, Series 3 *Panther Lake*) |
| Memory | **32 GB recommended** (16 GB is tight: Gemma 2 9B INT4 needs ≈5.5 GB for weights plus KV cache, shared with the iGPU) |
| Disk | 20 GB free (model ≈5.5 GB, images ≈4 GB); 25 GB more if you convert models yourself |
| OS | **Ubuntu 24.04 LTS, installed natively** (kernel 6.8 or newer), for Option A |
| Software | Docker Engine 24+ with Compose v2.20+, for Option A |

**For Docker, native Linux is required for the NPU.** The NPU is not exposed to WSL2 or Docker
Desktop Linux containers, so containerised OpenVINO there sees only the CPU (see
[microsoft/WSL#40842](https://github.com/microsoft/WSL/issues/40842)). **On Windows, run the stack
natively instead** (Option B, [section 10](#10-windows-11-native-install-no-docker-no-ubuntu)):
OpenVINO then uses the NPU and GPU directly through the Windows drivers.

---

## 2. Prepare the host (once)

### 2.1 GPU
Ubuntu 24.04's kernel already contains the Intel GPU driver (`/dev/dri/renderD128`). The
OpenVINO Model Server image (`-gpu` tag) brings its own GPU user-space runtime, so nothing else is
needed for the containers. Optional, for native OpenVINO tests on the host:
```bash
sudo add-apt-repository -y ppa:kobuk-team/intel-graphics
sudo apt update && sudo apt install -y libze-intel-gpu1 libze1 intel-opencl-icd clinfo
clinfo -l        # lists the Intel GPU
```

### 2.2 NPU driver
The `intel_vpu` kernel module ships with the kernel; the firmware and user-space driver come from
the [Intel NPU driver releases](https://github.com/intel/linux-npu-driver/releases). Release
v1.35.0 is distributed as a single Ubuntu 24.04 tarball:
```bash
wget https://github.com/intel/linux-npu-driver/releases/download/v1.35.0/linux-npu-driver-v1.35.0.20260722-29947505341-ubuntu2404.tar.gz
tar -xf linux-npu-driver-v1.35.0.20260722-29947505341-ubuntu2404.tar.gz
sudo dpkg --purge --force-remove-reinstreq intel-driver-compiler-npu intel-fw-npu intel-level-zero-npu 2>/dev/null || true
sudo apt install -y libtbb12 ./*.deb
sudo usermod -aG render $USER        # log out and in again
sudo reboot
```
After the reboot, `/dev/accel/accel0` must exist. If it is not accessible to the `render` group:
```bash
sudo chown root:render /dev/accel/accel0
sudo chmod g+rw /dev/accel/accel0
```

> Use the **same NPU driver release** on the host and in the API image. The image downloads the
> tarball given by `NPU_DRIVER_URL` in `.env`; change both together when you upgrade.

### 2.3 Check everything
```bash
cd coreultra-aipc
./scripts/check_host.sh
```
It checks the CPU, Ubuntu version, WSL, `/dev/dri`, `/dev/accel/accel0`, the `intel_vpu` module,
the render group, Docker and memory, and prints the `RENDER_GID` to use.

---

## 3. Configure and start

```bash
cd coreultra-aipc
cp .env.example .env
nano .env            # HF_TOKEN, RENDER_GID (from check_host.sh), HOST_UID/HOST_GID (id -u / id -g)
mkdir -p models      # Gemma IR is stored here
docker compose up -d --build
docker compose logs -f llm      # first start downloads OpenVINO/gemma-2-9b-it-int4-ov (~5.5 GB)
```
Gemma is gated: accept the licence on <https://huggingface.co/google/gemma-2-9b-it> (and on the
OpenVINO model page if Hugging Face asks) with the account that owns `HF_TOKEN`.

Open the dashboard at **http://\<ai-pc-ip\>:3000**. The API is at `:8080`, OVMS at `:8000`.

### Verify the device placement
```bash
# 1) Which devices the API container sees, and a test MatMul on each
docker compose exec api python scripts/ov_device_check.py
#    expected:  CPU OK … / GPU OK … / NPU OK  Intel(R) AI Boost

# 2) Where the classical ML actually runs, and parity with scikit-learn
curl -s localhost:8080/api/v1/system | python3 -m json.tool | grep -A12 '"ml_backend"'
#    "device": "NPU", "parity_vs_sklearn": {"class_agreement": 1.0, …}

# 3) The LLM on the GPU
curl -s localhost:8000/v1/config | python3 -m json.tool        # gemma-2-9b-it … "AVAILABLE"
docker compose logs llm | grep -i -m3 "GPU"
```
The dashboard's **Platform** page shows the same: OpenVINO devices, the ML device, compile time,
parity, and *LLM runs on: GPU (OpenVINO Model Server)*. The fleet page header shows
*“Last ML batch: N vehicles in X ms on NPU (OpenVINO)”*.

To watch the NPU work, its busy counter grows during scoring:
`watch -n1 cat /sys/class/accel/accel0/device/npu_busy_time_us`.

### Send data
* **Android app:** Settings → *Intel Core Ultra* → `http://<ai-pc-ip>:8080`.
* **Simulator:** `python ../xeon6-server/tools/fleet_simulator.py --url http://localhost:8080 --vehicles 20`

### Benchmark Gemma 2 9B on the GPU
```bash
cd coreultra-aipc
PROFILE=coreultra ../xeon6-server/tools/run_llm_benchmark.sh --quick      # then without --quick
```
It measures TTFT, TPOT, inter-token and end-to-end latency, throughput, goodput and percentiles at
concurrency 1, 2, 4, 8 against OVMS (`:8000/v3`), and records CPU/RAM of the system, the `ovms`
processes and the `fleet-ovms` container. Use `--concurrency 1,2,4` on smaller AI PCs. All metrics
and options: [Benchmarking Gemma 2 9B Instruct](../xeon6-server/README.md#benchmarking-gemma-2-9b-instruct).
To show the dashboard outside your network, see
[Share the dashboard publicly with ngrok](../fleet-dashboard/README.md#share-the-dashboard-publicly-with-ngrok).

---

## 4. OpenVINO model conversion

Two models are converted to OpenVINO: the LLM (by you, or pre-converted from Hugging Face) and the
classical-ML pipeline (automatically, at every start).

### 4.1 Gemma 2 9B Instruct → OpenVINO IR (INT4) for the GPU

**Option A: pre-converted (default).** OVMS pulls `OpenVINO/gemma-2-9b-it-int4-ov` from Hugging
Face on first start (`--source_model` in `docker-compose.yml`) into `./models`. Nothing to convert.

**Option B: convert it yourself.** Use this to control the quantisation, or to serve your
**fine-tuned diagnostics model**.
```bash
cd coreultra-aipc
export HF_TOKEN=hf_...
./scripts/convert_gemma_openvino.sh google/gemma-2-9b-it models/gemma-2-9b-it-int4-ov
```
The script creates a virtualenv with `optimum-intel[openvino]` and `nncf`, then runs:
```bash
optimum-cli export openvino \
  --model google/gemma-2-9b-it \
  --task text-generation-with-past \
  --weight-format int4 --sym --group-size 128 --ratio 1.0 \
  models/gemma-2-9b-it-int4-ov
```
| Flag | Meaning |
|---|---|
| `--task text-generation-with-past` | Stateful decoder with KV cache, as OVMS and OpenVINO GenAI expect |
| `--weight-format int4` | 4-bit weight compression with NNCF (≈5.5 GB instead of ≈18.5 GB BF16) |
| `--sym --group-size 128` | Symmetric quantisation in groups of 128 channels: the usual setting for Intel GPUs |
| `--ratio 1.0` | Compress all eligible layers to INT4 (lower it, e.g. `0.8`, to keep more layers INT8 for accuracy) |

Conversion runs on the CPU, needs ≈40 GB of RAM+swap (the BF16 checkpoint is loaded once) and takes
roughly 15–40 minutes. The output folder holds `openvino_model.xml/.bin`, the tokenizer and
detokenizer IR, and the configs.

Quick test before serving:
```bash
.venv-convert/bin/pip install openvino-genai
.venv-convert/bin/python - <<'PY'
import openvino_genai as g
pipe = g.LLMPipeline("models/gemma-2-9b-it-int4-ov", "GPU")
print(pipe.generate("What does OBD-II code P0171 mean?", max_new_tokens=80))
PY
```
Serve your converted folder instead of the Hugging Face one:
```bash
# .env: LOCAL_MODEL_DIR=gemma-2-9b-it-int4-ov
docker compose -f docker-compose.yml -f docker-compose.local-model.yml up -d
```
The override switches OVMS to `--model_path=/models/$LOCAL_MODEL_DIR --task text_generation
--target_device GPU`. The API still calls the model `gemma-2-9b-it`, so nothing else changes.

**Your fine-tuned Gemma (LoRA) → OpenVINO.** Merge the adapter into the base weights first, then
convert the merged folder:
```bash
python - <<'PY'
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer
base = AutoModelForCausalLM.from_pretrained("google/gemma-2-9b-it", torch_dtype="bfloat16")
merged = PeftModel.from_pretrained(base, "./gemma2-9b-dtc-lora").merge_and_unload()
merged.save_pretrained("./gemma2-9b-dtc-merged")
AutoTokenizer.from_pretrained("google/gemma-2-9b-it").save_pretrained("./gemma2-9b-dtc-merged")
PY
./scripts/convert_gemma_openvino.sh ./gemma2-9b-dtc-merged models/gemma2-9b-dtc-int4-ov
# .env: LOCAL_MODEL_DIR=gemma2-9b-dtc-int4-ov
```
The same IR also runs on the Xeon 6 server (OpenVINO on CPU) or in vLLM after merging, so one
fine-tuned model covers both tiers.

### 4.2 Classical ML (scikit-learn) → OpenVINO IR for the NPU

This conversion is **automatic**. At start-up, and after every `POST /api/v1/ml/retrain`, the API:

1. **Trains on the CPU with oneDAL**: StandardScaler, RandomForestClassifier (`RF_TREES`=64,
   `RF_MAX_DEPTH`=8), KMeans (k=8) and PCA (2 components), through Intel® Extension for Scikit-learn.
2. **Rewrites the random forest as matrix operations.** The NPU has no decision-tree kernel, so each
   tree becomes three tensors: a one-hot feature selector **A** with thresholds, a path matrix **C**
   (+1 left ancestor, −1 right ancestor) and leaf depths **D**, plus the leaf class distributions
   **E**. Then `cond = (x·A ≤ thr)`, `leaf = (cond·C == D)`, `P = mean(leaf·E)`. Thresholds are
   rounded down to float32, so decisions match scikit-learn exactly in FP32.
3. **Builds one OpenVINO graph** with the scaler, forest, KMeans distance and PCA projection: input
   `features [32, 25]`; outputs `failure_mode_proba [32, 7]`, `anomaly [32]`, `pca_xy [32, 2]`.
   Static shapes, as the NPU requires; batches are padded to `OV_BATCH`.
4. **Compiles it for `OV_ML_DEVICES` in order** (NPU → GPU → CPU). On each device it tries the
   *logical* graph (LessEqual/Equal) first, then an *arithmetic* graph (Clamp/Abs/Relu only) for
   compilers without boolean ops. Compiled blobs are cached in `/data/ov_cache`, so later starts are fast.
5. **Checks parity** against scikit-learn on 480 samples and reports class agreement and the largest
   probability difference at `/api/v1/system` and on the Platform page. NPU maths is FP16: in testing
   the FP16 version agreed with scikit-learn on 100 % of class predictions, with a probability
   difference of at most ≈0.03.

To write the IR to disk, benchmark it on each device, or inspect it in Netron:
```bash
docker compose exec api python scripts/export_ml_openvino.py
#  NPU   logical    compile … ms | batch of 32: … ms | agreement …%      (one line per device)
#  Saved /data/openvino/fleet_classical_ml.xml (+ .bin)
docker compose cp api:/data/openvino ./openvino-ml          # copy it out
benchmark_app -m openvino-ml/fleet_classical_ml.xml -d NPU -hint latency     # optional, needs openvino on the host
```
`--variant arithmetic` exports the Boolean-free graph. Retraining on your own labels
(`DATA_DIR/training.csv`, see the server README) recompiles for the NPU automatically.

**Stays on the CPU, by design:** training (the NPU is inference-only), the per-vehicle remaining-life
linear regressions (a handful of points each), and TF-IDF retrieval (sparse maths). Retrieval could
move to the NPU later with an OpenVINO embedding model.

---

## 5. Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `HF_TOKEN` | – | Hugging Face token (Gemma is gated) |
| `RENDER_GID` | 110 | Group owning `/dev/dri/renderD128` and `/dev/accel/accel0` |
| `HOST_UID` / `HOST_GID` | 1000 | Owner of `./models` (OVMS runs as this user) |
| `OVMS_TAG` | `latest-gpu` | OpenVINO Model Server image tag (pin a release for repeatable demos) |
| `OVMS_SOURCE_MODEL` | `OpenVINO/gemma-2-9b-it-int4-ov` | Hugging Face model OVMS pulls |
| `LLM_TARGET_DEVICE` | `GPU` | Device for Gemma (`GPU`; `CPU` to compare) |
| `OVMS_KV_CACHE_GB` | 2 | KV-cache memory on the GPU, in GB |
| `LOCAL_MODEL_DIR` | `gemma-2-9b-it-int4-ov` | Folder under `./models` for `docker-compose.local-model.yml` |
| `OV_ML_DEVICES` | `NPU,GPU,CPU` | Order of devices tried for the classical ML |
| `OV_BATCH` | 32 | Static batch of the NPU model |
| `RF_TREES` / `RF_MAX_DEPTH` | 64 / 8 | Forest size (kept compact for the NPU; bigger forests make bigger GEMMs) |
| `NPU_DRIVER_URL` | v1.35.0 tarball | NPU user-space driver baked into the API image (match the host) |
| `INGEST_API_KEY`, `READ_API_KEY` | empty | Same meaning as on Xeon 6 |
| `API_PORT`, `DASHBOARD_PORT`, `LLM_PORT` | 8080, 3000, 8000 | Host ports |

All the server settings documented in `xeon6-server/README.md` (`AUTO_DIAGNOSE`,
`SCORE_INTERVAL_S`, `FEATURE_WINDOW_MIN`, …) work here too.

---

## 6. Files

| Path | Purpose |
|---|---|
| `docker-compose.yml` | llm (OVMS on GPU) + api (CPU, NPU) + dashboard |
| `docker-compose.local-model.yml` | Serve a model you converted (section 4.1 B) |
| `.env.example` | Settings template |
| `scripts/check_host.sh` | Host readiness check |
| `scripts/convert_gemma_openvino.sh` | Gemma → OpenVINO IR INT4 with optimum-intel/NNCF |
| `../xeon6-server/api/Dockerfile.coreultra` | API image: Ubuntu 24.04 + NPU user-space driver + OpenVINO + Intel Extension for Scikit-learn |
| `../xeon6-server/api/app/ov_ml.py` | Forest-to-GEMM conversion, OpenVINO graph, device fallback, parity check |
| `../xeon6-server/api/scripts/ov_device_check.py` | Device probe inside the container |
| `../xeon6-server/api/scripts/export_ml_openvino.py` | Export, benchmark and compare the classical-ML IR |
| `../fleet-dashboard/` | The dashboard (shared with the Xeon 6 build) |
| `windows/config.ps1` | Windows settings (the equivalent of `.env`) |
| `windows/setup.ps1` | Windows one-time setup: Python environment, OpenVINO Model Server download, device check |
| `windows/check-host.ps1` | Windows readiness check: CPU, drivers, VC++ runtime, Python, OVMS, ports, OpenVINO devices |
| `windows/start-all.cmd` / `start-all.ps1` | Start the LLM, API and dashboard in three windows and open the dashboard |
| `windows/start-llm.ps1`, `start-api.ps1`, `start-dashboard.ps1` | Start one part |
| `windows/convert-gemma.ps1` | Gemma → OpenVINO IR INT4 on Windows (same settings as the Linux script) |
| `windows/export-ml.ps1` | Export, benchmark and compare the classical-ML IR on Windows |
| `windows/benchmark-llm.ps1` | Benchmark Gemma 2 9B on OVMS with CPU/RAM sampling (Windows) |
| `../xeon6-server/tools/llm_benchmark.py`, `run_llm_benchmark.sh` | LLM benchmark (all platforms) and its Linux wrapper |

## 7. Software used

| Component | Version |
|---|---|
| OpenVINO™ Model Server | `openvino/model_server:latest-gpu` |
| OpenVINO™ (API container) | `openvino >= 2025.4` (pip) |
| Gemma 2 9B Instruct | `OpenVINO/gemma-2-9b-it-int4-ov`, or your own conversion with `optimum-intel[openvino]` + NNCF |
| Intel NPU driver | linux-npu-driver v1.35.0 (Ubuntu 24.04), same on the host and in the image |
| Intel® Extension for Scikit-learn | `scikit-learn-intelex >= 2025.0` (oneDAL) |
| Python | 3.12 (Ubuntu 24.04) · Starlette · Uvicorn · Pydantic · NumPy · SQLite |
| Dashboard | nginx 1.27 · vanilla JS |
| Host | Ubuntu 24.04 LTS · Docker Engine + Compose v2 |
| **Windows 11 option** | OpenVINO Model Server for Windows 2026.4.1 (`ovms_windows_2026.4.1_python_on.zip`) · Python 3.12 · `openvino` pip wheel · Intel NPU Driver for Windows · Intel Arc & Iris Xe Graphics driver · Microsoft Visual C++ Redistributable |

---

## 8. Troubleshooting

| Symptom | Fix |
|---|---|
| Platform page: ML device **CPU**, NPU "not available in this container" | `ls -l /dev/accel/accel0` on the host; set `RENDER_GID` to its group; same NPU driver release on host and image (`NPU_DRIVER_URL`), then `docker compose build api`. |
| `ov_device_check.py`: NPU FAIL with a Level Zero / driver-version error | Host and container NPU user-space drivers differ: align `NPU_DRIVER_URL` with the host release and rebuild. |
| NPU compiles but ML shows GPU/CPU with "logical"/"arithmetic" errors | Your NPU compiler rejected both graphs; the error is listed under *Skipped* on the Platform page. Try a newer NPU driver, or reduce `RF_MAX_DEPTH`. |
| `fleet-ovms` exits: 401/403 | Accept the Gemma licence on Hugging Face; check `HF_TOKEN`. |
| `fleet-ovms` exits: permission denied on `/models` | `HOST_UID`/`HOST_GID` must own `./models` (`sudo chown -R $USER: models`). |
| `fleet-ovms` reports no GPU | `RENDER_GID` wrong, or `/dev/dri` missing (check `ls /dev/dri`). |
| OVMS rejects an option such as `--cache_size` | Pin `OVMS_TAG` to a recent release; options vary between versions. |
| Diagnoses show "Rule-based fallback" | OVMS still downloading or loading: `docker compose logs -f llm`; `curl localhost:8000/v1/config`. |
| Running out of memory | Lower `OVMS_KV_CACHE_GB` to 1; close other GPU apps; 32 GB RAM recommended. |
| On WSL2 / Docker Desktop | GPU and NPU are not exposed; use native Ubuntu 24.04, or the native Windows install (section 10). |

## 9. Testing status

* The forest-to-GEMM conversion was validated against scikit-learn: exact in FP32 (differences
  ≈1e-7) and 100 % class agreement in simulated FP16, for both graph variants.
* The API's OpenVINO backend, its fallback to oneDAL, the `/system` reporting and the dashboard
  were run end to end against the simulator, with a mock LLM.
* **Not run in the build environment:** OpenVINO compilation on a real NPU/GPU, the NPU driver
  inside the container, and Gemma 2 9B on OpenVINO Model Server. Rehearse on the AI PC before the
  talk: steps 2.3 and 3 (*Verify the device placement*) cover it in about 10 minutes once the
  model is downloaded.
* **Windows 11 option (section 10):** the API and dashboard code paths it relies on (Windows CPU and
  memory detection, the default folders, the dashboard server) were checked here on Linux. The
  PowerShell scripts, OpenVINO Model Server for Windows and the Windows NPU/GPU drivers were **not
  run**. Rehearse with `check-host.ps1` and section 10.5 on the AI PC.

---

## 10. Windows 11 native install (no Docker, no Ubuntu)

Option B runs the same three parts as ordinary Windows processes, each in its own PowerShell window.
OpenVINO reaches the GPU and NPU directly through the Windows drivers, so the work is split the same
way as with Docker:

| Window | Process | Runs on |
|---|---|---|
| *Fleet Insight - LLM* | `ovms.exe` (OpenVINO Model Server for Windows) serving Gemma 2 9B INT4 on `:8000/v3` | **GPU** |
| *Fleet Insight - API* | Python + Uvicorn on `:8080` (the same `xeon6-server/api` code); classical-ML inference compiled with OpenVINO | **CPU**, ML inference on the **NPU** |
| *Fleet Insight - Dashboard* | `fleet-dashboard/dev_server.py` on `:3000` (same HTML/JS; proxies `/api` and the live stream to the API) | CPU |

```
 Android app / simulator ──HTTP :8080──▶ ┌─────────────── Intel Core Ultra AI PC (Windows 11) ───────────────┐
                                         │  API        python -m uvicorn app.main:app         (CPU)          │
                                         │   ├─ training: oneDAL (Intel Extension for Scikit-learn) on CPU   │
                                         │   └─ inference: OpenVINO ──▶ NPU "Intel(R) AI Boost"              │
                                         │                  │ http://127.0.0.1:8000/v3                       │
                                         │  LLM       ovms.exe ── Gemma 2 9B INT4 ──▶ GPU "Intel(R) Arc(TM)" │
 Browser ──────────────HTTP :3000──────▶ │  Dashboard  dev_server.py  (proxies /api to :8080)                │
                                         └───────────────────────────────────────────────────────────────────┘
```

Everything lives in one folder; nothing is installed system-wide except Python, the Visual C++
runtime and the drivers. The helper scripts are in `coreultra-aipc\windows\`, and section 10.4 also
shows the plain commands they run.

### 10.1 Requirements

| | |
|---|---|
| Processor | Intel® Core™ Ultra with Arc GPU and NPU, as in section 1 |
| Memory | **32 GB recommended** (16 GB minimum) |
| Disk | 15 GB free (Python packages ≈2 GB, OVMS ≈1 GB, Gemma INT4 ≈5.5 GB, caches); 25 GB more to convert models yourself |
| OS | **Windows 11 64-bit, 23H2 / 24H2 / 25H2** (the Intel NPU driver does not run workloads on Windows 10) |
| Drivers | Intel® Arc™ & Iris® Xe Graphics driver · Intel® NPU Driver for Windows |
| Software | Python 3.12 (64-bit) · Microsoft Visual C++ Redistributable x64 · Windows PowerShell 5.1 (built in) or PowerShell 7 |

Administrator rights are needed only for the drivers, the Visual C++ runtime and the optional firewall
rule. Docker, WSL and Ubuntu are not used.

### 10.2 Install the drivers

**GPU.** Device Manager → *Display adapters* should list **Intel(R) Arc(TM) Graphics** (or *Intel(R)
Graphics*). Install the latest
[Intel Arc & Iris Xe Graphics – Windows driver](https://www.intel.com/content/www/us/en/download/785597/intel-arc-iris-xe-graphics-windows.html)
or use Intel® Driver & Support Assistant. OEM drivers on laptops are often months old; OpenVINO's GPU
plugin works best with a recent driver. It includes the OpenCL™ and Level Zero runtimes that
OpenVINO uses, so nothing else is needed for the GPU.

**NPU.** Device Manager → *Neural processors* should list **Intel(R) AI Boost**.
1. If it is missing, enable the NPU in the BIOS/UEFI setup (on some laptops it is labelled *IPU* or
   *VPU*) and run Windows Update.
2. Install the latest
   [Intel NPU Driver – Windows](https://www.intel.com/content/www/us/en/download/794734/intel-npu-driver-windows.html)
   (current releases ship an installer) and reboot.
3. Device Manager → *Intel(R) AI Boost* → *Properties* → *Driver* shows the version
   (e.g. 32.0.100.xxxx).

Each NPU driver release names the OpenVINO version it supports. Keep the driver at least as new as
the `openvino` package that `setup.ps1` installs. If the NPU fails to compile, update the driver
first (section 10.9).

**Tip for the live demo:** Task Manager → *Performance* shows **CPU**, **GPU 0** and **NPU 0** side by
side on recent Windows 11 builds. GPU 0 rises while Gemma writes a diagnosis. NPU 0 shows short
blips at every scoring cycle (`SCORE_INTERVAL_S`, 10 s); each batch takes milliseconds.

### 10.3 Install the software

**1. Unpack the project** to a short path, for example `C:\fleet\dtc-fleet-insight`. Short paths avoid
Windows path-length limits in the Hugging Face cache. Then clear the "downloaded from the internet"
mark so Windows runs the scripts without warnings:
```powershell
cd C:\fleet\dtc-fleet-insight
Get-ChildItem -Recurse | Unblock-File
```

**2. Install Python 3.12 and the Visual C++ runtime** (or use the installers from python.org and
microsoft.com):
```powershell
winget install -e --id Python.Python.3.12
winget install -e --id Microsoft.VCRedist.2015+.x64
```
Open a **new** PowerShell window afterwards so that `py` is on the PATH.

**3. Run the setup script once:**
```powershell
cd C:\fleet\dtc-fleet-insight\coreultra-aipc
powershell -ExecutionPolicy Bypass -File .\windows\setup.ps1 -InstallOvms
```
It:
1. Creates the Python environment `coreultra-aipc\.venv-win`.
2. Installs `xeon6-server\api\requirements-coreultra.txt` into it: Starlette, Uvicorn, Pydantic,
   **Intel® Extension for Scikit-learn** (oneDAL) and **OpenVINO** (`openvino` pip wheel, which
   includes the CPU, GPU and NPU plugins on Windows).
3. Downloads **OpenVINO Model Server for Windows** (`ovms_windows_2026.4.1_python_on.zip`) and unpacks
   it to `coreultra-aipc\ovms`.
4. Creates `models\` and `data\`, then runs the OpenVINO device check.

`-ExecutionPolicy Bypass` applies to that one command only; it does not change your system policy.
If `py` is not available, pass the interpreter explicitly:
`.\windows\setup.ps1 -PythonExe C:\Python312\python.exe`.

To install OVMS by hand instead (or to use a newer release), run this in `coreultra-aipc`:
```powershell
curl.exe -fL https://github.com/openvinotoolkit/model_server/releases/download/v2026.4.1/ovms_windows_2026.4.1_python_on.zip -o ovms.zip
tar -xf ovms.zip          # creates .\ovms\ with ovms.exe, setupvars.ps1 and setupvars.bat
del ovms.zip
```
For a newer release, change `$OvmsVersion` in `windows\config.ps1` and run `setup.ps1 -InstallOvms`
again.

> The OVMS package ships its own Python with `openvino`, `openvino-tokenizers` and
> `openvino-genai`. Its `setupvars.ps1` changes the PATH for the window it runs in, so keep OVMS in
> its own window (the scripts do this), and **never `pip install` into the OVMS window**. The API's
> OpenVINO lives separately in `.venv-win`.

**4. Check the PC:**
```powershell
powershell -ExecutionPolicy Bypass -File .\windows\check-host.ps1
```
It checks Windows 11, the CPU, memory, the GPU and NPU drivers (with versions), the Visual C++
runtime, Python, the environment, `ovms.exe`, the Hugging Face token, disk space and free ports.
Then it lists the OpenVINO devices and runs a test MatMul on each:
```
  [ OK ] Intel NPU driver           Intel(R) AI Boost  driver 32.0.100.xxxx
  ...
OpenVINO 2026.x
available devices: ['CPU', 'GPU', 'NPU']
  CPU    OK   Intel(R) Core(TM) Ultra 7 …        (compile … ms, first inference … ms)
  GPU    OK   Intel(R) Arc(TM) Graphics (iGPU)   (compile … ms, first inference … ms)
  NPU    OK   Intel(R) AI Boost                  (compile … ms, first inference … ms)
```

### 10.4 Configure and start

1. Edit **`coreultra-aipc\windows\config.ps1`** (the Windows equivalent of `.env`) and set
   `$HF_TOKEN = "hf_..."`. Accept the Gemma licence on <https://huggingface.co/google/gemma-2-9b-it>
   with the same account (and on the OpenVINO model page if Hugging Face asks). Every other setting
   has a working default (section 10.8).
2. **Start everything:** double-click **`windows\start-all.cmd`**, or run
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\windows\start-all.ps1
   ```
   Three windows open (*LLM*, *API*, *Dashboard*), and the browser opens
   **http://localhost:3000** once the API answers.
3. **First start:**
   * The LLM window downloads `OpenVINO/gemma-2-9b-it-int4-ov` (≈5.5 GB) into `models\` and compiles
     it for the GPU, which takes several minutes. Later starts load from the compiled cache in
     `models\.ov_cache`. Until Gemma is ready, diagnoses use the rule-based fallback.
   * The API trains the classical models on the CPU (seconds) and compiles them for the NPU.
4. **Firewall prompt:** Windows asks whether `python.exe` and `ovms.exe` may use the network.
   * Allow **python.exe** on **private** networks so phones and other PCs can reach the API and
     dashboard.
   * `ovms.exe` can be denied: the API calls it on `127.0.0.1`, which the firewall does not block.
5. **Stop:** close the three windows, or press Ctrl+C in each.

Data stays in `coreultra-aipc\data` (SQLite database `fleet.db`, trained models, OpenVINO cache)
and models in `coreultra-aipc\models`.

**The same thing without the scripts:** three PowerShell windows (paths assume
`C:\fleet\dtc-fleet-insight`).
```powershell
# Window 1 - LLM on the GPU (OpenVINO Model Server)
Set-ExecutionPolicy -Scope Process Bypass
cd C:\fleet\dtc-fleet-insight\coreultra-aipc
.\ovms\setupvars.ps1
$env:HF_TOKEN = "hf_..."
.\ovms\ovms.exe --source_model OpenVINO/gemma-2-9b-it-int4-ov --model_repository_path models `
     --model_name gemma-2-9b-it --task text_generation --target_device GPU `
     --rest_port 8000 --cache_size 2 --cache_dir models\.ov_cache
```
```powershell
# Window 2 - API on the CPU, classical-ML inference on the NPU
cd C:\fleet\dtc-fleet-insight\xeon6-server\api
$env:DATA_DIR = "C:\fleet\dtc-fleet-insight\coreultra-aipc\data"
$env:SERVER_PROFILE = "coreultra"; $env:ML_BACKEND = "openvino"; $env:OV_ML_DEVICES = "NPU,GPU,CPU"
$env:RF_TREES = "64"; $env:RF_MAX_DEPTH = "8"; $env:PYTHONUTF8 = "1"
$env:LLM_BASE_URL = "http://127.0.0.1:8000/v3"; $env:LLM_MODEL = "gemma-2-9b-it"
$env:LLM_DEVICE = "GPU (OpenVINO Model Server)"; $env:LLM_CONCURRENCY = "1"; $env:LLM_TIMEOUT_S = "300"
..\..\coreultra-aipc\.venv-win\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8080
```
```powershell
# Window 3 - Dashboard
cd C:\fleet\dtc-fleet-insight\fleet-dashboard
..\coreultra-aipc\.venv-win\Scripts\python.exe dev_server.py --api http://127.0.0.1:8080 --port 3000 --title "Fleet Insight - Core Ultra"
```

### 10.5 Verify the device placement

```powershell
# 1) OpenVINO devices and a test MatMul on each (also printed by check-host.ps1)
cd C:\fleet\dtc-fleet-insight\xeon6-server\api
..\..\coreultra-aipc\.venv-win\Scripts\python.exe scripts\ov_device_check.py
#    expected:  CPU OK … / GPU OK  Intel(R) Arc(TM) Graphics … / NPU OK  Intel(R) AI Boost

# 2) Where the classical ML runs, and parity with scikit-learn
(Invoke-RestMethod http://localhost:8080/api/v1/system).ml_backend | ConvertTo-Json -Depth 6
#    "device": "NPU", … "parity_vs_sklearn": { "class_agreement": 1.0, … }

# 3) The LLM on the GPU
Invoke-RestMethod http://localhost:8000/v1/config | ConvertTo-Json -Depth 6     # gemma-2-9b-it … "AVAILABLE"
$body = @{ model = "gemma-2-9b-it"; max_tokens = 80
           messages = @(@{ role = "user"; content = "What does OBD-II code P0171 mean?" }) } | ConvertTo-Json -Depth 4
(Invoke-RestMethod http://localhost:8000/v3/chat/completions -Method Post -ContentType "application/json" -Body $body).choices[0].message.content
```
The dashboard's **Platform** page shows the same as on Linux: OpenVINO devices, the ML device,
compile time, parity, and *LLM runs on: GPU (OpenVINO Model Server)*. The fleet page header shows
*“Last ML batch: N vehicles in X ms on NPU (OpenVINO)”*. Task Manager's GPU 0 and NPU 0 graphs
confirm it (section 10.2).

### 10.6 OpenVINO model conversion on Windows

The conversion steps are those of section 4; only the commands differ.

**Gemma 2 9B Instruct → OpenVINO IR (INT4) for the GPU**

* **Option A: pre-converted (default).** `start-llm.ps1` passes `--source_model
  OpenVINO/gemma-2-9b-it-int4-ov`, and OVMS pulls it into `models\OpenVINO\gemma-2-9b-it-int4-ov`.
  Nothing to convert.
* **Option B: convert it yourself** (to control quantisation, or for your fine-tuned model):
  ```powershell
  cd C:\fleet\dtc-fleet-insight\coreultra-aipc
  powershell -ExecutionPolicy Bypass -File .\windows\convert-gemma.ps1 -Test
  ```
  The script creates `.venv-convert` with `optimum-intel[openvino]`, `nncf` and `openvino-genai`,
  then runs the same export as section 4.1 (the flags are explained there) into
  `models\gemma-2-9b-it-int4-ov`. `-Test` generates a short answer on the GPU afterwards. Its manual
  equivalent:
  ```powershell
  py -3.12 -m venv .venv-convert
  .\.venv-convert\Scripts\python.exe -m pip install "optimum-intel[openvino]" nncf openvino-genai
  $env:HF_TOKEN = "hf_..."
  .\.venv-convert\Scripts\optimum-cli.exe export openvino --model google/gemma-2-9b-it `
      --task text-generation-with-past --weight-format int4 --sym --group-size 128 --ratio 1.0 `
      models\gemma-2-9b-it-int4-ov
  ```
  Conversion runs on the CPU and needs ≈40 GB of RAM plus page file. With a *System managed* page
  file, Windows grows it automatically if the disk has room; otherwise raise it under *System →
  About → Advanced system settings → Performance → Advanced → Virtual memory*.

  **Serve your converted model:** set `$LocalModelDir = "gemma-2-9b-it-int4-ov"` in
  `windows\config.ps1` and restart the LLM window. `start-llm.ps1` then uses
  `--model_path models\<folder>` instead of `--source_model`. The API still calls the model
  `gemma-2-9b-it`.
* **Your fine-tuned Gemma (LoRA):** merge the adapter, then convert the merged folder.
  ```powershell
  .\.venv-convert\Scripts\python.exe -m pip install peft
  @'
  from peft import PeftModel
  from transformers import AutoModelForCausalLM, AutoTokenizer
  base = AutoModelForCausalLM.from_pretrained("google/gemma-2-9b-it", torch_dtype="bfloat16")
  merged = PeftModel.from_pretrained(base, r"C:\work\gemma2-9b-dtc-lora").merge_and_unload()
  merged.save_pretrained(r"C:\work\gemma2-9b-dtc-merged")
  AutoTokenizer.from_pretrained("google/gemma-2-9b-it").save_pretrained(r"C:\work\gemma2-9b-dtc-merged")
  '@ | Set-Content -Encoding UTF8 merge_lora.py
  .\.venv-convert\Scripts\python.exe merge_lora.py
  powershell -ExecutionPolicy Bypass -File .\windows\convert-gemma.ps1 -Source C:\work\gemma2-9b-dtc-merged -Name gemma2-9b-dtc-int4-ov
  # then in windows\config.ps1:  $LocalModelDir = "gemma2-9b-dtc-int4-ov"
  ```

**Classical ML (scikit-learn) → OpenVINO IR for the NPU:** automatic, exactly as described in
section 4.2. The API trains with oneDAL on the CPU, rewrites the forest as matrix operations, builds
one static-shape OpenVINO graph, compiles it for NPU → GPU → CPU and checks parity. Compiled blobs
are cached in `data\ov_cache`. To write the IR to disk and benchmark it on every device:
```powershell
powershell -ExecutionPolicy Bypass -File .\windows\export-ml.ps1            # add --variant arithmetic for the Boolean-free graph
#  Saved ...\coreultra-aipc\data\openvino\fleet_classical_ml.xml (+ .bin)
.\.venv-win\Scripts\benchmark_app.exe -m data\openvino\fleet_classical_ml.xml -d NPU -hint latency
```
`export-ml.ps1` uses the same settings and saved models as the API, so it does not retrain them.

### 10.7 Send data

* **Simulator** (from the project root):
  ```powershell
  cd C:\fleet\dtc-fleet-insight
  .\coreultra-aipc\.venv-win\Scripts\python.exe xeon6-server\tools\fleet_simulator.py --url http://127.0.0.1:8080 --vehicles 20
  ```
* **Android app:** Settings → *Intel Core Ultra* → `http://<pc-ip>:8080`. `ipconfig` shows the PC's
  IPv4 address. The phone must be on the same network, and Windows must treat that network as
  **Private** (*Settings → Network & internet → Wi-Fi → your network → Private network*). If you
  denied the firewall prompt, add the rule in an **administrator** PowerShell:
  ```powershell
  New-NetFirewallRule -DisplayName "Fleet Insight" -Direction Inbound -Protocol TCP -LocalPort 8080,3000 -Action Allow -Profile Private
  ```
* **Optional, start at log-on:** Task Scheduler can run `start-all.cmd` when you sign in.
  ```powershell
  $a = New-ScheduledTaskAction -Execute "C:\fleet\dtc-fleet-insight\coreultra-aipc\windows\start-all.cmd"
  Register-ScheduledTask -TaskName "Fleet Insight" -Action $a -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME)
  ```
  Keep the PC awake during a demo: `powercfg /change standby-timeout-ac 0`.

### 10.8 Settings (`windows\config.ps1`)

| Variable | Default | Same as `.env` |
|---|---|---|
| `$HF_TOKEN` | empty (falls back to the `HF_TOKEN` environment variable) | `HF_TOKEN` |
| `$OvmsVersion` | `2026.4.1` | (`OVMS_TAG`) |
| `$OvmsSourceModel` | `OpenVINO/gemma-2-9b-it-int4-ov` | `OVMS_SOURCE_MODEL` |
| `$LocalModelDir` | empty | `LOCAL_MODEL_DIR` + `docker-compose.local-model.yml` |
| `$LlmTargetDevice` | `GPU` | `LLM_TARGET_DEVICE` |
| `$OvmsKvCacheGB` | 2 | `OVMS_KV_CACHE_GB` |
| `$OvMlDevices`, `$OvBatch` | `NPU,GPU,CPU`, 32 | `OV_ML_DEVICES`, `OV_BATCH` |
| `$RfTrees`, `$RfMaxDepth` | 64, 8 | `RF_TREES`, `RF_MAX_DEPTH` |
| `$ApiPort`, `$DashboardPort`, `$LlmPort` | 8080, 3000, 8000 | `API_PORT`, `DASHBOARD_PORT`, `LLM_PORT` |
| `$IngestApiKey`, `$ReadApiKey` | empty | `INGEST_API_KEY`, `READ_API_KEY` |
| Folders | `ovms\`, `models\`, `data\`, `.venv-win\` under `coreultra-aipc` | (Docker volumes) |

Any other server setting from `xeon6-server/README.md` (`AUTO_DIAGNOSE`, `SCORE_INTERVAL_S`, …) can be
added to the `Set-ApiEnvironment` function in `windows\_common.ps1`. Linux-only settings
(`RENDER_GID`, `HOST_UID`/`HOST_GID`, `NPU_DRIVER_URL`) are not used on Windows.

### 10.9 Troubleshooting on Windows

| Symptom | Fix |
|---|---|
| "running scripts is disabled on this system" | Start scripts with `powershell -ExecutionPolicy Bypass -File …` or `start-all.cmd`, or once run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` and `Get-ChildItem -Recurse \| Unblock-File`. |
| `py` not recognised, or `python` opens the Microsoft Store | Install Python 3.12 (winget or python.org) and open a new window, or run `setup.ps1 -PythonExe <path\to\python.exe>`. |
| pip: "No matching distribution" for `scikit-learn-intelex` or `openvino` | Use **64-bit Python 3.12** (3.11–3.13 also work); brand-new Python versions may not have wheels yet. |
| Device check lists no **NPU**, or *NPU FAIL* | Device Manager must show *Intel(R) AI Boost* without a warning icon. Update the NPU driver to a release that supports your `openvino` version, then reboot. As a stopgap, install the OpenVINO version named in the driver notes: `.venv-win\Scripts\python.exe -m pip install openvino==<version>`. |
| NPU listed but ML shows GPU/CPU with "logical"/"arithmetic" errors | The NPU compiler rejected both graphs (listed under *Skipped* on the Platform page). Update the NPU driver, or reduce `$RfMaxDepth`. |
| No **GPU** in the device check | Install the current Intel graphics driver (section 10.2); OEM drivers can be too old. |
| `ovms.exe` exits at once, or "VCRUNTIME140.dll / MSVCP140.dll was not found" | Install the Visual C++ Redistributable x64 (`winget install -e --id Microsoft.VCRedist.2015+.x64`). |
| OVMS: 401/403 or "repository not found" | Accept the Gemma licence on Hugging Face; check `$HF_TOKEN`. |
| OVMS rejects an option such as `--cache_size` | Options vary between versions: use the `$OvmsVersion` in `config.ps1`, or remove that option from `start-llm.ps1`. |
| Diagnoses show "Rule-based fallback" | Gemma is still downloading or compiling: watch the LLM window; `Invoke-RestMethod http://localhost:8000/v1/config`. |
| Out of memory / everything slows down | Set `$OvmsKvCacheGB = 1`, close other GPU-heavy apps; 32 GB RAM recommended. |
| Android app cannot connect | Use the PC's IP (not `localhost`), same Wi-Fi, *Private* network, firewall rule for ports 8080/3000 (section 10.7). |
| Port already in use | `check-host.ps1` shows the process; change `$ApiPort`/`$DashboardPort`/`$LlmPort`. |
| Hugging Face warning about symlinks | Harmless (the cache uses copies). Enable *Developer Mode* in Windows settings to remove it. |
| Gemma conversion stops with MemoryError | Increase the page file (section 10.6) and close other apps. |
| Dashboard opens but stays empty | Check the API window for errors and <http://localhost:8080/api/v1/health>. |

### 10.10 Benchmark Gemma 2 9B on the GPU (Windows)

With the LLM window running and Gemma loaded:
```powershell
cd C:\fleet\dtc-fleet-insight\coreultra-aipc
powershell -ExecutionPolicy Bypass -File .\windows\benchmark-llm.ps1 --quick     # about 2 minutes
powershell -ExecutionPolicy Bypass -File .\windows\benchmark-llm.ps1             # concurrency 1, 2, 4
powershell -ExecutionPolicy Bypass -File .\windows\benchmark-llm.ps1 --dataset synthetic --input-len 1024 --max-tokens 256 --ignore-eos
```
The first run installs `psutil` and `matplotlib` into `.venv-win`. The script sends DTC-diagnosis
prompts to OVMS (`http://127.0.0.1:8000/v3`) and reports TTFT, TPOT, inter-token latency, end-to-end
latency, requests/s, output/input/total tokens/s, goodput and their percentiles, plus system CPU %,
RAM and the CPU cores and memory used by `ovms.exe`. Results go to
`coreultra-aipc\bench_results\gemma_windows_<time>\` (`report.md`, CSV, JSON and PNG charts). Every
option is described in [Benchmarking Gemma 2 9B Instruct](../xeon6-server/README.md#benchmarking-gemma-2-9b-instruct).

`psutil` sees the CPU and RAM. GPU and NPU load are not exposed to Python on Windows, so keep Task
Manager's *GPU 0* graph open during the run (the *Compute* or *3D* engine shows OpenVINO's work).
Stop the simulator first so automatic diagnoses don't compete with the benchmark.

### 10.11 Share the dashboard publicly (ngrok)

Install *ngrok* from the Microsoft Store (or unpack `ngrok.exe` from <https://download.ngrok.com>),
then in a new PowerShell window:
```powershell
ngrok config add-authtoken <YOUR_AUTHTOKEN>
cd C:\fleet\dtc-fleet-insight
notepad fleet-dashboard\ngrok\basic-auth.yml        # set your own username:password
ngrok http 3000 --traffic-policy-file fleet-dashboard\ngrok\basic-auth.yml
```
Share the `https://….ngrok-free.app` address it prints. A fixed address and background options are in
[Share the dashboard publicly with ngrok](../fleet-dashboard/README.md#share-the-dashboard-publicly-with-ngrok).
