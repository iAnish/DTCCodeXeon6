# Fleet Insight: from DTC codes to actionable insights

Demo applications for the tech talk

> ### From DTC Codes to Actionable Insights for Enterprise Vehicle Health Management with oneAPI
> **Anish Kumar**, Head of AI Practice, Zinier Technologies Pvt Ltd
> **oneAPI DevSummit 2026: Advancing AI, HPC, and Edge with oneAPI**, hosted by the UXL Foundation
> Tuesday **1 December 2026**, 08:00–08:30 PST · virtual
> [Session page](https://uxlfoundation.org/events/oneapi-devsummit-hosted-by-uxl-foundation-2026/#session-from-dtc-codes-to-actionable-insights-for-enterprise-vehicle-health-management-with-oneapi)

A hybrid AI pipeline that turns noisy diagnostic trouble codes (DTCs) and live OBD-II sensor data
into prioritised, plain-English maintenance actions:

```
 ELM327 dongle ─BT─▶ Android app ──HTTP──▶ Intel Xeon 6 (or Core Ultra) server ──▶ Web dashboard
   OBD-II PIDs,       live view,              • oneDAL via Intel® Extension for        fleet status,
   DTCs, freeze       timestamped buffer,       Scikit-learn: risk, failure mode,      drill-down,
   frame, VIN         scheduled sync            anomaly, PCA map, RUL                  AI diagnoses,
                                              • Gemma 2 9B Instruct on vLLM CPU        work orders
                                                (oneDNN + AMX, BF16) with retrieval
```

| Folder | App | README |
|---|---|---|
| [`android-obd-app/`](android-obd-app/) | Android app (Kotlin, Jetpack Compose): ELM327 over Bluetooth, live home screen, local buffer, configurable sync to Xeon 6 or Core Ultra | [README](android-obd-app/README.md) |
| [`xeon6-server/`](xeon6-server/) | Python server in Docker: ingest API, oneDAL analytics with Intel® Extension for Scikit-learn, Gemma 2 9B on `vllm/vllm-openai-cpu:v0.26.0`, REST + SSE; plus a Core Ultra profile, a physics-based real-time OBD-II fleet simulator, a Gemma inference benchmark and a mock LLM | [README](xeon6-server/README.md) |
| [`coreultra-aipc/`](coreultra-aipc/) | **Intel Core Ultra AI PC** edition, in Docker on Ubuntu 24.04 or **natively on Windows 11 (no Docker)**: Gemma 2 9B INT4 on the **GPU** (OpenVINO Model Server), classical-ML inference compiled with OpenVINO for the **NPU**, API on the **CPU**; same API and dashboard; OpenVINO model-conversion guide | [README](coreultra-aipc/README.md) |
| [`fleet-dashboard/`](fleet-dashboard/) | HTML/JS dashboard in an nginx container: fleet status, drill-down, live readings, AI diagnoses, work orders, platform info; ngrok guide for public access | [README](fleet-dashboard/README.md) |

## Quick start (one Intel Xeon 6 host)
```bash
cp xeon6-server/.env.example .env       # set HF_TOKEN (accept the Gemma licence on Hugging Face first)
docker compose up -d --build            # vLLM + API + dashboard
open http://<host>:3000                 # dashboard
python3 xeon6-server/tools/fleet_simulator.py --url http://<host>:8080   # optional: real-time simulated fleet (every 2 s)
```
**On an Intel Core Ultra AI PC (Ubuntu 24.04):** `cd coreultra-aipc && ./scripts/check_host.sh && cp .env.example .env && docker compose up -d --build`.

**On an Intel Core Ultra AI PC (Windows 11, no Docker):** `powershell -ExecutionPolicy Bypass -File coreultra-aipc\windows\setup.ps1 -InstallOvms`, set `$HF_TOKEN` in `coreultra-aipc\windows\config.ps1`, then double-click `coreultra-aipc\windows\start-all.cmd` ([section 10](coreultra-aipc/README.md#10-windows-11-native-install-no-docker-no-ubuntu)).

Then build the Android app in Android Studio, set the server URL in its Settings, and connect the dongle,
or tap **Demo vehicle**.

## Benchmark Gemma 2 9B Instruct
`xeon6-server/tools/llm_benchmark.py` measures TTFT, TPOT, inter-token latency, end-to-end latency,
request and token throughput, goodput and percentiles across concurrency levels, and records CPU and
RAM (system, LLM processes and container) while it runs:
```bash
./xeon6-server/tools/run_llm_benchmark.sh --quick          # Xeon 6 host, vLLM (then without --quick)
PROFILE=coreultra ./xeon6-server/tools/run_llm_benchmark.sh # Core Ultra on Linux, OVMS
powershell -ExecutionPolicy Bypass -File coreultra-aipc\windows\benchmark-llm.ps1   # Core Ultra on Windows 11
```
Details: [Benchmarking Gemma 2 9B Instruct](xeon6-server/README.md#benchmarking-gemma-2-9b-instruct).

## Share the dashboard publicly (ngrok)
On the server: `ngrok config add-authtoken <token>`, edit the password in
`fleet-dashboard/ngrok/basic-auth.yml`, then
`ngrok http 3000 --traffic-policy-file fleet-dashboard/ngrok/basic-auth.yml` and share the HTTPS
address it prints. Install steps, a fixed address for your slides and running it in the background:
[Share the dashboard publicly with ngrok](fleet-dashboard/README.md#share-the-dashboard-publicly-with-ngrok).

## Software used (summary)
| Layer | Software |
|---|---|
| Classical ML | **Intel® Extension for Scikit-learn** (`scikit-learn-intelex`) → **oneDAL**: RandomForest, KMeans, PCA, LinearRegression |
| LLM serving (Xeon 6) | **vLLM CPU** `vllm/vllm-openai-cpu:v0.26.0` · **Gemma 2 9B Instruct** (`google/gemma-2-9b-it`) in BF16 · **oneDNN** kernels on **AMX** |
| LLM serving (Core Ultra) | **OpenVINO™ Model Server** · `OpenVINO/gemma-2-9b-it-int4-ov` (or your own `optimum-cli` INT4 conversion) on the integrated **GPU** |
| Classical ML (Core Ultra) | Trained with oneDAL on the CPU, then compiled with **OpenVINO™** for the **NPU** (random forest rewritten as GEMMs) |
| API | Python 3.12 · Starlette · Uvicorn · Pydantic · SQLite |
| Dashboard | nginx 1.27 · vanilla JavaScript · SVG charts |
| Android | Kotlin 2.1 · Jetpack Compose · Room · WorkManager · DataStore · OkHttp · kotlinx.serialization |
| Packaging | Docker · Docker Compose v2 |

Gemma 2 is subject to Google's Gemma Terms of Use. The vehicle data in the simulator is synthetic.
