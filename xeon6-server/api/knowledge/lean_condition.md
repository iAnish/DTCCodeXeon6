# Lean condition (P0171 / P0174)

## What the codes mean
P0171 (bank 1) and P0174 (bank 2) set when long-term fuel trim reaches the ECU's lean limit, typically about +20 to +25 %. The ECU is adding fuel because the oxygen sensors report more oxygen than expected. Both banks lean at once points to a cause shared by both banks: unmetered air, fuel delivery, or MAF reading low.

## Reading the fuel trims
- Trims high at idle that come back toward normal above 2,000 rpm: classic vacuum (unmetered air) leak. A fixed leak is a large share of total airflow at idle and a small share at high load.
- Trims high at all engine speeds and worse under load: fuel delivery (weak pump, clogged filter, failing regulator) or a MAF sensor reading low.
- Only one bank lean: leak on that bank's intake runners or injectors, or an exhaust leak ahead of that bank's upstream O2 sensor.

## Recommended tests
1. Smoke-test the intake tract, PCV hoses and brake-booster hose with the engine off.
2. Inspect the intake boot between MAF and throttle body for cracks.
3. Compare MAF g/s at idle with the expected value (roughly engine litres × 1 to 1.3 g/s for a warm petrol engine at idle). Clean the MAF with sensor-safe cleaner if low.
4. Measure fuel pressure against specification if no leak is found.

## Risk if ignored
Prolonged lean running raises combustion temperature, can cause misfires (P0300) and damage the catalytic converter. Usually safe to drive gently for a few days.
