"""BDT-denominated outage cost model. ALL PARAMETERS ARE ASSUMED PLACEHOLDERS - calibrate with real
surveys / supervisor input and state this in the report. Edit DEFAULTS or pass params=..."""
import numpy as np

DEFAULTS = {   # per consumer profile
    "residential": dict(people=4,  wage_h=60,  output_h=0,     downtime_mult=1.0, damage_prob=0.02, equip_cost=20_000,  restart_min=5,  backup_frac=0.0),
    "commercial":  dict(people=8,  wage_h=100, output_h=800,   downtime_mult=0.6, damage_prob=0.03, equip_cost=60_000,  restart_min=10, backup_frac=0.0),
    "industrial":  dict(people=60, wage_h=70,  output_h=12_000, downtime_mult=1.0, damage_prob=0.05, equip_cost=250_000, restart_min=30, backup_frac=0.0),
}
WARNING_DAMAGE_REDUCTION = 0.7     # assumed: orderly shutdown after a 30-min warning avoids 70 % of damage risk
WARNING_RESTART_REDUCTION = 0.5    # ... and halves restart losses


def cost_of_outage(profile, duration_min, warned=False, params=None):
    p = dict(DEFAULTS.get(profile, DEFAULTS["residential"])); p.update(params or {})
    h = duration_min / 60.0
    wages = h * p["people"] * p["wage_h"] * (1 - p["backup_frac"])
    production = h * p["output_h"] * p["downtime_mult"]
    restart = p["restart_min"] / 60.0 * (p["people"] * p["wage_h"] + p["output_h"]) * (WARNING_RESTART_REDUCTION if warned else 1.0)
    damage = p["damage_prob"] * p["equip_cost"] * (1 - WARNING_DAMAGE_REDUCTION if warned else 1.0)
    total = wages + production + restart + damage
    return dict(total_bdt=round(total, 2), wages=round(wages, 2), production=round(production, 2),
                restart=round(restart, 2), equipment_risk=round(damage, 2), warned=bool(warned))


def extract_events(df, profile, params=None):
    """df: 10 s grid with boolean 'outage' (+ optional 'pred' prob). Returns list of events with cost."""
    out, o = [], df["outage"].values
    i, n = 0, len(df)
    while i < n:
        if o[i]:
            j = i
            while j < n and o[j]:
                j += 1
            dur = (j - i) * 10 / 60
            warned = False
            if "pred" in df:
                lo = max(0, i - 180); warned = bool(np.nanmax(np.r_[df["pred"].values[lo:i], 0]) >= 0.38)
            out.append(dict(start=str(df.index[i]), end=str(df.index[min(j, n - 1)]), duration_min=round(dur, 1), **cost_of_outage(profile, dur, warned, params)))
            i = j
        else:
            i += 1
    return out
