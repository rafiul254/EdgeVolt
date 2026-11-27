"""SQLite store (zero-setup, always on) + optional InfluxDB mirror (set INFLUX_URL/TOKEN/ORG/BUCKET)."""
import os, sqlite3, threading, time

FIELDS = ["voltage", "current", "pf", "freq", "power", "temp", "hum"]


class Store:
    def __init__(self, path="edgevolt.db"):
        self.c = sqlite3.connect(path, check_same_thread=False); self.l = threading.Lock()
        with self.l:
            self.c.executescript("""
            CREATE TABLE IF NOT EXISTS telemetry(ts REAL, node TEXT, voltage REAL, current REAL, pf REAL, freq REAL, power REAL, temp REAL, hum REAL, seq INTEGER);
            CREATE INDEX IF NOT EXISTS ix_t ON telemetry(node, ts);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, node TEXT, start_ts REAL, end_ts REAL, duration_min REAL, cost_bdt REAL, warned INTEGER, lead_min REAL, detail TEXT);
            CREATE TABLE IF NOT EXISTS alerts(ts REAL, node TEXT, cls INTEGER, label TEXT, voltage REAL, current REAL);
            CREATE TABLE IF NOT EXISTS predictions(ts REAL, node TEXT, prob REAL, low REAL, high REAL);""")
        self.influx = None
        if os.getenv("INFLUX_URL"):
            try:
                from influxdb_client import InfluxDBClient, Point
                from influxdb_client.client.write_api import SYNCHRONOUS
                cl = InfluxDBClient(os.environ["INFLUX_URL"], os.environ["INFLUX_TOKEN"], org=os.environ["INFLUX_ORG"])
                self.influx = (cl.write_api(write_options=SYNCHRONOUS), os.environ["INFLUX_BUCKET"], os.environ["INFLUX_ORG"], Point)
            except Exception as e:
                print("InfluxDB disabled:", e)

    def _q(self, sql, args=(), one=False):
        with self.l:
            cur = self.c.execute(sql, args); rows = cur.fetchall(); cols = [d[0] for d in cur.description or []]
        return [dict(zip(cols, r)) for r in rows]

    def _x(self, sql, args=()):
        with self.l:
            self.c.execute(sql, args); self.c.commit()

    def add_telemetry(self, node, ts, r, seq=0):
        self._x("INSERT INTO telemetry VALUES(?,?,?,?,?,?,?,?,?,?)", (ts, node, *[r[k] for k in FIELDS], seq))
        if self.influx:
            w, bucket, org, Point = self.influx
            try:
                pt = Point("power_quality").tag("node", node).time(int(ts * 1e9))
                for k in FIELDS:
                    pt = pt.field(k, float(r[k]))
                w.write(bucket=bucket, org=org, record=pt)
            except Exception as e:
                print("influx write failed:", e)

    def history(self, node, since_ts, limit=20000):
        return self._q("SELECT * FROM telemetry WHERE node=? AND ts>=? ORDER BY ts LIMIT ?", (node, since_ts, limit))

    def add_event(self, e):
        self._x("INSERT INTO events(node,start_ts,end_ts,duration_min,cost_bdt,warned,lead_min,detail) VALUES(?,?,?,?,?,?,?,?)",
                (e["node"], e["start_ts"], e["end_ts"], e["duration_min"], e["cost_bdt"], int(e["warned"]), e.get("lead_min"), e.get("detail", "")))

    def events(self, node):
        return self._q("SELECT * FROM events WHERE node=? ORDER BY start_ts DESC LIMIT 200", (node,))

    def add_alert(self, node, ts, cls, label, v, i):
        self._x("INSERT INTO alerts VALUES(?,?,?,?,?,?)", (ts, node, cls, label, v, i))

    def alerts(self, node, limit=100):
        return self._q("SELECT * FROM alerts WHERE node=? ORDER BY ts DESC LIMIT ?", (node, limit))

    def add_pred(self, node, ts, p):
        self._x("INSERT INTO predictions VALUES(?,?,?,?,?)", (ts, node, p["prob"], p["low"], p["high"]))

    def preds(self, node, since_ts):
        return self._q("SELECT * FROM predictions WHERE node=? AND ts>=? ORDER BY ts", (node, since_ts))

    def nodes(self):
        return [r["node"] for r in self._q("SELECT DISTINCT node FROM telemetry ORDER BY node")]
