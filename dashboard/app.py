"""EdgeVolt monitoring dashboard (Streamlit).

Works in two modes automatically:
  live — pulls from the FastAPI backend (which reads InfluxDB)
  demo — falls back to the synthetic benchmark CSV (no hardware needed)

Run:  streamlit run dashboard/app.py
"""
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import streamlit as st
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ml"))
API = os.getenv("EDGEVOLT_API", "http://localhost:8000")
DEMO_CSV = ROOT / "ml" / "data" / "synthetic_1min.csv"

LEVELS = {0: ("NORMAL", "#2e7d32"),
          1: ("SAG / PRE-OUTAGE", "#f9a825"),
          2: ("OUTAGE", "#c62828")}


# ------------------------------------------------------------------ data
@st.cache_data(ttl=30)
def api_get(path: str):
    try:
        r = requests.get(API + path, timeout=4)
        r.raise_for_status()
        return r.json()
    except Exception:
        return None


@st.cache_data(ttl=30)
def load_history(node: str, mins: int):
    j = api_get(f"/history/{node}?mins={mins}")
    if j and j.get("points"):
        df = pd.DataFrame(j["points"]).set_index("ts")
        df.index = pd.to_datetime(df.index, utc=True)
        return df, j.get("source", "api")
    if DEMO_CSV.exists():  # offline fallback
        df = pd.read_csv(DEMO_CSV, parse_dates=["ts"], index_col="ts")
        df.index = df.index.tz_localize("UTC")
        return df.tail(mins).copy(), "synthetic-demo"
    return None, None


def local(df: pd.DataFrame):
    """UTC index -> Asia/Dhaka for display."""
    return df.index.tz_convert("Asia/Dhaka")


def find_events(v: pd.Series):
    """Contiguous v < 180 V blocks -> event list."""
    out = v < 180
    eid = (out & ~out.shift(fill_value=False)).cumsum()
    events = []
    for _, g in v[out].groupby(eid[out]):
        events.append({"start": g.index[0], "duration_min": int(len(g))})
    return events


def plot_voltage(df, events, window_label):
    fig, ax = plt.subplots(figsize=(10, 3.4), constrained_layout=True)
    idx = local(df)
    ax.plot(idx, df["v_rms"], lw=0.8, color="#1f5fa8", label="V RMS")
    ax.axhline(198, color="#f9a825", ls="--", lw=1, label="sag threshold 198 V")
    ax.axhline(170, color="#c62828", ls="--", lw=1, label="outage threshold 170 V")
    for e in events:
        start = e["start"].tz_convert("Asia/Dhaka")
        ax.axvspan(start, start + pd.Timedelta(minutes=e["duration_min"]),
                   color="#c62828", alpha=0.25)
    ax.set_ylabel("Voltage (V)")
    ax.set_xlabel("Time (BST, UTC+6)")
    ax.set_title(f"Voltage over the last {window_label}")
    ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1), fontsize=8)
    ax.grid(alpha=0.3)
    return fig


