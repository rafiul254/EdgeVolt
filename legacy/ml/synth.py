"""Synthetic Bangladesh-style distribution-node data.
 - make_dataset():      10 s resolution, 3 consumer profiles, load-shedding events with
                        pre-event grid-stress signatures (voltage sag, frequency dip, rising current)
 - make_edge_dataset(): 1 s resolution voltage/current with injected anomalies for the edge Decision Tree
ASSUMPTIONS (document them to your supervisor): nominal 220 V / 50 Hz, 2-5 events/day of 40-90 min,
80 % of events have a 20-40 min stress ramp (20 % are sudden/unpredictable), plus false-alarm stress ramps (35 % of event count).
"""
import numpy as np
import pandas as pd
from scipy.signal import lfilter

STEP_S = 10
DAY = 86400 // STEP_S
PER_MIN = 60 // STEP_S
H_STEPS = 30 * PER_MIN           # 30-minute prediction horizon
RAW = ["voltage", "current", "pf", "freq", "power", "temp", "hum"]

PROFILES = {
    "residential": dict(base_i=2.0, peak_i=9.0,  pf=(0.88, 0.96), peaks=[(7.5, 1.2, 0.5), (20.0, 2.2, 1.0)]),
    "commercial":  dict(base_i=3.0, peak_i=14.0, pf=(0.90, 0.97), peaks=[(13.0, 3.5, 1.0)]),
    "industrial":  dict(base_i=8.0, peak_i=28.0, pf=(0.80, 0.92), peaks=[(11.0, 4.0, 1.0), (15.0, 3.0, 0.8)]),
}
NODE_PROFILE = {"node01": "residential", "node02": "commercial", "node03": "industrial"}


def _gauss(h, mu, sd):
    return np.exp(-0.5 * ((h - mu) / sd) ** 2)


def _ar(rng, n, phi, sigma):
    e = rng.normal(0, sigma * np.sqrt(1 - phi ** 2), n)
    return lfilter([1.0], [1.0, -phi], e)


def _make_events(rng, days):
    N, gap, ev = days * DAY, 90 * PER_MIN, []
    for d in range(days):
        n, got, tries = int(rng.integers(2, 6)), 0, 0
        while got < n and tries < 100:
            tries += 1
            u = rng.uniform()
            hr = (rng.uniform(0, 24) if u < 0.15 else rng.normal(13, 2) if u < 0.55 else rng.normal(20.5, 1.8)) % 24
            s = d * DAY + int(hr * 3600 / STEP_S)
            e = min(s + int(rng.integers(40, 91)) * PER_MIN, N)
            if s < 40 * PER_MIN or e - s < 10:
                continue
            if any(s < pe + gap and e > ps - gap for ps, pe in ev):
                continue
            ev.append((s, e)); got += 1
    return sorted(ev)


