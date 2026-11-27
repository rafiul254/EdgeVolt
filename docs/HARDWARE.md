# EdgeVolt node — hardware guide

> ⚠️ **Mains safety first.** Everything on the breadboard side is low-voltage. The ZMPT101B screw terminals and the
> CT clamp work on **220–240 V mains**. Never push bare wires into a multiplug, never touch the circuit while it is
> energised, and have a qualified person build/inspect any mains adapter. See [Safety](#6-mains-side-safety).

## 1. Bill of materials (planning estimate, Dhaka retail)

| # | Part | Qty | ≈ BDT |
|---|---|---|---|
| 1 | ESP32-WROOM-32 DevKit V1 (38-pin) | 1 | 450 |
| 2 | ZMPT101B AC voltage module | 1 | 450 |
| 3 | **SCT-013-030** current transformer (30 A : 1 V, built-in burden) | 1 | 350 |
| 4 | DHT22 (AM2302) | 1 | 250 |
| 5 | Breadboard, jumpers, 2× 10 kΩ, 2× 220 Ω, 1× ≥10 µF electrolytic, active buzzer, red + green LED | – | 500 |
| 6 | 5 V power bank (reuse) | 1 | 0 |

## 2. Pin map

| ESP32 pin | Connected to |
|---|---|
| 3V3 | R1 top, DHT22 VCC, ZMPT101B VCC *(see §4)* |
| GND | **one common ground rail** (all GNDs, LED/buzzer cathodes) |
| GPIO34 (ADC1) | ZMPT101B OUT |
| GPIO35 (ADC1) | CT lead B (node "J" is the bias point, lead A) |
| GPIO4 | DHT22 DATA (module version has the pull-up; bare sensor needs 10 kΩ DATA↔3V3) |
| GPIO25 | Active buzzer (+) |
| GPIO26 | Red LED anode through 220 Ω |
| GPIO27 | Green LED anode through 220 Ω |
| USB | 5 V power bank |

Use **ADC1** pins only (GPIO32–39): ADC2 cannot be used while WiFi is active.

## 3. Current channel — SCT-013-030

The SCT-013-030 outputs **1 V RMS at 30 A** and already contains its burden resistor, so there is **no external
burden resistor**. Firmware: `I_rms = 30 A/V × V_ct,rms`.

The ESP32 ADC cannot read negative voltages, so the AC signal is lifted onto a 1.65 V mid-rail ("node J"):

```
3V3 ──R1 10k──┬── J (≈1.65 V) ──R2 10k── GND
              ├── C1 (≥10 µF, + on J, – on GND)
              └── CT lead A
                  CT lead B ──────────────► GPIO35
```

- Put R1, R2, C1 and lead A in the **same 5-hole breadboard column** (that column *is* node J).
- Lead A / lead B polarity does not matter for RMS current.
- The tip/sleeve of the 3.5 mm plug are the two leads. If your plug cannot go in a breadboard, use a 3.5 mm
  jack breakout module, or strip the two wires of the cable; identify them with a multimeter, not by colour.
- Measure node J with a multimeter (power from USB, no mains): it must read **≈ 1.65 V (1.5–1.75 V)**.

<p align="center"><img src="img/ct_interface_sct013_030.png" width="85%" alt="CT interface"/></p>

**Small loads:** 30 A full-scale means 1 A ≈ 33 mV RMS. A 15 W LED bulb (~0.07 A ≈ 2 mV) is at the ADC noise
floor. For demos use ≥ 100 W (incandescent bulb, fan, heater). Measure the noise floor with no load and put it in
`I_NOISE_A` in `firmware/src/main.cpp`.

## 4. Voltage channel — ZMPT101B

Low-voltage side: `VCC`, `GND`, `OUT` → `GPIO34`. The AC side (two screw terminals, **L** and **N**) is connected
**in parallel** with the load, i.e. across the same live and neutral that feed the bulb — never in series with it.

**Supply voltage — verify on your own module.** The OUT pin idles at ≈ VCC/2.
- On **3.3 V** the centre is a safe 1.65 V, but some modules (LM358 output stage) cannot swing far above
  ~VCC − 1.5 V, which can clip the positive half-wave. The project is designed for 3.3 V.
- On **5 V** the centre is ≈ 2.5 V and the peaks can exceed the ESP32's 3.3 V limit. If you use 5 V you **must** add a
  10 kΩ / 10 kΩ divider on OUT.
- Test: before mains, measure OUT (≈ VCC/2). After mains is connected (see safety), print the min/max of raw ADC samples:
  a healthy sine sits in roughly 300–3800 counts without flat tops. Reduce the trimmer gain if the top is flat.

## 5. Bring-up order (do not skip)

1. **No mains.** Wire everything low-voltage. Power the ESP32 from the power bank / USB.
2. Flash firmware (`firmware/include/secrets.h` from the example). Serial monitor should show 1 Hz `V=… I=… f=…` lines
   (≈ 0 V and ≈ 0 A without mains).
3. Multimeter: node J ≈ 1.65 V; ZMPT OUT ≈ VCC/2.
4. Only then connect the mains side through an enclosed, fused, insulated arrangement.
5. **Calibrate voltage:** compare with a multimeter, then `VOLTAGE_CAL ← VOLTAGE_CAL × (V_true / V_displayed)`.
6. **Calibrate current:** use a load of known power (e.g. 100 W bulb ≈ 0.43 A at 230 V) or a reference clamp meter; scale
   `CT_AMPS_PER_VOLT` if needed; set `I_NOISE_A` from the no-load reading.
7. Switch the load on/off and confirm I changes; unplug the load and confirm V collapses and the red LED/buzzer react.

## 6. Mains-side safety

- Clamp the CT around **one insulated conductor** only (live *or* neutral carries the same current). Clamping a whole
  2-core cable gives ≈ 0 A because the two currents cancel.
- Do **not** cut or strip a live cable to get access to a single conductor. Use a commercially made enclosed
  line-splitter, or have an electrician build one.
- The ZMPT101B must sit in an enclosure with strain relief, a fuse in the live line, and no exposed screw terminals.
- Keep the breadboard and the mains terminals physically separated; never handle the board while it is energised.

## 7. Troubleshooting

| Symptom | Likely cause |
|---|---|
| I ≈ 0 with a load on | Clamp around both conductors; clamp not closed; CT leads not on J / GPIO35 |
| I noisy at small loads | Load too small (see §3); set `I_NOISE_A` |
| V reads 0 with mains on | ZMPT OUT not on GPIO34, `VOLTAGE_CAL` far off, trimmer at an extreme |
| V waveform flat-topped | ZMPT gain too high / supply too low (see §4) |
| `mqtt fail rc=-2` | `MQTT_HOST` wrong (use the PC's LAN IP), firewall blocking 1883 |
| WiFi never connects | 5 GHz network — ESP32 needs 2.4 GHz |
