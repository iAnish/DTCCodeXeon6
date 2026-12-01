# Sensors and network faults

## O2 sensors (P0130–P0141)
Heater circuit faults (P0135/P0141) delay closed-loop fuelling. Slow response (P0133) usually means an ageing sensor. A contaminated upstream sensor can bias fuel trims rich or lean.

## MAF and MAP (P0101–P0106, P0068)
A dirty MAF under-reports airflow, which makes trims go positive across the rev range. A MAF reading higher than expected makes trims negative (rich). Check the intake for leaks and filters for oil contamination.

## Network codes (U0100, U0101, U0121, U0140, U0155)
Lost communication codes often follow low system voltage, a corroded connector or a module that reset. Check battery and charging first, then CAN wiring and terminating resistance (about 60 Ω across CAN-H and CAN-L with the bus powered down).

## Heavy-duty J1939
Trucks and buses report faults as SPN (suspect parameter number) plus FMI (failure mode identifier) in DM1 messages. Example: SPN 110 is engine coolant temperature; FMI 0 means data valid but above the normal operating range, most severe level.
