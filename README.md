# VSOL OLT Management System (Telnet)

Web-based OLT management system with:
- ONU list and live status
- RX/TX power reading per ONU
- **Job Queue System** (priority focus)
- Telnet execution against VSOL OLT

## Run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open `http://localhost:8080`

## Telnet configuration

By default app runs in mock mode (`OLT_MOCK=1`).
To use a real VSOL OLT:

```bash
export OLT_MOCK=0
export OLT_HOST=192.168.1.100
export OLT_PORT=23
export OLT_USERNAME=admin
export OLT_PASSWORD=admin
python app.py
```

## API

- `GET /api/onus`
- `GET /api/power/<onu_sn>`
- `GET /api/jobs`
- `POST /api/jobs` with JSON `{ "command": "show onu all" }`
