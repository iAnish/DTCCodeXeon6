# Fleet Insight Server (Intel® Xeon® 6)

The Python back end for the fleet vehicle-health demo. It:

1. **receives OBD-II data** (live PIDs, stored/pending/permanent DTCs, freeze frames) from the
   Android app over HTTP;
2. **scores the whole fleet with classical ML on oneDAL**, through **Intel® Extension for
   Scikit-learn** (`sklearnex`): failure-mode classification, anomaly detection, a PCA fleet map
   and remaining-useful-life trends;
3. **explains each at-risk vehicle with Gemma 2 9B Instruct**, served by **vLLM on CPU**
   (`vllm/vllm-openai-cpu:v0.26.0`), with BF16 matrix maths on **AMX** through **oneDNN**,
   grounded with retrieval over manuals, service bulletins and repair notes;
4. **serves REST and Server-Sent Events APIs** for the dashboard.

Everything runs in Docker containers. An **Intel® Core™ Ultra AI PC** edition of the same code runs
Gemma on the GPU and the classical ML on the NPU with OpenVINO™ (see
[`../coreultra-aipc/`](../coreultra-aipc/README.md)).

> **Tech talk:** *“From DTC Codes to Actionable Insights for Enterprise Vehicle Health Management with
> oneAPI”*, presented by **Anish Kumar**, Head of AI Practice, Zinier Technologies Pvt Ltd, at the
> **oneAPI DevSummit 2026, hosted by the UXL Foundation**, Tuesday 1 December 2026, 08:00–08:30 PST (virtual).
> [Session page](https://uxlfoundation.org/events/oneapi-devsummit-hosted-by-uxl-foundation-2026/#session-from-dtc-codes-to-actionable-insights-for-enterprise-vehicle-health-management-with-oneapi)

---

## Architecture

```
 Android app (ELM327)        ┌───────────────────────── Intel Xeon 6 host ──────────────────────────┐
 POST /api/v1/ingest  ──────▶│  api  (python:3.12, Starlette + Uvicorn)                            │
                             │   ├─ SQLite (WAL) on volume fleet-data: vehicles, readings, DTCs,    │
                             │   │   freeze frames, scores, diagnoses, work orders                  │
                             │   ├─ analytics.py  ── Intel® Extension for Scikit-learn → oneDAL      │
                             │   │     RandomForest · KMeans · PCA · LinearRegression (AVX-512/AMX)  │
                             │   ├─ diagnosis.py  ── TF-IDF retrieval over knowledge/*.md            │
                             │   │     + JSON-schema prompt ──────────────┐                          │
                             │   └─ REST + SSE  ◀── dashboard (nginx)     │ OpenAI-compatible HTTP   │
                             │                                            ▼                          │
                             │  vllm (vllm/vllm-openai-cpu:v0.26.0)  Gemma 2 9B Instruct, BF16      │
                             │        PyTorch → oneDNN kernels → AMX tiles                          │
                             └──────────────────────────────────────────────────────────────────────┘
```

**Data flow per vehicle**
1. The app uploads batches of timestamped readings; the ingest endpoint de-duplicates by client UUID.
2. Every `SCORE_INTERVAL_S` (10 s), all vehicles with new data are scored in **one batched oneDAL call**.
3. A vehicle reaching `warning` or `critical` is queued for an LLM diagnosis automatically, at most
   once per `DIAGNOSE_COOLDOWN_MIN`, or sooner if its DTC set changes. The dashboard can also
   trigger one on demand.
4. The diagnosis prompt holds the DTCs (with SAE J2012 definitions), the freeze frame, a sensor
   summary, the oneDAL results and the top-k retrieved knowledge passages. Gemma must answer in a
   fixed JSON schema and cite its evidence (`DTC:P0171`, `ML:failure_mode`, `KB:lean_condition.md#…`).
5. If the model server is down or still loading, a **rule-based diagnosis** is returned instead,
   marked `source: "rules"`, so the dashboard never shows an empty panel during a live demo.

## Where each Intel technology is used

| Technology | Where | How |
|---|---|---|
| **Intel® Extension for Scikit-learn** (`scikit-learn-intelex`) | `api/app/analytics.py` | `patch_sklearn()` runs before any estimator is imported, so `RandomForestClassifier`, `KMeans`, `PCA` and `LinearRegression` dispatch to oneDAL. Training (12,000 samples) and fleet batch scoring times are reported at `GET /api/v1/system` and on the dashboard's Platform page. |
| **oneDAL** | via the extension | Batch scoring of every vehicle in one call; online/streaming-friendly algorithms. |
| **vLLM CPU backend** | `vllm` container | `vllm/vllm-openai-cpu:v0.26.0`, `--dtype=bfloat16`, continuous batching and paged attention, OpenAI-compatible API. |
| **oneDNN + AMX** | inside vLLM / PyTorch CPU | BF16 GEMMs in Gemma's attention and MLP layers run on AMX tiles of Xeon 6 P-cores. Proof: [Verify AMX](#verify-that-amx-is-used). |
| **OpenVINO™** | Core Ultra AI PC edition only | Gemma 2 9B INT4 on the GPU via OpenVINO Model Server; classical-ML inference compiled for the NPU (`app/ov_ml.py`). |

## Software used

| Component | Version |
|---|---|
| Docker Engine + Compose v2 | 24+ / 2.20+ |
| vLLM CPU image | `vllm/vllm-openai-cpu:v0.26.0` (linux/amd64) |
| Model | `google/gemma-2-9b-it` (Gemma 2 9B Instruct, 8K context), served as `gemma-2-9b-it` |
| Python | 3.12 (`python:3.12-slim`) |
| Intel® Extension for Scikit-learn | `scikit-learn-intelex >= 2025.0` (pulls a compatible scikit-learn + oneDAL runtime) |
| Web | Starlette ≥ 0.47 (the ASGI toolkit FastAPI is built on), Uvicorn, Pydantic v2 |
| Other | NumPy, joblib, requests, SQLite (WAL) |
| Core Ultra AI PC edition | `openvino/model_server:latest-gpu`, `OpenVINO/gemma-2-9b-it-int4-ov`, `openvino` (pip), Intel NPU driver |

## Hardware sizing

| | Minimum | Recommended for the demo |
|---|---|---|
| CPU | Intel Xeon with AVX-512 | **Intel Xeon 6 with P-cores** (6900P / 6700P), or AWS 8th-generation Intel EC2 instances |
| Memory | 48 GB (≈18.5 GB BF16 weights + 16 GB KV cache + OS) | 64 GB+ |
| Disk | 40 GB free (image ≈1.6 GB compressed, model ≈18.5 GB) | SSD |

E-core-only Xeon 6 SKUs have **no AMX**: vLLM still runs on them, but more slowly.

---

## Installation

### 1. Prerequisites
```bash
# Ubuntu 22.04/24.04 on the Xeon 6 host
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER && newgrp docker
docker compose version          # must be v2.20 or newer
grep -o 'amx_bf16' /proc/cpuinfo | head -1   # prints amx_bf16 on Xeon 6 P-cores
```
Gemma is a **gated model**: sign in at <https://huggingface.co/google/gemma-2-9b-it>, accept the
Gemma licence, and create a read token at <https://huggingface.co/settings/tokens>.

### 2. Configure
```bash
cd xeon6-server
cp .env.example .env
nano .env        # set HF_TOKEN; optionally INGEST_API_KEY / READ_API_KEY
```
Adjust `VLLM_CPU_KVCACHE_SPACE` (GiB) and `VLLM_CPU_OMP_THREADS_BIND` for your machine. On a
2-socket server, pin vLLM to one socket (for example `0-63`) to avoid cross-NUMA memory traffic.

### 3. Start
```bash
docker compose up -d --build
docker compose logs -f vllm      # first start downloads ~18.5 GB, then loads the model
curl http://localhost:8080/api/v1/health
curl http://localhost:8000/v1/models     # lists gemma-2-9b-it once vLLM is ready
```
The API is usable straight away. Until vLLM is ready, diagnoses use the rule-based fallback.

To run the server **and** the dashboard on one host, use the repository-root `docker-compose.yml`
(copy this `.env` to the repository root first).

### 4. Send data
* **Real vehicle:** in the Android app's Settings, set *Intel Xeon 6 server URL* to `http://<host-ip>:8080`.
* **Simulated fleet** (rehearsals, or a fuller dashboard on stage): see [Fleet simulator](#fleet-simulator).
  ```bash
  pip install requests
  python tools/fleet_simulator.py --url http://localhost:8080          # 20 vehicles, a reading every 2 s
  ```

### 5. Test a diagnosis from the command line
```bash
VIN=$(curl -s localhost:8080/api/v1/vehicles | python3 -c "import sys,json;print(json.load(sys.stdin)['vehicles'][0]['vin'])")
curl -s -X POST "localhost:8080/api/v1/vehicles/$VIN/diagnose?wait=1" | python3 -m json.tool
```

### Verify that AMX is used
```bash
# 1) the API reports the CPU flags and the oneDAL patch state
curl -s localhost:8080/api/v1/system | python3 -m json.tool | grep -E 'amx|enabled|sklearn'
# 2) oneDNN kernel log from vLLM: set ONEDNN_VERBOSE=1 in .env, restart vllm, run one diagnosis
docker compose up -d vllm && docker compose logs vllm | grep -m5 -i "amx"
#    look for implementations such as "brg_matmul:avx512_core_amx" — then set ONEDNN_VERBOSE back to 0
```

### Develop without Docker or the 9B model
```bash
cd api
pip install -r requirements.txt
python ../tools/mock_llm.py --port 8100 &              # tiny OpenAI-compatible stand-in
DATA_DIR=/tmp/fleet KNOWLEDGE_DIR=$PWD/knowledge LLM_BASE_URL=http://localhost:8100/v1 \
  uvicorn app.main:app --port 8080 --reload
```

---

## Fleet simulator

`tools/fleet_simulator.py` streams **real-time OBD-II data for a whole fleet** to the server, every
**2 s** by default, in exactly the Android app's upload format. Only `requests` is needed.

**What makes the data realistic**
* **Physics per vehicle.** Each one follows a drive cycle (urban stop-and-go, highway, bus stops,
  delivery and taxi-rank idling, parking with the engine off). The model includes gear selection,
  road load, calculated engine load, speed-density MAF, MAP/turbo boost with EGR, throttle or pedal
  position, ignition timing, catalyst temperature, alternator voltage and fuel use.
* **Thermal behaviour.** Cold starts with fast idle, coolant warm-up with a thermostat, oil lagging
  the coolant, and intake heat soak when stationary.
* **Closed-loop fuelling.** STFT oscillates with the upstream O2 sensor; LTFT learns separate idle
  and part-load cells; each engine has its own fuelling offset; open loop on cold start, under fuel
  cut and at wide-open throttle; downstream O2 shows catalyst efficiency.
* **ECU resolution and PID support.** Every value is encoded to its SAE J1979 bytes and decoded
  back. Inline-4 petrols report one bank, the V6 vans two; diesels report boost and DPF pressure
  (PIDs 70/7A) but no fuel trims or timing.
* **Codes set by OBD monitors.** Each code goes pending → stored + MIL → permanent, with a freeze
  frame captured at first set, driven by measured behaviour (trims beyond ±22 %, misfire rate,
  coolant > 115 °C, voltage < 12.5 V, …).
* **Faults that develop over `--ramp-min`.** Petrol: vacuum leak (P0171/P0174), misfire
  (P0300/P0302), overheating (P0217), thermostat stuck open (P0128), charging (P0562, then U0100),
  catalyst (P0420), O2 sensor (P0133, P0172). Diesel: overheating, charging, DPF soot (P2463),
  injector misfire (P0300/P0304). *Van 0417* always has the talk's vacuum-leak walkthrough.
* **App-like transport.** DTCs, MIL and freeze frame are sent every `--dtc-interval` seconds; no
  data while parked; readings buffered and retried when the server is unreachable
  (store-and-forward), with UUIDs so retries are never duplicated.
* **VINs** are structurally valid with correct check digits; the `ZZZ` prefix marks them as test vehicles.

**Typical commands**
```bash
python tools/fleet_simulator.py --url http://<server>:8080                       # 20 vehicles, every 2 s
python tools/fleet_simulator.py --vehicles 50 --interval 1 --ramp-min 10         # bigger, faster
python tools/fleet_simulator.py --repair-after-min 10                            # "fix" vehicles after their MIL
python tools/fleet_simulator.py --dry-run --vehicles 3 --duration-min 1          # print payloads, no server
python tools/fleet_simulator.py --csv fleet.csv --elm-log elm327.log             # also save a dataset
```

| Option | Default | Meaning |
|---|---|---|
| `--url` | `http://localhost:8080` | Server base URL (Xeon 6 or Core Ultra) |
| `--api-key` | – | `INGEST_API_KEY`, if set on the server |
| `--vehicles` | 20 | Fleet size |
| `--interval` | 2 | Seconds between uploads per vehicle |
| `--samples-per-upload` | 1 | Readings per upload (sampled every interval/N s) |
| `--dtc-interval` | 30 | Seconds between DTC/MIL/freeze-frame reads |
| `--mix` | `car,van,truck,bus,cab` | Vehicle types to cycle through |
| `--fault-rate` | 0.45 | Share of vehicles that develop a fault |
| `--ramp-min` | 15 | Minutes for a fault to develop fully (codes typically appear after 1–2× this) |
| `--repair-after-min` | 0 | Repair and clear codes N minutes after the MIL comes on (0 = never) |
| `--ambient` | 28 | Ambient temperature, °C |
| `--no-parking` / `--warm-start` / `--no-walkthrough` | | Keep engines running / start warm / omit Van 0417 |
| `--duration-min` | 0 | Stop after N minutes (0 = until Ctrl+C) |
| `--csv`, `--elm-log` | – | Also write every reading as CSV, and the equivalent raw ELM327 transcript (`>010C` / `410C0BB8`) |
| `--dry-run`, `--quiet` | | Don't send; print less |
| `--seed` | 42 | Same seed, same fleet |

The console prints one status line per tick (vehicles online, uploads, buffered readings, latency)
and a fleet table every 30 s (state, speed, RPM, load, coolant, LTFT, MAF, voltage, fault %, codes).
For a demo, start it 30–60 minutes before going live so faults and codes have developed.

## Intel® Core™ Ultra AI PC edition

The same API and dashboard also run on an Intel Core Ultra AI PC, with **Gemma 2 9B on the GPU**
(OpenVINO Model Server), **classical-ML inference on the NPU** (the trained pipeline compiled with
OpenVINO) and the **API on the CPU**. See **[`../coreultra-aipc/README.md`](../coreultra-aipc/README.md)**:
host setup, NPU driver, `docker compose`, and the OpenVINO model-conversion steps.

It uses this folder's code with `api/Dockerfile.coreultra` and these settings:
`ML_BACKEND=openvino`, `OV_ML_DEVICES=NPU,GPU,CPU`, `RF_TREES=64`, `RF_MAX_DEPTH=8`,
`LLM_BASE_URL=http://llm:8000/v3`. The OpenVINO path is in `api/app/ov_ml.py`.

---

## API reference

Base path `/api/v1`. JSON throughout. If `READ_API_KEY` is set, send it as the `X-API-Key` header
(or `?token=` for the SSE stream).

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness and server profile |
| GET | `/system` | CPU model and AI flags, oneDAL/sklearnex status and timings, LLM status, talk info |
| POST | `/ingest` | **Android app upload** (needs `INGEST_API_KEY` if set) |
| GET | `/fleet/summary` | KPIs: counts by level and type, failure modes, top DTCs, 24 h diagnoses |
| GET | `/fleet/map` | PCA coordinates of every vehicle (oneDAL) |
| GET | `/vehicles?level=&type=&q=` | Fleet list with score, DTCs, live values, last AI summary |
| GET | `/vehicles/{vin}` | Detail: latest reading, score, DTCs, freeze frame, last diagnosis, work orders |
| GET | `/vehicles/{vin}/readings?minutes=60` | Time series (columnar, downsampled to ≤600 points) |
| GET | `/vehicles/{vin}/dtcs` · `/freeze-frames` · `/risk-history` · `/diagnoses` | Detail lists |
| POST | `/vehicles/{vin}/diagnose[?wait=1]` | Queue a Gemma diagnosis (`wait=1` blocks until done) |
| GET | `/diagnoses` · `/diagnoses/{id}` | All diagnoses; `{id}` includes the full evidence sent to the model |
| GET | `/alerts` | Warning/critical vehicles and newest codes |
| GET/POST | `/work-orders` | List / create (from a `diagnosis_id`) |
| PATCH | `/work-orders/{id}` | Update `status`, `assignee`, `resolution`, `priority`, `title` |
| GET | `/dtc/{code}` · `/pids` | DTC lookup; PID dictionary |
| POST | `/ml/retrain` | Retrain on `DATA_DIR/training.csv` (or synthetic data) and rescore the fleet |
| POST | `/knowledge/reload` | Re-index `knowledge/` after adding manuals or TSBs |
| GET | `/stream` | **Server-Sent Events**: `reading`, `scores`, `dtc`, `diagnosis`, `work_order` |

### Ingest payload (what the Android app sends)
```json
{
  "device_id": "android-1a2b3c",
  "app_version": "1.0.0",
  "vehicle": {"vin": "2DEMVAN417XFLT001", "name": "Van 0417", "vehicle_type": "van",
              "protocol": "AUTO, ISO 15765-4 (CAN 11/500)"},
  "records": [
    {"id": "6f1c…uuid", "ts": 1796000000000,
     "pids": {"rpm": 762, "speed_kmh": 0, "coolant_c": 91, "ltft_b1_pct": 18.0, "ltft_b2_pct": 16.4,
              "maf_gps": 2.6, "module_voltage_v": 14.12},
     "mil_on": true, "dtc_count": 2,
     "dtcs": {"stored": ["P0171", "P0174"], "pending": [], "permanent": ["P0171"]},
     "freeze_frame": {"dtc": "P0171", "pids": {"rpm": 1850, "coolant_c": 88}}}
  ]
}
```
`GET /api/v1/pids` lists all the canonical PID keys; unknown keys are kept in `readings.extra`.
`dtcs` and `freeze_frame` are optional: send them only on rounds where they were read.

---

## The ML models

| Estimator (oneDAL) | Output |
|---|---|
| `RandomForestClassifier` (150 trees) | P(failure mode): healthy, vacuum_leak, misfire_ignition, cooling_system, charging_system, catalyst, sensor_fault |
| `KMeans` (k=8, healthy data) | Anomaly score = distance to the nearest healthy centroid ÷ 95th-percentile distance |
| `PCA` (2 components) | Fleet signature map |
| `LinearRegression` | Days until running voltage < 13.0 V, coolant > 110 °C or \|fuel trim\| > 25 %, when there is a significant trend |

Risk = 0.65·P(fault) + 0.2·anomaly + 0.15·DTC severity (+ MIL), capped by failure-mode severity.
Levels: `ok` < 0.30 ≤ `watch` < 0.55 ≤ `warning` < 0.75 ≤ `critical`.

**The bootstrap model is trained on synthetic data** that encodes textbook failure signatures
(about 40 % of developing faults carry no DTC yet, so the model learns to flag them before the code
sets). For production, export labelled history (features + confirmed cause from closed work orders)
to `DATA_DIR/training.csv` with the columns listed in `analytics.FEATURES` plus `label`, then call
`POST /api/v1/ml/retrain`.

## Knowledge base (RAG)
Put `.md` or `.txt` files in `api/knowledge/`: OEM manual sections, TSBs and your own repair notes.
They are split on headings, indexed with TF-IDF, and the top `RAG_TOP_K` passages go into every
prompt. The starter files are generic workshop guidance written for this demo.

## Configuration
All settings are environment variables; `.env.example` documents the common ones. The rest are in
`api/app/config.py`: `FEATURE_WINDOW_MIN`, `SCORE_INTERVAL_S`, `ONLINE_TIMEOUT_S`, `AUTO_DIAGNOSE`,
`AUTO_DIAGNOSE_LEVELS`, `DIAGNOSE_COOLDOWN_MIN`, `LLM_*`, `RAG_TOP_K`, `RETENTION_DAYS`,
`RUL_MIN_SPAN_MIN`, `CORS_ORIGINS`, `LOG_LEVEL`, and for the OpenVINO backend `ML_BACKEND`,
`OV_ML_DEVICES`, `OV_BATCH`, `OV_CACHE_DIR`, `RF_TREES`, `RF_MAX_DEPTH`, `LLM_DEVICE`.

## Security notes
* Set `INGEST_API_KEY` and `READ_API_KEY` outside a closed lab network, and put the API behind
  HTTPS (a reverse proxy) before it carries real fleet data. VINs and locations are personal data in
  many jurisdictions.
* The vLLM port (8000) does not need to be exposed beyond the host; remove its `ports:` mapping in production.
* Work orders are drafts: a person approves each one.

## Licence notes
Gemma 2 is provided under Google's **Gemma Terms of Use**, which allow commercial use and fine-tuning,
subject to the Gemma Prohibited Use Policy. Review it before production use.

## Testing status
The API, oneDAL analytics, retrieval, automatic diagnosis queue, SSE stream and the fleet simulator
were run end to end against a mock OpenAI-compatible LLM endpoint (`tools/mock_llm.py`). The Docker
images and the real Gemma 2 9B on vLLM CPU were **not** run in the build environment, so do a full
rehearsal on the Xeon 6 host before the talk. If vLLM rejects a Gemma-specific option on your
hardware, the API keeps working with the rule-based fallback while you adjust the `command:` flags.

## Troubleshooting
| Symptom | Fix |
|---|---|
| `vllm` exits with "Illegal instruction" | The CPU lacks AVX-512; use a Xeon with AVX-512 (Xeon 6 P-cores recommended). |
| `vllm` is OOM-killed | Lower `VLLM_CPU_KVCACHE_SPACE` or `VLLM_MAX_NUM_SEQS`; check `free -g`. |
| 401/403 downloading the model | Accept the Gemma licence on Hugging Face; check `HF_TOKEN`. |
| Diagnoses say "Rule-based fallback" | vLLM is not ready: `docker compose logs vllm`, `curl localhost:8000/v1/models`. |
| Platform page shows "stock scikit-learn" | `scikit-learn-intelex` failed to import; rebuild the API image and check its logs. |
| Android app cannot connect | Phone and server on the same network? Allow port 8080 in the firewall (`sudo ufw allow 8080`). |
