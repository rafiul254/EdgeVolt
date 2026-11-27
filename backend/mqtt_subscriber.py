"""EdgeVolt MQTT -> InfluxDB bridge.

Subscribes to edgevolt/+/data, validates physical sanity (but NEVER
rejects outage/sag values — that is exactly the data we want), and
writes to InfluxDB. Timestamps are taken at receipt, so a data gap
itself marks an outage when the node (or the Wi-Fi router) dies.

Run:  python backend/mqtt_subscriber.py
Requires paho-mqtt >= 2.0 (pinned in requirements.txt).
"""
import json
import logging
import os
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
from influxdb_client import InfluxDBClient, Point, WritePrecision
from influxdb_client.client.write_api import SYNCHRONOUS

BROKER_HOST = os.getenv("MQTT_HOST", "localhost")
BROKER_PORT = int(os.getenv("MQTT_PORT", "1883"))

INFLUX_URL    = os.getenv("INFLUX_URL", "http://localhost:8086")
INFLUX_TOKEN  = os.getenv("INFLUX_TOKEN", "edgevolt-token-123456")
INFLUX_ORG    = os.getenv("INFLUX_ORG", "edgevolt")
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET", "edgevolt")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("edgevolt.subscriber")

influx = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG, timeout=5000)
write = influx.write_api(write_options=SYNCHRONOUS)


def validate(d: dict) -> bool:
    """Physical sanity only — outage/sag readings MUST pass through."""
    try:
        return (
            0 <= float(d["v_rms"]) <= 300
            and 0 <= float(d["i_rms"]) < 110
            and (float(d["freq"]) == 0 or 45 < float(d["freq"]) < 55)
        )
    except (KeyError, TypeError, ValueError):
        return False


def to_point(d: dict) -> Point:
    p = Point("grid_reading").tag("node", str(d.get("node", "unknown")))
    for name in ("v_rms", "i_rms", "freq", "power_va", "temp", "hum"):
        v = d.get(name)
        if v is not None:
            p.field(name, float(v))
    p.field("anomaly", int(d.get("anomaly", 0)))
    p.time(datetime.now(timezone.utc), WritePrecision.NS)
    return p


def on_connect(client, userdata, flags, reason_code, properties):
    log.info("connected to broker %s:%s (rc=%s)", BROKER_HOST, BROKER_PORT, reason_code)
    client.subscribe("edgevolt/+/data")


def on_message(client, userdata, msg):
    try:
        d = json.loads(msg.payload.decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        log.warning("bad json on %s", msg.topic)
        return
    if not validate(d):
        log.warning("rejected: %s", d)
        return
    try:
        write.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG, record=to_point(d))
    except Exception as e:  # keep the bridge alive if InfluxDB hiccups
        log.error("influx write failed: %s", e)


def main():
    # paho-mqtt 2.x callback API
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="edgevolt-subscriber")
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(BROKER_HOST, BROKER_PORT, keepalive=60)
    log.info("subscriber started — waiting for edgevolt/+/data ...")
    try:
        client.loop_forever()
    except KeyboardInterrupt:
        log.info("stopped")


if __name__ == "__main__":
    main()