def generate_node(profile="residential", days=14, seed=0, start="2026-06-01"):
    rng = np.random.default_rng(seed)
    p = PROFILES[profile]
    N = days * DAY
    t = np.arange(N)
    hour = (t % DAY) * STEP_S / 3600
    day = t // DAY
    d = np.clip(sum(a * _gauss(hour, mu, sd) for mu, sd, a in p["peaks"]), 0, 1.2)

    temp = 28 + 5 * np.sin(2 * np.pi * (hour - 9) / 24) + rng.normal(0, 1.5, days)[day] + _ar(rng, N, 0.995, 0.4)
    hum = np.clip(78 - 2.2 * (temp - 28) + _ar(rng, N, 0.99, 1.5), 30, 100)

    events = _make_events(rng, days)
    outage = np.zeros(N, bool); marks = np.zeros(N); r = np.zeros(N)
    for s, e in events:
        outage[s:e] = True; marks[s] = 1
        if rng.uniform() < 0.80:                                   # event has a stress signature
            a = max(0, s - int(rng.integers(20, 41)) * PER_MIN)
            r[a:s] = np.maximum(r[a:s], np.linspace(0, 1, s - a) ** 1.5 * rng.uniform(0.8, 1.2))
    for _ in range(int(0.35 * len(events))):                       # false-alarm stress episodes
        L = int(rng.integers(20, 40)) * PER_MIN
        s = int(rng.integers(0, N - L))
        if outage[max(0, s - 30 * PER_MIN): s + L + 30 * PER_MIN].any():
            continue
        r[s:s + L] = np.maximum(r[s:s + L], np.sin(np.linspace(0, np.pi, L)) * rng.uniform(0.4, 0.8))

    V = 220 + rng.normal(0, 1.5) - 5 * d - 12 * r + _ar(rng, N, 0.98, 0.9) + rng.normal(0, 1.0, days)[day] + rng.normal(0, 0.3, N)
    F = 50 - 0.08 * d - 0.45 * r + _ar(rng, N, 0.95, 0.03) + rng.normal(0, 0.01, N)
    steps = np.zeros(N)
    for _ in range(days * 25):                                     # appliance on/off steps
        s = int(rng.integers(0, N)); steps[s:s + int(rng.integers(30, 360))] += rng.uniform(0.3, 2.5) * p["peak_i"] / 10
    I = (p["base_i"] + (p["peak_i"] - p["base_i"]) * np.clip(d, 0, 1) + steps) * (1 + 0.12 * r) * (220 / V)
    I = np.clip(I + _ar(rng, N, 0.9, 0.03 * p["peak_i"]), 0.05, None)
    PF = np.clip(rng.uniform(*p["pf"]) + _ar(rng, N, 0.97, 0.01), 0.6, 1.0)
    P = V * I * PF

    for a in (V, F, I, PF, P):                                     # node sees nothing during an outage
        a[outage] = 0.0
    V[outage] = np.abs(rng.normal(0, 0.4, outage.sum()))

    cs = np.concatenate([[0], np.cumsum(marks)])                   # label: event starts in (t, t+30 min]
    y = (cs[np.minimum(t + H_STEPS + 1, N)] - cs[t + 1]) > 0

    idx = pd.date_range(start, periods=N, freq=f"{STEP_S}s")
    df = pd.DataFrame(dict(voltage=V, current=I, pf=PF, freq=F, power=P, temp=temp, hum=hum), index=idx).round(3)
    df["outage"] = outage
    df["label"] = y.astype(int)
    return df


def make_dataset(days=14, seed=42):
    frames = []
    for k, (node, prof) in enumerate(NODE_PROFILE.items()):
        g = generate_node(prof, days, seed + k)
        g["node"] = node; g["profile"] = prof
        frames.append(g)
    return pd.concat(frames)


# ---- edge anomaly dataset (1 s) -----------------------------------------------------------
EDGE_CLASSES = {0: "normal", 1: "undervoltage", 2: "overvoltage", 3: "current_step", 4: "rapid_voltage_change"}


def make_edge_dataset(n=400_000, seed=7):
    rng = np.random.default_rng(seed)
    v = 220 + _ar(rng, n, 0.995, 2.5) + rng.normal(0, 0.3, n)
    i = np.clip(8 + _ar(rng, n, 0.999, 5), 0.1, 28) + rng.normal(0, 0.05, n)
    def inject(count, lmin, lmax, fn):
        for _ in range(count):
            s = int(rng.integers(10, n - 60)); L = int(rng.integers(lmin, lmax)); fn(s, L)
    inject(400, 3, 40, lambda s, L: v.__setitem__(slice(s, s + L), v[s:s + L] - rng.uniform(25, 70)))
    inject(300, 3, 30, lambda s, L: v.__setitem__(slice(s, s + L), v[s:s + L] + rng.uniform(25, 45)))
    inject(500, 1, 20, lambda s, L: i.__setitem__(slice(s, s + L), i[s:s + L] + rng.uniform(6, 25)))
    inject(300, 1, 3, lambda s, L: v.__setitem__(slice(s, s + L), v[s:s + L] + rng.choice([-1, 1]) * rng.uniform(14, 30)))
    dv = np.r_[np.zeros(5), v[5:] - v[:-5]]; di = np.r_[np.zeros(5), i[5:] - i[:-5]]
    y = np.zeros(n, int)
    y[np.abs(di) > 5] = 3
    y[np.abs(dv) > 12] = 4
    y[v > 242] = 2
    y[v < 198] = 1                     # +-10 % of 220 V (ASSUMED limits; confirm with supervisor / BERC)
    X = np.c_[v, i, np.abs(dv), np.abs(di)].astype("float32")
    return X, y
