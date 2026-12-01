#!/usr/bin/env python3
"""
Inference benchmark for Gemma 2 9B Instruct behind Fleet Insight's OpenAI-compatible endpoint:
  * Intel Xeon 6      : vLLM CPU (AMX / oneDNN)        http://localhost:8000/v1
  * Intel Core Ultra  : OpenVINO Model Server (GPU)     http://localhost:8000/v3

Part of the demo for the talk "From DTC Codes to Actionable Insights for Enterprise Vehicle Health
Management with oneAPI" (Anish Kumar, oneAPI DevSummit 2026, UXL Foundation).

Measures, for each concurrency level (closed loop) or request rate (open loop, Poisson arrivals):
  latency    TTFT (time to first token), TPOT (time per output token after the first),
             ITL (inter-token latency, per streamed chunk), E2E request latency,
             each as mean / median / p90 / p95 / p99 / min / max / std
  throughput requests/s, output tokens/s, input (prefill) tokens/s, total tokens/s,
             per-request decode speed (tokens/s) and prefill speed (prompt tokens / TTFT)
  quality    success rate, goodput (requests/s meeting the TTFT/TPOT SLOs) and SLO attainment
  resources  system CPU % (mean/peak), per-core peak, RAM used (GB, %), swap, load average,
             CPU cores and RSS used by the LLM server processes (vLLM / OVMS), and optionally
             `docker stats` of the LLM container - sampled every --sample-interval seconds

Writes summary.json, summary.csv, requests.csv, resources.csv and report.md (+ PNG charts when
matplotlib is installed) to --out-dir.

Run it ON THE MACHINE THAT RUNS THE MODEL, so the CPU/RAM figures are the server's:
    python3 llm_benchmark.py --base-url http://localhost:8000/v1 --concurrency 1,2,4,8 \
        --docker-container fleet-vllm
    python3 llm_benchmark.py --quick                         # 2-minute smoke test
    python3 llm_benchmark.py --dataset synthetic --input-len 1024 --max-tokens 256 --ignore-eos
    python3 llm_benchmark.py --request-rate 0.5 --num-requests 30     # open loop, 0.5 req/s

Dependencies: Python 3.9+ standard library; psutil for CPU/RAM (Linux works without it through
/proc); matplotlib optional for charts.   pip install -r requirements-bench.txt
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import glob
import http.client
import json
import math
import os
import platform
import random
import re
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

try:
    import psutil  # type: ignore
except ImportError:  # Linux falls back to /proc
    psutil = None

HERE = os.path.dirname(os.path.abspath(__file__))
KNOWLEDGE_DIR = os.path.join(HERE, "..", "api", "knowledge")

# --------------------------------------------------------------------------------------- prompts
SCENARIOS = [
    ("2019 Ford Transit 350 van, 3.5L V6 petrol, 148,300 km", ["P0171", "P0174"],
     "System too lean (banks 1 and 2)", "LTFT +18% idle / +6% at 2500 rpm, MAF 2.1 g/s at idle, STFT +9%",
     "vacuum_leak 0.71"),
    ("2017 Toyota Corolla taxi, 1.8L petrol, 312,000 km", ["P0300", "P0302"],
     "Random misfire, cylinder 2 misfire", "RPM unstable at idle (±90 rpm), misfire counter cyl 2 = 41/1000",
     "misfire_ignition 0.64"),
    ("2020 Volvo FH 500 truck, 13L diesel, 610,000 km", ["P2463", "P244A"],
     "DPF soot accumulation, DPF differential pressure too low", "DPF dP 28 kPa at 1400 rpm, EGT 420 °C",
     "dpf_clogging 0.58"),
    ("2018 Mercedes Sprinter bus, 2.1L diesel, 402,000 km", ["P0128"],
     "Coolant thermostat below regulating temperature", "Coolant 71 °C after 25 min at 80 km/h, ambient 28 °C",
     "cooling_system 0.62"),
    ("2016 Honda City cab, 1.5L petrol, 288,000 km", ["P0420"],
     "Catalyst efficiency below threshold bank 1", "Downstream O2 switching 0.1-0.8 V, upstream normal",
     "catalyst_degraded 0.55"),
    ("2021 Tata Ace delivery truck, 0.7L diesel, 96,000 km", ["P0562", "U0100"],
     "System voltage low; lost communication with ECM", "Battery 11.6 V at idle, 12.1 V at 2000 rpm",
     "charging_system 0.69"),
]


def _knowledge_snippets() -> list[str]:
    out = []
    for path in sorted(glob.glob(os.path.join(KNOWLEDGE_DIR, "*.md"))):
        if os.path.basename(path).lower() == "readme.md":
            continue
        with open(path, encoding="utf-8") as f:
            text = f.read()
        out.extend(p.strip() for p in re.split(r"\n(?=#)", text) if len(p.strip()) > 200)
    return out or ["Lean condition: check for vacuum leaks downstream of the MAF sensor, PCV hoses, "
                   "intake gaskets and brake booster lines. Confirm with a smoke test. " * 6]


def dtc_prompt(i: int, rng: random.Random, snippets: list[str]) -> str:
    """A prompt shaped like the API's diagnosis prompt: evidence + retrieved manual text + JSON schema."""
    veh, codes, desc, pids, ml = SCENARIOS[i % len(SCENARIOS)]
    ctx = "\n\n".join(rng.sample(snippets, k=min(2, len(snippets))))
    return (
        "You are an automotive diagnostic assistant for a fleet maintenance team. Use ONLY the evidence "
        "below. Answer as JSON with keys summary, urgency, safe_to_drive, root_causes[cause, likelihood, "
        "evidence], recommended_actions[step, who], parts_likely, estimated_labor_hours, driver_message, "
        "citations.\n\n"
        f"VEHICLE: {veh} (unit {1000 + i})\n"
        f"ACTIVE DTCs: {', '.join(f'DTC:{c}' for c in codes)} - {desc}\n"
        f"LIVE DATA (last 30 min): {pids}\n"
        f"FREEZE FRAME: load 34%, coolant 88 °C, speed 0 km/h, rpm 760\n"
        f"ML SIGNALS: failure_mode {ml}; anomaly score {rng.uniform(1.5, 4.0):.2f}; health {rng.randint(35, 70)}/100\n\n"
        f"REPAIR KNOWLEDGE (retrieved):\n{ctx}\n\n"
        "Give the most likely root causes in order, the checks a technician should do first, and a one-line "
        "message for the driver."
    )


