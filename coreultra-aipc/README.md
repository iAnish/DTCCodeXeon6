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

---

## 1. Requirements

| | |
|---|---|
| Processor | Intel® Core™ Ultra with integrated Arc GPU and NPU (Series 1 *Meteor Lake*, Series 2 *Lunar Lake / Arrow Lake*, Series 3 *Panther Lake*) |
| Memory | **32 GB recommended** (16 GB is tight: Gemma 2 9B INT4 needs ≈5.5 GB for weights plus KV cache, shared with the iGPU) |
| Disk | 20 GB free (model ≈5.5 GB, images ≈4 GB); 25 GB more if you convert models yourself |
| OS | **Ubuntu 24.04 LTS, installed natively** (kernel 6.8 or newer) |
| Software | Docker Engine 24+ with Compose v2.20+ |

**Native Linux is required for the NPU.** The NPU works from Windows with OpenVINO, but it is not
exposed to WSL2 or Docker Desktop Linux containers, so containerised OpenVINO there sees only the
CPU (see [microsoft/WSL#40842](https://github.com/microsoft/WSL/issues/40842)). On WSL2 the stack
still runs, with the ML model on the CPU.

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
| On WSL2 / Docker Desktop | GPU and NPU are not exposed; use native Ubuntu 24.04. |

## 9. Testing status

* The forest-to-GEMM conversion was validated against scikit-learn: exact in FP32 (differences
  ≈1e-7) and 100 % class agreement in simulated FP16, for both graph variants.
* The API's OpenVINO backend, its fallback to oneDAL, the `/system` reporting and the dashboard
  were run end to end against the simulator, with a mock LLM.
* **Not run in the build environment:** OpenVINO compilation on a real NPU/GPU, the NPU driver
  inside the container, and Gemma 2 9B on OpenVINO Model Server. Rehearse on the AI PC before the
  talk: steps 2.3 and 3 (*Verify the device placement*) cover it in about 10 minutes once the
  model is downloaded.
