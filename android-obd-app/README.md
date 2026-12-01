# Fleet Insight OBD (Android)

An Android app that connects to an **ELM327 OBD-II Bluetooth dongle**, reads the vehicle's
diagnostic information, shows it **live on the home screen**, buffers every reading **with a
timestamp in local storage**, and uploads it on a **configurable schedule** to the Fleet Insight
server running on an **Intel® Xeon® 6** server or an **Intel® Core™ Ultra** edge box. You pick the
server in Settings.

> Built for the tech talk **“From DTC Codes to Actionable Insights for Enterprise Vehicle Health
> Management with oneAPI”**, presented by **Anish Kumar** (Head of AI Practice, Zinier Technologies)
> at the **oneAPI DevSummit 2026, hosted by the UXL Foundation**, 1 December 2026 (virtual).
> [Session page](https://uxlfoundation.org/events/oneapi-devsummit-hosted-by-uxl-foundation-2026/#session-from-dtc-codes-to-actionable-insights-for-enterprise-vehicle-health-management-with-oneapi)

## Features

| | |
|---|---|
| **Bluetooth ELM327** | Bluetooth Classic SPP (RFCOMM) to ELM327 v1.x/v2.x dongles and clones (Vgate, Veepeak, Konnwei, OBDLink LX/MX…). Automatic protocol detection (CAN 11/29-bit, ISO 9141, KWP2000, J1850). |
| **Diagnostic data read** | 21 Mode 01 PIDs (RPM, speed, coolant, engine load, throttle, MAF, MAP, intake air, short/long fuel trims for both banks, timing advance, module voltage, fuel level, oil temp, ambient, barometric, run time, distance with MIL, distance since codes cleared) · MIL state and DTC count (01 01) · **stored DTCs (Mode 03)** · **pending DTCs (Mode 07)** · **permanent DTCs (Mode 0A)** · **freeze frame (Mode 02)** · **VIN (Mode 09)** · supported-PID discovery, so only PIDs the vehicle supports are polled |
| **Live home screen** | Connection state, adapter, protocol, VIN, check-engine lamp, DTC chips, freeze frame, live value tiles (out-of-range values highlighted), sync status and the server's latest **oneDAL health score** for the vehicle |
| **Local buffer** | Room (SQLite) table; every snapshot is stored with its capture timestamp and a UUID. Rows are deleted only **after** the server confirms them, and only once older than the retention period. |
| **Configurable sync** | Every 5 s to 15 min (or a custom value), optional Wi-Fi only. Runs inside the foreground service while connected, with a WorkManager job (every 15 min) as a safety net after the app closes. Upload is idempotent, so retries never duplicate data. |
| **Two server profiles** | *Intel Xeon 6* and *Intel Core Ultra*, each with its own URL; switch with one tap. Optional API key (`X-API-Key`). A *Test* button checks `/api/v1/health`. |
| **Demo vehicle** | A built-in simulated ELM327 for rehearsals or stage demos without a car. It develops the talk's walkthrough fault (lean at idle → P0171/P0174 → MIL on). |
| **Background-safe** | Foreground service (type `connectedDevice`) with a notification showing live values and a *Disconnect* action; automatic reconnect with back-off. |

## Requirements
* Android 8.0 (API 26) or newer, with Bluetooth Classic.
* An **ELM327 Bluetooth Classic** dongle. BLE-only dongles (for example Vgate iCar Pro BLE, OBDLink CX) are not supported in this version.
* A petrol or diesel vehicle with OBD-II/EOBD (for example, most cars from 1996 in the US, and 2001 petrol / 2004 diesel in the EU).
  Heavy trucks and buses on **J1939** need a J1939-capable adapter; ELM327 reads their OBD-II/EOBD side only where offered.
* Android Studio Ladybug (2024.2) or newer, with JDK 17 (bundled with Android Studio).

## Build and install

### Android Studio (recommended)
1. **File → Open** and select the `android-obd-app` folder.
2. Let Gradle sync (it downloads Gradle 8.11.1, AGP 8.9.1 and the libraries). If Android Studio
   offers to upgrade AGP or library versions, accepting is safe.
3. Enable **Developer options → USB debugging** on the phone, connect it, and press **Run ▶**.

### Command line
```bash
cd android-obd-app
./gradlew assembleDebug          # APK: app/build/outputs/apk/debug/app-debug.apk
adb install -r app/build/outputs/apk/debug/app-debug.apk
./gradlew test                   # JVM unit tests for the ELM327 response parser
```
On macOS/Linux you may need `chmod +x gradlew` first. Gradle needs `ANDROID_HOME` (or `local.properties`
with `sdk.dir=…`); Android Studio creates that for you.

## First run
1. Start the server (`xeon6-server/README.md`) and note its IP address, e.g. `http://192.168.1.50:8080`.
2. Open the app → **Settings**: choose **Intel Xeon 6** or **Intel Core Ultra**, enter the URL,
   press **Test**, set the **upload interval**, give the vehicle a name (e.g. *Van 0417*) and type, then **Save**.
3. Plug the dongle into the OBD-II port (usually under the steering column) and switch the ignition on.
4. Android **Bluetooth settings** → pair the dongle (PIN `1234` or `0000`).
5. App → **Dongle** tab → tap the dongle. The **Live** tab fills within a few seconds, and the vehicle
   appears on the dashboard after the first upload.

No car at hand? On the **Live** tab tap **Demo vehicle**.

## Settings reference

| Setting | Default | Notes |
|---|---|---|
| Server profile | Intel Xeon 6 | Which of the two URLs receives uploads |
| Intel Xeon 6 server URL | `http://192.168.1.50:8080` | Base URL; the app posts to `/api/v1/ingest` |
| Intel Core Ultra server URL | `http://192.168.1.60:8080` | Same API, edge profile |
| API key | empty | Must match `INGEST_API_KEY` on the server if set |
| Upload interval | 15 s | 5 s – 3600 s |
| Upload on Wi-Fi only | off | Readings stay buffered until on Wi-Fi |
| Keep synced readings | 7 days | Unsynced readings are never deleted |
| PID polling interval | 1000 ms | A round reads the fast PIDs; slow PIDs every 5th round |
| DTC + freeze-frame interval | 30 s | Modes 01 01, 03, 07, 0A and 02 |
| Reconnect automatically | on | Back-off 2 s → 30 s |
| Vehicle name / type | – / car | Shown on the dashboard |

## How it works

```
ui/ (Jetpack Compose)            service/ObdService (foreground)            sync/
  HomeScreen ◀── LiveHub ◀──────  poll loop ─▶ obd/ObdSession ─▶ ObdTransport ─▶ ELM327 (Bluetooth SPP)
  DevicesScreen                      │                         (or SimulatedElm327 for the demo)
  SettingsScreen ─▶ DataStore        ├─▶ Room: readings (ts, PIDs, DTCs, freeze frame, synced=false)
                                     └─▶ sync loop every N s ─▶ SyncClient ─▶ POST /api/v1/ingest
                                                         WorkManager SyncWorker (15 min safety net)
```

| File | Role |
|---|---|
| `obd/ObdTransport.kt` | Bluetooth SPP socket (secure, then insecure fallback), reads until the ELM327 `>` prompt |
| `obd/ObdSession.kt` | AT initialisation (`ATZ ATE0 ATL0 ATS0 ATH0 ATAT1 ATSP0`), protocol and VIN detection, PID discovery, polling, DTCs, freeze frame |
| `obd/ObdParser.kt` | Pure parsing: multi-ECU replies, ISO-TP multi-frame (CAN) and K-line DTC formats, VIN, bitmaps (unit-tested) |
| `obd/Pids.kt` | PID table and SAE J1979 formulas; keys match the server's columns |
| `obd/SimulatedElm327.kt` | Software ELM327 for demos |
| `data/db/*` | Room entity/DAO: the timestamped local buffer |
| `data/SettingsRepository.kt` | DataStore-backed settings |
| `sync/SyncClient.kt` | Batched, idempotent upload; Wi-Fi-only rule; purge of old synced rows |
| `sync/SyncWorker.kt` | WorkManager periodic and one-off sync |
| `ui/*` | Compose screens and view model |

The upload format is documented in `xeon6-server/README.md` → *Ingest payload*.

## Software used
Kotlin 2.1 · Jetpack Compose (BOM 2025.04) + Material 3 · AndroidX Lifecycle, Navigation, Room 2.7,
WorkManager 2.10, DataStore 1.1 · OkHttp 4.12 · kotlinx.serialization 1.8 · kotlinx.coroutines 1.10 ·
Gradle 8.11.1 · Android Gradle Plugin 8.9.1 · compileSdk/targetSdk 35, minSdk 26.

## Permissions
`BLUETOOTH_CONNECT` (Android 12+) or `BLUETOOTH`/`BLUETOOTH_ADMIN` (≤ 11) for the dongle ·
`INTERNET`, `ACCESS_NETWORK_STATE` for uploads · `FOREGROUND_SERVICE(_CONNECTED_DEVICE)`, `WAKE_LOCK`,
`POST_NOTIFICATIONS` to keep reading with the screen off.
Cleartext HTTP is allowed (`res/xml/network_security_config.xml`) because demo servers usually run on
a LAN without TLS. Use HTTPS and disable cleartext for production.

## Troubleshooting
| Symptom | Fix |
|---|---|
| Dongle not listed | Pair it first in Android Bluetooth settings; grant the Nearby devices permission. |
| "Vehicle not responding (UNABLE TO CONNECT)" | Ignition must be ON (engine running is best); check the dongle's LED; some clones need a second try. |
| Connects but few values | The vehicle only supports some PIDs; the app polls only those it reports. |
| Values update slowly | Cheap clones manage about 5–10 requests per second; raise the polling interval or accept fewer fast PIDs. |
| "Sync failed: …" | Wrong URL or IP, server firewall, or API key mismatch. Use **Test** in Settings. Data stays buffered. |
| VIN shows `ELM-<address>` | The vehicle doesn't support Mode 09; the app uses the dongle address as a stable ID. |

## Status
The ELM327 response parser was checked against sample CAN, multi-frame, K-line and multi-ECU
responses (also covered by `app/src/test`). The app was not compiled in the build environment (no
Android SDK there), so build it once in Android Studio and do a rehearsal with your dongle and
vehicle before the talk.
