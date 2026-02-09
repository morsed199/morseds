import json
import os
import re
import sqlite3
import telnetlib
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

DB_PATH = os.environ.get("DB_PATH", "olt_jobs.db")
POLL_INTERVAL_SECONDS = float(os.environ.get("JOB_POLL_INTERVAL", "1.0"))
BASE_DIR = Path(__file__).parent


class TelnetOLTClient:
    def __init__(self, host: str, port: int = 23, username: str = "", password: str = "", timeout: int = 8):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.timeout = timeout

    @contextmanager
    def _session(self):
        tn = telnetlib.Telnet(self.host, self.port, timeout=self.timeout)
        try:
            if self.username:
                tn.read_until(b"Username:", timeout=2)
                tn.write(self.username.encode() + b"\n")
            if self.password:
                tn.read_until(b"Password:", timeout=2)
                tn.write(self.password.encode() + b"\n")
            yield tn
        finally:
            try:
                tn.write(b"exit\n")
            except Exception:
                pass
            tn.close()

    def run_command(self, command: str) -> str:
        with self._session() as tn:
            tn.write(command.encode() + b"\n")
            time.sleep(0.6)
            return tn.read_very_eager().decode(errors="ignore")

    def get_onu_list(self):
        output = self.run_command("show onu all")
        rows = []
        for line in output.splitlines():
            m = re.search(r"(\d+)/(\d+)/(\d+)\s+(\S+)\s+(online|offline)", line, re.IGNORECASE)
            if m:
                rows.append({"pon": f"{m.group(1)}/{m.group(2)}/{m.group(3)}", "sn": m.group(4), "status": m.group(5).lower()})
        return rows

    def get_onu_power(self, onu_sn: str):
        output = self.run_command(f"show onu optical-info sn {onu_sn}")
        rx = tx = None
        for line in output.splitlines():
            rxm = re.search(r"rx\s*power\s*[:=]\s*([\-\d\.]+)", line, re.IGNORECASE)
            txm = re.search(r"tx\s*power\s*[:=]\s*([\-\d\.]+)", line, re.IGNORECASE)
            if rxm:
                rx = float(rxm.group(1))
            if txm:
                tx = float(txm.group(1))
        return {"sn": onu_sn, "rx_dbm": rx, "tx_dbm": tx, "raw": output}


class MockOLTClient:
    def get_onu_list(self):
        return [
            {"pon": "1/1/1", "sn": "VSOL0001AAAA", "status": "online"},
            {"pon": "1/1/2", "sn": "VSOL0001AAAB", "status": "offline"},
            {"pon": "1/1/3", "sn": "VSOL0001AAAC", "status": "online"},
        ]

    def get_onu_power(self, onu_sn: str):
        seed = sum(ord(c) for c in onu_sn)
        return {"sn": onu_sn, "rx_dbm": round(-26 + (seed % 90) / 20.0, 2), "tx_dbm": round(1 + (seed % 60) / 30.0, 2), "raw": "mock"}

    def run_command(self, command: str):
        return f"MOCK EXECUTED: {command}"


def get_olt_client():
    if os.environ.get("OLT_MOCK", "1") == "1":
        return MockOLTClient()
    return TelnetOLTClient(
        host=os.environ["OLT_HOST"],
        port=int(os.environ.get("OLT_PORT", "23")),
        username=os.environ.get("OLT_USERNAME", ""),
        password=os.environ.get("OLT_PASSWORD", ""),
    )


conn = sqlite3.connect(DB_PATH, check_same_thread=False)
conn.row_factory = sqlite3.Row


def init_db():
    conn.execute("""
    CREATE TABLE IF NOT EXISTS jobs (
      id TEXT PRIMARY KEY,
      command TEXT NOT NULL,
      status TEXT NOT NULL,
      result TEXT,
      created_at TEXT NOT NULL,
      started_at TEXT,
      finished_at TEXT,
      error TEXT
    )
    """)
    conn.commit()


def enqueue_job(command: str):
    jid = str(uuid.uuid4())
    conn.execute("INSERT INTO jobs (id, command, status, created_at) VALUES (?, ?, 'queued', ?)", (jid, command, datetime.utcnow().isoformat()))
    conn.commit()
    return jid


def fetch_jobs(limit=100):
    rows = conn.execute("SELECT * FROM jobs ORDER BY datetime(created_at) DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def job_worker():
    while True:
        row = conn.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY datetime(created_at) ASC LIMIT 1").fetchone()
        if row is None:
            time.sleep(POLL_INTERVAL_SECONDS)
            continue

        conn.execute("UPDATE jobs SET status='running', started_at=? WHERE id=?", (datetime.utcnow().isoformat(), row["id"]))
        conn.commit()
        try:
            result = get_olt_client().run_command(row["command"])
            conn.execute("UPDATE jobs SET status='done', result=?, finished_at=? WHERE id=?", (result, datetime.utcnow().isoformat(), row["id"]))
        except Exception as exc:
            conn.execute("UPDATE jobs SET status='failed', error=?, finished_at=? WHERE id=?", (str(exc), datetime.utcnow().isoformat(), row["id"]))
        conn.commit()


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, code, html):
        body = html.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            html = (BASE_DIR / "templates" / "index.html").read_text()
            return self._send_html(200, html)
        if path == "/api/onus":
            return self._send_json(200, {"onus": get_olt_client().get_onu_list(), "timestamp": datetime.utcnow().isoformat()})
        if path.startswith("/api/power/"):
            sn = path.split("/api/power/", 1)[1]
            return self._send_json(200, get_olt_client().get_onu_power(sn))
        if path == "/api/jobs":
            return self._send_json(200, {"jobs": fetch_jobs()})
        return self._send_json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/api/jobs":
            return self._send_json(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length", "0"))
        data = json.loads(self.rfile.read(length) or b"{}")
        command = (data.get("command") or "").strip()
        if not command:
            return self._send_json(400, {"error": "command is required"})
        return self._send_json(201, {"job_id": enqueue_job(command), "status": "queued"})


def run():
    init_db()
    threading.Thread(target=job_worker, daemon=True).start()
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Server listening on :{port}")
    server.serve_forever()


if __name__ == "__main__":
    run()
