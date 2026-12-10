# RUET BYTE CITY — Night Watch

Native Python FastAPI backend for **RUET BYTE CITY AI Hackathon — Mission 01: Night Watch** (Phase 1 environment setup, no Docker).

## Project Structure

```text
night-watch/
├── app/
│   ├── __init__.py
│   ├── main.py
│   ├── config.py
│   ├── api/
│   │   ├── __init__.py
│   │   ├── health.py
│   │   └── decide.py
│   ├── schemas/
│   │   ├── __init__.py
│   │   └── events.py
│   ├── engine/
│   │   └── __init__.py
│   ├── ledger/
│   │   └── __init__.py
│   ├── services/
│   │   └── __init__.py
│   └── database/
│       ├── __init__.py
│       └── connection.py
├── tests/
│   └── test_health.py
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

## Local Setup & Run Instructions (Windows PowerShell)

Run these commands from the `night-watch` directory:

1. **Create virtual environment (Python 3.12):**
   ```powershell
   python -m venv .venv
   ```

2. **Activate virtual environment:**
   ```powershell
   .\.venv\Scripts\Activate.ps1
   ```
   *(If PowerShell blocks script execution, run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` first, then activate.)*

3. **Install dependencies:**
   ```powershell
   python -m pip install --upgrade pip
   pip install -r requirements.txt
   ```

4. **Configure `.env`:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Edit `.env` to set your local `DATABASE_URL` when ready to connect PostgreSQL. `GET /health` works without a running database.

5. **Start FastAPI locally:**
   ```powershell
   uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
   ```

6. **Open Swagger documentation:**
   Visit [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) in your browser.

7. **Run tests:**
   ```powershell
   python -m pytest
   ```

## Local PostgreSQL Database Setup

`GET /health` does not require PostgreSQL. For upcoming phases that persist data:

1. Install PostgreSQL natively on Windows (from [https://www.postgresql.org/download/windows/](https://www.postgresql.org/download/windows/)) and ensure the `postgresql` Windows service is running on port `5432`.
2. Open `psql` (or pgAdmin / SQL Shell) as the `postgres` superuser and create the database:
   ```sql
   CREATE DATABASE night_watch;
   ```
   *(Optional dedicated user)*:
   ```sql
   CREATE USER night_watch_user WITH PASSWORD 'your_secure_password';
   GRANT ALL PRIVILEGES ON DATABASE night_watch TO night_watch_user;
   ```
3. Update `DATABASE_URL` in `.env`:
   ```env
   DATABASE_URL=postgresql+psycopg://postgres:your_secure_password@localhost:5432/night_watch
   ```

## Native Deployment Readiness (Railway / Render — No Docker)

Both Railway and Render support native Python builds using `requirements.txt` and inject `PORT` and `DATABASE_URL` automatically:

- **Build command:**
  ```bash
  pip install -r requirements.txt
  ```
- **Start command (either works):**
  ```bash
  uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
  ```
  or:
  ```bash
  python -m app.main
  ```
- `app/config.py` reads `PORT` (defaulting to `8000`) and automatically normalizes `postgres://` or `postgresql://` connection strings from Railway/Render to `postgresql+psycopg://` for SQLAlchemy 2.x with `psycopg` 3.