# ------------------------------------------------------------------ page
def main():
    st.set_page_config(page_title="EdgeVolt Dashboard", page_icon="⚡", layout="wide")
    st.title("⚡ EdgeVolt — Grid Monitoring & Load-Shedding Prediction")

    node = st.sidebar.text_input("Node", "node1")
    window = st.sidebar.selectbox("Window", [60, 180, 720, 1440],
                                  format_func=lambda m: f"last {m} min", index=1)
    if st.sidebar.button("Refresh"):
        st.cache_data.clear()

    df, source = load_history(node, window)
    if df is None:
        st.error("No data: start the API (`uvicorn backend.main:app`) "
                 "or run `python ml/make_synthetic.py` first.")
        return
    if source == "synthetic-demo":
        st.warning("⚙️ **Demo mode** — showing the 60-day synthetic benchmark "
                   "(hardware offline). Start the API + InfluxDB for live data.")

    v = df["v_rms"].resample("1min").mean()
    events = find_events(v)
    last = df.iloc[-1]

    tab1, tab2, tab3, tab4, tab5 = st.tabs(
        ["Overview", "Trends", "Anomalies", "Cost", "Prediction"])

    with tab1:
        lvl = 2 if last["v_rms"] < 170 else (1 if last["v_rms"] < 198 else 0)
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Voltage", f"{last['v_rms']:.1f} V")
        c2.metric("Current", f"{last['i_rms']:.2f} A")
        c3.metric("Frequency", f"{last['freq']:.2f} Hz")
        c4.metric("Anomaly level", LEVELS[lvl][0])
        st.markdown(
            f"<span style='color:{LEVELS[lvl][1]};font-size:1.4rem'>● "
            f"{LEVELS[lvl][0]}</span>", unsafe_allow_html=True)
        st.dataframe(df.tail(12).round(2))

    with tab2:
        fig, ax = plt.subplots(figsize=(10, 3.4), constrained_layout=True)
        ax.plot(local(df), df["v_rms"], color="#1f5fa8", lw=0.9, label="V RMS (V)")
        ax2 = ax.twinx()
        ax2.plot(local(df), df["i_rms"], color="#e07b00", lw=0.9, label="I RMS (A)")
        ax.set_ylabel("Voltage (V)", color="#1f5fa8")
        ax2.set_ylabel("Current (A)", color="#e07b00")
        ax.set_xlabel("Time (BST, UTC+6)")
        ax.grid(alpha=0.3)
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax.legend(h1 + h2, l1 + l2, loc="upper left", bbox_to_anchor=(1.08, 1), fontsize=8)
        st.pyplot(fig)

    with tab3:
        st.pyplot(plot_voltage(df, events, f"{window} min"))
        if events:
            ev = pd.DataFrame(events)
            ev["start"] = ev["start"].dt.tz_convert("Asia/Dhaka")
            st.markdown(f"**{len(events)} events** detected (V < 180 V):")
            st.dataframe(ev.sort_values("start", ascending=False)
                         .rename(columns={"start": "start (BST)",
                                          "duration_min": "duration (min)"})
                         .head(20))
        else:
            st.success("No outage events in this window.")

    with tab4:
        st.markdown("**Economic impact of outages** (from 1-minute resampled data)")
        tariff = st.number_input("Tariff (BDT/kWh)", 1.0, 50.0, 7.0, 0.5)
        j = api_get(f"/cost/{node}?tariff={tariff}&mins={window}")
        if j:
            m1, m2, m3 = st.columns(3)
            m1.metric("Outage minutes", j["outage_min"])
            m2.metric("Energy not served", f"{j['energy_not_served_kwh']:.2f} kWh")
            m3.metric("Estimated loss", f"{j['estimated_loss_bdt']:.0f} BDT")
        else:  # API down — compute locally
            d1 = df.resample("1min").mean()
            outage_min = int((d1["v_rms"] < 180).sum())
            live = d1.loc[d1.get("power_va", 0) > 0, "power_va"] \
                if "power_va" in d1 else pd.Series(dtype=float)
            load_va = float(live.median()) if len(live) else 0.0
            kwh = load_va / 1000 * outage_min / 60
            m1, m2, m3 = st.columns(3)
            m1.metric("Outage minutes", outage_min)
            m2.metric("Energy not served", f"{kwh:.2f} kWh")
            m3.metric("Estimated loss", f"{kwh * tariff:.0f} BDT (local calc)")

    with tab5:
        at = st.text_input(
            "Replay at (UTC, optional)",
            "",
            help="e.g. 2026-10-30 21:00:00 — show the prediction as it was "
                 "at that historical moment (great for demos/viva)")
        q = f"/predict/{node}?mins=120"
        if at:
            q += f"&at={at.strip().replace(' ', 'T')}"
        j = api_get(q)
        if j:
            proba = j["probability_outage_30min"]
            st.markdown(f"**P(load shedding within 30 min): {proba:.1%}** "
                        f"(threshold {j['threshold']:.2f})")
            st.progress(min(proba, 1.0))
            if j["alert"]:
                st.error("🚨 ALERT — outage predicted within 30 minutes")
            else:
                st.success("No outage predicted in the next 30 minutes")
            st.caption(f"as of {j['timestamp']} (UTC) · source: {j['source']}")
            st.json(j)
        else:
            st.info("Start the API for live prediction "
                    "(`uvicorn backend.main:app --port 8000`).")


if __name__ == "__main__":
    main()