def synthetic_prompt(i: int, input_len: int, snippets: list[str]) -> str:
    """About input_len tokens (≈4 characters per token for English text with Gemma's tokenizer)."""
    base = "\n".join(snippets)
    need = max(16, input_len) * 4
    text = (base * (need // max(1, len(base)) + 1))
    start = (i * 997) % max(1, len(base))
    body = (text[start:] + text)[:need]
    return f"Request {i}. Summarise the key diagnostic checks in the following notes.\n\n{body}"


def load_prompts(args) -> list[str]:
    rng = random.Random(args.seed)
    if args.prompts_file:
        prompts = []
        with open(args.prompts_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                if line.startswith("{"):
                    obj = json.loads(line)
                    prompts.append(obj.get("prompt") or obj.get("text") or obj["messages"][-1]["content"])
                else:
                    prompts.append(line)
        return prompts
    snippets = _knowledge_snippets()
    if args.dataset == "synthetic":
        return [synthetic_prompt(i, args.input_len, snippets) for i in range(64)]
    return [dtc_prompt(i, rng, snippets) for i in range(64)]


# ------------------------------------------------------------------------------- statistics helpers
def pct(values: list[float], q: float):
    if not values:
        return None
    v = sorted(values)
    k = (len(v) - 1) * q / 100
    f, c = math.floor(k), math.ceil(k)
    return v[f] if f == c else v[f] + (v[c] - v[f]) * (k - f)


def dist(values: list[float]) -> dict:
    values = [x for x in values if x is not None]
    if not values:
        return {k: None for k in ("mean", "median", "p90", "p95", "p99", "min", "max", "std", "n")}
    return {"mean": statistics.fmean(values), "median": pct(values, 50), "p90": pct(values, 90),
            "p95": pct(values, 95), "p99": pct(values, 99), "min": min(values), "max": max(values),
            "std": statistics.pstdev(values) if len(values) > 1 else 0.0, "n": len(values)}


def r(x, nd=1):
    return None if x is None else round(x, nd)


# ------------------------------------------------------------------------------- resource monitor
_UNITS = {"b": 1, "kb": 1e3, "kib": 1024, "mb": 1e6, "mib": 1024 ** 2, "gb": 1e9, "gib": 1024 ** 3,
          "tb": 1e12, "tib": 1024 ** 4}


def _bytes(s: str) -> float:
    m = re.match(r"\s*([\d.]+)\s*([a-zA-Z]+)", s)
    return float(m.group(1)) * _UNITS.get(m.group(2).lower(), 1) if m else 0.0


class ProcCpu:
    """System CPU % from /proc/stat when psutil is missing (Linux)."""

    def __init__(self):
        self.prev = self._read()

    @staticmethod
    def _read():
        with open("/proc/stat") as f:
            rows = [l.split() for l in f if l.startswith("cpu")]
        return [(sum(map(int, r_[1:])), int(r_[4]) + int(r_[5])) for r_ in rows]  # (total, idle+iowait)

    def sample(self):
        cur = self._read()
        res = []
        for (t0, i0), (t1, i1) in zip(self.prev, cur):
            dt_, di = t1 - t0, i1 - i0
            res.append(100.0 * (1 - di / dt_) if dt_ > 0 else 0.0)
        self.prev = cur
        return res[0], res[1:]


_NOT_LLM = {"docker", "docker.exe", "sudo", "bash", "sh", "zsh", "timeout", "tee", "tail", "grep", "less",
            "powershell.exe", "pwsh", "pwsh.exe", "cmd.exe", "conhost.exe", "curl", "curl.exe"}


class ResourceMonitor(threading.Thread):
    def __init__(self, interval: float, proc_match: list[str], containers: list[str]):
        super().__init__(daemon=True)
        self.interval, self.match, self.containers = interval, [m.lower() for m in proc_match if m], containers
        self.samples: list[dict] = []
        self.label = "idle"
        self.stop_evt = threading.Event()
        self.t0 = time.time()
        self._procs: dict[int, object] = {}
        self._docker: dict = {}
        self._fallback = None if psutil else (ProcCpu() if os.path.exists("/proc/stat") else None)
        self.available = bool(psutil or self._fallback)
        if containers and shutil.which("docker"):
            threading.Thread(target=self._docker_loop, daemon=True).start()
        elif containers:
            print("! docker not found: --docker-container ignored")

    # -- LLM server processes (vLLM / OVMS) --------------------------------------------------------
    def _matching(self):
        if not psutil or not self.match:
            return []
        alive = []
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                name = (p.info["name"] or "").lower()
                hay = name + " " + " ".join(p.info["cmdline"] or []).lower()
                # skip shells / docker CLI / this benchmark, whose command lines can contain "vllm"
                if name in _NOT_LLM or "llm_benchmark" in hay:
                    continue
                if p.pid != os.getpid() and any(m in hay for m in self.match):
                    if p.pid not in self._procs:
                        p.cpu_percent(None)          # prime the counter
                        self._procs[p.pid] = p
                    alive.append(self._procs[p.pid])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return alive

    def _docker_loop(self):
        while not self.stop_evt.is_set():
            try:
                out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{json .}}", *self.containers],
                                     capture_output=True, text=True, timeout=15).stdout
                cpu = mem = 0.0
                for line in out.splitlines():
                    o = json.loads(line)
                    cpu += float(o.get("CPUPerc", "0%").rstrip("%") or 0)
                    mem += _bytes(o.get("MemUsage", "0B / 0B").split("/")[0])
                self._docker = {"container_cpu_pct": cpu, "container_mem_gb": mem / 1024 ** 3}
            except Exception as exc:  # noqa: BLE001
                self._docker = {"container_error": str(exc)[:80]}
            self.stop_evt.wait(max(1.0, self.interval))

    def _sample(self) -> dict:
        s = {"t": round(time.time() - self.t0, 2), "label": self.label}
        if psutil:
            per = psutil.cpu_percent(None, percpu=True)
            s["cpu_pct"] = sum(per) / len(per) if per else None
            s["cpu_core_max_pct"] = max(per) if per else None
            vm, sw = psutil.virtual_memory(), psutil.swap_memory()
            s.update(ram_used_gb=(vm.total - vm.available) / 1024 ** 3, ram_pct=vm.percent,
                     swap_used_gb=sw.used / 1024 ** 3)
            procs = self._matching()
            if procs:
                cpu = rss = 0.0
                for p in procs:
                    try:
                        cpu += p.cpu_percent(None)
                        rss += p.memory_info().rss
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        self._procs.pop(p.pid, None)
                s.update(llm_proc_cores=cpu / 100, llm_proc_rss_gb=rss / 1024 ** 3, llm_proc_count=len(procs))
        elif self._fallback:
            tot, per = self._fallback.sample()
            s["cpu_pct"], s["cpu_core_max_pct"] = tot, (max(per) if per else None)
            mem = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    mem[k] = int(v.split()[0]) * 1024
            s.update(ram_used_gb=(mem["MemTotal"] - mem.get("MemAvailable", 0)) / 1024 ** 3,
                     ram_pct=100 * (1 - mem.get("MemAvailable", 0) / mem["MemTotal"]),
                     swap_used_gb=(mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) / 1024 ** 3)
        try:
            s["load1"] = os.getloadavg()[0]
        except (OSError, AttributeError):
            pass
        s.update(self._docker)
        return s

    def run(self):
        if psutil:
            psutil.cpu_percent(None, percpu=True)
        while not self.stop_evt.wait(self.interval):
            try:
                self.samples.append(self._sample())
            except Exception as exc:  # noqa: BLE001
                self.samples.append({"t": round(time.time() - self.t0, 2), "label": self.label, "error": str(exc)})

    def stop(self):
        self.stop_evt.set()

    def summary(self, label: str) -> dict:
        rows = [s for s in self.samples if s.get("label") == label]
        out = {"samples": len(rows)}

        def agg(key, how=("mean", "max")):
            vals = [s[key] for s in rows if s.get(key) is not None]
            if vals:
                if "mean" in how:
                    out[f"{key}_mean"] = statistics.fmean(vals)
                if "max" in how:
                    out[f"{key}_max"] = max(vals)

        for k in ("cpu_pct", "ram_used_gb", "ram_pct", "llm_proc_cores", "llm_proc_rss_gb",
                  "container_cpu_pct", "container_mem_gb", "load1", "swap_used_gb"):
            agg(k)
        agg("cpu_core_max_pct", ("max",))
        return out


# ----------------------------------------------------------------------------------- HTTP client
class Client:
    def __init__(self, args):
        self.args = args
        self.url = urllib.parse.urlparse(args.base_url.rstrip("/"))
        self.path = self.url.path + "/chat/completions"
        self.use_usage = not args.no_usage
        self.use_ignore_eos = args.ignore_eos

    def _conn(self):
        cls = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
        return cls(self.url.hostname, self.url.port or (443 if self.url.scheme == "https" else 80),
                   timeout=self.args.timeout)

    def payload(self, prompt: str) -> dict:
        body = {"model": self.args.model, "messages": [{"role": "user", "content": prompt}],
                "max_tokens": self.args.max_tokens, "temperature": self.args.temperature, "stream": True}
        if self.use_usage:
            body["stream_options"] = {"include_usage": True}
        if self.use_ignore_eos:
            body["ignore_eos"] = True
        return body

    def request(self, prompt: str, idx: int) -> dict:
        rec = {"id": idx, "ok": False, "error": "", "start": time.time(), "prompt_chars": len(prompt),
               "prompt_tokens": None, "output_tokens": None, "tokens_source": "usage", "chunks": 0,
               "ttft_ms": None, "tpot_ms": None, "e2e_ms": None, "itl_ms": [], "finish_reason": None}
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self.args.api_key:
            headers["Authorization"] = f"Bearer {self.args.api_key}"
        conn = self._conn()
        times: list[float] = []
        usage = None
        t0 = time.perf_counter()
        try:
            conn.request("POST", self.path, body=json.dumps(self.payload(prompt)), headers=headers)
            resp = conn.getresponse()
            if resp.status != 200:
                rec["error"] = f"HTTP {resp.status}: {resp.read()[:300].decode(errors='replace')}"
                rec["status"] = resp.status
                return rec
            while True:
                line = resp.readline()
                if not line:
                    break
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                if obj.get("error"):
                    rec["error"] = str(obj["error"])[:300]
                    return rec
                if obj.get("usage"):
                    usage = obj["usage"]
                for ch in obj.get("choices") or []:
                    delta = ch.get("delta") or {}
                    piece = delta.get("content") or delta.get("reasoning_content") or ch.get("text")
                    if piece:
                        times.append(time.perf_counter())
                    if ch.get("finish_reason"):
                        rec["finish_reason"] = ch["finish_reason"]
        except Exception as exc:  # noqa: BLE001
            rec["error"] = f"{type(exc).__name__}: {exc}"
            return rec
        finally:
            conn.close()
        t_end = time.perf_counter()
        if not times:
            rec["error"] = "no tokens streamed"
            return rec
        rec["chunks"] = len(times)
        rec["ttft_ms"] = (times[0] - t0) * 1000
        rec["e2e_ms"] = (t_end - t0) * 1000
        rec["itl_ms"] = [(b - a) * 1000 for a, b in zip(times, times[1:])]
        if usage and usage.get("completion_tokens"):
            rec["output_tokens"] = usage["completion_tokens"]
            rec["prompt_tokens"] = usage.get("prompt_tokens")
        else:
            rec["output_tokens"], rec["tokens_source"] = len(times), "chunks"
        if rec["output_tokens"] > 1:
            rec["tpot_ms"] = (times[-1] - times[0]) * 1000 / (rec["output_tokens"] - 1)
        decode_s = (times[-1] - times[0])
        rec["decode_tok_s"] = (rec["output_tokens"] - 1) / decode_s if decode_s > 0 else None
        if rec["prompt_tokens"]:
            rec["prefill_tok_s"] = rec["prompt_tokens"] / (rec["ttft_ms"] / 1000)
        rec["ok"] = True
        return rec


# ------------------------------------------------------------------------------------ benchmark
def get_json(url: str, key: str = "", timeout=5):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"} if key else {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def host_info() -> dict:
    info = {"hostname": platform.node(), "os": platform.platform(), "python": platform.python_version(),
            "logical_cpus": os.cpu_count(), "cpu": platform.processor() or platform.machine()}
    try:
        with open("/proc/cpuinfo") as f:
            txt = f.read()
        m = re.search(r"model name\s*:\s*(.+)", txt)
        info["cpu"] = m.group(1).strip() if m else info["cpu"]
        flags = set((re.search(r"flags\s*:\s*(.+)", txt) or [None, ""])[1].split())
        info["isa"] = [f for f in ("avx2", "avx512f", "avx512_bf16", "avx512_vnni", "avx_vnni", "amx_tile",
                                   "amx_bf16", "amx_int8", "amx_fp16") if f in flags]
        info["sockets"] = len(set(re.findall(r"physical id\s*:\s*(\d+)", txt))) or None
    except OSError:
        pass
    if psutil:
        info["ram_gb"] = round(psutil.virtual_memory().total / 1024 ** 3, 1)
        info["physical_cores"] = psutil.cpu_count(logical=False)
    return info


def summarise(level: str, recs: list[dict], wall_s: float, args, mon: ResourceMonitor | None) -> dict:
    ok = [x for x in recs if x["ok"]]
    out_tok = sum(x["output_tokens"] or 0 for x in ok)
    in_tok = sum(x["prompt_tokens"] or 0 for x in ok)
    in_known = all(x["prompt_tokens"] for x in ok) and ok
    slo_ok = [x for x in ok if (args.slo_ttft_ms is None or x["ttft_ms"] <= args.slo_ttft_ms)
              and (args.slo_tpot_ms is None or (x["tpot_ms"] or 0) <= args.slo_tpot_ms)]
    res = {
        "level": level, "requests": len(recs), "successful": len(ok), "failed": len(recs) - len(ok),
        "duration_s": wall_s,
        "request_throughput_rps": len(ok) / wall_s if wall_s else None,
        "input_tokens": in_tok if in_known else None, "output_tokens": out_tok,
        "input_tok_s": in_tok / wall_s if (in_known and wall_s) else None,
        "output_tok_s": out_tok / wall_s if wall_s else None,
        "total_tok_s": (in_tok + out_tok) / wall_s if (in_known and wall_s) else None,
        "ttft_ms": dist([x["ttft_ms"] for x in ok]),
        "tpot_ms": dist([x["tpot_ms"] for x in ok]),
        "itl_ms": dist([v for x in ok for v in x["itl_ms"]]),
        "e2e_ms": dist([x["e2e_ms"] for x in ok]),
        "decode_tok_s_per_request": dist([x.get("decode_tok_s") for x in ok]),
        "prefill_tok_s_per_request": dist([x.get("prefill_tok_s") for x in ok]),
        "input_len": dist([x["prompt_tokens"] for x in ok]),
        "output_len": dist([x["output_tokens"] for x in ok]),
        "goodput_rps": len(slo_ok) / wall_s if wall_s else None,
        "slo_attainment_pct": 100 * len(slo_ok) / len(ok) if ok else None,
        "tokens_source": sorted({x["tokens_source"] for x in ok}),
        "errors": sorted({x["error"][:120] for x in recs if x["error"]})[:5],
    }
    if mon and mon.available:
        res["resources"] = mon.summary(level)
    return res


def run_level(client: Client, prompts: list[str], level: str, concurrency: int, n: int, rate: float | None,
              mon: ResourceMonitor | None, offset: int) -> tuple[list[dict], float]:
    if mon:
        mon.label = level
    recs: list[dict] = []
    lock = threading.Lock()

    def task(i):
        rec = client.request(prompts[(offset + i) % len(prompts)], offset + i)
        rec["level"] = level
        with lock:
            recs.append(rec)
            done = len(recs)
        if done % max(1, math.ceil(n / 5)) == 0 or done == n:
            print(f"    {done}/{n} done", flush=True)

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        if rate:
            rng = random.Random(offset)
            for i in range(n):
                pool.submit(task, i)
                time.sleep(rng.expovariate(rate))
        else:
            for i in range(n):
                pool.submit(task, i)
    wall = time.perf_counter() - t0
    if mon:
        mon.label = "between"
    return recs, wall


# --------------------------------------------------------------------------------------- output
def fmt(x, nd=0):
    return "–" if x is None else f"{x:,.{nd}f}"


def print_table(levels: list[dict]):
    hdr = (f"{'level':<10}{'ok/req':>8}{'req/s':>8}{'out tok/s':>11}{'tot tok/s':>11}"
           f"{'TTFT p50':>10}{'TTFT p99':>10}{'TPOT p50':>10}{'TPOT p99':>10}{'ITL p50':>9}"
           f"{'E2E p50 s':>10}{'E2E p99 s':>10}{'CPU% avg':>9}{'CPU% max':>9}{'RAM GB':>8}{'LLM cores':>10}")
    print("\n" + hdr + "\n" + "-" * len(hdr))
    for L in levels:
        R = L.get("resources", {})
        print(f"{L['level']:<10}{L['successful']:>4}/{L['requests']:<3}{fmt(L['request_throughput_rps'], 2):>8}"
              f"{fmt(L['output_tok_s'], 1):>11}{fmt(L['total_tok_s'], 1):>11}"
              f"{fmt(L['ttft_ms']['median']):>10}{fmt(L['ttft_ms']['p99']):>10}"
              f"{fmt(L['tpot_ms']['median'], 1):>10}{fmt(L['tpot_ms']['p99'], 1):>10}{fmt(L['itl_ms']['median'], 1):>9}"
              f"{fmt((L['e2e_ms']['median'] or 0) / 1000, 2):>10}{fmt((L['e2e_ms']['p99'] or 0) / 1000, 2):>10}"
              f"{fmt(R.get('cpu_pct_mean'), 1):>9}{fmt(R.get('cpu_pct_max'), 1):>9}{fmt(R.get('ram_used_gb_max'), 1):>8}"
              f"{fmt(R.get('llm_proc_cores_mean'), 1):>10}")
    print("TTFT/TPOT/ITL in ms. RAM GB = peak system RAM in use. LLM cores = CPU cores busy in the LLM server processes.")


FLAT_KEYS = [("ttft_ms", "TTFT ms"), ("tpot_ms", "TPOT ms"), ("itl_ms", "ITL ms"), ("e2e_ms", "E2E ms"),
             ("decode_tok_s_per_request", "decode tok/s/req"), ("prefill_tok_s_per_request", "prefill tok/s/req")]


def flat(L: dict) -> dict:
    row = {k: L[k] for k in ("level", "requests", "successful", "failed", "duration_s", "request_throughput_rps",
                             "input_tokens", "output_tokens", "input_tok_s", "output_tok_s", "total_tok_s",
                             "goodput_rps", "slo_attainment_pct")}
    for key, _ in FLAT_KEYS:
        for s in ("mean", "median", "p90", "p95", "p99", "min", "max", "std"):
            row[f"{key}_{s}"] = L[key][s]
    row["input_len_mean"], row["output_len_mean"] = L["input_len"]["mean"], L["output_len"]["mean"]
    for k, v in (L.get("resources") or {}).items():
        row[f"res_{k}"] = v
    return row


def write_report(out: str, result: dict):
    os.makedirs(out, exist_ok=True)
    levels = result["levels"]
    with open(os.path.join(out, "summary.json"), "w") as f:
        json.dump(result, f, indent=2, default=str)
    rows = [flat(L) for L in levels]
    keys = list(dict.fromkeys(k for row in rows for k in row))
    with open(os.path.join(out, "summary.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    with open(os.path.join(out, "requests.csv"), "w", newline="") as f:
        cols = ["level", "id", "ok", "error", "start", "prompt_chars", "prompt_tokens", "output_tokens", "tokens_source",
                "chunks", "ttft_ms", "tpot_ms", "e2e_ms", "decode_tok_s", "prefill_tok_s", "finish_reason"]
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(result["requests"])
    if result["resources"]:
        keys = list(dict.fromkeys(k for s in result["resources"] for k in s))
        with open(os.path.join(out, "resources.csv"), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(result["resources"])

    cfg, env = result["config"], result["environment"]
    md = [f"# Gemma 2 9B Instruct inference benchmark", "",
          f"*{result['started']}* · endpoint `{cfg['base_url']}` · model `{cfg['model']}`"
          f" · server `{env.get('server_version') or '–'}`", "",
          f"Host: {env['host'].get('cpu')} · {env['host'].get('logical_cpus')} logical CPUs"
          f" · {env['host'].get('ram_gb', '–')} GB RAM · ISA {', '.join(env['host'].get('isa', [])) or '–'}", "",
          f"Workload: `{cfg['dataset']}` prompts, max_tokens {cfg['max_tokens']}, ignore_eos {cfg['ignore_eos']},"
          f" temperature {cfg['temperature']}, warm-up {cfg['warmup']} requests."
          + (f" SLOs: TTFT ≤ {cfg['slo_ttft_ms']} ms, TPOT ≤ {cfg['slo_tpot_ms']} ms." if cfg['slo_ttft_ms'] or cfg['slo_tpot_ms'] else ""),
          "", "## Throughput", "",
          "| Level | OK / req | Req/s | Output tok/s | Input tok/s | Total tok/s | Goodput req/s | Mean in → out tokens |",
          "|---|---|---|---|---|---|---|---|"]
    for L in levels:
        md.append(f"| {L['level']} | {L['successful']}/{L['requests']} | {fmt(L['request_throughput_rps'], 3)} | "
                  f"{fmt(L['output_tok_s'], 1)} | {fmt(L['input_tok_s'], 1)} | {fmt(L['total_tok_s'], 1)} | "
                  f"{fmt(L['goodput_rps'], 3)} | {fmt(L['input_len']['mean'])} → {fmt(L['output_len']['mean'])} |")
    md += ["", "## Latency (ms)", "",
           "| Level | TTFT mean | TTFT p50 | TTFT p90 | TTFT p99 | TPOT mean | TPOT p50 | TPOT p99 | ITL p50 | ITL p99 | E2E p50 | E2E p99 | Decode tok/s/req |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for L in levels:
        t, p, i, e = L["ttft_ms"], L["tpot_ms"], L["itl_ms"], L["e2e_ms"]
        md.append(f"| {L['level']} | {fmt(t['mean'])} | {fmt(t['median'])} | {fmt(t['p90'])} | {fmt(t['p99'])} | "
                  f"{fmt(p['mean'], 1)} | {fmt(p['median'], 1)} | {fmt(p['p99'], 1)} | {fmt(i['median'], 1)} | "
                  f"{fmt(i['p99'], 1)} | {fmt(e['median'])} | {fmt(e['p99'])} | {fmt(L['decode_tok_s_per_request']['median'], 1)} |")
    if any(L.get("resources") for L in levels):
        b = result.get("baseline") or {}
        md += ["", "## CPU and memory (sampled every %.1f s)" % cfg["sample_interval"], "",
               f"Idle baseline: CPU {fmt(b.get('cpu_pct_mean'), 1)} %, RAM {fmt(b.get('ram_used_gb_mean'), 1)} GB"
               f", LLM processes {fmt(b.get('llm_proc_rss_gb_max'), 1)} GB RSS.", "",
               "| Level | CPU % mean | CPU % peak | Busiest core peak % | RAM used GB mean | RAM peak GB | RAM peak % | LLM cores mean | LLM cores peak | LLM RSS peak GB | Container CPU % mean | Container mem peak GB | Load avg peak |",
               "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for L in levels:
            R = L.get("resources", {})
            md.append(f"| {L['level']} | {fmt(R.get('cpu_pct_mean'), 1)} | {fmt(R.get('cpu_pct_max'), 1)} | "
                      f"{fmt(R.get('cpu_core_max_pct_max'), 0)} | {fmt(R.get('ram_used_gb_mean'), 1)} | {fmt(R.get('ram_used_gb_max'), 1)} | "
                      f"{fmt(R.get('ram_pct_max'), 1)} | {fmt(R.get('llm_proc_cores_mean'), 1)} | {fmt(R.get('llm_proc_cores_max'), 1)} | "
                      f"{fmt(R.get('llm_proc_rss_gb_max'), 1)} | {fmt(R.get('container_cpu_pct_mean'), 0)} | "
                      f"{fmt(R.get('container_mem_gb_max'), 1)} | {fmt(R.get('load1_max'), 1)} |")
    errs = [e for L in levels for e in L["errors"]]
    if errs:
        md += ["", "## Errors", ""] + [f"* `{e}`" for e in sorted(set(errs))]
    md += ["", "## Metric definitions", "",
           "* **TTFT**: time from sending the request to the first streamed token (queueing + prefill).",
           "* **TPOT**: (last token time − first token time) / (output tokens − 1); the decode speed one user sees.",
           "* **ITL**: time between consecutive streamed chunks (one token per chunk on vLLM; OVMS may group tokens).",
           "* **E2E**: request sent → last token received.",
           "* **Output tok/s**: all output tokens of the level / wall time of the level (server throughput).",
           "* **Goodput**: successful requests per second that met the TTFT and TPOT SLOs.",
           "* **LLM cores**: CPU time of the vLLM/OVMS processes, in cores (400 % = 4 cores).",
           f"* Token counts in this run: {', '.join(sorted({s for L in levels for s in L['tokens_source']})) or '–'}"
           " (`usage` = exact Gemma tokens reported by the server; `chunks` = number of streamed chunks, an"
           " approximation used when the server sends no usage).", "",
           "Generated by `xeon6-server/tools/llm_benchmark.py` (Fleet Insight, oneAPI DevSummit 2026)."]
    with open(os.path.join(out, "report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")
    plots(out, result)


def plots(out: str, result: dict):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return
    levels = result["levels"]
    x = [L["level"] for L in levels]
    fig, ax = plt.subplots(1, 3, figsize=(15, 4))
    ax[0].plot(x, [L["output_tok_s"] or 0 for L in levels], marker="o", label="output tok/s")
    ax[0].set_title("Throughput")
    ax[0].set_xlabel("level")
    ax[0].legend()
    for key, lab in (("median", "p50"), ("p99", "p99")):
        ax[1].plot(x, [L["ttft_ms"][key] or 0 for L in levels], marker="o", label=f"TTFT {lab}")
        ax[2].plot(x, [L["tpot_ms"][key] or 0 for L in levels], marker="o", label=f"TPOT {lab}")
    ax[1].set_title("Time to first token (ms)")
    ax[2].set_title("Time per output token (ms)")
    for a in ax[1:]:
        a.set_xlabel("level")
        a.legend()
    for a in ax:
        a.set_ylim(bottom=0)
    fig.suptitle("Gemma 2 9B Instruct")
    fig.tight_layout()
    fig.savefig(os.path.join(out, "latency_throughput.png"), dpi=120)
    plt.close(fig)
    res = [s for s in result["resources"] if s.get("cpu_pct") is not None]
    if res:
        fig, ax1 = plt.subplots(figsize=(12, 4))
        t = [s["t"] for s in res]
        ax1.plot(t, [s["cpu_pct"] for s in res], label="system CPU %", color="tab:blue")
        ax1.set_ylabel("CPU %")
        ax1.set_xlabel("seconds")
        ax2 = ax1.twinx()
        ax2.plot(t, [s.get("ram_used_gb") for s in res], label="RAM used GB", color="tab:orange")
        ax2.set_ylabel("RAM GB")
        ax2.set_ylim(0, max(s.get("ram_used_gb") or 0 for s in res) * 1.15 + 0.1)
        last = None
        for s in res:
            if s["label"] != last and s["label"] not in ("between", "idle"):
                ax1.axvline(s["t"], color="grey", lw=0.6, ls="--")
                ax1.text(s["t"], 100, s["label"], fontsize=7, rotation=90, va="top")
            last = s["label"]
        ax1.set_ylim(0, 105)
        fig.legend(loc="upper right")
        fig.suptitle("CPU and RAM during the benchmark")
        fig.tight_layout()
        fig.savefig(os.path.join(out, "resources.png"), dpi=120)
        plt.close(fig)


# ----------------------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Gemma 2 9B Instruct inference benchmark (OpenAI-compatible endpoint)",
                                 formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("--base-url", default=os.getenv("LLM_BASE_URL", "http://localhost:8000/v1"),
                    help="vLLM: http://host:8000/v1 · OVMS: http://host:8000/v3")
    ap.add_argument("--model", default=os.getenv("LLM_MODEL", "gemma-2-9b-it"))
    ap.add_argument("--api-key", default=os.getenv("LLM_API_KEY", ""))
    ap.add_argument("--dataset", choices=["dtc", "synthetic"], default="dtc",
                    help="dtc: diagnosis prompts like the API's (~700-1000 tokens); synthetic: --input-len tokens")
    ap.add_argument("--prompts-file", help="txt (one prompt per line) or jsonl with 'prompt' / 'messages'")
    ap.add_argument("--input-len", type=int, default=1024, help="approx. prompt tokens for --dataset synthetic")
    ap.add_argument("--max-tokens", type=int, default=256, help="max output tokens per request")
    ap.add_argument("--ignore-eos", action="store_true", help="always generate max-tokens (fixed output length)")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--concurrency", default="1,2,4,8", help="comma-separated concurrency levels (closed loop)")
    ap.add_argument("--num-requests", type=int, default=0, help="requests per level (default: max(8, 4 x concurrency))")
    ap.add_argument("--request-rate", type=float, default=0, help="open loop: Poisson arrivals at this req/s "
                                                                    "(uses the highest --concurrency as the cap)")
    ap.add_argument("--warmup", type=int, default=2, help="warm-up requests (not measured)")
    ap.add_argument("--slo-ttft-ms", type=float, help="goodput SLO for TTFT, e.g. 2000")
    ap.add_argument("--slo-tpot-ms", type=float, help="goodput SLO for TPOT, e.g. 150")
    ap.add_argument("--timeout", type=float, default=600, help="per-request timeout, seconds")
    ap.add_argument("--no-usage", action="store_true", help="don't send stream_options.include_usage")
    ap.add_argument("--sample-interval", type=float, default=0.5, help="CPU/RAM sampling period, seconds")
    ap.add_argument("--idle-seconds", type=float, default=3, help="idle baseline sampling before the run")
    ap.add_argument("--proc-match", default="vllm,ovms", help="LLM server process names/cmdline to track ('' = off)")
    ap.add_argument("--docker-container", default="", help="also record `docker stats` of these containers (comma)")
    ap.add_argument("--no-monitor", action="store_true", help="don't sample CPU/RAM (e.g. benchmarking a remote server)")
    ap.add_argument("--out-dir", default="", help="default: bench_results/gemma_<timestamp>")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--quick", action="store_true", help="smoke test: concurrency 1,2 · 4 requests · 64 tokens")
    args = ap.parse_args()
    if args.quick:
        args.concurrency, args.num_requests, args.max_tokens, args.warmup = "1,2", 4, 64, 1

    levels_c = [int(c) for c in str(args.concurrency).split(",") if c.strip()]
    started = dt.datetime.now().astimezone()
    out = args.out_dir or os.path.join("bench_results", f"gemma_{started:%Y%m%d_%H%M%S}")
    base = args.base_url.rstrip("/")

    print(f"Gemma 2 9B benchmark → {base}  (model '{args.model}')")
    server = {}
    try:
        server["models"] = [m.get("id") for m in get_json(base + "/models", args.api_key).get("data", [])]
    except Exception as exc:  # noqa: BLE001
        server["models_error"] = str(exc)[:200]
    try:
        root = base.rsplit("/", 1)[0]
        server["server_version"] = get_json(root + "/version").get("version")
    except Exception:  # noqa: BLE001
        pass
    print(f"  served models: {server.get('models') or server.get('models_error')}")
    if server.get("models") and args.model not in server["models"]:
        print(f"! model '{args.model}' not in {server['models']}; pass --model")

    prompts = load_prompts(args)
    client = Client(args)

    # Warm-up, and graceful fallback for servers that reject optional fields
    print(f"  warm-up ({args.warmup} request{'s' if args.warmup != 1 else ''}) …", flush=True)
    for i in range(max(1, args.warmup)):
        rec = client.request(prompts[i % len(prompts)], -1 - i)
        if not rec["ok"] and rec.get("status") == 400 and (client.use_usage or client.use_ignore_eos):
            print(f"! server rejected optional fields ({rec['error'][:120]}); retrying without "
                  "stream_options / ignore_eos")
            client.use_usage = client.use_ignore_eos = False
            rec = client.request(prompts[i % len(prompts)], -1 - i)
        if not rec["ok"]:
            sys.exit(f"Warm-up failed: {rec['error']}\nIs the model loaded? Try: curl {base}/models")
        print(f"    TTFT {rec['ttft_ms']:.0f} ms · {rec['output_tokens']} tokens in {rec['e2e_ms'] / 1000:.1f} s")

    mon = None
    if not args.no_monitor:
        mon = ResourceMonitor(args.sample_interval, args.proc_match.split(","),
                              [c for c in args.docker_container.split(",") if c])
        if mon.available:
            mon.start()
            if not psutil:
                print("  (psutil not installed: system CPU/RAM from /proc; LLM-process figures need psutil)")
            time.sleep(args.idle_seconds)
        else:
            print("! CPU/RAM monitoring needs psutil on this OS: pip install psutil")
            mon = None
    baseline = mon.summary("idle") if mon else None

    results, all_recs = [], []
    interrupted = False

    def on_sigint(*_):
        nonlocal interrupted
        interrupted = True
        print("\n! Ctrl+C: finishing the current level, then writing results")

    signal.signal(signal.SIGINT, on_sigint)
    offset = 0
    for c in levels_c:
        if interrupted:
            break
        n = args.num_requests or max(8, 4 * c)
        label = f"rate={args.request_rate:g}" if args.request_rate else f"c={c}"
        if args.request_rate and results:
            break                                  # open loop: one pass at the given rate
        cap = max(levels_c) if args.request_rate else c
        print(f"\n▶ {label}: {n} requests, max_tokens {args.max_tokens}", flush=True)
        recs, wall = run_level(client, prompts, label, cap, n, args.request_rate or None, mon, offset)
        offset += n
        summ = summarise(label, recs, wall, args, mon)
        results.append(summ)
        all_recs += recs
        R = summ.get("resources", {})
        print(f"  {summ['successful']}/{n} ok in {wall:.1f} s · {fmt(summ['output_tok_s'], 1)} output tok/s · "
              f"TTFT p50 {fmt(summ['ttft_ms']['median'])} ms · TPOT p50 {fmt(summ['tpot_ms']['median'], 1)} ms · "
              f"CPU {fmt(R.get('cpu_pct_mean'), 0)}% avg / {fmt(R.get('cpu_pct_max'), 0)}% peak · "
              f"RAM peak {fmt(R.get('ram_used_gb_max'), 1)} GB")
        if summ["errors"]:
            print(f"  errors: {summ['errors']}")

    if mon:
        mon.stop()
    if not results:
        sys.exit("No results.")
    print_table(results)
    result = {
        "started": started.isoformat(timespec="seconds"),
        "config": {k: getattr(args, k) for k in ("base_url", "model", "dataset", "input_len", "max_tokens", "ignore_eos",
                                                  "temperature", "concurrency", "num_requests", "request_rate", "warmup",
                                                  "slo_ttft_ms", "slo_tpot_ms", "sample_interval", "proc_match",
                                                  "docker_container", "prompts_file")},
        "environment": {"host": host_info(), **server,
                        "stream_usage": client.use_usage, "ignore_eos_sent": client.use_ignore_eos},
        "baseline": baseline,
        "levels": results,
        "requests": [{k: v for k, v in x.items() if k != "itl_ms"} for x in all_recs],
        "resources": mon.samples if mon else [],
    }
    write_report(out, result)
    print(f"\nResults: {os.path.abspath(out)}  (report.md, summary.csv/json, requests.csv, resources.csv"
          f"{', PNG charts' if os.path.exists(os.path.join(out, 'resources.png')) or os.path.exists(os.path.join(out, 'latency_throughput.png')) else ''})")


if __name__ == "__main__":
    main()
