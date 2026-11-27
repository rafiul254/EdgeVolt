"""Smoke test: API answers in demo mode (no InfluxDB needed). Run: pytest -q"""
from fastapi.testclient import TestClient
from backend.main import app

c = TestClient(app)

def test_health():
    assert c.get("/health").status_code == 200

def test_predict_replay():
    r = c.get("/predict/node1", params={"at": "2026-10-30T20:41:00"}).json()
    assert r["alert"] is True and 0.0 <= r["probability_outage_30min"] <= 1.0
