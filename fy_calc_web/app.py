import csv
import io
import json
import math
import os
import re
import shutil
import sqlite3
import threading
import time
from collections import deque
from io import StringIO
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from flask import Flask, Response, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.utils import secure_filename
import numpy as np
from werkzeug.security import check_password_hash

try:
    import joblib
    import torch
    import torch.nn as nn
except Exception:  # pragma: no cover
    joblib = None
    torch = None
    nn = None

# Some demo deployments want the web UI even if inference deps are missing.
# Keep imports independent so "torch missing" doesn't also disable joblib.
try:  # pragma: no cover
    import joblib as _joblib  # type: ignore

    if joblib is None:
        joblib = _joblib
except Exception:  # pragma: no cover
    joblib = None

try:  # pragma: no cover
    import torch as _torch  # type: ignore
    import torch.nn as _nn  # type: ignore

    if torch is None:
        torch = _torch
    if nn is None:
        nn = _nn
except Exception:  # pragma: no cover
    torch = None
    nn = None


@dataclass(frozen=True)
class AppConfig:
    # 默认 CSV 在工程根目录（`fy_calc_web/..`），避免从 `fy_calc_web` 启动时报找不到文件
    csv_path: str = os.environ.get(
        "FY_CSV_PATH",
        str(Path(__file__).resolve().parent.parent / "FY_measurements_noerr.csv"),
    )
    db_path: str = os.environ.get(
        "FY_DB_PATH", str(Path(__file__).resolve().parent / "fy_calc.db")
    )
    default_preview_n: int = int(os.environ.get("FY_PREVIEW_N", "200"))
    max_preview_n: int = int(os.environ.get("FY_MAX_PREVIEW_N", "2000"))
    upload_max_mb: int = int(os.environ.get("FY_UPLOAD_MAX_MB", "200"))
    spec_limits_path: str = os.environ.get(
        "FY_SPEC_LIMITS_PATH", str(Path(__file__).resolve().parent.parent / "spec_limits.csv")
    )


CONFIG = AppConfig()
APP = Flask(__name__)
APP.config["MAX_CONTENT_LENGTH"] = CONFIG.upload_max_mb * 1024 * 1024
APP.secret_key = os.environ.get("FY_SECRET_KEY") or os.urandom(24).hex()
APP.config["SESSION_COOKIE_HTTPONLY"] = True
APP.config["SESSION_COOKIE_SAMESITE"] = "Lax"
APP.config["SESSION_COOKIE_SECURE"] = os.environ.get("FY_COOKIE_SECURE", "0") == "1"

AUTH_ENABLED = os.environ.get("FY_AUTH_ENABLED", "1") == "1"
AUTH_USER = os.environ.get("FY_AUTH_USER", "admin")
AUTH_PASSWORD = os.environ.get("FY_AUTH_PASSWORD", "admin")
# Demo-first defaults:
# - FY_NO_DB=1: run without SQLite (history resets on restart)
# - ingest autorun enabled (poll every 100s; delete incoming copy on success)
# Env vars still override these defaults.
NO_DB = os.environ.get("FY_NO_DB", "1") == "1"


class _NoDbStore:
    """In-memory store for demo mode (FY_NO_DB=1). Resets on restart."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next_ingest_id = 1
        self._next_report_id = 1
        self._ingest_max = 300
        self._reports_max = 500
        self._ingest_order: deque[int] = deque()
        self._ingest_by_id: Dict[int, Dict[str, Any]] = {}
        self._reports_order: deque[int] = deque()
        self._report_by_id: Dict[int, Dict[str, Any]] = {}
        self._events_by_report: Dict[int, List[Dict[str, Any]]] = {}
        self._ref_panel_by_report: Dict[int, Dict[str, Any]] = {}

    def add_ingest_record(self, record: Dict[str, Any]) -> int:
        with self._lock:
            rid = int(self._next_ingest_id)
            self._next_ingest_id += 1
            rec = dict(record)
            rec["id"] = rid
            self._ingest_by_id[rid] = rec
            self._ingest_order.appendleft(rid)
            while len(self._ingest_order) > self._ingest_max:
                old = int(self._ingest_order.pop())
                self._ingest_by_id.pop(old, None)
            return rid

    def get_ingest_record(self, record_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            r = self._ingest_by_id.get(int(record_id))
            return dict(r) if isinstance(r, dict) else None

    def list_ingest_records(self, limit: int) -> List[Dict[str, Any]]:
        limit = max(1, int(limit))
        out: List[Dict[str, Any]] = []
        with self._lock:
            for rid in list(self._ingest_order)[:limit]:
                r = self._ingest_by_id.get(int(rid))
                if isinstance(r, dict):
                    out.append(dict(r))
        return out

    def add_alarm_report(self, report: Dict[str, Any], events: List[Dict[str, Any]]) -> int:
        with self._lock:
            rid = int(self._next_report_id)
            self._next_report_id += 1
            rep = dict(report)
            rep["id"] = rid
            self._report_by_id[rid] = rep
            self._events_by_report[rid] = list(events or [])
            self._reports_order.appendleft(rid)
            while len(self._reports_order) > self._reports_max:
                old = int(self._reports_order.pop())
                self._report_by_id.pop(old, None)
                self._events_by_report.pop(old, None)
                self._ref_panel_by_report.pop(old, None)
            return rid

    def get_alarm_report(self, report_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            r = self._report_by_id.get(int(report_id))
            return dict(r) if isinstance(r, dict) else None

    def list_alarm_reports(self, limit: int) -> List[Dict[str, Any]]:
        limit = max(1, int(limit))
        out: List[Dict[str, Any]] = []
        with self._lock:
            for rid in list(self._reports_order)[:limit]:
                r = self._report_by_id.get(int(rid))
                if isinstance(r, dict):
                    out.append(dict(r))
        return out

    def get_alarm_events(self, report_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._events_by_report.get(int(report_id)) or []
            return [dict(x) for x in rows if isinstance(x, dict)]

    def upsert_alarm_ref_panel(self, *, report_id: int, payload: Dict[str, Any]) -> None:
        rid = int(report_id)
        if rid <= 0:
            return
        with self._lock:
            self._ref_panel_by_report[rid] = dict(payload)

    def get_alarm_ref_panel(self, report_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            r = self._ref_panel_by_report.get(int(report_id))
            return dict(r) if isinstance(r, dict) else None


NO_DB_STORE = _NoDbStore() if NO_DB else None

_DATA: Optional[pd.DataFrame] = None
BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
UPLOAD_DIR = Path(os.environ.get("FY_UPLOAD_DIR", str(ROOT_DIR / "uploads"))).resolve()
INFER_DIR = Path(os.environ.get("FY_INFER_DIR", str(UPLOAD_DIR / "infer"))).resolve()
ALARM_DIR = Path(os.environ.get("FY_ALARM_DIR", str(UPLOAD_DIR / "alarms"))).resolve()
LSTM_DIR = Path(os.environ.get("FY_LSTM_DIR", str(ROOT_DIR / "LSTM"))).resolve()
LSTM_TREND_DIR = Path(
    os.environ.get("FY_LSTM_TREND_DIR", str(ROOT_DIR / "LSTM_trend"))
).resolve()
LSTM_5STEP_DIR = Path(os.environ.get("FY_LSTM_5STEP_DIR", str(ROOT_DIR / "LSTM_5step"))).resolve()
INFER_DEVICE = os.environ.get("FY_INFER_DEVICE", "auto")
SPEC_LIMITS_PATH = Path(CONFIG.spec_limits_path).resolve()

MODEL_SEARCH_DIRS = [BASE_DIR, ROOT_DIR]

# simple file-ingest interface (for progress demo / MVP)
INGEST_INCOMING_DIR = Path(os.environ.get("FY_INGEST_INCOMING_DIR", str(UPLOAD_DIR / "incoming"))).resolve()
INGEST_PATTERN = os.environ.get("FY_INGEST_PATTERN", "*.txt")
INGEST_STABLE_SECONDS = int(os.environ.get("FY_INGEST_STABLE_SECONDS", "3"))
# Default ON: for realtime ingest, successfully processed incoming copies should be cleaned up.
INGEST_DELETE_ON_SUCCESS = os.environ.get("FY_INGEST_DELETE_ON_SUCCESS", "1") == "1"
# Default ON for demo: no need to set env vars each time.
INGEST_AUTORUN = os.environ.get("FY_INGEST_AUTORUN", "1") == "1"
INGEST_POLL_SECONDS = int(os.environ.get("FY_INGEST_POLL_SECONDS", "100"))
INGEST_AUTORUN_MAX_PER_CYCLE = int(os.environ.get("FY_INGEST_AUTORUN_MAX_PER_CYCLE", "50"))
INGEST_RUN_MODELS = os.environ.get("FY_INGEST_RUN_MODELS", "1") == "1"
# Dedup is optional; default off to avoid hiding repeated demo runs.
INGEST_DEDUP = os.environ.get("FY_INGEST_DEDUP", "0") == "1"
INGEST_ROLLING_DEFAULT = os.environ.get("FY_INGEST_ROLLING", "0") == "1"
# Optional: force which feature set ingest uses (e.g. 01008XL / 16001XL / 16003YR).
INGEST_FEATURE_KEY = (os.environ.get("FY_INGEST_FEATURE_KEY", "") or "").strip()
INGEST_AUTORUN_PAUSED = os.environ.get("FY_INGEST_AUTORUN_PAUSED", "0") == "1"

_INGEST_SEEN: Dict[str, Dict[str, Any]] = {}
_INGEST_PROCESSING: set[str] = set()
_INGEST_PROCESSING_LOCK = threading.Lock()
_INGEST_AUTORUN_THREAD: Optional[threading.Thread] = None

# ingest feeder demo (server-side file dropper, controlled from /ingest UI)
FEEDER_SOURCE_DIR = Path(os.environ.get("FY_FEEDER_SOURCE_DIR", str(UPLOAD_DIR / "feeder_source"))).resolve()
FEEDER_ENABLED = os.environ.get("FY_FEEDER_ENABLED", "1") == "1"
FEEDER_DEFAULT_INTERVAL_SECONDS = int(os.environ.get("FY_FEEDER_INTERVAL_SECONDS", "100"))
FEEDER_DEFAULT_BATCH = int(os.environ.get("FY_FEEDER_BATCH", "1"))
_FEEDER_LOCK = threading.Lock()
_FEEDER_THREAD: Optional[threading.Thread] = None
_FEEDER_STOP: Optional[threading.Event] = None
_FEEDER_STATE: Dict[str, Any] = {
    "running": False,
    "started_at": None,
    "interval_seconds": FEEDER_DEFAULT_INTERVAL_SECONDS,
    "batch": FEEDER_DEFAULT_BATCH,
    "source": "",
    "dropped": 0,
    "last_drop": None,
    "last_error": None,
}

# Alarm rule A support for multi-step models:
# - "step1" (default): only compute rule A (large jump) on step1 predictions
# - "all": compute rule A on step1..stepH predictions
ALARM_A_MULTI_STEP = os.environ.get("FY_ALARM_A_MULTI_STEP", "step1").strip().lower()
ALARM_C_WINDOW = int(os.environ.get("FY_ALARM_C_WINDOW", "8"))
ALARM_E_WINDOW = int(os.environ.get("FY_ALARM_E_WINDOW", "6"))


def _apply_ingest_cli_overrides(args) -> None:
    """Optional CLI overrides so demo runs don't require many env vars."""

    global INGEST_INCOMING_DIR
    global INGEST_PATTERN
    global INGEST_STABLE_SECONDS
    global INGEST_DELETE_ON_SUCCESS
    global INGEST_AUTORUN
    global INGEST_POLL_SECONDS
    global INGEST_AUTORUN_MAX_PER_CYCLE
    global INGEST_RUN_MODELS
    global INGEST_DEDUP

    if getattr(args, "ingest_demo", False):
        INGEST_INCOMING_DIR = (UPLOAD_DIR / "incoming_demo_100s1").resolve()
        INGEST_PATTERN = "*.txt"
        INGEST_STABLE_SECONDS = 3
        INGEST_AUTORUN = True
        INGEST_POLL_SECONDS = 100
        INGEST_AUTORUN_MAX_PER_CYCLE = 50
        INGEST_RUN_MODELS = True
        INGEST_DELETE_ON_SUCCESS = False
        INGEST_DEDUP = False

    incoming = (getattr(args, "ingest_incoming_dir", "") or "").strip()
    if incoming:
        INGEST_INCOMING_DIR = Path(incoming).resolve()

    if getattr(args, "ingest_poll_seconds", None) is not None:
        INGEST_POLL_SECONDS = max(1, int(args.ingest_poll_seconds))

    if getattr(args, "ingest_stable_seconds", None) is not None:
        INGEST_STABLE_SECONDS = max(0, int(args.ingest_stable_seconds))

    if getattr(args, "ingest_max_per_cycle", None) is not None:
        INGEST_AUTORUN_MAX_PER_CYCLE = max(1, int(args.ingest_max_per_cycle))

    if getattr(args, "ingest_run_models", None) is True:
        INGEST_RUN_MODELS = True
    if getattr(args, "ingest_skip_models", None) is True:
        INGEST_RUN_MODELS = False

    if getattr(args, "ingest_delete_on_success", None) is True:
        INGEST_DELETE_ON_SUCCESS = True
    if getattr(args, "ingest_keep_on_success", None) is True:
        INGEST_DELETE_ON_SUCCESS = False

    try:
        INGEST_INCOMING_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass


def _feeder_list_sources() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        FEEDER_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        return out
    for p in sorted(FEEDER_SOURCE_DIR.glob("*.txt")):
        try:
            st = p.stat()
            out.append(
                {
                    "name": p.name,
                    "size": int(getattr(st, "st_size", 0) or 0),
                    "mtime": datetime.fromtimestamp(getattr(st, "st_mtime", 0) or 0).isoformat(),
                }
            )
        except Exception:
            out.append({"name": p.name})
    return out


def _feeder_is_running() -> bool:
    return bool(_FEEDER_THREAD and _FEEDER_THREAD.is_alive())


def _feeder_stop() -> None:
    global _FEEDER_THREAD, _FEEDER_STOP
    with _FEEDER_LOCK:
        if _FEEDER_STOP:
            _FEEDER_STOP.set()
        _FEEDER_STATE["running"] = False
    t = _FEEDER_THREAD
    if t and t.is_alive():
        try:
            t.join(timeout=2.0)
        except Exception:
            pass


def _feeder_start(*, source_name: str, interval_seconds: int, batch: int) -> Dict[str, Any]:
    global _FEEDER_THREAD, _FEEDER_STOP
    if not FEEDER_ENABLED:
        return {"started": False, "error": "feeder disabled"}

    safe = Path(source_name).name
    if not safe:
        return {"started": False, "error": "missing source"}

    try:
        FEEDER_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    src = (FEEDER_SOURCE_DIR / safe).resolve()
    try:
        src.relative_to(FEEDER_SOURCE_DIR)
    except ValueError:
        return {"started": False, "error": "invalid source"}
    if not src.exists() or not src.is_file():
        return {"started": False, "error": f"source not found: {safe}"}

    interval_seconds = max(1, int(interval_seconds))
    batch = max(1, min(50, int(batch)))

    with _FEEDER_LOCK:
        if _feeder_is_running():
            return {"started": False, "error": "already running"}
        _FEEDER_STOP = threading.Event()
        _FEEDER_STATE.update(
            {
                "running": True,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "interval_seconds": interval_seconds,
                "batch": batch,
                "source": safe,
                "last_error": None,
            }
        )

        def _loop():
            cycle = 0
            while True:
                with _FEEDER_LOCK:
                    stop_evt = _FEEDER_STOP
                if stop_evt and stop_evt.is_set():
                    break
                cycle += 1
                try:
                    INGEST_INCOMING_DIR.mkdir(parents=True, exist_ok=True)
                    for i in range(batch):
                        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                        name = f"demo_{ts}_{cycle:04d}_{i+1:02d}_{safe}"
                        dest = (INGEST_INCOMING_DIR / name).resolve()
                        try:
                            dest.relative_to(INGEST_INCOMING_DIR)
                        except ValueError:
                            raise RuntimeError("invalid dest")
                        tmp = dest.with_suffix(dest.suffix + ".tmp")
                        shutil.copyfile(src, tmp)
                        os.replace(tmp, dest)
                        with _FEEDER_LOCK:
                            _FEEDER_STATE["dropped"] = int(_FEEDER_STATE.get("dropped") or 0) + 1
                            _FEEDER_STATE["last_drop"] = datetime.now(timezone.utc).isoformat()
                except Exception as e:
                    with _FEEDER_LOCK:
                        _FEEDER_STATE["last_error"] = str(e)
                with _FEEDER_LOCK:
                    stop_evt = _FEEDER_STOP
                if stop_evt and stop_evt.wait(interval_seconds):
                    break
            with _FEEDER_LOCK:
                _FEEDER_STATE["running"] = False

        t = threading.Thread(target=_loop, name="fy_ingest_feeder", daemon=True)
        _FEEDER_THREAD = t
        t.start()

    return {"started": True}


def _is_logged_in() -> bool:
    return session.get("fy_user") == AUTH_USER


def _is_public_path(path: str) -> bool:
    if not path:
        return True
    if path.startswith("/static/"):
        return True
    if path in ("/login", "/logout"):
        return True
    return False


@APP.before_request
def _enforce_login():
    if not AUTH_ENABLED:
        return None
    if _is_public_path(request.path):
        return None
    if _is_logged_in():
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "auth required", "login": url_for("login")}), 401
    return redirect(url_for("login", next=request.full_path if request.query_string else request.path))


@APP.context_processor
def _inject_auth_context():
    return {
        "auth_enabled": AUTH_ENABLED,
        "logged_in_user": session.get("fy_user"),
        "no_db_demo": NO_DB,
    }


def _check_password(user: str, password: str) -> bool:
    if user != AUTH_USER:
        return False
    stored = AUTH_PASSWORD or ""
    # Allow either plaintext or werkzeug hash.
    if stored.startswith("pbkdf2:") or stored.startswith("scrypt:"):
        return bool(check_password_hash(stored, password))
    return stored == password


@APP.get("/login")
def login():
    if not AUTH_ENABLED:
        return redirect(url_for("index"))
    if _is_logged_in():
        return redirect(url_for("index"))
    nxt = (request.args.get("next") or "").strip()
    return render_template("login.html", next=nxt)


@APP.post("/login")
def login_post():
    if not AUTH_ENABLED:
        return redirect(url_for("index"))
    user = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    nxt = (request.form.get("next") or "").strip()
    if not _check_password(user, password):
        return render_template("login.html", next=nxt, error="用户名或密码错误"), 401
    session["fy_user"] = AUTH_USER
    # prevent open redirects; only allow internal paths
    if nxt and nxt.startswith("/") and not nxt.startswith("//"):
        return redirect(nxt)
    return redirect(url_for("index"))


@APP.get("/logout")
def logout():
    session.pop("fy_user", None)
    return redirect(url_for("login"))


def _find_existing_dir(rel_name: str) -> Optional[Path]:
    for base in MODEL_SEARCH_DIRS:
        cand = (base / rel_name).resolve()
        if cand.exists() and cand.is_dir():
            return cand
    return None


def _any_exists(base: Path, names: List[str]) -> bool:
    return any((base / n).exists() for n in names)


def _auto_select_model_dirs() -> None:
    """Auto select model directories when env vars are not set.

    This makes it easy to run the site on another machine: as long as the
    model folders are placed either next to `app.py` or next to the repo root,
    the website can discover them without extra configuration.
    """

    global LSTM_DIR, LSTM_5STEP_DIR

    if "FY_LSTM_DIR" not in os.environ:
        # Prefer exported 1-step artifacts if present.
        preferred = _find_existing_dir("LSTM_1step_sanitycheck_out")
        if preferred and (preferred / "scaler.pkl").exists() and (preferred / "lstm_model.pth").exists():
            LSTM_DIR = preferred

    if "FY_LSTM_5STEP_DIR" not in os.environ:
        # Prefer exported 5-step artifacts if present.
        preferred = _find_existing_dir("LSTM_5step_out")
        if preferred and (preferred / "scaler.pkl").exists() and _any_exists(
            preferred, ["lstm_5step_model.pth", "lstm_model.pth"]
        ):
            LSTM_5STEP_DIR = preferred


_auto_select_model_dirs()

LSTM_1STEP_Y_DIR = _find_existing_dir("LSTM_1step_01008XL_Y_out") or (ROOT_DIR / "LSTM_1step_01008XL_Y_out").resolve()
LSTM_1STEP_Z_DIR = _find_existing_dir("LSTM_1step_01008XL_Z_out") or (ROOT_DIR / "LSTM_1step_01008XL_Z_out").resolve()
LSTM_5STEP_Y_DIR = _find_existing_dir("LSTM_5step_01008XL_Y_out") or (ROOT_DIR / "LSTM_5step_01008XL_Y_out").resolve()
LSTM_5STEP_Z_DIR = _find_existing_dir("LSTM_5step_01008XL_Z_out") or (ROOT_DIR / "LSTM_5step_01008XL_Z_out").resolve()
LSTM_5STEP_16001XL_X_DIR = _find_existing_dir("LSTM_5step_16001XL_X_out") or (ROOT_DIR / "LSTM_5step_16001XL_X_out").resolve()
LSTM_5STEP_16001XL_Y_DIR = _find_existing_dir("LSTM_5step_16001XL_Y_out") or (ROOT_DIR / "LSTM_5step_16001XL_Y_out").resolve()
LSTM_5STEP_16001XL_Z_DIR = _find_existing_dir("LSTM_5step_16001XL_Z_out") or (ROOT_DIR / "LSTM_5step_16001XL_Z_out").resolve()
LSTM_5STEP_16003YR_X_DIR = _find_existing_dir("LSTM_5step_16003YR_X_out") or (ROOT_DIR / "LSTM_5step_16003YR_X_out").resolve()
LSTM_5STEP_16003YR_Y_DIR = _find_existing_dir("LSTM_5step_16003YR_Y_out") or (ROOT_DIR / "LSTM_5step_16003YR_Y_out").resolve()
LSTM_5STEP_16003YR_Z_DIR = _find_existing_dir("LSTM_5step_16003YR_Z_out") or (ROOT_DIR / "LSTM_5step_16003YR_Z_out").resolve()

_SPEC_LIMITS_LSL_USL: Optional[Dict[str, Tuple[Optional[float], Optional[float]]]] = None
_SPEC_LIMITS_LSL_USL_MTIME: Optional[float] = None


def _resolve_csv_path(name: str) -> Path:
    """将配置中的 CSV 路径解析为绝对路径。

    - 绝对路径：原样使用；
    - 相对路径：相对于 fy_calc_web 目录解析（这样 `..\\xxx.csv` 会正确指向工程根目录）。
    """
    p = Path(name)
    if not p.is_absolute():
        p = (BASE_DIR / p).resolve()
    return p


def _resolve_csv_by_name(name: str) -> Path:
    """允许从 ROOT_DIR 或 UPLOAD_DIR 选择 csv，禁止路径穿越。"""
    if not name:
        raise ValueError("name is required")
    safe = Path(name).name
    candidates = [ROOT_DIR / safe, UPLOAD_DIR / safe]
    for c in candidates:
        if c.exists() and c.is_file() and c.suffix.lower() == ".csv":
            return c
    raise FileNotFoundError(safe)


def _resolve_lstm_result_path(name: str) -> Path:
    p = Path(name)
    if p.is_absolute():
        raise ValueError("only relative filename is allowed")
    p = (LSTM_DIR / p).resolve()
    try:
        p.relative_to(LSTM_DIR)
    except ValueError as e:
        raise ValueError("invalid path") from e
    return p


def _resolve_lstm_asset_path(name: str) -> Path:
    p = _resolve_lstm_result_path(name)
    if p.suffix.lower() not in (".csv", ".png", ".jpg", ".jpeg"):
        raise ValueError("unsupported file type")
    return p


def _resolve_lstm_trend_path(name: str) -> Path:
    p = Path(name)
    if p.is_absolute():
        raise ValueError("only relative filename is allowed")
    p = (LSTM_TREND_DIR / p).resolve()
    try:
        p.relative_to(LSTM_TREND_DIR)
    except ValueError as e:
        raise ValueError("invalid path") from e
    return p


def _resolve_lstm_trend_asset_path(name: str) -> Path:
    p = _resolve_lstm_trend_path(name)
    if p.suffix.lower() not in (".csv", ".png", ".jpg", ".jpeg"):
        raise ValueError("unsupported file type")
    return p


CURRENT_CSV_PATH: Path = _resolve_csv_path(CONFIG.csv_path)


@dataclass
class ComputedResult:
    mode: str  # "basic" or "formula"
    result: pd.Series
    inputs: Dict[str, pd.Series]
    input_order: List[str]
    formula: Optional[str] = None


FORMULA_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_]*")


def db_connect() -> sqlite3.Connection:
    if NO_DB:
        raise RuntimeError("database disabled (FY_NO_DB=1)")
    conn = sqlite3.connect(CONFIG.db_path)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema() -> None:
    if NO_DB:
        return
    with db_connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              created_at TEXT NOT NULL,
              source_csv TEXT NOT NULL,
              col_a TEXT NOT NULL,
              col_b TEXT NOT NULL,
              op TEXT NOT NULL,
              limit_value REAL NULL,
              stats_json TEXT NOT NULL,
              formula TEXT NULL
            );

            CREATE TABLE IF NOT EXISTS run_values (
              run_id INTEGER NOT NULL,
              idx INTEGER NOT NULL,
              pvi TEXT NULL,
              date TEXT NULL,
              time TEXT NULL,
              a REAL NULL,
              b REAL NULL,
              r REAL NULL,
              PRIMARY KEY (run_id, idx),
              FOREIGN KEY (run_id) REFERENCES runs(id)
            );

            CREATE INDEX IF NOT EXISTS idx_run_values_run_id ON run_values(run_id);

            CREATE TABLE IF NOT EXISTS formula_templates (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              name TEXT NOT NULL,
              formula TEXT NOT NULL,
              description TEXT NULL,
              version INTEGER NOT NULL DEFAULT 1,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_formula_templates_name ON formula_templates(name);

            CREATE TABLE IF NOT EXISTS formula_template_versions (
              template_id INTEGER NOT NULL,
              version INTEGER NOT NULL,
              formula TEXT NOT NULL,
              description TEXT NULL,
              updated_at TEXT NOT NULL,
              PRIMARY KEY (template_id, version),
              FOREIGN KEY (template_id) REFERENCES formula_templates(id)
            );

            CREATE TABLE IF NOT EXISTS alarm_reports (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              created_at TEXT NOT NULL,
              source_csv TEXT NOT NULL,
              model_id TEXT NOT NULL,
              feature_col TEXT NOT NULL,
              lsl REAL NULL,
              usl REAL NULL,
              n_total INTEGER NOT NULL,
              n_alarm INTEGER NOT NULL,
              confusion_json TEXT NULL,
              report_csv TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_alarm_reports_created_at ON alarm_reports(created_at);

            CREATE TABLE IF NOT EXISTS alarm_events (
              report_id INTEGER NOT NULL,
              idx INTEGER NOT NULL,
              step INTEGER NULL,
              ts TEXT NULL,
              pvi TEXT NULL,
              predicted REAL NULL,
              true_value REAL NULL,
              base_status TEXT NULL,
              has_a INTEGER NULL,
              has_d INTEGER NULL,
              has_c INTEGER NULL,
              has_e INTEGER NULL,
              status TEXT NOT NULL,
              PRIMARY KEY (report_id, idx),
              FOREIGN KEY (report_id) REFERENCES alarm_reports(id)
            );

            CREATE INDEX IF NOT EXISTS idx_alarm_events_report_id ON alarm_events(report_id);

            CREATE TABLE IF NOT EXISTS ingest_files (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              processed_at TEXT NOT NULL,
              file_name TEXT NOT NULL,
              n_rows INTEGER NOT NULL,
              last_ts TEXT NULL,
              x_value REAL NULL,
              y_value REAL NULL,
              z_value REAL NULL,
              x_lsl REAL NULL,
              x_usl REAL NULL,
              y_lsl REAL NULL,
              y_usl REAL NULL,
              z_lsl REAL NULL,
              z_usl REAL NULL,
              x_oos INTEGER NULL,
              y_oos INTEGER NULL,
              z_oos INTEGER NULL,
              alarm_x_report_id INTEGER NULL,
              alarm_y_report_id INTEGER NULL,
              alarm_z_report_id INTEGER NULL,
              alarm_x_n_alarm INTEGER NULL,
              alarm_y_n_alarm INTEGER NULL,
              alarm_z_n_alarm INTEGER NULL,
              status TEXT NOT NULL,
              message TEXT NULL
            );

            CREATE TABLE IF NOT EXISTS alarm_ref_panels (
              report_id INTEGER PRIMARY KEY,
              created_at TEXT NOT NULL,
              file_name TEXT NULL,
              feature_col TEXT NULL,
              model_id TEXT NULL,
              ref_panel_json TEXT NOT NULL
            );
            """
        )
        ingest_info = {
            row["name"] for row in conn.execute("PRAGMA table_info('ingest_files')").fetchall()
        }
        if "ref_panel_json" not in ingest_info:
            conn.execute("ALTER TABLE ingest_files ADD COLUMN ref_panel_json TEXT NULL")
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_alarm_ref_panels_created_at ON alarm_ref_panels(created_at)")
        except Exception:
            pass
        info = {
            row["name"]
            for row in conn.execute("PRAGMA table_info('runs')").fetchall()
        }
        if "limit_value" not in info:
            conn.execute("ALTER TABLE runs ADD COLUMN limit_value REAL NULL")
        if "formula" not in info:
            conn.execute("ALTER TABLE runs ADD COLUMN formula TEXT NULL")

        # alarm_events schema extensions (status -> base_status + has_a + step)
        alarm_evt_info = {
            row["name"]
            for row in conn.execute("PRAGMA table_info('alarm_events')").fetchall()
        }
        if "step" not in alarm_evt_info:
            conn.execute("ALTER TABLE alarm_events ADD COLUMN step INTEGER NULL")
        if "base_status" not in alarm_evt_info:
            conn.execute("ALTER TABLE alarm_events ADD COLUMN base_status TEXT NULL")
        if "has_a" not in alarm_evt_info:
            conn.execute("ALTER TABLE alarm_events ADD COLUMN has_a INTEGER NULL")
        if "has_d" not in alarm_evt_info:
            conn.execute("ALTER TABLE alarm_events ADD COLUMN has_d INTEGER NULL")
        if "has_c" not in alarm_evt_info:
            conn.execute("ALTER TABLE alarm_events ADD COLUMN has_c INTEGER NULL")
        if "has_e" not in alarm_evt_info:
            conn.execute("ALTER TABLE alarm_events ADD COLUMN has_e INTEGER NULL")
        if "pvi" not in alarm_evt_info:
            conn.execute("ALTER TABLE alarm_events ADD COLUMN pvi TEXT NULL")

        # ingest_files schema extensions
        ingest_info = {
            row["name"]
            for row in conn.execute("PRAGMA table_info('ingest_files')").fetchall()
        }
        if "alarm_x_report_id" not in ingest_info:
            conn.execute("ALTER TABLE ingest_files ADD COLUMN alarm_x_report_id INTEGER NULL")
        if "alarm_y_report_id" not in ingest_info:
            conn.execute("ALTER TABLE ingest_files ADD COLUMN alarm_y_report_id INTEGER NULL")
        if "alarm_z_report_id" not in ingest_info:
            conn.execute("ALTER TABLE ingest_files ADD COLUMN alarm_z_report_id INTEGER NULL")
        if "alarm_x_n_alarm" not in ingest_info:
            conn.execute("ALTER TABLE ingest_files ADD COLUMN alarm_x_n_alarm INTEGER NULL")
        if "alarm_y_n_alarm" not in ingest_info:
            conn.execute("ALTER TABLE ingest_files ADD COLUMN alarm_y_n_alarm INTEGER NULL")
        if "alarm_z_n_alarm" not in ingest_info:
            conn.execute("ALTER TABLE ingest_files ADD COLUMN alarm_z_n_alarm INTEGER NULL")
        if "file_size" not in ingest_info:
            conn.execute("ALTER TABLE ingest_files ADD COLUMN file_size INTEGER NULL")
        if "file_mtime" not in ingest_info:
            conn.execute("ALTER TABLE ingest_files ADD COLUMN file_mtime REAL NULL")
        if "file_sha256" not in ingest_info:
            conn.execute("ALTER TABLE ingest_files ADD COLUMN file_sha256 TEXT NULL")
        if "dedup_of_id" not in ingest_info:
            conn.execute("ALTER TABLE ingest_files ADD COLUMN dedup_of_id INTEGER NULL")
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ingest_files_sha256 ON ingest_files(file_sha256)")
        except Exception:
            pass

        # seed default templates once
        try:
            n_tpl = int(conn.execute("SELECT COUNT(*) AS n FROM formula_templates").fetchone()["n"])
        except Exception:
            n_tpl = 0
        if n_tpl == 0:
            now = datetime.now(timezone.utc).isoformat()
            seeds = [
                ("冲孔公式一", "16002XL_Z[Z] + 0.40", "默认冲孔计算模板"),
                ("冲孔公式二", "(32018SR[y]+32018SL[y]+16033SL[y]+16033SR[y])/2+0.49", "默认冲孔计算模板"),
                ("冲孔公式三", "0.378*(16008SL[X]+16028SL[X])+0.122*(16008SR[X]+16028SR[X])-0.15", "默认冲孔计算模板"),
            ]
            for name, formula, desc in seeds:
                cur = conn.execute(
                    """
                    INSERT INTO formula_templates (name, formula, description, version, created_at, updated_at)
                    VALUES (?, ?, ?, 1, ?, ?)
                    """,
                    (name, formula, desc, now, now),
                )
                tpl_id = cur.lastrowid
                conn.execute(
                    """
                    INSERT INTO formula_template_versions (template_id, version, formula, description, updated_at)
                    VALUES (?, 1, ?, ?, ?)
                    """,
                    (tpl_id, formula, desc, now),
                )


def load_df() -> pd.DataFrame:
    global _DATA
    if _DATA is None:
        ensure_schema()
        _DATA = pd.read_csv(CURRENT_CSV_PATH, low_memory=False)
    return _DATA


def _convert_fy_txt_to_csv(txt_path: Path, out_prefix: str) -> Tuple[Path, Path]:
    """将 FY TXT 解析为 measurements.csv + measurements_noerr.csv，返回两个文件路径。"""
    raw_lines = txt_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    if len(raw_lines) < 3:
        raise ValueError("TXT 内容过短，疑似不是完整的 FY 导出")

    header_line = raw_lines[1]
    cols = header_line.split("\t")

    nominal_idx = None
    for i, line in enumerate(raw_lines):
        if line.startswith("NOMINAL"):
            nominal_idx = i
            break
    if nominal_idx is None:
        raise ValueError("找不到 NOMINAL 行，无法定位数据起始位置")

    data_text = "\n".join(raw_lines[nominal_idx + 1 :])
    df = pd.read_csv(
        StringIO(data_text),
        sep="\t",
        engine="python",
        header=None,
        names=cols,
        dtype=str,
    )

    id_cols = {"PVI", "Date", "Time", "CYCLE MODE"}
    for c in cols:
        if c in id_cols:
            continue
        df[c] = (
            df[c]
            .astype("string")
            .str.replace(",", "", regex=False)
            .str.strip()
            .replace({"": pd.NA, "nan": pd.NA, "None": pd.NA})
        )
        df[c] = pd.to_numeric(df[c], errors="coerce")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    out_meas = UPLOAD_DIR / f"{out_prefix}_measurements.csv"
    out_noerr = UPLOAD_DIR / f"{out_prefix}_measurements_noerr.csv"
    df.to_csv(out_meas, index=False, encoding="utf-8-sig")
    noerr_cols = [c for c in df.columns if not str(c).endswith("[err]")]
    df[noerr_cols].to_csv(out_noerr, index=False, encoding="utf-8-sig")
    return out_meas, out_noerr


def _parse_fy_txt_to_df(text: str) -> pd.DataFrame:
    """解析 FY TXT 的数据区（NOMINAL 后）并返回 DataFrame。"""
    raw_lines = text.splitlines()
    if len(raw_lines) < 3:
        raise ValueError("TXT 内容过短，疑似不是完整的 FY 导出")

    header_line = raw_lines[1]
    cols = header_line.split("\t")

    nominal_idx = None
    for i, line in enumerate(raw_lines):
        if line.startswith("NOMINAL"):
            nominal_idx = i
            break
    if nominal_idx is None:
        raise ValueError("找不到 NOMINAL 行，无法定位数据起始位置")

    data_text = "\n".join(raw_lines[nominal_idx + 1 :])
    df = pd.read_csv(
        StringIO(data_text),
        sep="\t",
        engine="python",
        header=None,
        names=cols,
        dtype=str,
    )

    id_cols = {"PVI", "Date", "Time", "CYCLE MODE"}
    for c in cols:
        if c in id_cols:
            continue
        df[c] = (
            df[c]
            .astype("string")
            .str.replace(",", "", regex=False)
            .str.strip()
            .replace({"": pd.NA, "nan": pd.NA, "None": pd.NA})
        )
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _infer_lstm_5step_latest_predictions(
    df: pd.DataFrame, *, feature_col: str, model_dir: Path, horizon: int
) -> Tuple[pd.DataFrame, int]:
    """Run 5-step inference on the latest lookback window.

    This returns a 1-row DataFrame containing:
    - timestamp (step1), predicted_value (step1)
    - ts_step2..H, pred_step2..H
    true_value columns are omitted because "future true" is unknown for realtime ingest.
    """
    if torch is None or joblib is None:
        raise RuntimeError("torch/joblib not available; cannot run inference")

    df = _sort_df_by_date_time(df)
    model_dir = Path(model_dir).resolve()
    look_back = _model_lookback(model_dir, 20)
    horizon = _model_horizon(model_dir, horizon)
    model, scaler = _load_5step_model_from_dir(model_dir)

    ts = _infer_make_timestamp(df)
    series = _infer_series_from_df(df, feature_col)
    arr = series.to_numpy(dtype=float).reshape(-1, 1)
    scaled = scaler.transform(arr)
    if len(scaled) < look_back:
        raise ValueError(f"data too short: need >= {look_back} rows (lookback)")

    x_win = scaled[-look_back:, 0].astype(np.float32, copy=False)
    x_t = torch.from_numpy(x_win.reshape(1, look_back, 1))  # type: ignore[union-attr]
    x_t = x_t.to(_get_device())  # type: ignore[union-attr]
    with torch.no_grad():  # type: ignore[union-attr]
        pred_scaled = model(x_t).detach().cpu().numpy()  # type: ignore[union-attr]

    pred_scaled = np.asarray(pred_scaled, dtype=float).reshape(1, horizon)
    pred_raw = scaler.inverse_transform(pred_scaled.reshape(-1, 1)).reshape(1, horizon)

    base_ts = str(ts.iloc[-1]) if len(ts) else "t"
    out: Dict[str, Any] = {
        "timestamp": [f"{base_ts} +1"],
        "predicted_value": [float(pred_raw[0, 0])],
    }
    for k in range(2, horizon + 1):
        out[f"ts_step{k}"] = [f"{base_ts} +{k}"]
        out[f"pred_step{k}"] = [float(pred_raw[0, k - 1])]
    return pd.DataFrame(out), int(horizon)


def _infer_lstm_5step_rolling_predictions(
    df: pd.DataFrame, *, feature_col: str, model_dir: Path, horizon: int
) -> Tuple[pd.DataFrame, int]:
    """Run 5-step inference in rolling mode over the full series.

    Returns an out_df containing per-sample step1..stepH predictions with aligned timestamps and true values:
      - timestamp / true_value / predicted_value (step1)
      - ts_step2..H / true_step2..H / pred_step2..H
    """
    if torch is None or joblib is None:
        raise RuntimeError("torch/joblib not available; cannot run inference")

    df = _sort_df_by_date_time(df)
    model_dir = Path(model_dir).resolve()
    look_back = _model_lookback(model_dir, 20)
    horizon = _model_horizon(model_dir, horizon)
    model, scaler = _load_5step_model_from_dir(model_dir)

    ts = _infer_make_timestamp(df)
    series = _infer_series_from_df(df, feature_col)
    arr = series.to_numpy(dtype=float).reshape(-1, 1)
    scaled = scaler.transform(arr)
    if len(scaled) <= look_back + horizon:
        raise ValueError(f"data too short: need > {look_back + horizon} rows (lookback+horizon)")

    X = []
    for i in range(len(scaled) - look_back - horizon + 1):
        X.append(scaled[i : i + look_back, 0])
    X = np.asarray(X, dtype=np.float32)
    X_t = torch.from_numpy(X).unsqueeze(-1)  # type: ignore[union-attr]
    X_t = X_t.to(_get_device())  # type: ignore[union-attr]
    with torch.no_grad():  # type: ignore[union-attr]
        pred_scaled = model(X_t).detach().cpu().numpy()  # type: ignore[union-attr]

    pred_scaled = np.asarray(pred_scaled, dtype=float).reshape(-1, horizon)
    pred_raw = scaler.inverse_transform(pred_scaled.reshape(-1, 1)).reshape(-1, horizon)
    n_samples = int(pred_raw.shape[0])

    true_raw = np.zeros_like(pred_raw)
    for i in range(n_samples):
        true_raw[i, :] = arr[i + look_back : i + look_back + horizon, 0]

    base_idx = np.arange(n_samples, dtype=int) + int(look_back)
    ts1 = ts.iloc[look_back : look_back + n_samples].astype(str).to_numpy()
    out_df = pd.DataFrame(
        {
            "timestamp": ts1,
            "true_value": true_raw[:, 0],
            "predicted_value": pred_raw[:, 0],
        },
        index=base_idx,
    )
    out_df["error"] = out_df["predicted_value"] - out_df["true_value"]
    for k in range(1, horizon):
        out_df[f"ts_step{k+1}"] = ts.iloc[look_back + k : look_back + k + n_samples].astype(str).to_numpy()
        out_df[f"true_step{k+1}"] = true_raw[:, k]
        out_df[f"pred_step{k+1}"] = pred_raw[:, k]
    return out_df, int(horizon)


def _ingest_try_create_5step_alarm(
    df: pd.DataFrame, *, source_file: str, model_id: str, rolling: bool
) -> Tuple[Optional[int], Optional[int], Optional[str]]:
    """Run 5-step model inference for one feature and create an alarm report.

    Returns: (report_id, n_alarm, error_message)
    """
    model_meta = next((m for m in _infer_model_registry() if str(m.get("id")) == model_id), None)
    if model_meta is None:
        return (None, None, f"unknown model: {model_id}")

    model_dir = Path(model_meta.get("dir")).resolve()
    horizon = int(model_meta.get("horizon") or 5)
    feature_col = str(model_meta.get("feature") or "").strip()
    if not feature_col:
        return (None, None, f"invalid model feature: {model_id}")
    if not _model_available_5step(model_dir):
        return (None, None, f"model files missing: {model_dir}")

    lsl, usl = get_spec_limits(feature_col)
    if lsl is None or usl is None:
        return (None, None, f"missing spec limits for {feature_col}")

    try:
        df_sorted = _sort_df_by_date_time(df)
        pvi_series = df_sorted["PVI"].astype(str).reset_index(drop=True) if "PVI" in df_sorted.columns else None
        pvi_as_of = str(df_sorted["PVI"].iloc[-1]) if "PVI" in df_sorted.columns and len(df_sorted) else None
        if rolling:
            out_df, hz = _infer_lstm_5step_rolling_predictions(
                df_sorted, feature_col=feature_col, model_dir=model_dir, horizon=horizon
            )
        else:
            out_df, hz = _infer_lstm_5step_latest_predictions(
                df_sorted, feature_col=feature_col, model_dir=model_dir, horizon=horizon
            )
        alarm = _create_alarm_report_from_multistep_prediction(
            source_csv=source_file,
            model_id=model_id,
            feature_col=feature_col,
            out_df=out_df,
            horizon=int(hz),
            lsl=float(lsl),
            usl=float(usl),
            pvi_series=pvi_series,
            pvi_as_of=pvi_as_of,
        )
        return (int(alarm.get("reportId")), int(alarm.get("nAlarm") or 0), None)
    except Exception as e:
        return (None, None, str(e))


def _ingest_list_files() -> List[Dict[str, Any]]:
    INGEST_INCOMING_DIR.mkdir(parents=True, exist_ok=True)
    files: List[Dict[str, Any]] = []
    now = datetime.now(timezone.utc).timestamp()
    for p in sorted(INGEST_INCOMING_DIR.glob(INGEST_PATTERN)):
        if not p.is_file():
            continue
        try:
            st = p.stat()
        except Exception:
            continue
        key = p.name
        prev = _INGEST_SEEN.get(key)
        stable = False
        first_seen = now
        if prev and prev.get("size") == st.st_size and prev.get("mtime") == st.st_mtime:
            first_seen = float(prev.get("first_seen", now))
            stable = (now - first_seen) >= float(INGEST_STABLE_SECONDS)
        _INGEST_SEEN[key] = {"size": st.st_size, "mtime": st.st_mtime, "first_seen": first_seen}
        files.append(
            {
                "name": p.name,
                "size": int(st.st_size),
                "mtime": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                "stable": bool(stable),
            }
        )
    return files


def _ingest_insert_result(
    *,
    file_name: str,
    file_size: Optional[int],
    file_mtime: Optional[float],
    file_sha256: Optional[str],
    dedup_of_id: Optional[int],
    n_rows: int,
    last_ts: Optional[str],
    x_value: Optional[float],
    y_value: Optional[float],
    z_value: Optional[float],
    x_lsl: Optional[float],
    x_usl: Optional[float],
    y_lsl: Optional[float],
    y_usl: Optional[float],
    z_lsl: Optional[float],
    z_usl: Optional[float],
    x_oos: Optional[bool],
    y_oos: Optional[bool],
    z_oos: Optional[bool],
    alarm_x_report_id: Optional[int],
    alarm_y_report_id: Optional[int],
    alarm_z_report_id: Optional[int],
    alarm_x_n_alarm: Optional[int],
    alarm_y_n_alarm: Optional[int],
    alarm_z_n_alarm: Optional[int],
    status: str,
    message: Optional[str],
    ref_panel_json: Optional[str],
) -> None:
    if NO_DB and NO_DB_STORE is not None:
        NO_DB_STORE.add_ingest_record(
            {
                "processed_at": _utc_now(),
                "file_name": file_name,
                "n_rows": int(n_rows),
                "last_ts": last_ts,
                "file_size": file_size,
                "file_mtime": file_mtime,
                "file_sha256": file_sha256,
                "dedup_of_id": dedup_of_id,
                "x_value": x_value,
                "y_value": y_value,
                "z_value": z_value,
                "x_lsl": x_lsl,
                "x_usl": x_usl,
                "y_lsl": y_lsl,
                "y_usl": y_usl,
                "z_lsl": z_lsl,
                "z_usl": z_usl,
                "x_oos": bool(x_oos) if x_oos is not None else None,
                "y_oos": bool(y_oos) if y_oos is not None else None,
                "z_oos": bool(z_oos) if z_oos is not None else None,
                "alarm_x_report_id": alarm_x_report_id,
                "alarm_y_report_id": alarm_y_report_id,
                "alarm_z_report_id": alarm_z_report_id,
                "alarm_x_n_alarm": alarm_x_n_alarm,
                "alarm_y_n_alarm": alarm_y_n_alarm,
                "alarm_z_n_alarm": alarm_z_n_alarm,
                "status": status,
                "message": message,
                "ref_panel_json": ref_panel_json,
            }
        )
        return

    ensure_schema()
    with db_connect() as conn:
        conn.execute(
            """
            INSERT INTO ingest_files (
              processed_at, file_name, n_rows, last_ts,
              file_size, file_mtime, file_sha256, dedup_of_id,
              x_value, y_value, z_value,
              x_lsl, x_usl, y_lsl, y_usl, z_lsl, z_usl,
              x_oos, y_oos, z_oos,
              alarm_x_report_id, alarm_y_report_id, alarm_z_report_id,
              alarm_x_n_alarm, alarm_y_n_alarm, alarm_z_n_alarm,
              status, message, ref_panel_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _utc_now(),
                file_name,
                int(n_rows),
                last_ts,
                file_size,
                file_mtime,
                file_sha256,
                dedup_of_id,
                x_value,
                y_value,
                z_value,
                x_lsl,
                x_usl,
                y_lsl,
                y_usl,
                z_lsl,
                z_usl,
                1 if x_oos else 0 if x_oos is False else None,
                1 if y_oos else 0 if y_oos is False else None,
                1 if z_oos else 0 if z_oos is False else None,
                alarm_x_report_id,
                alarm_y_report_id,
                alarm_z_report_id,
                alarm_x_n_alarm,
                alarm_y_n_alarm,
                alarm_z_n_alarm,
                status,
                message,
                ref_panel_json,
            ),
        )


def _ingest_recent(limit: int = 50) -> List[Dict[str, Any]]:
    limit = max(1, min(200, int(limit)))

    def _status_for_vals(axis: str, *, val: Optional[float], lsl: Optional[float], usl: Optional[float], oos: Any) -> str:
        if val is None:
            return f"{axis.upper()}:null"
        if lsl is None or usl is None:
            return f"{axis.upper()}:{val:g}"
        if oos in (1, True):
            return f"{axis.upper()}:{val:g} (OOS)"
        return f"{axis.upper()}:{val:g}"

    if NO_DB and NO_DB_STORE is not None:
        rows = NO_DB_STORE.list_ingest_records(limit)
        out: List[Dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "processed_at": r.get("processed_at"),
                    "file_name": r.get("file_name"),
                    "n_rows": int(r.get("n_rows") or 0),
                    "last_ts": r.get("last_ts"),
                    "x_status": _status_for_vals(
                        "x",
                        val=_safe_float(r.get("x_value")),
                        lsl=_safe_float(r.get("x_lsl")),
                        usl=_safe_float(r.get("x_usl")),
                        oos=r.get("x_oos"),
                    ),
                    "y_status": _status_for_vals(
                        "y",
                        val=_safe_float(r.get("y_value")),
                        lsl=_safe_float(r.get("y_lsl")),
                        usl=_safe_float(r.get("y_usl")),
                        oos=r.get("y_oos"),
                    ),
                    "z_status": _status_for_vals(
                        "z",
                        val=_safe_float(r.get("z_value")),
                        lsl=_safe_float(r.get("z_lsl")),
                        usl=_safe_float(r.get("z_usl")),
                        oos=r.get("z_oos"),
                    ),
                    "alarm_x_report_id": r.get("alarm_x_report_id"),
                    "alarm_y_report_id": r.get("alarm_y_report_id"),
                    "alarm_z_report_id": r.get("alarm_z_report_id"),
                    "alarm_x_n_alarm": r.get("alarm_x_n_alarm"),
                    "alarm_y_n_alarm": r.get("alarm_y_n_alarm"),
                    "alarm_z_n_alarm": r.get("alarm_z_n_alarm"),
                    "status": r.get("status"),
                    "message": r.get("message"),
                    "record_id": int(r.get("id") or 0),
                    "ref_panel_available": bool(r.get("ref_panel_json")),
                }
            )
        return out

    ensure_schema()
    with db_connect() as conn:
        rows = conn.execute(
            """
            SELECT id, processed_at, file_name, n_rows, last_ts,
                   x_value, y_value, z_value,
                   x_lsl, x_usl, y_lsl, y_usl, z_lsl, z_usl,
                   x_oos, y_oos, z_oos,
                   alarm_x_report_id, alarm_y_report_id, alarm_z_report_id,
                   alarm_x_n_alarm, alarm_y_n_alarm, alarm_z_n_alarm,
                   status, message, ref_panel_json
            FROM ingest_files
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        out.append(
                {
                    "processed_at": r["processed_at"],
                    "file_name": r["file_name"],
                    "n_rows": int(r["n_rows"]),
                    "last_ts": r["last_ts"],
                    "x_status": _status_for_vals(
                        "x",
                        val=_safe_float(r["x_value"]),
                        lsl=_safe_float(r["x_lsl"]),
                        usl=_safe_float(r["x_usl"]),
                        oos=r["x_oos"],
                    ),
                    "y_status": _status_for_vals(
                        "y",
                        val=_safe_float(r["y_value"]),
                        lsl=_safe_float(r["y_lsl"]),
                        usl=_safe_float(r["y_usl"]),
                        oos=r["y_oos"],
                    ),
                    "z_status": _status_for_vals(
                        "z",
                        val=_safe_float(r["z_value"]),
                        lsl=_safe_float(r["z_lsl"]),
                        usl=_safe_float(r["z_usl"]),
                        oos=r["z_oos"],
                    ),
                    "alarm_x_report_id": r["alarm_x_report_id"],
                    "alarm_y_report_id": r["alarm_y_report_id"],
                    "alarm_z_report_id": r["alarm_z_report_id"],
                    "alarm_x_n_alarm": r["alarm_x_n_alarm"],
                    "alarm_y_n_alarm": r["alarm_y_n_alarm"],
                    "alarm_z_n_alarm": r["alarm_z_n_alarm"],
                    "status": r["status"],
                    "message": r["message"],
                    "record_id": int(r["id"]),
                    "ref_panel_available": bool(r["ref_panel_json"]),
                }
            )
    return out


def _ingest_claim_file(name: str) -> bool:
    safe = Path(name).name
    with _INGEST_PROCESSING_LOCK:
        if safe in _INGEST_PROCESSING:
            return False
        _INGEST_PROCESSING.add(safe)
        return True


def _ingest_release_file(name: str) -> None:
    safe = Path(name).name
    with _INGEST_PROCESSING_LOCK:
        _INGEST_PROCESSING.discard(safe)


def _ingest_sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _ingest_find_duplicate_by_hash(file_sha256: str) -> Optional[sqlite3.Row]:
    ensure_schema()
    if NO_DB:
        return None
    if not file_sha256:
        return None
    with db_connect() as conn:
        row = conn.execute(
            """
            SELECT *
            FROM ingest_files
            WHERE file_sha256 = ?
              AND status != 'dup'
            ORDER BY id DESC
            LIMIT 1
            """,
            (file_sha256,),
        ).fetchone()
    return row


_INGEST_FEATURE_SETS: List[Dict[str, Any]] = [
    {
        "key": "01008XL",
        "x_col": "01008XL[X]",
        "y_col": "01008XL[Y]",
        "z_col": "01008XL[Z]",
        "model_x": "lstm_5step_x",
        "model_y": "lstm_5step_y",
        "model_z": "lstm_5step_z",
    },
    {
        "key": "16001XL",
        "x_col": "16001XL[X]",
        "y_col": "16001XL[Y]",
        "z_col": "16001XL[Z]",
        "model_x": "lstm_5step_16001xl_x",
        "model_y": "lstm_5step_16001xl_y",
        "model_z": "lstm_5step_16001xl_z",
    },
    {
        "key": "16003YR",
        "x_col": "16003YR[X]",
        "y_col": "16003YR[Y]",
        "z_col": "16003YR[Z]",
        "model_x": "lstm_5step_16003yr_x",
        "model_y": "lstm_5step_16003yr_y",
        "model_z": "lstm_5step_16003yr_z",
    },
]


# Reference-point map for hole/feature columns. This is used for UI hints only (no root-cause inference).
_REF_POINTS_MAP: Dict[str, List[str]] = {
    "16001XL[X]": ["16008SL[X]", "16028SL[X]", "16008SR[X]", "16028SR[X]"],
    "16001XL[Y]": ["32018SL[Y]", "32018SR[Y]", "16033SL[Y]", "16033SR[Y]"],
    "16001XL[Z]": ["16002XL_Z[Z]"],
    "16003YR[X]": ["16008SL[X]", "16028SL[X]", "16008SR[X]", "16028SR[X]"],
    "16003YR[Y]": ["32018SL[Y]", "32018SR[Y]", "16033SL[Y]", "16033SR[Y]"],
    "16003YR[Z]": ["16002XL_Z[Z]"],
}


def _ref_points_for_feature(feature_col: str) -> List[str]:
    return list(_REF_POINTS_MAP.get(str(feature_col or "").strip(), []))


def _margin_to_spec(value: Any, lsl: Optional[float], usl: Optional[float]) -> Optional[float]:
    v = _safe_float(value)
    if v is None or lsl is None or usl is None:
        return None
    try:
        lo = float(lsl)
        hi = float(usl)
    except Exception:
        return None
    if not (lo == lo and hi == hi):
        return None
    if lo > hi:
        lo, hi = hi, lo
    return float(min(v - lo, hi - v))


def _is_oos(value: Any, lsl: Optional[float], usl: Optional[float]) -> Optional[bool]:
    v = _safe_float(value)
    if v is None or lsl is None or usl is None:
        return None
    lo = float(lsl)
    hi = float(usl)
    if lo > hi:
        lo, hi = hi, lo
    return bool(v < lo or v > hi)


def _build_ref_panel(df: pd.DataFrame, *, features: List[str], k: int = 20) -> Optional[Dict[str, Any]]:
    """Build a reference-point panel payload (real measured values, last K rows).

    Triggering is handled by caller; this function only formats the panel data.
    """
    if df is None or df.empty:
        return None
    df = _sort_df_by_date_time(df)
    k = max(1, int(k))
    features = [str(x).strip() for x in (features or []) if str(x).strip()]
    if not features:
        return None

    ts_all = _infer_make_timestamp(df).astype(str)
    tail = df.tail(k).copy()
    n_tail = int(len(tail))
    ts_tail = ts_all.iloc[-n_tail:].reset_index(drop=True)
    if "PVI" in df.columns:
        pvi_tail = df["PVI"].astype(str).iloc[-n_tail:].reset_index(drop=True)
        as_of_pvi: Optional[str] = str(df["PVI"].iloc[-1])
    else:
        pvi_tail = pd.Series([None] * n_tail)
        as_of_pvi = None
    as_of_ts: Optional[str] = str(ts_all.iloc[-1]) if len(ts_all) else None

    groups: List[Dict[str, Any]] = []
    for feat in features:
        ref_cols = _ref_points_for_feature(feat)
        if not ref_cols:
            continue

        refs: List[Dict[str, Any]] = []
        for ref_col in ref_cols:
            lsl, usl = get_spec_limits(ref_col)
            lsl_f = _safe_float(lsl)
            usl_f = _safe_float(usl)

            if ref_col not in df.columns:
                refs.append(
                    {
                        "col": ref_col,
                        "missing": True,
                        "lsl": lsl_f,
                        "usl": usl_f,
                        "current": None,
                        "oos": None,
                        "margin": None,
                        "min_k": None,
                        "max_k": None,
                        "spark": [],
                        "rows": [],
                    }
                )
                continue

            s = pd.to_numeric(tail[ref_col], errors="coerce").reset_index(drop=True)
            vals = [_safe_float(v) for v in s.to_list()]
            current = vals[-1] if vals else None
            current_oos = _is_oos(current, lsl_f, usl_f) if current is not None else None
            current_margin = _margin_to_spec(current, lsl_f, usl_f) if current is not None else None

            clean = s.dropna()
            min_k = _safe_float(clean.min()) if len(clean) else None
            max_k = _safe_float(clean.max()) if len(clean) else None

            rows: List[Dict[str, Any]] = []
            for i in range(n_tail):
                v = vals[i] if i < len(vals) else None
                rows.append(
                    {
                        "pvi": None if pvi_tail.iloc[i] is None else str(pvi_tail.iloc[i]),
                        "timestamp": str(ts_tail.iloc[i]),
                        "value": v,
                        "oos": _is_oos(v, lsl_f, usl_f) if v is not None else None,
                        "margin": _margin_to_spec(v, lsl_f, usl_f) if v is not None else None,
                    }
                )

            refs.append(
                {
                    "col": ref_col,
                    "missing": False,
                    "lsl": lsl_f,
                    "usl": usl_f,
                    "current": current,
                    "oos": current_oos,
                    "margin": current_margin,
                    "min_k": min_k,
                    "max_k": max_k,
                    "spark": vals,
                    "rows": rows,
                }
            )

        groups.append({"feature": feat, "k": n_tail, "refs": refs})

    if not groups:
        return None
    return {"k": int(n_tail), "asOf": {"timestamp": as_of_ts, "pvi": as_of_pvi}, "groups": groups}


def _upsert_alarm_ref_panel(
    *,
    report_id: int,
    file_name: str,
    feature_col: str,
    model_id: str,
    ref_panel_json: str,
) -> None:
    if not report_id or not ref_panel_json:
        return
    if NO_DB and NO_DB_STORE is not None:
        NO_DB_STORE.upsert_alarm_ref_panel(
            report_id=int(report_id),
            payload={
                "report_id": int(report_id),
                "created_at": _utc_now(),
                "file_name": file_name,
                "feature_col": feature_col,
                "model_id": model_id,
                "ref_panel_json": ref_panel_json,
            },
        )
        return
    ensure_schema()
    with db_connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO alarm_ref_panels (report_id, created_at, file_name, feature_col, model_id, ref_panel_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (int(report_id), _utc_now(), file_name, feature_col, model_id, ref_panel_json),
        )


def _pred_oos_any_from_latest_row(out_df: pd.DataFrame, *, horizon: int, lsl: float, usl: float) -> bool:
    """Check the latest row of a 5-step out_df (timestamp/predicted_value/pred_stepK)."""
    if out_df is None or out_df.empty:
        return False
    horizon = max(1, int(horizon))
    try:
        row = out_df.iloc[-1]
    except Exception:
        return False
    preds: List[Optional[float]] = []
    preds.append(_safe_float(row.get("predicted_value")))
    for k in range(2, horizon + 1):
        preds.append(_safe_float(row.get(f"pred_step{k}")))
    for v in preds:
        if v is None:
            continue
        if v < float(lsl) or v > float(usl):
            return True
    return False


def _ingest_pick_feature_set(df: pd.DataFrame) -> Dict[str, Any]:
    """Pick the best matching feature set for this FY file.

    Preference: the set with most X/Y/Z columns present; tie-broken by list order.
    """
    forced = (INGEST_FEATURE_KEY or "").strip()
    if forced:
        for s in _INGEST_FEATURE_SETS:
            if str(s.get("key") or "").strip().lower() == forced.lower():
                return s
    best = _INGEST_FEATURE_SETS[0]
    best_n = -1
    for s in _INGEST_FEATURE_SETS:
        n = 0
        for k in ("x_col", "y_col", "z_col"):
            col = str(s.get(k) or "")
            if col and col in df.columns:
                n += 1
        if n > best_n:
            best = s
            best_n = n
    return best


def _ingest_process_file(
    path: Path,
    *,
    delete_after: bool,
    run_models: Optional[bool] = None,
    rolling: Optional[bool] = None,
) -> Dict[str, Any]:
    """Parse one FY txt file, write trace record, optionally run models, optionally delete on success."""
    safe = Path(path.name).name
    run_models = INGEST_RUN_MODELS if run_models is None else bool(run_models)
    rolling_mode = INGEST_ROLLING_DEFAULT if rolling is None else bool(rolling)
    x_col = ""
    y_col = ""
    z_col = ""
    x_lsl, x_usl = (None, None)
    y_lsl, y_usl = (None, None)
    z_lsl, z_usl = (None, None)
    ref_points: Dict[str, List[str]] = {}
    ref_panel: Optional[Dict[str, Any]] = None
    ref_panel_json: Optional[str] = None
    model_runs: List[Dict[str, Any]] = []

    file_size = None
    file_mtime = None
    file_sha256 = None
    dedup_of_id = None

    n_rows = 0
    last_ts = None
    x_value = None
    y_value = None
    z_value = None
    x_oos = None
    y_oos = None
    z_oos = None
    alarm_x_report_id = None
    alarm_y_report_id = None
    alarm_z_report_id = None
    alarm_x_n_alarm = None
    alarm_y_n_alarm = None
    alarm_z_n_alarm = None
    status = "ok"
    message = None

    try:
        try:
            st = path.stat()
            file_size = int(st.st_size)
            file_mtime = float(st.st_mtime)
        except Exception:
            st = None

        if INGEST_DEDUP:
            try:
                file_sha256 = _ingest_sha256(path)
            except Exception as e:
                status = "warn"
                message = f"hash_failed:{e}"
                file_sha256 = None

        if INGEST_DEDUP and file_sha256:
            dup = _ingest_find_duplicate_by_hash(file_sha256)
            if dup is not None:
                dedup_of_id = int(dup["id"])
                n_rows = int(dup["n_rows"] or 0)
                last_ts = dup["last_ts"]
                x_value = _safe_float(dup["x_value"])
                y_value = _safe_float(dup["y_value"])
                z_value = _safe_float(dup["z_value"])
                x_lsl = _safe_float(dup["x_lsl"])
                x_usl = _safe_float(dup["x_usl"])
                y_lsl = _safe_float(dup["y_lsl"])
                y_usl = _safe_float(dup["y_usl"])
                z_lsl = _safe_float(dup["z_lsl"])
                z_usl = _safe_float(dup["z_usl"])
                x_oos = dup["x_oos"]
                y_oos = dup["y_oos"]
                z_oos = dup["z_oos"]
                alarm_x_report_id = dup["alarm_x_report_id"]
                alarm_y_report_id = dup["alarm_y_report_id"]
                alarm_z_report_id = dup["alarm_z_report_id"]
                alarm_x_n_alarm = dup["alarm_x_n_alarm"]
                alarm_y_n_alarm = dup["alarm_y_n_alarm"]
                alarm_z_n_alarm = dup["alarm_z_n_alarm"]
                status = "dup"
                message = f"duplicate_of:{dedup_of_id}"

                if delete_after:
                    try:
                        path.unlink()
                    except Exception as e:
                        status = "warn"
                        message = f"{message}; delete_failed:{e}" if message else f"delete_failed:{e}"

                _ingest_insert_result(
                    file_name=safe,
                    file_size=file_size,
                    file_mtime=file_mtime,
                    file_sha256=file_sha256,
                    dedup_of_id=dedup_of_id,
                    n_rows=n_rows,
                    last_ts=last_ts,
                    x_value=x_value,
                    y_value=y_value,
                    z_value=z_value,
                    x_lsl=x_lsl,
                    x_usl=x_usl,
                    y_lsl=y_lsl,
                    y_usl=y_usl,
                    z_lsl=z_lsl,
                    z_usl=z_usl,
                    x_oos=bool(x_oos) if x_oos in (0, 1) else None,
                    y_oos=bool(y_oos) if y_oos in (0, 1) else None,
                    z_oos=bool(z_oos) if z_oos in (0, 1) else None,
                    alarm_x_report_id=alarm_x_report_id,
                    alarm_y_report_id=alarm_y_report_id,
                    alarm_z_report_id=alarm_z_report_id,
                    alarm_x_n_alarm=alarm_x_n_alarm,
                    alarm_y_n_alarm=alarm_y_n_alarm,
                    alarm_z_n_alarm=alarm_z_n_alarm,
                    status=status,
                    message=message,
                    ref_panel_json=None,
                )

                return {
                    "processed": True,
                    "file": safe,
                    "status": status,
                    "message": message,
                    "ref_points": {},
                    "ref_panel": None,
                    "model_runs": [],
                    "alarms": {
                        "x": {"reportId": alarm_x_report_id, "nAlarm": alarm_x_n_alarm},
                        "y": {"reportId": alarm_y_report_id, "nAlarm": alarm_y_n_alarm},
                        "z": {"reportId": alarm_z_report_id, "nAlarm": alarm_z_n_alarm},
                    },
                    "dedup": {"sha256": file_sha256, "of": dedup_of_id},
                    "runModels": bool(run_models),
                    "rolling": bool(rolling_mode),
                }

        raw = path.read_text(encoding="utf-8", errors="ignore")
        df = _parse_fy_txt_to_df(raw)
        df = _sort_df_by_date_time(df)
        n_rows = int(len(df))
        if n_rows == 0:
            raise ValueError("no rows parsed")

        feature_set = _ingest_pick_feature_set(df)
        x_col = str(feature_set.get("x_col") or "")
        y_col = str(feature_set.get("y_col") or "")
        z_col = str(feature_set.get("z_col") or "")
        x_lsl, x_usl = get_spec_limits(x_col) if x_col else (None, None)
        y_lsl, y_usl = get_spec_limits(y_col) if y_col else (None, None)
        z_lsl, z_usl = get_spec_limits(z_col) if z_col else (None, None)
        ref_points = {}
        for c in (x_col, y_col, z_col):
            pts = _ref_points_for_feature(c)
            if pts:
                ref_points[c] = pts

        ts = _infer_make_timestamp(df)
        if len(ts):
            last_ts = str(ts.iloc[-1])

        def _last_num(col: str) -> Optional[float]:
            if col not in df.columns:
                return None
            s = pd.to_numeric(df[col], errors="coerce").dropna()
            if s.empty:
                return None
            return _safe_float(s.iloc[-1])

        x_value = _last_num(x_col)
        y_value = _last_num(y_col)
        z_value = _last_num(z_col)

        def _oos(v: Optional[float], lsl: Optional[float], usl: Optional[float]) -> Optional[bool]:
            if v is None or lsl is None or usl is None:
                return None
            return bool(v < lsl or v > usl)

        x_oos = _oos(x_value, x_lsl, x_usl)
        y_oos = _oos(y_value, y_lsl, y_usl)
        z_oos = _oos(z_value, z_lsl, z_usl)

        if any(v is True for v in (x_oos, y_oos, z_oos)):
            status = "oos"

        pred_alarm_any = False
        pred_msgs: List[str] = []
        model_runs = []
        ref_panel = None
        if run_models:
            model_x = str(feature_set.get("model_x") or "")
            model_y = str(feature_set.get("model_y") or "")
            model_z = str(feature_set.get("model_z") or "")

            # Run every 5-step model that matches a present column in this FY file.
            # (So one incoming file can generate multiple alarm reports.)
            wanted_ids: List[str] = []
            for m in _infer_model_registry():
                mid = str(m.get("id") or "")
                if not mid.startswith("lstm_5step_"):
                    continue
                feature_col = str(m.get("feature") or "").strip()
                if feature_col and feature_col in df.columns:
                    wanted_ids.append(mid)

            any_err = False
            seen: set[str] = set()
            for mid in wanted_ids:
                if mid in seen:
                    continue
                seen.add(mid)
                meta = next((m for m in _infer_model_registry() if str(m.get("id")) == mid), None)
                feature_col = str(meta.get("feature") or "").strip() if meta else ""
                rid, n_alarm, err = _ingest_try_create_5step_alarm(
                    df, source_file=safe, model_id=mid, rolling=rolling_mode
                )
                model_runs.append(
                    {
                        "model": mid,
                        "feature": feature_col,
                        "reportId": int(rid) if rid is not None else None,
                        "nAlarm": int(n_alarm) if n_alarm is not None else None,
                        "error": err,
                    }
                )
                if rid is not None:
                    pred_msgs.append(f"{feature_col or mid}#{int(rid)}(n={int(n_alarm or 0)})")
                    if int(n_alarm or 0) > 0:
                        pred_alarm_any = True
                if err:
                    any_err = True
                    pred_msgs.append(f"{feature_col or mid}_err:{err}")

                # Fill the legacy X/Y/Z slots for the selected feature_set (for trace + UI compatibility).
                if mid == model_x and rid is not None:
                    alarm_x_report_id, alarm_x_n_alarm = rid, n_alarm
                if mid == model_y and rid is not None:
                    alarm_y_report_id, alarm_y_n_alarm = rid, n_alarm
                if mid == model_z and rid is not None:
                    alarm_z_report_id, alarm_z_n_alarm = rid, n_alarm

                if any_err:
                    status = "warn"
                else:
                    if pred_alarm_any:
                        status = "oos+pred" if status == "oos" else "pred_alarm"
                    elif status == "ok":
                        status = "pred_ok"

            try:
                triggered_features: List[str] = []
                for mr in model_runs:
                    feat = str(mr.get("feature") or "").strip()
                    if not feat:
                        continue
                    if int(mr.get("nAlarm") or 0) <= 0:
                        continue
                    if _ref_points_for_feature(feat):
                        triggered_features.append(feat)
                if triggered_features:
                    ref_panel = _build_ref_panel(df, features=triggered_features, k=20)

                    # Persist per-report panels so the alarms list can fetch by reportId.
                    for feat in triggered_features:
                        mr = next((x for x in model_runs if str(x.get("feature") or "").strip() == feat), None)
                        rid = int(mr.get("reportId")) if mr and mr.get("reportId") is not None else None
                        mid = str(mr.get("model") or "").strip() if mr else ""
                        if not rid:
                            continue
                        try:
                            panel_one = _build_ref_panel(df, features=[feat], k=20)
                            if panel_one is None:
                                continue
                            panel_one_json = json.dumps(panel_one, ensure_ascii=False)
                            _upsert_alarm_ref_panel(
                                report_id=int(rid),
                                file_name=safe,
                                feature_col=feat,
                                model_id=mid,
                                ref_panel_json=panel_one_json,
                            )
                        except Exception:
                            pass
            except Exception:
                ref_panel = None
        else:
            if status == "ok":
                status = "parsed"

        if pred_msgs:
            message = "; ".join(pred_msgs)

        if ref_panel is not None:
            try:
                ref_panel_json = json.dumps(ref_panel, ensure_ascii=False)
            except Exception:
                ref_panel_json = None

        if delete_after and status not in ("error", "warn"):
            try:
                path.unlink()
            except Exception as e:
                status = "warn"
                message = f"{message}; delete_failed:{e}" if message else f"delete_failed:{e}"
    except Exception as e:
        status = "error"
        message = str(e)

    _ingest_insert_result(
        file_name=safe,
        file_size=file_size,
        file_mtime=file_mtime,
        file_sha256=file_sha256,
        dedup_of_id=dedup_of_id,
        n_rows=n_rows,
        last_ts=last_ts,
        x_value=x_value,
        y_value=y_value,
        z_value=z_value,
        x_lsl=x_lsl,
        x_usl=x_usl,
        y_lsl=y_lsl,
        y_usl=y_usl,
        z_lsl=z_lsl,
        z_usl=z_usl,
        x_oos=x_oos,
        y_oos=y_oos,
        z_oos=z_oos,
        alarm_x_report_id=alarm_x_report_id,
        alarm_y_report_id=alarm_y_report_id,
        alarm_z_report_id=alarm_z_report_id,
        alarm_x_n_alarm=alarm_x_n_alarm,
        alarm_y_n_alarm=alarm_y_n_alarm,
        alarm_z_n_alarm=alarm_z_n_alarm,
        status=status,
        message=message,
        ref_panel_json=ref_panel_json,
    )

    return {
        "processed": True,
        "file": safe,
        "status": status,
        "message": message,
        "ref_points": ref_points,
        "ref_panel": ref_panel,
        "model_runs": model_runs,
        "alarms": {
            "x": {"reportId": alarm_x_report_id, "nAlarm": alarm_x_n_alarm},
            "y": {"reportId": alarm_y_report_id, "nAlarm": alarm_y_n_alarm},
            "z": {"reportId": alarm_z_report_id, "nAlarm": alarm_z_n_alarm},
        },
        "dedup": {"enabled": bool(INGEST_DEDUP), "sha256": file_sha256, "of": dedup_of_id},
        "runModels": bool(run_models),
        "rolling": bool(rolling_mode),
    }


def _start_ingest_autorun(debug: bool) -> None:
    global _INGEST_AUTORUN_THREAD
    if not INGEST_AUTORUN:
        return
    if debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return
    if _INGEST_AUTORUN_THREAD and _INGEST_AUTORUN_THREAD.is_alive():
        return

    poll_seconds = max(1, int(INGEST_POLL_SECONDS))
    max_per_cycle = max(1, int(INGEST_AUTORUN_MAX_PER_CYCLE))

    def _loop():
        APP.logger.info("ingest autorun started: poll=%ss max_per_cycle=%s delete=%s run_models=%s dir=%s pattern=%s",
                        poll_seconds, max_per_cycle, INGEST_DELETE_ON_SUCCESS, INGEST_RUN_MODELS, INGEST_INCOMING_DIR, INGEST_PATTERN)
        while True:
            try:
                if INGEST_AUTORUN_PAUSED:
                    time.sleep(poll_seconds)
                    continue
                files = _ingest_list_files()
                stable = [f for f in files if f.get("stable")]
                for f in stable[:max_per_cycle]:
                    name = str(f.get("name") or "")
                    if not name:
                        continue
                    if not _ingest_claim_file(name):
                        continue
                    try:
                        safe = Path(name).name
                        path = (INGEST_INCOMING_DIR / safe).resolve()
                        try:
                            path.relative_to(INGEST_INCOMING_DIR)
                        except ValueError:
                            continue
                        if path.exists() and path.is_file():
                            _ingest_process_file(
                                path,
                                delete_after=bool(INGEST_DELETE_ON_SUCCESS),
                                run_models=None,
                                rolling=None,
                            )
                    finally:
                        _ingest_release_file(name)
            except Exception as e:
                try:
                    APP.logger.exception("ingest autorun loop error: %s", e)
                except Exception:
                    pass
            time.sleep(poll_seconds)

    t = threading.Thread(target=_loop, name="fy-ingest-autorun", daemon=True)
    _INGEST_AUTORUN_THREAD = t
    t.start()


def to_numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def _safe_float(value: Any) -> Optional[float]:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not (f == f) or f in (float("inf"), float("-inf")):
        return None
    return f


def _json_num(value: Any) -> Optional[float]:
    return _safe_float(value)


def _normalize_feature_name(name: str) -> str:
    """Normalize FY feature naming (best-effort)."""
    name = (name or "").strip()
    m = re.match(r"^(.+)\[([^\]]+)\]$", name)
    if not m:
        return name
    base = m.group(1)
    metric = m.group(2)
    if len(metric) == 1:
        return f"{base}[{metric.upper()}]"
    return name


def load_spec_limits() -> Dict[str, Tuple[Optional[float], Optional[float]]]:
    """Load spec limits mapping: feature -> (LSL, USL)."""
    global _SPEC_LIMITS_LSL_USL, _SPEC_LIMITS_LSL_USL_MTIME
    try:
        mtime = SPEC_LIMITS_PATH.stat().st_mtime
    except FileNotFoundError:
        _SPEC_LIMITS_LSL_USL = {}
        _SPEC_LIMITS_LSL_USL_MTIME = None
        return {}

    if _SPEC_LIMITS_LSL_USL is not None and _SPEC_LIMITS_LSL_USL_MTIME == mtime:
        return _SPEC_LIMITS_LSL_USL

    try:
        df = pd.read_csv(SPEC_LIMITS_PATH, low_memory=False)
    except Exception:
        _SPEC_LIMITS_LSL_USL = {}
        _SPEC_LIMITS_LSL_USL_MTIME = mtime
        return {}

    cols_lower = {str(c).lower(): c for c in df.columns}
    key_col = cols_lower.get("raw_col") or cols_lower.get("col") or cols_lower.get("feature")
    usl_col = cols_lower.get("usl") or cols_lower.get("upper") or cols_lower.get("upper_limit")
    lsl_col = cols_lower.get("lsl") or cols_lower.get("lower") or cols_lower.get("lower_limit")
    if not key_col or not (usl_col and lsl_col):
        _SPEC_LIMITS_LSL_USL = {}
        _SPEC_LIMITS_LSL_USL_MTIME = mtime
        return {}

    limits: Dict[str, Tuple[Optional[float], Optional[float]]] = {}
    for _, row in df.iterrows():
        raw = str(row.get(key_col, "")).strip()
        if not raw:
            continue
        key = _normalize_feature_name(raw)
        usl = _safe_float(row.get(usl_col))
        lsl = _safe_float(row.get(lsl_col))
        limits[key] = (lsl, usl)

    _SPEC_LIMITS_LSL_USL = limits
    _SPEC_LIMITS_LSL_USL_MTIME = mtime
    return limits


def get_spec_limits(feature_col: str) -> Tuple[Optional[float], Optional[float]]:
    limits = load_spec_limits()
    raw = (feature_col or "").strip()
    if not raw:
        return (None, None)
    if raw in limits:
        return limits[raw]
    norm = _normalize_feature_name(raw)
    if norm in limits:
        return limits[norm]
    return (None, None)


_TORCH_AVAILABLE = torch is not None and nn is not None


if _TORCH_AVAILABLE:

    class _RawLSTMModel(nn.Module):  # type: ignore[misc]
        def __init__(self, input_size: int = 1, hidden_size: int = 64, num_layers: int = 2, dropout: float = 0.2):
            super().__init__()
            self.lstm = nn.LSTM(input_size, hidden_size, num_layers, batch_first=True, dropout=dropout)
            self.fc = nn.Linear(hidden_size, 1)

        def forward(self, x):  # type: ignore[override]
            out, _ = self.lstm(x)
            out = out[:, -1, :]
            return self.fc(out)

    class _TrendLSTMModel(nn.Module):  # type: ignore[misc]
        def __init__(self, input_size: int = 1, hidden_size: int = 64, num_layers: int = 2, dropout: float = 0.2):
            super().__init__()
            self.lstm = nn.LSTM(input_size, hidden_size, num_layers, batch_first=True, dropout=dropout)
            self.dropout = nn.Dropout(dropout)
            self.fc = nn.Linear(hidden_size, 1)

        def forward(self, x):  # type: ignore[override]
            out, _ = self.lstm(x)
            out = out[:, -1, :]
            out = self.dropout(out)
            return self.fc(out)

    class _MultiStepLSTMModel(nn.Module):  # type: ignore[misc]
        def __init__(
            self,
            input_size: int = 1,
            hidden_size: int = 64,
            num_layers: int = 2,
            dropout: float = 0.2,
            forecast_horizon: int = 5,
            n_heads: int = 4,
        ):
            super().__init__()
            self.forecast_horizon = forecast_horizon
            self.lstm = nn.LSTM(
                input_size,
                hidden_size,
                num_layers,
                batch_first=True,
                dropout=dropout if num_layers > 1 else 0.0,
            )
            self.attention = nn.MultiheadAttention(hidden_size, num_heads=n_heads, batch_first=True)
            self.fc = nn.Sequential(
                nn.Dropout(dropout),
                nn.Linear(hidden_size, hidden_size // 2),
                nn.ReLU(),
                nn.Dropout(dropout),
                nn.Linear(hidden_size // 2, forecast_horizon),
            )

        def forward(self, x):  # type: ignore[override]
            lstm_out, _ = self.lstm(x)  # [B, L, H]
            query = lstm_out[:, -1:, :]  # [B, 1, H]
            key = value = lstm_out
            attn_out, _ = self.attention(query, key, value)  # [B, 1, H]
            last_hidden = attn_out.squeeze(1)  # [B, H]
            return self.fc(last_hidden)  # [B, horizon]

    class _Seq2SeqLSTM5Model(nn.Module):  # type: ignore[misc]
        def __init__(
            self,
            input_size: int = 1,
            hidden_size: int = 64,
            num_layers: int = 2,
            dropout: float = 0.2,
            forecast_horizon: int = 5,
        ):
            super().__init__()
            self.forecast_horizon = forecast_horizon
            self.encoder = nn.LSTM(
                input_size,
                hidden_size,
                num_layers,
                batch_first=True,
                dropout=dropout if num_layers > 1 else 0.0,
            )
            self.decoder_cell = nn.LSTMCell(hidden_size, hidden_size)
            self.fc_out = nn.Linear(hidden_size, 1)

        def forward(self, x):  # type: ignore[override]
            encoder_out, (hidden, cell) = self.encoder(x)
            decoder_input = encoder_out[:, -1, :]
            decoder_hidden = hidden[-1]
            decoder_cell = cell[-1]

            outputs = []
            for _ in range(self.forecast_horizon):
                decoder_hidden, decoder_cell = self.decoder_cell(decoder_input, (decoder_hidden, decoder_cell))
                out = self.fc_out(decoder_hidden)
                outputs.append(out)
                decoder_input = decoder_hidden

            return torch.stack(outputs, dim=1).squeeze(-1)

else:  # pragma: no cover

    class _RawLSTMModel:  # type: ignore[misc]
        def __init__(self, *args: Any, **kwargs: Any):
            raise ValueError("缺少 torch 依赖，无法加载 LSTM 模型（请安装 torch）")

    class _TrendLSTMModel:  # type: ignore[misc]
        def __init__(self, *args: Any, **kwargs: Any):
            raise ValueError("缺少 torch 依赖，无法加载 Trend 模型（请安装 torch）")

    class _MultiStepLSTMModel:  # type: ignore[misc]
        def __init__(self, *args: Any, **kwargs: Any):
            raise ValueError("缺少 torch 依赖，无法加载 5-step LSTM 模型（请安装 torch）")

    class _Seq2SeqLSTM5Model:  # type: ignore[misc]
        def __init__(self, *args: Any, **kwargs: Any):
            raise ValueError("缺少 torch 依赖，无法加载 5-step LSTM 模型（请安装 torch）")


_RAW_MODEL = None
_RAW_SCALER = None
_TREND_MODEL = None
_TREND_SCALER = None
_MULTI_MODEL = None
_MULTI_SCALER = None


def _get_device() -> str:
    if torch is None:
        return "cpu"
    if INFER_DEVICE != "auto":
        return INFER_DEVICE
    return "cuda" if torch.cuda.is_available() else "cpu"


def _ensure_torch() -> None:
    if torch is None or joblib is None or nn is None:
        raise ValueError("缺少 torch/joblib 依赖，无法进行在线推理，请在环境中安装 torch 和 joblib")


def _load_raw_model():
    global _RAW_MODEL, _RAW_SCALER
    _ensure_torch()
    if _RAW_MODEL is None or _RAW_SCALER is None:
        scaler_path = LSTM_DIR / "scaler.pkl"
        model_path = LSTM_DIR / "lstm_model.pth"
        if not scaler_path.exists() or not model_path.exists():
            raise ValueError(
                f"找不到 LSTM 模型文件：请确认 {LSTM_DIR}/scaler.pkl 和 {LSTM_DIR}/lstm_model.pth 存在（或通过 FY_LSTM_DIR 指定）"
            )
        _RAW_SCALER = joblib.load(str(scaler_path))
        model = _RawLSTMModel()
        state = torch.load(str(model_path), map_location="cpu")
        model.load_state_dict(state)
        model.eval()
        device = _get_device()
        model.to(device)
        _RAW_MODEL = model
    return _RAW_MODEL, _RAW_SCALER


_ONE_STEP_CACHE: Dict[str, Tuple[Any, Any]] = {}
_FIVE_STEP_CACHE: Dict[str, Tuple[Any, Any]] = {}


def _load_1step_model_from_dir(model_dir: Path):
    _ensure_torch()
    key = str(model_dir.resolve())
    if key in _ONE_STEP_CACHE:
        return _ONE_STEP_CACHE[key]

    scaler_path = model_dir / "scaler.pkl"
    model_path = model_dir / "lstm_model.pth"
    if not scaler_path.exists() or not model_path.exists():
        raise ValueError(f"找不到 1-step LSTM 模型文件：请确认 {model_dir}/scaler.pkl 和 {model_dir}/lstm_model.pth 存在")

    scaler = joblib.load(str(scaler_path))
    model = _RawLSTMModel()
    state = torch.load(str(model_path), map_location="cpu")
    model.load_state_dict(state)
    model.eval()
    model.to(_get_device())

    _ONE_STEP_CACHE[key] = (model, scaler)
    return model, scaler


def _load_trend_model():
    global _TREND_MODEL, _TREND_SCALER
    _ensure_torch()
    if _TREND_MODEL is None or _TREND_SCALER is None:
        scaler_path = LSTM_TREND_DIR / "scaler.pkl"
        model_path = LSTM_TREND_DIR / "trend_model.pth"
        if not scaler_path.exists() or not model_path.exists():
            raise ValueError("找不到 Trend 模型文件：请确认 LSTM_trend/scaler.pkl 和 LSTM_trend/trend_model.pth 存在")
        _TREND_SCALER = joblib.load(str(scaler_path))
        model = _TrendLSTMModel()
        state = torch.load(str(model_path), map_location="cpu")
        model.load_state_dict(state)
        model.eval()
        device = _get_device()
        model.to(device)
        _TREND_MODEL = model
    return _TREND_MODEL, _TREND_SCALER


def _load_5step_model():
    global _MULTI_MODEL, _MULTI_SCALER
    _ensure_torch()
    if _MULTI_MODEL is None or _MULTI_SCALER is None:
        scaler_path = LSTM_5STEP_DIR / "scaler.pkl"
        model_path_candidates = [
            LSTM_5STEP_DIR / "lstm_5step_model.pth",
            LSTM_5STEP_DIR / "lstm_model.pth",
        ]
        model_path = next((p for p in model_path_candidates if p.exists()), None)
        if not scaler_path.exists() or model_path is None or not model_path.exists():
            raise ValueError(
                f"找不到 5-step LSTM 模型文件：请确认 {LSTM_5STEP_DIR}/scaler.pkl 和 {LSTM_5STEP_DIR}/lstm_model.pth (或 lstm_5step_model.pth) 存在（或通过 FY_LSTM_5STEP_DIR 指定）"
            )
        _MULTI_SCALER = joblib.load(str(scaler_path))
        state = torch.load(str(model_path), map_location="cpu")
        # The repo has two 5-step variants:
        # - attention multi-step (legacy): keys like "lstm.", "attention.", "fc."
        # - seq2seq (from LSTM_5step.ipynb): keys like "encoder.", "decoder_cell.", "fc_out."
        state_keys = list(state.keys()) if isinstance(state, dict) else []
        if any(k.startswith("encoder.") or k.startswith("decoder_cell.") for k in state_keys):
            model = _Seq2SeqLSTM5Model(forecast_horizon=5)
        else:
            model = _MultiStepLSTMModel(forecast_horizon=5)
        model.load_state_dict(state)
        model.eval()
        device = _get_device()
        model.to(device)
        _MULTI_MODEL = model
    return _MULTI_MODEL, _MULTI_SCALER


def _load_5step_model_from_dir(model_dir: Path):
    _ensure_torch()
    key = str(model_dir.resolve())
    if key in _FIVE_STEP_CACHE:
        return _FIVE_STEP_CACHE[key]

    scaler_path = model_dir / "scaler.pkl"
    model_path_candidates = [
        model_dir / "lstm_5step_model.pth",
        model_dir / "lstm_model.pth",
    ]
    model_path = next((p for p in model_path_candidates if p.exists()), None)
    if not scaler_path.exists() or model_path is None or not model_path.exists():
        raise ValueError(
            f"找不到 5-step LSTM 模型文件：请确认 {model_dir}/scaler.pkl 和 {model_dir}/lstm_model.pth (或 lstm_5step_model.pth) 存在"
        )

    scaler = joblib.load(str(scaler_path))
    state = torch.load(str(model_path), map_location="cpu")
    state_keys = list(state.keys()) if isinstance(state, dict) else []
    if any(k.startswith("encoder.") or k.startswith("decoder_cell.") for k in state_keys):
        model = _Seq2SeqLSTM5Model(forecast_horizon=5)
    else:
        model = _MultiStepLSTMModel(forecast_horizon=5)
    model.load_state_dict(state)
    model.eval()
    model.to(_get_device())

    _FIVE_STEP_CACHE[key] = (model, scaler)
    return model, scaler


def _read_model_cfg(model_dir: Path) -> Dict[str, Any]:
    path = model_dir / "metrics.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _cfg_int(cfg: Dict[str, Any], key: str) -> Optional[int]:
    v = cfg.get(key)
    if v is None:
        return None
    try:
        return int(v)
    except Exception:
        return None


def _model_lookback(model_dir: Path, default: int) -> int:
    meta = _read_model_cfg(model_dir)
    cfg = meta.get("cfg") if isinstance(meta.get("cfg"), dict) else {}
    lb = _cfg_int(cfg, "look_back") or _cfg_int(cfg, "lookback")
    return lb if lb is not None and lb > 0 else default


def _model_horizon(model_dir: Path, default: int) -> int:
    meta = _read_model_cfg(model_dir)
    cfg = meta.get("cfg") if isinstance(meta.get("cfg"), dict) else {}
    hz = _cfg_int(cfg, "horizon") or _cfg_int(cfg, "forecast_horizon")
    return hz if hz is not None and hz > 0 else default


def _model_available_1step(model_dir: Path) -> bool:
    return (model_dir / "scaler.pkl").exists() and (model_dir / "lstm_model.pth").exists()


def _model_available_5step(model_dir: Path) -> bool:
    return (model_dir / "scaler.pkl").exists() and _any_exists(model_dir, ["lstm_5step_model.pth", "lstm_model.pth"])


def _infer_model_registry() -> List[Dict[str, Any]]:
    """Online inference only supports these models (X/Y/Z; 1-step/5-step)."""

    models: List[Dict[str, Any]] = []

    # 1-step
    models.append(
        {
            "id": "lstm_1step_x",
            "name": "LSTM 1-step（X）",
            "feature": "01008XL[X]",
            "dir": LSTM_DIR,
            "horizon": 1,
        }
    )
    models.append(
        {
            "id": "lstm_1step_y",
            "name": "LSTM 1-step（Y）",
            "feature": "01008XL[Y]",
            "dir": LSTM_1STEP_Y_DIR,
            "horizon": 1,
        }
    )
    models.append(
        {
            "id": "lstm_1step_z",
            "name": "LSTM 1-step（Z）",
            "feature": "01008XL[Z]",
            "dir": LSTM_1STEP_Z_DIR,
            "horizon": 1,
        }
    )

    # 5-step
    models.append(
        {
            "id": "lstm_5step_x",
            "name": "LSTM 5-step（X）",
            "feature": "01008XL[X]",
            "dir": LSTM_5STEP_DIR,
            "horizon": 5,
        }
    )
    models.append(
        {
            "id": "lstm_5step_y",
            "name": "LSTM 5-step（Y）",
            "feature": "01008XL[Y]",
            "dir": LSTM_5STEP_Y_DIR,
            "horizon": 5,
        }
    )
    models.append(
        {
            "id": "lstm_5step_z",
            "name": "LSTM 5-step（Z）",
            "feature": "01008XL[Z]",
            "dir": LSTM_5STEP_Z_DIR,
            "horizon": 5,
        }
    )

    # 5-step: 16001XL / 16003YR
    models.append(
        {
            "id": "lstm_5step_16001xl_x",
            "name": "LSTM 5-step (16001XL X)",
            "feature": "16001XL[X]",
            "dir": LSTM_5STEP_16001XL_X_DIR,
            "horizon": 5,
        }
    )
    models.append(
        {
            "id": "lstm_5step_16001xl_y",
            "name": "LSTM 5-step (16001XL Y)",
            "feature": "16001XL[Y]",
            "dir": LSTM_5STEP_16001XL_Y_DIR,
            "horizon": 5,
        }
    )
    models.append(
        {
            "id": "lstm_5step_16001xl_z",
            "name": "LSTM 5-step (16001XL Z)",
            "feature": "16001XL[Z]",
            "dir": LSTM_5STEP_16001XL_Z_DIR,
            "horizon": 5,
        }
    )
    models.append(
        {
            "id": "lstm_5step_16003yr_x",
            "name": "LSTM 5-step (16003YR X)",
            "feature": "16003YR[X]",
            "dir": LSTM_5STEP_16003YR_X_DIR,
            "horizon": 5,
        }
    )
    models.append(
        {
            "id": "lstm_5step_16003yr_y",
            "name": "LSTM 5-step (16003YR Y)",
            "feature": "16003YR[Y]",
            "dir": LSTM_5STEP_16003YR_Y_DIR,
            "horizon": 5,
        }
    )
    models.append(
        {
            "id": "lstm_5step_16003yr_z",
            "name": "LSTM 5-step (16003YR Z)",
            "feature": "16003YR[Z]",
            "dir": LSTM_5STEP_16003YR_Z_DIR,
            "horizon": 5,
        }
    )

    return models


def evaluate_basic(df: pd.DataFrame, col_a: str, col_b: str, op: str) -> ComputedResult:
    if not col_a or not col_b:
        raise ValueError("colA 和 colB 是必填项")
    if col_a not in df.columns or col_b not in df.columns:
        raise ValueError("找不到指定的列")
    a = to_numeric(df[col_a])
    b = to_numeric(df[col_b])
    if op == "add":
        r = a + b
    elif op == "sub":
        r = a - b
    else:
        raise ValueError("op must be 'add' or 'sub'")
    return ComputedResult(
        mode="basic",
        result=r,
        inputs={col_a: a, col_b: b},
        input_order=[col_a, col_b],
    )


def _prepare_formula(df: pd.DataFrame, formula: str):
    if not formula:
        raise ValueError("公式不能为空")
    mapping: Dict[str, str] = {}
    order: List[str] = []

    def replace(match: re.Match[str]) -> str:
        token = match.group(0)

        # Allow small normalization so user can write e.g. [y] instead of [Y].
        norm = token
        if norm not in df.columns:
            m = _FEATURE_RE.match(norm)
            if m:
                base = m.group(1)
                metric = m.group(2)
                if len(metric) == 1:
                    cand = f"{base}[{metric.upper()}]"
                    if cand in df.columns:
                        norm = cand
                if norm not in df.columns and len(metric) == 1:
                    suf = f"_{metric}"
                    if base.lower().endswith(suf.lower()):
                        base2 = base[: -len(suf)]
                        for met in (metric, metric.upper()):
                            cand = f"{base2}[{met}]"
                            if cand in df.columns:
                                norm = cand
                                break

        if norm in df.columns and norm not in mapping:
            placeholder = f"__c{len(mapping)}__"
            mapping[norm] = placeholder
            order.append(norm)
        return mapping.get(norm, token)

    expr = FORMULA_TOKEN_RE.sub(replace, formula)
    if not mapping:
        raise ValueError("公式中没有匹配到有效的列名")
    return expr, mapping, order


def evaluate_formula(df: pd.DataFrame, formula: str) -> ComputedResult:
    expr, mapping, order = _prepare_formula(df, formula)
    local_dict: Dict[str, pd.Series] = {}
    inputs: Dict[str, pd.Series] = {}
    for col, placeholder in mapping.items():
        series = to_numeric(df[col])
        inputs[col] = series
        local_dict[placeholder] = series
    try:
        result = pd.eval(expr, local_dict=local_dict, engine="python")
    except Exception as exc:  # pragma: no cover - pandas eval raises many errors
        raise ValueError(f"公式解析失败: {exc}") from exc
    return ComputedResult(
        mode="formula",
        result=result,
        inputs=inputs,
        input_order=order,
        formula=formula,
    )


def evaluate_request(
    df: pd.DataFrame, col_a: Optional[str], col_b: Optional[str], op: str, formula: str
) -> ComputedResult:
    if formula.strip():
        return evaluate_formula(df, formula.strip())
    return evaluate_basic(df, col_a or "", col_b or "", op)


def compute_stats(series: pd.Series, limit: Optional[float]) -> Dict[str, Any]:
    clean = series.dropna()
    stats: Dict[str, Any] = {
        "count_total": int(series.shape[0]),
        "count_non_null": int(clean.shape[0]),
        "count_null": int(series.isna().sum()),
    }
    if clean.empty:
        stats.update({"mean": None, "std": None, "min": None, "max": None, "range": None})
    else:
        mean_v = _safe_float(clean.mean())
        std_v = _safe_float(clean.std(ddof=1)) if clean.shape[0] > 1 else 0.0
        min_v = _safe_float(clean.min())
        max_v = _safe_float(clean.max())
        stats.update(
            {
                "mean": mean_v,
                "std": std_v,
                "min": min_v,
                "max": max_v,
                "range": _safe_float(clean.max() - clean.min()),
            }
        )
    if limit is not None and not clean.empty:
        pass_rate = float((clean.abs() <= limit).mean())
        stats.update({"limit": float(limit), "pass_rate": pass_rate, "violations": int((clean.abs() > limit).sum())})
    else:
        stats.update({"limit": float(limit) if limit is not None else None, "pass_rate": None, "violations": None})
    return stats


def _infer_make_timestamp(df: pd.DataFrame) -> pd.Series:
    if "timestamp" in df.columns:
        return df["timestamp"].astype(str)
    if "Date" in df.columns and "Time" in df.columns:
        return (df["Date"].astype(str) + " " + df["Time"].astype(str)).astype(str)
    if "PVI" in df.columns:
        return df["PVI"].astype(str)
    return pd.Series([str(i) for i in range(len(df))])


def _increment_pvi(pvi: str, step: int) -> str:
    """Increment a PVI identifier by step.

    Supports forms like:
      - "P0030" -> "P0031" (keeps prefix + zero padding)
      - "254037215" -> "254037216"

    If PVI is not a simple prefix+integer, returns original.
    """
    s = str(pvi or "").strip()
    if not s:
        return s
    m = re.match(r"^(?P<prefix>[A-Za-z]*)(?P<num>\d+)$", s)
    if not m:
        return s
    prefix = m.group("prefix") or ""
    num_s = m.group("num")
    try:
        n = int(num_s)
        k = int(step)
    except Exception:
        return s
    width = len(num_s)
    return prefix + str(n + k).zfill(width)


def _sort_df_by_date_time(df: pd.DataFrame) -> pd.DataFrame:
    """Ensure time order is ascending by Date+Time.

    - Only applies when both Date and Time exist.
    - Stable: rows with same/invalid timestamps keep original relative order.
    - Does not drop/merge any rows.
    """
    if df is None or df.empty:
        return df
    if "Date" not in df.columns or "Time" not in df.columns:
        return df
    dt = pd.to_datetime(
        (df["Date"].astype(str).str.strip() + " " + df["Time"].astype(str).str.strip()),
        errors="coerce",
    )
    if not dt.notna().any():
        return df
    work = df.copy()
    work["_fy_dt"] = dt
    work["_fy_ord"] = np.arange(len(work), dtype=int)
    work = work.sort_values(["_fy_dt", "_fy_ord"], ascending=[True, True], kind="mergesort")
    return work.drop(columns=["_fy_dt", "_fy_ord"])


def _infer_series_from_df(df: pd.DataFrame, col: str) -> pd.Series:
    if col not in df.columns:
        raise ValueError(f"找不到列：{col}")
    s = pd.to_numeric(df[col], errors="coerce")
    if not s.notna().any():
        raise ValueError(f"列 {col} 全为空，无法预测")
    # 为了“在线推理可用”，这里对缺失做简单填补；如果你希望严格丢弃窗口，可再加一个选项
    return s.ffill().bfill()


def _infer_save_output_csv(df: pd.DataFrame, prefix: str) -> str:
    INFER_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = f"{prefix}_{ts}.csv"
    out_path = (INFER_DIR / name).resolve()
    df.to_csv(out_path, index=False, encoding="utf-8-sig")
    return name


def _alarm_save_report_csv(df: pd.DataFrame, prefix: str) -> str:
    ALARM_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = f"{prefix}_{ts}.csv"
    out_path = (ALARM_DIR / name).resolve()
    df.to_csv(out_path, index=False, encoding="utf-8-sig")
    return name


def _compute_alarm_confusion(
    true_value: pd.Series, predicted: pd.Series, lsl: float, usl: float
) -> Dict[str, Any]:
    tv = pd.to_numeric(true_value, errors="coerce")
    pv = pd.to_numeric(predicted, errors="coerce")
    valid = tv.notna() & pv.notna()
    if not valid.any():
        return {"tp": 0, "fp": 0, "tn": 0, "fn": 0, "precision": None, "recall": None, "f1": None, "accuracy": None}
    tv = tv[valid]
    pv = pv[valid]
    true_alarm = (tv < lsl) | (tv > usl)
    pred_alarm = (pv < lsl) | (pv > usl)
    tp = int((true_alarm & pred_alarm).sum())
    fp = int((~true_alarm & pred_alarm).sum())
    tn = int((~true_alarm & ~pred_alarm).sum())
    fn = int((true_alarm & ~pred_alarm).sum())
    precision = tp / (tp + fp) if (tp + fp) else None
    recall = tp / (tp + fn) if (tp + fn) else None
    f1 = (2 * precision * recall / (precision + recall)) if precision is not None and recall is not None and (precision + recall) else None
    accuracy = (tp + tn) / (tp + tn + fp + fn) if (tp + tn + fp + fn) else None
    return {
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "accuracy": accuracy,
        "lsl": float(lsl),
        "usl": float(usl),
        "n": int(len(tv)),
    }


def _compute_regression_metrics(true_value: pd.Series, predicted: pd.Series) -> Dict[str, Any]:
    tv = pd.to_numeric(true_value, errors="coerce")
    pv = pd.to_numeric(predicted, errors="coerce")
    valid = tv.notna() & pv.notna()
    if not valid.any():
        return {"n": 0, "rmse": None, "mae": None, "mean_error": None}
    diff = (pv[valid] - tv[valid]).to_numpy(dtype=float)
    rmse = float(math.sqrt(float(np.mean(diff * diff))))
    mae = float(np.mean(np.abs(diff)))
    mean_error = float(np.mean(diff))
    return {"n": int(len(diff)), "rmse": rmse, "mae": mae, "mean_error": mean_error}


def _eval_flatten_row(row: Dict[str, Any]) -> Dict[str, Any]:
    s1 = row.get("step1") or {}
    ov = row.get("overall") or {}
    per = row.get("per_step") or {}

    def _get(d: Dict[str, Any], k: str):
        return d.get(k)

    out: Dict[str, Any] = {
        "model_id": row.get("model_id"),
        "model_name": row.get("model_name"),
        "feature": row.get("feature"),
        "dataset": row.get("dataset"),
        "n_rows": row.get("n_rows"),
        "look_back": row.get("look_back"),
        "horizon": row.get("horizon"),
        "lsl": row.get("lsl"),
        "usl": row.get("usl"),
        "rmse_step1": _get(s1, "rmse"),
        "mae_step1": _get(s1, "mae"),
        "mean_error_step1": _get(s1, "mean_error"),
        "n_step1": _get(s1, "n"),
        "n_true_oos_step1": _get(s1, "n_true_oos"),
        "n_pred_oos_step1": _get(s1, "n_pred_oos"),
        "tp_step1": _get(s1, "tp"),
        "fp_step1": _get(s1, "fp"),
        "fn_step1": _get(s1, "fn"),
        "tn_step1": _get(s1, "tn"),
        "precision_step1": _get(s1, "precision"),
        "recall_step1": _get(s1, "recall"),
        "f1_step1": _get(s1, "f1"),
        "event_recall_step1": _get(s1, "event_recall"),
        "event_hit_step1": _get(s1, "event_hit"),
        "event_n_step1": _get(s1, "event_n"),
        "rmse_overall": _get(ov, "rmse"),
        "mae_overall": _get(ov, "mae"),
        "mean_error_overall": _get(ov, "mean_error"),
        "n_overall": _get(ov, "n"),
        "n_true_oos_overall": _get(ov, "n_true_oos"),
        "n_pred_oos_overall": _get(ov, "n_pred_oos"),
        "tp_overall": _get(ov, "tp"),
        "fp_overall": _get(ov, "fp"),
        "fn_overall": _get(ov, "fn"),
        "tn_overall": _get(ov, "tn"),
        "precision_overall": _get(ov, "precision"),
        "recall_overall": _get(ov, "recall"),
        "f1_overall": _get(ov, "f1"),
        "event_recall_overall": _get(ov, "event_recall"),
        "event_hit_overall": _get(ov, "event_hit"),
        "event_n_overall": _get(ov, "event_n"),
        "rmse_by_step": ",".join([str(x) for x in (per.get("rmse") or [])]) if isinstance(per.get("rmse"), list) else None,
        "mae_by_step": ",".join([str(x) for x in (per.get("mae") or [])]) if isinstance(per.get("mae"), list) else None,
        "error": row.get("error"),
    }
    return out


def _eval_compute_for_model(df: pd.DataFrame, *, csv_name: str, model: Dict[str, Any]) -> Dict[str, Any]:
    model_id = str(model.get("id"))
    model_name = str(model.get("name") or model_id)
    feature = str(model.get("feature"))
    model_dir = Path(model.get("dir"))
    horizon = int(model.get("horizon") or 1)

    row: Dict[str, Any] = {
        "model_id": model_id,
        "model_name": model_name,
        "feature": feature,
        "dataset": csv_name,
        "n_rows": int(len(df)),
        "horizon": horizon,
    }

    lsl, usl = get_spec_limits(feature)
    if lsl is None or usl is None:
        row.update({"lsl": lsl, "usl": usl, "error": f"missing LSL/USL for feature: {feature}"})
        return row
    row.update({"lsl": float(lsl), "usl": float(usl)})

    try:
        series = _infer_series_from_df(df, feature)
        arr = series.to_numpy(dtype=float).reshape(-1, 1)
        nominal = (float(lsl) + float(usl)) / 2.0
        c_win = max(1, int(ALARM_C_WINDOW))

        def _bc_flags_from_pred(pred_1d: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
            s = pd.Series(np.asarray(pred_1d, dtype=float))
            pred_alarm = (s < float(lsl)) | (s > float(usl))
            abs_dev = (s - float(nominal)).abs()
            hist_max_abs = abs_dev.rolling(window=c_win, min_periods=c_win).max()
            hist_alarm = (abs_dev >= (hist_max_abs - 1e-12)).fillna(False)
            combo_bc = (pred_alarm & hist_alarm).fillna(False)
            bc_high = (combo_bc & (s > float(usl))).fillna(False).to_numpy(dtype=bool)
            bc_low = (combo_bc & (s < float(lsl))).fillna(False).to_numpy(dtype=bool)
            return bc_high, bc_low

        if horizon == 1:
            look_back = _model_lookback(model_dir, 10)
            row["look_back"] = int(look_back)
            if not _model_available_1step(model_dir):
                raise ValueError(f"model files missing in {model_dir}")
            model_obj, scaler = _load_1step_model_from_dir(model_dir)
            scaled = scaler.transform(arr)
            if len(scaled) <= look_back:
                raise ValueError(f"data length <= look_back ({look_back})")
            X = np.asarray([scaled[i : i + look_back, 0] for i in range(len(scaled) - look_back)], dtype=np.float32)
            X_t = torch.from_numpy(X).unsqueeze(-1)  # type: ignore[union-attr]
            X_t = X_t.to(_get_device())  # type: ignore[union-attr]
            with torch.no_grad():  # type: ignore[union-attr]
                pred_scaled = model_obj(X_t).detach().cpu().numpy()  # type: ignore[union-attr]
            pred = scaler.inverse_transform(pred_scaled).reshape(-1)
            true = arr[look_back:, 0].reshape(-1)

            s1_reg = _compute_regression_metrics(pd.Series(true), pd.Series(pred))
            s1_conf = _compute_alarm_confusion(pd.Series(true), pd.Series(pred), float(lsl), float(usl))
            s1_reg.update(s1_conf)
            s1_reg["n_true_oos"] = int(s1_conf["tp"] + s1_conf["fn"])
            s1_reg["n_pred_oos"] = int(s1_conf["tp"] + s1_conf["fp"])
            try:
                bc_high, bc_low = _bc_flags_from_pred(pred)
                s1_reg.update(
                    _event_level_recall_bc_only(
                        true_values=np.asarray(true, dtype=float),
                        lsl=float(lsl),
                        usl=float(usl),
                        bc_high=bc_high,
                        bc_low=bc_low,
                        lead_steps=1,
                    )
                )
            except Exception:
                pass

            row["step1"] = s1_reg
            row["overall"] = dict(s1_reg)
            row["per_step"] = {"rmse": [s1_reg["rmse"]], "mae": [s1_reg["mae"]]}
            return row

        # 5-step (multi-step)
        look_back = _model_lookback(model_dir, 20)
        horizon = _model_horizon(model_dir, horizon)
        row["look_back"] = int(look_back)
        row["horizon"] = int(horizon)
        if not _model_available_5step(model_dir):
            raise ValueError(f"model files missing in {model_dir}")
        model_obj, scaler = _load_5step_model_from_dir(model_dir)
        scaled = scaler.transform(arr)
        if len(scaled) <= look_back + horizon:
            raise ValueError(f"data length <= look_back+horizon ({look_back + horizon})")

        X = np.asarray(
            [scaled[i : i + look_back, 0] for i in range(len(scaled) - look_back - horizon + 1)],
            dtype=np.float32,
        )
        X_t = torch.from_numpy(X).unsqueeze(-1)  # type: ignore[union-attr]
        X_t = X_t.to(_get_device())  # type: ignore[union-attr]
        with torch.no_grad():  # type: ignore[union-attr]
            pred_scaled = model_obj(X_t).detach().cpu().numpy()  # type: ignore[union-attr]

        pred_raw = scaler.inverse_transform(pred_scaled.reshape(-1, 1)).reshape(-1, horizon)
        n_samples = int(pred_raw.shape[0])
        true_raw = np.zeros_like(pred_raw)
        for i in range(n_samples):
            true_raw[i, :] = arr[i + look_back : i + look_back + horizon, 0]

        # step1
        true_s1 = true_raw[:, 0].reshape(-1)
        pred_s1 = pred_raw[:, 0].reshape(-1)
        s1_reg = _compute_regression_metrics(pd.Series(true_s1), pd.Series(pred_s1))
        s1_conf = _compute_alarm_confusion(pd.Series(true_s1), pd.Series(pred_s1), float(lsl), float(usl))
        s1_reg.update(s1_conf)
        s1_reg["n_true_oos"] = int(s1_conf["tp"] + s1_conf["fn"])
        s1_reg["n_pred_oos"] = int(s1_conf["tp"] + s1_conf["fp"])
        try:
            bc_high_s1, bc_low_s1 = _bc_flags_from_pred(pred_s1)
            s1_reg.update(
                _event_level_recall_bc_only(
                    true_values=np.asarray(true_s1, dtype=float),
                    lsl=float(lsl),
                    usl=float(usl),
                    bc_high=bc_high_s1,
                    bc_low=bc_low_s1,
                    lead_steps=1,
                )
            )
        except Exception:
            pass

        # overall (flatten step1..H)
        true_flat = true_raw.reshape(-1)
        pred_flat = pred_raw.reshape(-1)
        ov_reg = _compute_regression_metrics(pd.Series(true_flat), pd.Series(pred_flat))
        ov_conf = _compute_alarm_confusion(pd.Series(true_flat), pd.Series(pred_flat), float(lsl), float(usl))
        ov_reg.update(ov_conf)
        ov_reg["n_true_oos"] = int(ov_conf["tp"] + ov_conf["fn"])
        ov_reg["n_pred_oos"] = int(ov_conf["tp"] + ov_conf["fp"])
        try:
            tl_len = int(n_samples + horizon - 1)
            tl_true = np.full(tl_len, np.nan, dtype=float)
            tl_bc_high = np.zeros(tl_len, dtype=bool)
            tl_bc_low = np.zeros(tl_len, dtype=bool)
            for k in range(1, horizon + 1):
                shift = k - 1
                tl_true[shift : shift + n_samples] = true_raw[:, k - 1].reshape(-1)
                bc_high_k, bc_low_k = _bc_flags_from_pred(pred_raw[:, k - 1].reshape(-1))
                tl_bc_high[shift : shift + n_samples] |= bc_high_k
                tl_bc_low[shift : shift + n_samples] |= bc_low_k
            ov_reg.update(
                _event_level_recall_bc_only(
                    true_values=tl_true,
                    lsl=float(lsl),
                    usl=float(usl),
                    bc_high=tl_bc_high,
                    bc_low=tl_bc_low,
                    lead_steps=horizon,
                )
            )
        except Exception:
            pass

        # per-step rmse/mae (for display)
        diffs = pred_raw - true_raw
        rmse_by_step = [float(math.sqrt(float(np.mean(diffs[:, k] ** 2)))) for k in range(horizon)]
        mae_by_step = [float(np.mean(np.abs(diffs[:, k]))) for k in range(horizon)]

        row["step1"] = s1_reg
        row["overall"] = ov_reg
        row["per_step"] = {"rmse": rmse_by_step, "mae": mae_by_step}
        return row
    except Exception as exc:
        row["error"] = str(exc)
        return row


def _eval_compute_table(csv_name: str) -> Dict[str, Any]:
    path = _resolve_csv_by_name(csv_name)
    df = pd.read_csv(path, low_memory=False)
    models = _infer_model_registry()
    rows = [_eval_compute_for_model(df, csv_name=path.name, model=m) for m in models]
    flat_rows = [_eval_flatten_row(r) for r in rows]
    return {
        "csv": path.name,
        "csv_path": str(path),
        "n_rows": int(len(df)),
        "spec_limits_path": str(SPEC_LIMITS_PATH),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "rows": rows,
        "flat_rows": flat_rows,
    }


def _bool_segments(mask: np.ndarray) -> List[Tuple[int, int]]:
    """Return contiguous True segments as (start,end) positions, inclusive."""
    m = np.asarray(mask, dtype=bool)
    n = int(m.size)
    out: List[Tuple[int, int]] = []
    i = 0
    while i < n:
        if not m[i]:
            i += 1
            continue
        start = i
        while i + 1 < n and m[i + 1]:
            i += 1
        out.append((start, i))
        i += 1
    return out


def _event_level_recall_bc_only(
    *,
    true_values: np.ndarray,
    lsl: float,
    usl: float,
    bc_high: np.ndarray,
    bc_low: np.ndarray,
    lead_steps: int,
) -> Dict[str, Any]:
    """Event-level recall for BC_* alarms only (direction matched).

    - True events are contiguous segments where true_value > USL (HIGH) or < LSL (LOW).
    - A true event is "hit" if there exists at least one BC_HIGH/BC_LOW alarm in
      [start-lead_steps, end], with direction matched.
    """
    lead = max(0, int(lead_steps))
    y = np.asarray(true_values, dtype=float)
    pred_high = np.asarray(bc_high, dtype=bool)
    pred_low = np.asarray(bc_low, dtype=bool)
    if y.size == 0 or pred_high.size != y.size or pred_low.size != y.size:
        return {
            "event_lead_steps": lead,
            "event_alarm_set": "BC_*",
            "event_direction_match": True,
            "event_n": 0,
            "event_hit": 0,
            "event_recall": None,
            "event_n_high": 0,
            "event_hit_high": 0,
            "event_recall_high": None,
            "event_n_low": 0,
            "event_hit_low": 0,
            "event_recall_low": None,
        }

    true_high = y > float(usl)
    true_low = y < float(lsl)

    def _hit(segments: List[Tuple[int, int]], alarms: np.ndarray) -> int:
        hit = 0
        for s, e in segments:
            a0 = max(0, int(s) - lead)
            a1 = int(e)
            if a0 <= a1 and np.any(alarms[a0 : a1 + 1]):
                hit += 1
        return hit

    seg_high = _bool_segments(true_high)
    seg_low = _bool_segments(true_low)
    n_high = len(seg_high)
    n_low = len(seg_low)
    hit_high = _hit(seg_high, pred_high)
    hit_low = _hit(seg_low, pred_low)
    n_total = n_high + n_low
    hit_total = hit_high + hit_low

    def _safe_ratio(a: int, b: int) -> Optional[float]:
        if b <= 0:
            return None
        return float(a) / float(b)

    return {
        "event_lead_steps": lead,
        "event_alarm_set": "BC_*",
        "event_direction_match": True,
        "event_n": int(n_total),
        "event_hit": int(hit_total),
        "event_recall": _safe_ratio(hit_total, n_total),
        "event_n_high": int(n_high),
        "event_hit_high": int(hit_high),
        "event_recall_high": _safe_ratio(hit_high, n_high),
        "event_n_low": int(n_low),
        "event_hit_low": int(hit_low),
        "event_recall_low": _safe_ratio(hit_low, n_low),
    }


def _create_alarm_report_from_prediction(
    *,
    source_csv: str,
    model_id: str,
    feature_col: str,
    ts: pd.Series,
    predicted: pd.Series,
    true_value: Optional[pd.Series],
    lsl: float,
    usl: float,
) -> Dict[str, Any]:
    """Create an alarm report for predicted/true values exceeding spec limits.

    The report includes:
    - predicted exceedances (TP/FP): predicted is out of [LSL, USL]
    - missed exceedances (FN): true is out of [LSL, USL] but predicted is not
    """
    pred = pd.to_numeric(predicted, errors="coerce")
    tv = pd.to_numeric(true_value, errors="coerce") if true_value is not None else None

    width = float(usl - lsl)
    tol = width / 3.0 if width > 0 else None
    diff = pred.diff()
    nominal = (float(lsl) + float(usl)) / 2.0
    c_win = max(1, int(ALARM_C_WINDOW))
    e_win = max(1, int(ALARM_E_WINDOW))

    # Rule B (超差): predicted out of [LSL, USL]
    pred_alarm = (pred < lsl) | (pred > usl)
    # Rule A (波动大): |pred[t]-pred[t-1]| > (USL-LSL)/3
    if tol is not None:
        jump_alarm = (diff.abs() > float(tol))
    else:
        jump_alarm = pd.Series(False, index=pred.index, dtype=bool)
    # Rule C (历史最差): within last N samples, the one farthest from nominal.
    abs_dev = (pred - float(nominal)).abs()
    hist_max_abs = abs_dev.rolling(window=c_win, min_periods=c_win).max()
    hist_alarm = (abs_dev >= (hist_max_abs - 1e-12)).fillna(False)
    # Rule E: sudden change vs previous N mean
    if tol is not None:
        mean_prev = pred.shift(1).rolling(window=e_win, min_periods=e_win).mean()
        mean_delta = pred - mean_prev
        sudden_alarm = (mean_delta.abs() > float(tol)).fillna(False)
    else:
        mean_delta = pred * np.nan
        sudden_alarm = pd.Series(False, index=pred.index, dtype=bool)
    # Rule D (连续变差): last 3 points move away from nominal monotonically on same side
    p0 = pred
    p1 = pred.shift(1)
    p2 = pred.shift(2)
    d_up = (p0 > nominal) & (p1 > nominal) & (p2 > nominal) & (p0 > p1) & (p1 > p2)
    d_dn = (p0 < nominal) & (p1 < nominal) & (p2 < nominal) & (p0 < p1) & (p1 < p2)
    trend_alarm = (d_up | d_dn).fillna(False)

    true_alarm = (tv < lsl) | (tv > usl) if tv is not None else pd.Series(False, index=pred.index, dtype=bool)

    mean_prev_in_spec = (mean_prev >= lsl) & (mean_prev <= usl) if "mean_prev" in locals() else pd.Series(False, index=pred.index, dtype=bool)
    edge_thr = 0.8 * (width / 2.0) if width > 0 else None
    edge_alarm = (abs_dev > float(edge_thr)).fillna(False) if edge_thr is not None else pd.Series(False, index=pred.index, dtype=bool)

    combo_ac = (jump_alarm & hist_alarm).fillna(False)
    combo_ad = (jump_alarm & trend_alarm).fillna(False)
    combo_bc = (pred_alarm & hist_alarm).fillna(False)
    combo_ae = (jump_alarm & sudden_alarm & (~mean_prev_in_spec | edge_alarm)).fillna(False)

    combo_mask = combo_ac | combo_ad | combo_ae | combo_bc
    miss_mask = (~pred_alarm) & true_alarm
    event_mask = combo_mask | miss_mask
    n_total = int(pred.notna().sum())
    n_pred_oos = int((pred_alarm & pred.notna()).sum())
    n_jump = int((jump_alarm & pred.notna()).sum())
    n_trend = int((trend_alarm & pred.notna()).sum())
    n_hist = int((hist_alarm & pred.notna()).sum())
    n_sudden = int((sudden_alarm & pred.notna()).sum())
    n_ac = int((combo_ac & pred.notna()).sum())
    n_ad = int((combo_ad & pred.notna()).sum())
    n_ae = int((combo_ae & pred.notna()).sum())
    n_bc = int((combo_bc & pred.notna()).sum())
    n_alarm = int((combo_mask & pred.notna()).sum())

    hist_gap = abs_dev.to_numpy(dtype=float)
    events = pd.DataFrame(
        {
            "idx": pred.index.astype(int),
            "step": np.ones(len(pred), dtype=int),
            "ts": ts.astype(str).to_numpy(),
            "predicted": pred.to_numpy(),
            "true_value": tv.to_numpy() if tv is not None else [None] * len(pred),
            "_pred_alarm": pred_alarm.to_numpy(),
            "_jump_alarm": jump_alarm.to_numpy(),
            "_hist_alarm": hist_alarm.to_numpy(),
            "_sudden_alarm": sudden_alarm.to_numpy(),
            "_trend_alarm": trend_alarm.to_numpy(),
            "_combo_ac": combo_ac.to_numpy(),
            "_combo_ad": combo_ad.to_numpy(),
            "_combo_ae": combo_ae.to_numpy(),
            "_combo_bc": combo_bc.to_numpy(),
            "_delta": diff.to_numpy(),
            "_mean_delta": mean_delta.to_numpy(),
            "_hist_gap": hist_gap,
            "_true_alarm": true_alarm.to_numpy(),
        }
    )
    # Use positional boolean mask (avoid index alignment issues in rolling mode)
    events = events.loc[event_mask.fillna(False).to_numpy(dtype=bool)].copy()
    if len(events):
        miss = (~events["_pred_alarm"].astype(bool)) & (events["_true_alarm"].astype(bool))
        pred_high = events["predicted"] > usl
        true_high = events["true_value"] > usl
        miss_status = np.where(true_high, "MISS_HIGH", "MISS_LOW")
        bc_status = np.where(pred_high, "BC_HIGH", "BC_LOW")
        combo_status = np.select(
            [
                events["_combo_bc"].astype(bool),
                events["_combo_ad"].astype(bool),
                events["_combo_ae"].astype(bool),
                events["_combo_ac"].astype(bool),
            ],
            [bc_status, "AD", "AE", "AC"],
            default="",
        ).astype(str)
        events["base_status"] = np.where(miss, miss_status, combo_status).astype(str)
        events["has_a"] = (events["_jump_alarm"].astype(bool)).astype(int)
        events["has_d"] = (events["_trend_alarm"].astype(bool)).astype(int)
        events["has_c"] = (events["_hist_alarm"].astype(bool)).astype(int)
        events["has_e"] = (events["_sudden_alarm"].astype(bool)).astype(int)
        # keep status as legacy display field (no step / no '+A' encoding)
        events["status"] = events["base_status"].astype(str)
        events["lsl"] = float(lsl)
        events["usl"] = float(usl)
        alarm_value = np.where(miss, events["true_value"], events["predicted"])
        alarm_high = np.where(miss, true_high, pred_high)
        exceed_spec = np.where(alarm_high, alarm_value - usl, lsl - alarm_value)
        if tol is not None:
            exceed_jump = np.abs(events["_delta"].to_numpy(dtype=float)) - float(tol)
            exceed_sudden = np.abs(events["_mean_delta"].to_numpy(dtype=float)) - float(tol)
        else:
            exceed_jump = np.zeros(len(events), dtype=float)
            exceed_sudden = np.zeros(len(events), dtype=float)
        exceed_hist = np.nan_to_num(events["_hist_gap"].to_numpy(dtype=float), nan=0.0)
        exceed = np.maximum(exceed_spec.astype(float), 0.0)
        exceed = np.maximum(exceed, np.where(events["_jump_alarm"].astype(bool), exceed_jump.astype(float), 0.0))
        exceed = np.maximum(exceed, np.where(events["_sudden_alarm"].astype(bool), exceed_sudden.astype(float), 0.0))
        exceed = np.maximum(exceed, np.where(events["_hist_alarm"].astype(bool), exceed_hist.astype(float), 0.0))
        events["exceed"] = exceed
        events = events.sort_values("exceed", ascending=False)
    else:
        events["base_status"] = []
        events["has_a"] = []
        events["has_d"] = []
        events["has_c"] = []
        events["has_e"] = []
        events["status"] = []
        events["lsl"] = []
        events["usl"] = []
        events["exceed"] = []

    events = events.drop(
        columns=[
            "_pred_alarm",
            "_true_alarm",
            "_jump_alarm",
            "_hist_alarm",
            "_sudden_alarm",
            "_trend_alarm",
            "_combo_ac",
            "_combo_ad",
            "_combo_ae",
            "_combo_bc",
            "_delta",
            "_mean_delta",
            "_hist_gap",
        ],
        errors="ignore",
    )
    events_for_csv = events.drop(columns=["status"], errors="ignore")
    report_csv = _alarm_save_report_csv(
        events_for_csv, f"alarm_{model_id}_{feature_col.replace('[', '_').replace(']', '_')}"
    )
    confusion = _compute_alarm_confusion(tv if tv is not None else pred * np.nan, pred, lsl, usl)
    try:
        if tv is not None and len(tv):
            bc_high = (combo_bc & (pred > usl)).fillna(False).to_numpy(dtype=bool)
            bc_low = (combo_bc & (pred < lsl)).fillna(False).to_numpy(dtype=bool)
            ev = _event_level_recall_bc_only(
                true_values=tv.to_numpy(dtype=float),
                lsl=float(lsl),
                usl=float(usl),
                bc_high=bc_high,
                bc_low=bc_low,
                lead_steps=1,
            )
            confusion.update(ev)
    except Exception:
        pass
    confusion["n_pred_oos"] = n_pred_oos
    confusion["n_jump"] = n_jump
    confusion["n_trend"] = n_trend
    confusion["n_hist_worst"] = n_hist
    confusion["n_sudden"] = n_sudden
    confusion["n_ac"] = n_ac
    confusion["n_ad"] = n_ad
    confusion["n_ae"] = n_ae
    confusion["n_bc"] = n_bc
    confusion["jump_threshold"] = float(tol) if tol is not None else None
    confusion["c_window"] = int(c_win)
    confusion["e_window"] = int(e_win)

    created_at = datetime.now(timezone.utc).isoformat()
    if NO_DB and NO_DB_STORE is not None:
        event_list: List[Dict[str, Any]] = []
        if len(events):
            for _, r in events.iterrows():
                event_list.append(
                    {
                        "idx": int(r["idx"]),
                        "step": int(r.get("step") or 1),
                        "ts": None if pd.isna(r["ts"]) else str(r["ts"]),
                        "pvi": None,
                        "predicted": _safe_float(r["predicted"]),
                        "true_value": _safe_float(r.get("true_value")),
                        "base_status": str(r.get("base_status") or r.get("status") or ""),
                        "has_a": int(r.get("has_a") or 0),
                        "has_d": int(r.get("has_d") or 0),
                        "has_c": int(r.get("has_c") or 0),
                        "has_e": int(r.get("has_e") or 0),
                        "status": str(r.get("status") or r.get("base_status") or ""),
                    }
                )
        report_id = NO_DB_STORE.add_alarm_report(
            {
                "created_at": created_at,
                "source_csv": source_csv,
                "model_id": model_id,
                "feature_col": feature_col,
                "lsl": float(lsl),
                "usl": float(usl),
                "n_total": int(n_total),
                "n_alarm": int(n_alarm),
                "report_csv": report_csv,
                "confusion": confusion,
            },
            event_list,
        )
    else:
        ensure_schema()
        with db_connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO alarm_reports (created_at, source_csv, model_id, feature_col, lsl, usl, n_total, n_alarm, confusion_json, report_csv)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    source_csv,
                    model_id,
                    feature_col,
                    float(lsl),
                    float(usl),
                    n_total,
                    n_alarm,
                    json.dumps(confusion, ensure_ascii=False),
                    report_csv,
                ),
            )
            report_id = int(cur.lastrowid)

            if len(events):
                rows = []
                for _, r in events.iterrows():
                    rows.append(
                        (
                            report_id,
                            int(r["idx"]),
                            int(r.get("step") or 1),
                            None if pd.isna(r["ts"]) else str(r["ts"]),
                            _safe_float(r["predicted"]),
                            _safe_float(r.get("true_value")),
                            str(r.get("base_status") or r.get("status") or ""),
                            int(r.get("has_a") or 0),
                            int(r.get("has_d") or 0),
                            int(r.get("has_c") or 0),
                            int(r.get("has_e") or 0),
                            str(r.get("status") or r.get("base_status") or ""),
                        )
                    )
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO alarm_events (report_id, idx, step, ts, predicted, true_value, base_status, has_a, has_d, has_c, has_e, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )

    return {
        "reportId": report_id,
        "reportCsv": report_csv,
        "createdAt": created_at,
        "feature": feature_col,
        "model": model_id,
        "lsl": float(lsl),
        "usl": float(usl),
        "nTotal": n_total,
        "nAlarm": n_alarm,
        "nPredOos": n_pred_oos,
        "nJump": n_jump,
        "nTrend": n_trend,
        "nHistWorst": n_hist,
        "nSudden": n_sudden,
        "nAC": n_ac,
        "nAD": n_ad,
        "nAE": n_ae,
        "nBC": n_bc,
        "confusion": confusion,
    }


def _create_alarm_report_from_multistep_prediction(
    *,
    source_csv: str,
    model_id: str,
    feature_col: str,
    out_df: pd.DataFrame,
    horizon: int,
    lsl: float,
    usl: float,
    pvi_series: Optional[pd.Series] = None,
    pvi_as_of: Optional[str] = None,
) -> Dict[str, Any]:
    """Create an alarm report for multi-step outputs.

    This flattens step1..stepH into event rows, and stores each step as one alarm_event.
    """
    horizon = max(1, int(horizon))
    if horizon <= 1:
        return _create_alarm_report_from_prediction(
            source_csv=source_csv,
            model_id=model_id,
            feature_col=feature_col,
            ts=out_df["timestamp"],
            predicted=out_df["predicted_value"],
            true_value=out_df.get("true_value"),
            lsl=float(lsl),
            usl=float(usl),
        )

    # Collect per-step arrays (timestamp/pred/true).
    per_step: List[Dict[str, Any]] = []
    for k in range(1, horizon + 1):
        ts_col = "timestamp" if k == 1 else f"ts_step{k}"
        pred_col = "predicted_value" if k == 1 else f"pred_step{k}"
        true_col = "true_value" if k == 1 else f"true_step{k}"
        if ts_col not in out_df.columns or pred_col not in out_df.columns:
            continue
        ts = out_df[ts_col].astype(str)
        pred = pd.to_numeric(out_df[pred_col], errors="coerce")
        tv = pd.to_numeric(out_df[true_col], errors="coerce") if true_col in out_df.columns else None
        per_step.append({"k": k, "ts": ts, "pred": pred, "tv": tv})

    if not per_step:
        raise ValueError("no multistep prediction columns found")

    event_rows = []
    width = float(usl - lsl)
    tol = width / 3.0 if width > 0 else None
    nominal = (float(lsl) + float(usl)) / 2.0
    c_win = max(1, int(ALARM_C_WINDOW))
    e_win = max(1, int(ALARM_E_WINDOW))
    n_pred_oos = 0
    n_jump = 0
    n_trend = 0
    n_hist = 0
    n_sudden = 0
    n_ac = 0
    n_ad = 0
    n_ae = 0
    n_bc = 0
    n_alarm = 0
    # Event-level recall (BC_* only) runs on a unified "target timeline" where step k is shifted by (k-1).
    # Length: n_samples + horizon - 1
    base_len = int(len(per_step[0]["pred"]))
    tl_len = base_len + horizon - 1
    tl_true = np.full(tl_len, np.nan, dtype=float)
    tl_bc_high = np.zeros(tl_len, dtype=bool)
    tl_bc_low = np.zeros(tl_len, dtype=bool)
    for item in per_step:
        k = int(item["k"])
        ts = item["ts"]
        pred = item["pred"]
        tv = item["tv"]
        pred_alarm = (pred < lsl) | (pred > usl)
        true_alarm = (tv < lsl) | (tv > usl) if tv is not None else pd.Series(False, index=pred.index, dtype=bool)
        allow_a = (ALARM_A_MULTI_STEP == "all") or (ALARM_A_MULTI_STEP != "all" and k == 1)
        diff = pred.diff()
        if allow_a and tol is not None:
            jump_alarm = (diff.abs() > float(tol))
        else:
            jump_alarm = pd.Series(False, index=pred.index, dtype=bool)
        abs_dev = (pred - float(nominal)).abs()
        hist_max_abs = abs_dev.rolling(window=c_win, min_periods=c_win).max()
        hist_alarm = (abs_dev >= (hist_max_abs - 1e-12)).fillna(False)
        if tol is not None:
            mean_prev = pred.shift(1).rolling(window=e_win, min_periods=e_win).mean()
            mean_delta = pred - mean_prev
            sudden_alarm = (mean_delta.abs() > float(tol)).fillna(False)
        else:
            mean_delta = pred * np.nan
            sudden_alarm = pd.Series(False, index=pred.index, dtype=bool)
        # Rule D (连续变差)
        p0 = pred
        p1 = pred.shift(1)
        p2 = pred.shift(2)
        d_up = (p0 > nominal) & (p1 > nominal) & (p2 > nominal) & (p0 > p1) & (p1 > p2)
        d_dn = (p0 < nominal) & (p1 < nominal) & (p2 < nominal) & (p0 < p1) & (p1 < p2)
        trend_alarm = (d_up | d_dn).fillna(False)

        mean_prev_in_spec = (mean_prev >= lsl) & (mean_prev <= usl) if "mean_prev" in locals() else pd.Series(False, index=pred.index, dtype=bool)
        edge_thr = 0.8 * (width / 2.0) if width > 0 else None
        edge_alarm = (abs_dev > float(edge_thr)).fillna(False) if edge_thr is not None else pd.Series(False, index=pred.index, dtype=bool)

        combo_ac = (jump_alarm & hist_alarm).fillna(False)
        combo_ad = (jump_alarm & trend_alarm).fillna(False)
        combo_bc = (pred_alarm & hist_alarm).fillna(False)
        combo_ae = (jump_alarm & sudden_alarm & (~mean_prev_in_spec | edge_alarm)).fillna(False)
        combo_mask = combo_ac | combo_ad | combo_ae | combo_bc

        # Realtime mode: if future true values are unknown (tv is None), use the business rule:
        # any predicted point outside [LSL,USL] triggers an alarm.
        if tv is None:
            jump_alarm = pd.Series(False, index=pred.index, dtype=bool)
            hist_alarm = pd.Series(False, index=pred.index, dtype=bool)
            sudden_alarm = pd.Series(False, index=pred.index, dtype=bool)
            trend_alarm = pd.Series(False, index=pred.index, dtype=bool)
            combo_ac = pd.Series(False, index=pred.index, dtype=bool)
            combo_ad = pd.Series(False, index=pred.index, dtype=bool)
            combo_ae = pd.Series(False, index=pred.index, dtype=bool)
            combo_bc = pred_alarm.fillna(False)
            combo_mask = combo_bc
            miss_mask = pd.Series(False, index=pred.index, dtype=bool)
            event_mask = combo_mask
        else:
            miss_mask = (~pred_alarm) & true_alarm
            event_mask = combo_mask | miss_mask

        n_pred_oos += int((pred_alarm & pred.notna()).sum())
        n_jump += int((jump_alarm & pred.notna()).sum())
        n_trend += int((trend_alarm & pred.notna()).sum())
        n_hist += int((hist_alarm & pred.notna()).sum())
        n_sudden += int((sudden_alarm & pred.notna()).sum())
        n_ac += int((combo_ac & pred.notna()).sum())
        n_ad += int((combo_ad & pred.notna()).sum())
        n_ae += int((combo_ae & pred.notna()).sum())
        n_bc += int((combo_bc & pred.notna()).sum())
        n_alarm += int((combo_mask & pred.notna()).sum())

        # Build BC_* alarm set on the target timeline (direction matched).
        try:
            shift = max(0, k - 1)
            n_here = int(len(pred))
            if tv is not None and n_here and shift + n_here <= tl_len:
                tv_arr = pd.to_numeric(tv, errors="coerce").to_numpy(dtype=float)
                tl_true[shift : shift + n_here] = tv_arr
            bc_high_k = (combo_bc & (pred > usl)).fillna(False).to_numpy(dtype=bool)
            bc_low_k = (combo_bc & (pred < lsl)).fillna(False).to_numpy(dtype=bool)
            if n_here and shift + n_here <= tl_len:
                tl_bc_high[shift : shift + n_here] |= bc_high_k
                tl_bc_low[shift : shift + n_here] |= bc_low_k
        except Exception:
            pass

        idx_base = (pred.index.astype(int) * horizon) + (k - 1)
        hist_gap = abs_dev.to_numpy(dtype=float)
        pvi_vals: List[Optional[str]] = [None] * int(len(pred))
        try:
            if tv is None and pvi_as_of is not None:
                pvi_vals = [_increment_pvi(str(pvi_as_of), int(k))] * int(len(pred))
            elif tv is not None and pvi_series is not None and len(pvi_series):
                base_pos = pred.index.astype(int).to_numpy(dtype=int)
                target_pos = base_pos + int(k - 1)
                out: List[Optional[str]] = []
                for pos in target_pos:
                    if pos < 0 or pos >= int(len(pvi_series)):
                        out.append(None)
                        continue
                    v = pvi_series.iloc[int(pos)]
                    out.append(None if pd.isna(v) else str(v))
                pvi_vals = out
        except Exception:
            pvi_vals = [None] * int(len(pred))
        df = pd.DataFrame(
            {
                "idx": idx_base.to_numpy(),
                "step": int(k),
                "ts": ts.to_numpy(),
                "pvi": pvi_vals,
                "predicted": pred.to_numpy(),
                "true_value": tv.to_numpy() if tv is not None else [None] * len(pred),
                "_pred_alarm": pred_alarm.to_numpy(),
                "_jump_alarm": jump_alarm.to_numpy(),
                "_hist_alarm": hist_alarm.to_numpy(),
                "_sudden_alarm": sudden_alarm.to_numpy(),
                "_trend_alarm": trend_alarm.to_numpy(),
                "_combo_ac": combo_ac.to_numpy(),
                "_combo_ad": combo_ad.to_numpy(),
                "_combo_ae": combo_ae.to_numpy(),
                "_combo_bc": combo_bc.to_numpy(),
                "_delta": diff.to_numpy(),
                "_mean_delta": mean_delta.to_numpy(),
                "_hist_gap": hist_gap,
                "_true_alarm": true_alarm.to_numpy(),
            }
        )
        # Use positional boolean mask (avoid index alignment issues in rolling mode)
        df = df.loc[event_mask.fillna(False).to_numpy(dtype=bool)].copy()
        if len(df):
            miss = (~df["_pred_alarm"].astype(bool)) & (df["_true_alarm"].astype(bool))
            pred_high = df["predicted"] > usl
            true_high = df["true_value"] > usl
            miss_status = np.where(true_high, "MISS_HIGH", "MISS_LOW")
            bc_status = np.where(pred_high, "BC_HIGH", "BC_LOW")
            combo_status = np.select(
                [
                    df["_combo_bc"].astype(bool),
                    df["_combo_ad"].astype(bool),
                    df["_combo_ae"].astype(bool),
                    df["_combo_ac"].astype(bool),
                ],
                [bc_status, "AD", "AE", "AC"],
                default="",
            ).astype(str)
            df["base_status"] = np.where(miss, miss_status, combo_status).astype(str)
            df["has_a"] = (df["_jump_alarm"].astype(bool)).astype(int)
            df["has_d"] = (df["_trend_alarm"].astype(bool)).astype(int)
            df["has_c"] = (df["_hist_alarm"].astype(bool)).astype(int)
            df["has_e"] = (df["_sudden_alarm"].astype(bool)).astype(int)
            # keep status as legacy display field (no step / no '+A' encoding)
            df["status"] = df["base_status"].astype(str)
            df["lsl"] = float(lsl)
            df["usl"] = float(usl)
            alarm_value = np.where(miss, df["true_value"], df["predicted"])
            alarm_high = np.where(miss, true_high, pred_high)
            exceed_spec = np.where(alarm_high, alarm_value - usl, lsl - alarm_value)
            if tol is not None:
                exceed_jump = np.abs(df["_delta"].to_numpy(dtype=float)) - float(tol)
                exceed_sudden = np.abs(df["_mean_delta"].to_numpy(dtype=float)) - float(tol)
            else:
                exceed_jump = np.zeros(len(df), dtype=float)
                exceed_sudden = np.zeros(len(df), dtype=float)
            exceed_hist = np.nan_to_num(df["_hist_gap"].to_numpy(dtype=float), nan=0.0)
            exceed = np.maximum(exceed_spec.astype(float), 0.0)
            exceed = np.maximum(exceed, np.where(df["_jump_alarm"].astype(bool), exceed_jump.astype(float), 0.0))
            exceed = np.maximum(exceed, np.where(df["_sudden_alarm"].astype(bool), exceed_sudden.astype(float), 0.0))
            exceed = np.maximum(exceed, np.where(df["_hist_alarm"].astype(bool), exceed_hist.astype(float), 0.0))
            df["exceed"] = exceed
        event_rows.append(df)

    events = pd.concat(event_rows, ignore_index=True) if event_rows else pd.DataFrame()
    if len(events):
        events = events.sort_values("exceed", ascending=False)
    else:
        events = pd.DataFrame(
            columns=[
                "idx",
                "step",
                "ts",
                "predicted",
                "true_value",
                "base_status",
                "has_a",
                "has_d",
                "has_c",
                "has_e",
                "status",
                "lsl",
                "usl",
                "exceed",
            ]
        )

    # Aggregate counts across all steps.
    all_pred = np.concatenate([pd.to_numeric(s["pred"], errors="coerce").to_numpy(dtype=float) for s in per_step])
    n_total = int(np.isfinite(all_pred).sum())
    n_alarm = int(n_alarm)

    # Confusion across all steps (flattened).
    all_true_parts: List[np.ndarray] = []
    for s in per_step:
        tv = s["tv"]
        if tv is None:
            all_true_parts.append(
                np.full_like(
                    pd.to_numeric(s["pred"], errors="coerce").to_numpy(dtype=float),
                    np.nan,
                    dtype=float,
                )
            )
        else:
            all_true_parts.append(pd.to_numeric(tv, errors="coerce").to_numpy(dtype=float))
    all_true = np.concatenate(all_true_parts)
    confusion = _compute_alarm_confusion(pd.Series(all_true), pd.Series(all_pred), lsl, usl)
    try:
        if np.isfinite(tl_true).any():
            ev = _event_level_recall_bc_only(
                true_values=tl_true,
                lsl=float(lsl),
                usl=float(usl),
                bc_high=tl_bc_high,
                bc_low=tl_bc_low,
                lead_steps=horizon,
            )
            confusion.update(ev)
    except Exception:
        pass
    confusion["n_pred_oos"] = int(n_pred_oos)
    confusion["n_jump"] = int(n_jump)
    confusion["n_trend"] = int(n_trend)
    confusion["n_hist_worst"] = int(n_hist)
    confusion["n_sudden"] = int(n_sudden)
    confusion["n_ac"] = int(n_ac)
    confusion["n_ad"] = int(n_ad)
    confusion["n_ae"] = int(n_ae)
    confusion["n_bc"] = int(n_bc)
    confusion["jump_threshold"] = float(tol) if tol is not None else None
    confusion["c_window"] = int(c_win)
    confusion["e_window"] = int(e_win)

    events = events.drop(
        columns=[
            "_pred_alarm",
            "_true_alarm",
            "_jump_alarm",
            "_hist_alarm",
            "_sudden_alarm",
            "_trend_alarm",
            "_combo_ac",
            "_combo_ad",
            "_combo_ae",
            "_combo_bc",
            "_delta",
            "_mean_delta",
            "_hist_gap",
        ],
        errors="ignore",
    )
    events_for_csv = events.drop(columns=["status"], errors="ignore")
    report_csv = _alarm_save_report_csv(
        events_for_csv, f"alarm_{model_id}_{feature_col.replace('[', '_').replace(']', '_')}_multistep"
    )

    created_at = datetime.now(timezone.utc).isoformat()
    if NO_DB and NO_DB_STORE is not None:
        event_list: List[Dict[str, Any]] = []
        if len(events):
            for _, r in events.iterrows():
                event_list.append(
                    {
                        "idx": int(r["idx"]),
                        "step": int(r.get("step") or 1),
                        "ts": None if pd.isna(r["ts"]) else str(r["ts"]),
                        "pvi": None if pd.isna(r.get("pvi")) else str(r.get("pvi")),
                        "predicted": _safe_float(r["predicted"]),
                        "true_value": _safe_float(r.get("true_value")),
                        "base_status": str(r.get("base_status") or r.get("status") or ""),
                        "has_a": int(r.get("has_a") or 0),
                        "has_d": int(r.get("has_d") or 0),
                        "has_c": int(r.get("has_c") or 0),
                        "has_e": int(r.get("has_e") or 0),
                        "status": str(r.get("status") or r.get("base_status") or ""),
                    }
                )
        report_id = NO_DB_STORE.add_alarm_report(
            {
                "created_at": created_at,
                "source_csv": source_csv,
                "model_id": model_id,
                "feature_col": feature_col,
                "lsl": float(lsl),
                "usl": float(usl),
                "n_total": int(n_total),
                "n_alarm": int(n_alarm),
                "report_csv": report_csv,
                "confusion": confusion,
            },
            event_list,
        )
    else:
        ensure_schema()
        with db_connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO alarm_reports (created_at, source_csv, model_id, feature_col, lsl, usl, n_total, n_alarm, confusion_json, report_csv)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    source_csv,
                    model_id,
                    feature_col,
                    float(lsl),
                    float(usl),
                    n_total,
                    n_alarm,
                    json.dumps(confusion, ensure_ascii=False),
                    report_csv,
                ),
            )
            report_id = int(cur.lastrowid)

            if len(events):
                rows = []
                for _, r in events.iterrows():
                    rows.append(
                        (
                            report_id,
                            int(r["idx"]),
                            int(r.get("step") or 1),
                            None if pd.isna(r["ts"]) else str(r["ts"]),
                            None if pd.isna(r.get("pvi")) else str(r.get("pvi")),
                            _safe_float(r["predicted"]),
                            _safe_float(r.get("true_value")),
                            str(r.get("base_status") or r.get("status") or ""),
                            int(r.get("has_a") or 0),
                            int(r.get("has_d") or 0),
                            int(r.get("has_c") or 0),
                            int(r.get("has_e") or 0),
                            str(r["status"]),
                        )
                    )
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO alarm_events (report_id, idx, step, ts, pvi, predicted, true_value, base_status, has_a, has_d, has_c, has_e, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )

    return {
        "reportId": report_id,
        "reportCsv": report_csv,
        "createdAt": created_at,
        "feature": feature_col,
        "model": model_id,
        "lsl": float(lsl),
        "usl": float(usl),
        "nTotal": n_total,
        "nAlarm": n_alarm,
        "nPredOos": int(n_pred_oos),
        "nJump": int(n_jump),
        "nTrend": int(n_trend),
        "nHistWorst": int(n_hist),
        "nSudden": int(n_sudden),
        "nAC": int(n_ac),
        "nAD": int(n_ad),
        "nAE": int(n_ae),
        "nBC": int(n_bc),
        "confusion": confusion,
        "horizon": int(horizon),
    }


_FEATURE_RE = re.compile(r"^(.+)\[([^\]]+)\]$")


def _parse_feature_key(raw_col: str) -> Dict[str, str]:
    m = _FEATURE_RE.match(raw_col)
    if not m:
        return {
            "raw_col": raw_col,
            "base": raw_col,
            "metric": "",
            "direction": "",
            "point_code": raw_col,
            "side": "",
            "station": "",
        }

    # FY feature name convention (examples):
    # - 01008XL[Z] -> point_code=01008, direction=XL, side=L, metric=Z, base=01008XL
    # - 04101ZL[X] -> point_code=04101, direction=ZL, side=L, metric=X, base=04101ZL
    base = m.group(1)
    metric = m.group(2)

    point_code = base
    direction = ""
    side = ""
    mm = re.match(r"^(\d{5})", base)
    if mm:
        point_code = mm.group(1)
        direction = base[len(point_code) :]
        if direction.endswith("L") or direction.endswith("R"):
            side = direction[-1]

    # station: default to first 2 digits of point_code (01/04/06/...)
    station = point_code[:2] if re.match(r"^\d{2,}$", point_code) else ""
    return {
        "raw_col": raw_col,
        "base": base,
        "metric": metric,
        "direction": direction,
        "point_code": point_code,
        "side": side,
        "station": station,
    }


def _node_id(node_type: str, dataset: str, key: str) -> str:
    return f"{node_type}:{dataset}:{key}"


_SPEC_LIMITS_MAP: Optional[Dict[str, Dict[str, Any]]] = None


def _get_spec_limits_map() -> Dict[str, Dict[str, Any]]:
    global _SPEC_LIMITS_MAP
    if _SPEC_LIMITS_MAP is not None:
        return _SPEC_LIMITS_MAP

    spec_map: Dict[str, Dict[str, Any]] = {}
    spec_path = SPEC_LIMITS_PATH
    if spec_path.exists():
        try:
            spec_df = pd.read_csv(spec_path, low_memory=False)
            if "raw_col" in spec_df.columns:
                for _, r in spec_df.iterrows():
                    raw = str(r.get("raw_col", ""))
                    if raw:
                        spec_map[raw] = {
                            "USL": _safe_float(r.get("USL")),
                            "LSL": _safe_float(r.get("LSL")),
                            "URL": _safe_float(r.get("URL")),
                            "LRL": _safe_float(r.get("LRL")),
                            "UTL": _safe_float(r.get("UTL")),
                            "LTL": _safe_float(r.get("LTL")),
                        }
        except Exception:
            spec_map = {}

    _SPEC_LIMITS_MAP = spec_map
    return _SPEC_LIMITS_MAP


def _build_graph_nodes_edges(df: pd.DataFrame, dataset: str) -> Tuple[pd.DataFrame, pd.DataFrame]:
    id_cols = {
        "PVI",
        "Date",
        "Time",
        "CYCLE MODE",
        "Process Id 1",
        "Process Id 2",
        "Process Id 3",
        "Process Id 4",
    }
    feature_cols = [c for c in df.columns if c not in id_cols and _FEATURE_RE.match(str(c))]

    # dataset node
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []

    ds_id = _node_id("dataset", dataset, dataset)
    nodes.append(
        {
            "id": ds_id,
            "type": "dataset",
            "name": dataset,
            "text": f"Dataset {dataset} from FY export",
            "dataset": dataset,
            "attrs_json": json.dumps({"csv": CURRENT_CSV_PATH.name}, ensure_ascii=False),
        }
    )

    # pre-load spec (optional, best-effort)
    spec_map = _get_spec_limits_map()

    # station/point caches
    station_seen: set[str] = set()
    point_seen: set[str] = set()
    spec_seen: set[str] = set()

    # feature nodes and topology edges
    for col in feature_cols:
        key = _parse_feature_key(str(col))
        station = key["station"] or "unknown"
        point = key["base"]
        station_id = _node_id("station", dataset, station)
        point_id = _node_id("point", dataset, point)
        feat_id = _node_id("feature", dataset, key["raw_col"])

        if station not in station_seen:
            station_seen.add(station)
            nodes.append(
                {
                    "id": station_id,
                    "type": "station",
                    "name": station,
                    "text": f"Station {station} in dataset {dataset}",
                    "dataset": dataset,
                    "attrs_json": json.dumps({}, ensure_ascii=False),
                }
            )
            edges.append(
                {
                    "source": ds_id,
                    "target": station_id,
                    "type": "dataset_has_station",
                    "dataset": dataset,
                    "attrs_json": "{}",
                }
            )

        if point not in point_seen:
            point_seen.add(point)
            nodes.append(
                {
                    "id": point_id,
                    "type": "point",
                    "name": point,
                    "text": f"Point {point} (direction={key['direction'] or 'NA'}, side={key['side'] or 'NA'})",
                    "dataset": dataset,
                    "attrs_json": json.dumps(
                        {"point_code": key["point_code"], "direction": key["direction"], "side": key["side"]},
                        ensure_ascii=False,
                    ),
                }
            )
            edges.append(
                {
                    "source": station_id,
                    "target": point_id,
                    "type": "station_has_point",
                    "dataset": dataset,
                    "attrs_json": "{}",
                }
            )

        # stats
        s = pd.to_numeric(df[col], errors="coerce")
        miss_rate = float(s.isna().mean()) if len(s) else None
        clean = s.dropna()
        stats = {
            "missing_rate": miss_rate,
            "mean": _safe_float(clean.mean()) if not clean.empty else None,
            "std": _safe_float(clean.std()) if not clean.empty else None,
            "min": _safe_float(clean.min()) if not clean.empty else None,
            "max": _safe_float(clean.max()) if not clean.empty else None,
            "count": int(len(s)),
        }

        nodes.append(
            {
                "id": feat_id,
                "type": "feature",
                "name": key["raw_col"],
                "text": f"Feature {key['raw_col']} (metric={key.get('metric','')}) missing_rate={miss_rate}",
                "dataset": dataset,
                "attrs_json": json.dumps(
                    {
                        **stats,
                        "base": key["base"],
                        "metric": key.get("metric", ""),
                        "direction": key["direction"],
                        "point_code": key["point_code"],
                        "side": key["side"],
                        "station": key["station"],
                    },
                    ensure_ascii=False,
                ),
            }
        )
        edges.append(
            {
                "source": point_id,
                "target": feat_id,
                "type": "point_has_feature",
                "dataset": dataset,
                "attrs_json": "{}",
            }
        )
        edges.append(
            {
                "source": ds_id,
                "target": feat_id,
                "type": "dataset_has_feature",
                "dataset": dataset,
                "attrs_json": "{}",
            }
        )

        # optional spec
        if key["raw_col"] in spec_map:
            spec_key = key["raw_col"]
            sp_id = _node_id("spec", dataset, spec_key)
            if spec_key not in spec_seen:
                spec_seen.add(spec_key)
                spec = spec_map[spec_key]
                nodes.append(
                    {
                        "id": sp_id,
                        "type": "spec",
                        "name": f"spec:{spec_key}",
                        "text": f"Spec for {spec_key} USL={spec.get('USL')} LSL={spec.get('LSL')}",
                        "dataset": dataset,
                        "attrs_json": json.dumps(spec, ensure_ascii=False),
                    }
                )
            edges.append(
                {
                    "source": feat_id,
                    "target": sp_id,
                    "type": "feature_has_spec",
                    "dataset": dataset,
                    "attrs_json": "{}",
                }
            )

    nodes_df = pd.DataFrame(nodes, columns=["id", "type", "name", "text", "dataset", "attrs_json"])
    edges_df = pd.DataFrame(edges, columns=["source", "target", "type", "dataset", "attrs_json"])
    return nodes_df, edges_df


def _find_row_by_pvi(df: pd.DataFrame, pvi: Optional[str]) -> int:
    if not pvi or "PVI" not in df.columns:
        return 0
    s = df["PVI"].astype(str)
    matches = np.where(s.to_numpy() == str(pvi))[0]
    return int(matches[0]) if len(matches) else 0


def _neighbors_for_feature(df: pd.DataFrame, feature: str, pvi: Optional[str], limit: Optional[float]) -> Dict[str, Any]:
    if feature not in df.columns:
        raise ValueError("找不到指定的列")

    idx = _find_row_by_pvi(df, pvi)
    if not pvi:
        s0 = pd.to_numeric(df[feature], errors="coerce")
        valid = np.where(~s0.isna().to_numpy())[0]
        if len(valid):
            idx = int(valid[-1])
    key = _parse_feature_key(feature)
    point = key["base"]
    station = key["station"] or "unknown"
    direction = key.get("direction", "")
    metric = key.get("metric", "")

    val = _safe_float(pd.to_numeric(df[feature], errors="coerce").iloc[idx])
    missing = val is None

    spec_map = _get_spec_limits_map()
    spec = spec_map.get(str(feature))

    def _is_violation(v: Optional[float]) -> bool:
        if v is None:
            return False
        if spec:
            lo = spec.get("LTL")
            hi = spec.get("UTL")
            if lo is None:
                lo = spec.get("LSL")
            if hi is None:
                hi = spec.get("USL")
            if lo is not None and v < float(lo):
                return True
            if hi is not None and v > float(hi):
                return True
        return bool(limit is not None and abs(v) > float(limit))

    violation = _is_violation(val)

    # candidates: same point
    id_cols = {
        "PVI",
        "Date",
        "Time",
        "CYCLE MODE",
        "Process Id 1",
        "Process Id 2",
        "Process Id 3",
        "Process Id 4",
    }
    feature_cols = [c for c in df.columns if c not in id_cols and _FEATURE_RE.match(str(c))]
    keys = {_parse_feature_key(str(c))["raw_col"]: _parse_feature_key(str(c)) for c in feature_cols}

    same_point = [c for c in feature_cols if keys[str(c)]["base"] == point]

    # station neighbors: same station + same direction + same metric, exclude same_point
    cand_station = []
    for c in feature_cols:
        k = keys[str(c)]
        st = k["station"] or "unknown"
        if st != station:
            continue
        if direction and k.get("direction", "") != direction:
            continue
        if metric and k.get("metric", "") != metric:
            continue
        if c in same_point:
            continue
        cand_station.append(c)

    # compute zscore at idx for station candidates, select top 20
    rows = []
    for c in same_point:
        k = keys[str(c)]
        v = _safe_float(pd.to_numeric(df[c], errors="coerce").iloc[idx])
        miss = v is None
        vio = _is_violation(v)
        rows.append(
            {
                "relation": "same_point",
                "feature": str(c),
                "value": v,
                "zscore": None,
                "missing": miss,
                "violation": vio,
                "point": point,
                "station": station,
            }
        )

    z_rows = []
    for c in cand_station:
        s = pd.to_numeric(df[c], errors="coerce")
        v = _safe_float(s.iloc[idx])
        if v is None:
            continue
        mean = _safe_float(s.mean())
        std = _safe_float(s.std())
        z = None
        if mean is not None and std not in (None, 0.0):
            z = float((v - mean) / std)
        k = keys[str(c)]
        p = k["base"]
        vio = _is_violation(v)
        z_rows.append(
            {
                "relation": "same_station_topk",
                "feature": str(c),
                "value": v,
                "zscore": z,
                "missing": False,
                "violation": vio,
                "point": p,
                "station": station,
            }
        )

    z_rows.sort(key=lambda r: abs(r["zscore"]) if isinstance(r["zscore"], (int, float)) else -1, reverse=True)
    rows.extend(z_rows[:20])

    return {
        "center": {
            "feature": feature,
            "value": val,
            "missing": missing,
            "violation": violation,
            "pvi": str(df["PVI"].iloc[idx]) if "PVI" in df.columns else None,
            "idx": idx,
            "point": point,
            "station": station,
            "direction": direction,
            "metric": metric,
            "spec": spec,
        },
        "neighbors": rows,
    }


@APP.get("/")
def index():
    csv_label = CURRENT_CSV_PATH.name if CURRENT_CSV_PATH.exists() else "(未选择)"
    return render_template("index.html", csv_path=csv_label, active_nav="ops")


@APP.get("/history")
def history():
    if NO_DB:
        return redirect(url_for("index"))
    csv_label = CURRENT_CSV_PATH.name if CURRENT_CSV_PATH.exists() else "(未选择)"
    return render_template("history.html", csv_path=csv_label, active_nav="history")


@APP.get("/lstm")
def lstm():
    return redirect(url_for("infer"))


@APP.get("/infer")
def infer():
    csv_label = CURRENT_CSV_PATH.name if CURRENT_CSV_PATH.exists() else "(未选择)"
    return render_template("infer.html", csv_path=csv_label, active_nav="infer")


@APP.get("/alarms")
def alarms():
    csv_label = CURRENT_CSV_PATH.name if CURRENT_CSV_PATH.exists() else "(未选择)"
    return render_template("alarms.html", csv_path=csv_label, active_nav="alarms")


@APP.get("/ingest")
def ingest():
    csv_label = CURRENT_CSV_PATH.name if CURRENT_CSV_PATH.exists() else "(未选择)"
    return render_template("ingest.html", csv_path=csv_label, active_nav="ingest")


@APP.get("/api/columns")
def api_columns():
    try:
        df = load_df()
    except FileNotFoundError:
        return jsonify({"columns": [], "ready": False, "error": "no csv selected"})
    return jsonify({"columns": list(df.columns), "ready": True})


@APP.get("/api/csvs")
def api_csvs():
    files = []
    for p in sorted(ROOT_DIR.glob("*.csv")):
        files.append({"name": p.name})
    if UPLOAD_DIR.exists():
        for p in sorted(UPLOAD_DIR.glob("*.csv")):
            files.append({"name": p.name})
    current = CURRENT_CSV_PATH.name if CURRENT_CSV_PATH.exists() else ""
    return jsonify({"current": current, "files": files})




@APP.get("/api/ingest/status")
def api_ingest_status():
    return jsonify(
        {
            "incoming_dir": str(INGEST_INCOMING_DIR),
            "pattern": INGEST_PATTERN,
            "stable_seconds": int(INGEST_STABLE_SECONDS),
            "delete_on_success": bool(INGEST_DELETE_ON_SUCCESS),
            "autorun": bool(INGEST_AUTORUN),
            "autorun_paused": bool(INGEST_AUTORUN_PAUSED),
            "poll_seconds": int(INGEST_POLL_SECONDS),
            "max_per_cycle": int(INGEST_AUTORUN_MAX_PER_CYCLE),
            "run_models": bool(INGEST_RUN_MODELS),
            "dedup": bool(INGEST_DEDUP),
            "rolling_default": bool(INGEST_ROLLING_DEFAULT),
            "feature_key": INGEST_FEATURE_KEY or None,
            "autorun_thread_alive": bool(_INGEST_AUTORUN_THREAD and _INGEST_AUTORUN_THREAD.is_alive()),
            "feeder_enabled": bool(FEEDER_ENABLED),
            "feeder_running": bool(_feeder_is_running()),
        }
    )


@APP.post("/api/ingest/autorun/pause")
def api_ingest_autorun_pause():
    payload = request.get_json(silent=True) or {}
    paused = payload.get("paused", None)
    if paused is None:
        return jsonify({"error": "paused is required"}), 400
    global INGEST_AUTORUN_PAUSED
    INGEST_AUTORUN_PAUSED = bool(paused)
    return jsonify({"paused": bool(INGEST_AUTORUN_PAUSED)})


@APP.get("/api/ingest/feeder/status")
def api_ingest_feeder_status():
    with _FEEDER_LOCK:
        state = dict(_FEEDER_STATE)
        state["running"] = bool(_feeder_is_running())
    return jsonify(
        {
            "enabled": bool(FEEDER_ENABLED),
            "incoming_dir": str(INGEST_INCOMING_DIR),
            "source_dir": str(FEEDER_SOURCE_DIR),
            "sources": _feeder_list_sources(),
            "state": state,
        }
    )


@APP.post("/api/ingest/feeder/upload")
def api_ingest_feeder_upload():
    if not FEEDER_ENABLED:
        return jsonify({"uploaded": False, "error": "feeder disabled"}), 400
    if "file" not in request.files:
        return jsonify({"uploaded": False, "error": "file is required"}), 400
    f = request.files["file"]
    if not f or not f.filename:
        return jsonify({"uploaded": False, "error": "file is required"}), 400

    filename = secure_filename(f.filename)
    ext = Path(filename).suffix.lower()
    if ext != ".txt":
        return jsonify({"uploaded": False, "error": "only .txt is supported"}), 400

    FEEDER_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    out_path = (FEEDER_SOURCE_DIR / filename).resolve()
    if out_path.exists():
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = (FEEDER_SOURCE_DIR / f"{Path(filename).stem}_{ts}{ext}").resolve()
    try:
        out_path.relative_to(FEEDER_SOURCE_DIR)
    except ValueError:
        return jsonify({"uploaded": False, "error": "invalid name"}), 400
    f.save(str(out_path))
    return jsonify({"uploaded": True, "name": out_path.name, "size": int(out_path.stat().st_size)})


@APP.post("/api/ingest/feeder/start")
def api_ingest_feeder_start():
    payload = request.get_json(silent=True) or {}
    source = str(payload.get("source") or "").strip()
    interval = payload.get("intervalSeconds", FEEDER_DEFAULT_INTERVAL_SECONDS)
    batch = payload.get("batch", FEEDER_DEFAULT_BATCH)
    try:
        res = _feeder_start(source_name=source, interval_seconds=int(interval), batch=int(batch))
    except Exception as e:
        return jsonify({"started": False, "error": str(e)}), 400
    if not res.get("started"):
        return jsonify(res), 400
    # UX: when user starts the demo feeder from /ingest, automatically enable ingest autorun
    # so dropped files are processed without needing manual "process next" clicks.
    global INGEST_AUTORUN
    if not INGEST_AUTORUN:
        INGEST_AUTORUN = True
    try:
        _start_ingest_autorun(debug=False)
    except Exception:
        pass
    return jsonify(res)


@APP.post("/api/ingest/feeder/stop")
def api_ingest_feeder_stop():
    _feeder_stop()
    return jsonify({"stopped": True})


@APP.get("/api/ingest/preview")
def api_ingest_preview():
    name = str(request.args.get("name") or "").strip()
    safe = Path(name).name
    if not safe:
        return jsonify({"error": "missing name"}), 400

    try:
        max_lines = int(request.args.get("lines") or "80")
    except Exception:
        max_lines = 80
    max_lines = max(1, min(500, max_lines))

    try:
        max_bytes = int(request.args.get("maxBytes") or "200000")
    except Exception:
        max_bytes = 200000
    max_bytes = max(1000, min(5_000_000, max_bytes))

    path = (INGEST_INCOMING_DIR / safe).resolve()
    try:
        path.relative_to(INGEST_INCOMING_DIR)
    except ValueError:
        return jsonify({"error": "invalid name"}), 400
    if not path.exists() or not path.is_file():
        return jsonify({"error": "file not found"}), 404

    try:
        st = path.stat()
    except Exception:
        st = None

    meta = next((f for f in _ingest_list_files() if f.get("name") == safe), None)
    stable = None if not meta else bool(meta.get("stable"))

    data = b""
    truncated = False
    try:
        with path.open("rb") as f:
            data = f.read(max_bytes + 1)
        if len(data) > max_bytes:
            truncated = True
            data = data[:max_bytes]
    except Exception as e:
        return jsonify({"error": f"read failed: {e}"}), 400

    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()[:max_lines]
    preview_text = "\n".join(lines)
    if truncated:
        preview_text += "\n…(truncated)"

    summary: Dict[str, Any] = {"can_parse": None, "parse_error": None, "n_rows": None, "has_cols": None}
    try:
        if st and int(getattr(st, "st_size", 0) or 0) <= 2_000_000:
            raw = path.read_text(encoding="utf-8", errors="ignore")
            df = _parse_fy_txt_to_df(raw)
            summary["can_parse"] = True
            summary["n_rows"] = int(len(df))
            summary["has_cols"] = {
                "01008XL[X]": "01008XL[X]" in df.columns,
                "01008XL[Y]": "01008XL[Y]" in df.columns,
                "01008XL[Z]": "01008XL[Z]" in df.columns,
                "16001XL[X]": "16001XL[X]" in df.columns,
                "16001XL[Y]": "16001XL[Y]" in df.columns,
                "16001XL[Z]": "16001XL[Z]" in df.columns,
                "16003YR[X]": "16003YR[X]" in df.columns,
                "16003YR[Y]": "16003YR[Y]" in df.columns,
                "16003YR[Z]": "16003YR[Z]" in df.columns,
            }
    except Exception as e:
        summary["can_parse"] = False
        summary["parse_error"] = str(e)

    return jsonify(
        {
            "name": safe,
            "path": str(path),
            "size": None if not st else int(getattr(st, "st_size", 0) or 0),
            "mtime": None
            if not st
            else datetime.fromtimestamp(getattr(st, "st_mtime", 0) or 0, tz=timezone.utc).isoformat(),
            "stable": stable,
            "preview": preview_text,
            "summary": summary,
        }
    )


@APP.post("/api/ingest/scan")
def api_ingest_scan():
    try:
        files = _ingest_list_files()
    except Exception as e:
        return jsonify({"error": str(e), "files": [], "recent": _ingest_recent(20)}), 400
    return jsonify({"files": files, "recent": _ingest_recent(20)})


@APP.post("/api/ingest/process")
def api_ingest_process():
    """Process one incoming FY TXT file (parse + LSL/USL OOS check) and optionally delete on success."""
    payload = request.get_json(silent=True) or {}
    name = str(payload.get("name") or "").strip()
    delete_after = payload.get("delete")
    delete_after = bool(delete_after) if delete_after is not None else bool(INGEST_DELETE_ON_SUCCESS)
    run_models_override = payload.get("runModels", None)
    rolling_override = payload.get("rolling", None)

    # pick first stable file if name not provided
    files = _ingest_list_files()
    if not name:
        stable = next((f for f in files if f.get("stable")), None)
        if not stable:
            return jsonify({"processed": False, "error": "no stable files"}), 200
        name = str(stable.get("name") or "")

    safe = Path(name).name
    if not safe:
        return jsonify({"processed": False, "error": "invalid name"}), 400

    if not _ingest_claim_file(safe):
        return jsonify({"processed": False, "error": "already processing"}), 409

    try:
        path = (INGEST_INCOMING_DIR / safe).resolve()
        try:
            path.relative_to(INGEST_INCOMING_DIR)
        except ValueError:
            return jsonify({"processed": False, "error": "invalid name"}), 400
        if not path.exists() or not path.is_file():
            return jsonify({"processed": False, "error": "file not found"}), 404

        # enforce stable before processing to avoid reading partial file
        meta = next((f for f in files if f.get("name") == safe), None)
        if meta and meta.get("stable") is False:
            return jsonify({"processed": False, "error": "file not stable yet"}), 409

        return jsonify(
            _ingest_process_file(
                path,
                delete_after=delete_after,
                run_models=run_models_override,
                rolling=rolling_override,
            )
        )
    finally:
        _ingest_release_file(safe)


@APP.get("/api/ingest/ref-panel")
def api_ingest_ref_panel():
    record_id_raw = (request.args.get("id") or request.args.get("recordId") or "").strip()
    report_id_raw = (request.args.get("reportId") or "").strip()
    record_id = None
    report_id = None
    if record_id_raw.isdigit():
        record_id = int(record_id_raw)
    if report_id_raw.isdigit():
        report_id = int(report_id_raw)
    if record_id is None and report_id is None:
        return jsonify({"error": "invalid or missing record/report id"}), 400

    if NO_DB and NO_DB_STORE is not None:
        if record_id is not None:
            rec = NO_DB_STORE.get_ingest_record(int(record_id))
            if not rec or not rec.get("ref_panel_json"):
                return jsonify({"error": "reference panel not found"}), 404
            try:
                panel = json.loads(str(rec["ref_panel_json"]))
            except Exception as e:
                return jsonify({"error": f"invalid panel: {e}"}), 500
            file_name = rec.get("file_name")
            processed_at = rec.get("processed_at")
            actual_record_id = int(rec.get("id") or record_id)
        else:
            row = NO_DB_STORE.get_alarm_ref_panel(int(report_id))
            if not row or not row.get("ref_panel_json"):
                return jsonify({"error": "reference panel not found"}), 404
            try:
                panel = json.loads(str(row["ref_panel_json"]))
            except Exception as e:
                return jsonify({"error": f"invalid panel: {e}"}), 500
            file_name = row.get("file_name")
            processed_at = row.get("created_at")
            actual_record_id = None

        ref_points: Dict[str, List[str]] = {}
        for grp in panel.get("groups", []) if isinstance(panel, dict) else []:
            feat = str(grp.get("feature") or "").strip()
            cols = [
                str(ref.get("col") or "").strip()
                for ref in grp.get("refs") or []
                if str(ref.get("col") or "").strip()
            ]
            if feat and cols:
                ref_points[feat] = cols

        return jsonify(
            {
                "record_id": actual_record_id,
                "report_id": report_id,
                "file_name": file_name,
                "processed_at": processed_at,
                "ref_panel": panel,
                "ref_points": ref_points or None,
            }
        )

    ensure_schema()
    if record_id is not None:
        with db_connect() as conn:
            row = conn.execute(
                """
                SELECT ref_panel_json, file_name, processed_at, id
                FROM ingest_files
                WHERE id=? AND ref_panel_json IS NOT NULL
                """,
                (record_id,),
            ).fetchone()
        if not row or not row["ref_panel_json"]:
            return jsonify({"error": "reference panel not found"}), 404
        try:
            panel = json.loads(row["ref_panel_json"])
        except Exception as e:
            return jsonify({"error": f"invalid panel: {e}"}), 500
        file_name = row["file_name"]
        processed_at = row["processed_at"]
        actual_record_id = int(row["id"])
    else:
        with db_connect() as conn:
            row = conn.execute(
                """
                SELECT report_id, created_at, file_name, feature_col, model_id, ref_panel_json
                FROM alarm_ref_panels
                WHERE report_id=?
                """,
                (report_id,),
            ).fetchone()
        if not row or not row["ref_panel_json"]:
            return jsonify({"error": "reference panel not found"}), 404
        try:
            panel = json.loads(row["ref_panel_json"])
        except Exception as e:
            return jsonify({"error": f"invalid panel: {e}"}), 500
        file_name = row["file_name"]
        processed_at = row["created_at"]
        actual_record_id = None

    ref_points: Dict[str, List[str]] = {}
    for grp in panel.get("groups", []) if isinstance(panel, dict) else []:
        feat = str(grp.get("feature") or "").strip()
        cols = [
            str(ref.get("col") or "").strip()
            for ref in grp.get("refs") or []
            if str(ref.get("col") or "").strip()
        ]
        if feat and cols:
            ref_points[feat] = cols

    return jsonify(
        {
            "record_id": actual_record_id,
            "report_id": report_id,
            "file_name": file_name,
            "processed_at": processed_at,
            "ref_panel": panel,
            "ref_points": ref_points or None,
        }
    )


@APP.post("/api/csvs/select")
def api_csvs_select():
    global CURRENT_CSV_PATH, _DATA
    payload = request.get_json(force=True, silent=False) or {}
    name = payload.get("name")
    if not name:
        return jsonify({"error": "name is required"}), 400
    try:
        candidate = _resolve_csv_by_name(name)
    except FileNotFoundError:
        return jsonify({"error": f"file not found: {name}"}), 400
    CURRENT_CSV_PATH = candidate.resolve()
    _DATA = None
    return jsonify({"current": CURRENT_CSV_PATH.name})


@APP.post("/api/upload")
def api_upload():
    """上传本地文件：支持 .csv 直接导入；支持 FY .txt 自动转为 measurements/noerr CSV 并导入。"""
    global CURRENT_CSV_PATH, _DATA

    if "file" not in request.files:
        return jsonify({"error": "file is required"}), 400
    f = request.files["file"]
    if not f or not f.filename:
        return jsonify({"error": "file is required"}), 400

    filename = secure_filename(f.filename)
    ext = Path(filename).suffix.lower()
    if ext not in (".csv", ".txt"):
        return jsonify({"error": "only .csv or .txt is supported"}), 400

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    if ext == ".csv":
        out_name = filename
        out_path = UPLOAD_DIR / out_name
        if out_path.exists():
            out_name = f"{Path(filename).stem}_{ts}.csv"
            out_path = UPLOAD_DIR / out_name
        f.save(str(out_path))
        CURRENT_CSV_PATH = out_path.resolve()
        _DATA = None
        return jsonify(
            {"uploaded": filename, "generated": [out_name], "selected": CURRENT_CSV_PATH.name}
        )

    # FY TXT -> CSV
    raw_name = filename
    raw_path = UPLOAD_DIR / (f"{Path(filename).stem}_{ts}.txt")
    f.save(str(raw_path))
    prefix = f"{Path(filename).stem}_{ts}"
    try:
        out_meas, out_noerr = _convert_fy_txt_to_csv(raw_path, prefix)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    CURRENT_CSV_PATH = out_noerr.resolve()
    _DATA = None
    return jsonify(
        {
            "uploaded": raw_name,
            "generated": [out_meas.name, out_noerr.name],
            "selected": CURRENT_CSV_PATH.name,
        }
    )


@APP.get("/api/infer/models")
def api_infer_models():
    models = []
    for m in _infer_model_registry():
        model_dir = Path(m["dir"]).resolve()
        horizon = int(m.get("horizon") or 1)
        available = _model_available_1step(model_dir) if horizon == 1 else _model_available_5step(model_dir)
        lookback_default = 10 if horizon == 1 else 20
        lookback = _model_lookback(model_dir, lookback_default)
        hz = _model_horizon(model_dir, horizon)
        models.append(
            {
                "id": m["id"],
                "name": m["name"],
                "feature": m["feature"],
                "lookback": lookback,
                "horizon": hz,
                "available": bool(available),
            }
        )
    return jsonify({"models": models})


@APP.post("/api/infer/run")
def api_infer_run():
    """
    在线推理：用户上传 .csv/.txt 或选择现有 CSV，实时生成预测结果并返回预览与指标。
    - model: lstm_raw / lstm_trend
    - csvName: 可选（从 root 或 uploads 选择）
    - file: 可选（上传 .csv 或 FY .txt）
    """
    model_id = (request.form.get("model") or "").strip()
    col = (request.form.get("col") or "01008XL[X]").strip()
    preview_n = int(request.form.get("previewN", str(CONFIG.default_preview_n)))
    offset = int(request.form.get("offset", "0"))
    preview_n = max(1, min(CONFIG.max_preview_n, preview_n))
    offset = max(0, offset)

    csv_name = (request.form.get("csvName") or "").strip()
    up = request.files.get("file")

    if not model_id:
        return jsonify({"error": "model is required"}), 400

    # backwards compatible aliases
    if model_id == "lstm_raw":
        model_id = "lstm_1step_x"
    if model_id == "lstm_5step":
        model_id = "lstm_5step_x"

    model_meta = next((m for m in _infer_model_registry() if m.get("id") == model_id), None)
    if model_meta is None:
        return jsonify({"error": f"unknown model: {model_id}"}), 400
    expected_col = str(model_meta.get("feature") or "").strip()
    if expected_col and col != expected_col:
        return jsonify({"error": f"当前模型仅支持列：{expected_col}"}), 400
    col = expected_col
    model_dir = Path(model_meta.get("dir")).resolve()
    horizon = int(model_meta.get("horizon") or 1)

    try:
        if up and up.filename:
            filename = secure_filename(up.filename)
            ext = Path(filename).suffix.lower()
            if ext not in (".csv", ".txt"):
                return jsonify({"error": "only .csv or .txt is supported"}), 400
            raw = up.read()
            if ext == ".txt":
                df = _parse_fy_txt_to_df(raw.decode("utf-8", errors="ignore"))
            else:
                df = pd.read_csv(io.BytesIO(raw), low_memory=False)
        elif csv_name:
            path = _resolve_csv_by_name(csv_name)
            df = pd.read_csv(path, low_memory=False)
        else:
            return jsonify({"error": "csvName or file is required"}), 400
    except FileNotFoundError:
        return jsonify({"error": f"file not found: {csv_name}"}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 400

    ts = _infer_make_timestamp(df)
    series = _infer_series_from_df(df, col)

    try:
        if horizon == 1:
            look_back = _model_lookback(model_dir, 10)
            model, scaler = _load_1step_model_from_dir(model_dir)
            arr = series.to_numpy(dtype=float).reshape(-1, 1)
            scaled = scaler.transform(arr)
            if len(scaled) <= look_back:
                return jsonify({"error": f"数据长度不足：需要 > {look_back} 行"}), 400
            X = []
            for i in range(len(scaled) - look_back):
                X.append(scaled[i : i + look_back, 0])
            X = np.asarray(X, dtype=np.float32)
            X = torch.from_numpy(X).unsqueeze(-1)  # type: ignore[union-attr]
            X = X.to(_get_device())  # type: ignore[union-attr]
            with torch.no_grad():  # type: ignore[union-attr]
                pred_scaled = model(X).detach().cpu().numpy()  # type: ignore[union-attr]
            pred = scaler.inverse_transform(pred_scaled).reshape(-1)
            true = arr[look_back:].reshape(-1)
            out_df = pd.DataFrame(
                {
                    "timestamp": ts.iloc[look_back:].astype(str).to_numpy(),
                    "true_value": true,
                    "predicted_value": pred,
                }
            )
            out_df["error"] = out_df["predicted_value"] - out_df["true_value"]
        elif horizon > 1:
            look_back = _model_lookback(model_dir, 20)
            horizon = _model_horizon(model_dir, horizon)
            model, scaler = _load_5step_model_from_dir(model_dir)
            arr = series.to_numpy(dtype=float).reshape(-1, 1)
            scaled = scaler.transform(arr)
            if len(scaled) <= look_back + horizon:
                return jsonify({"error": f"数据长度不足：需要 > {look_back + horizon} 行"}), 400

            X = []
            for i in range(len(scaled) - look_back - horizon + 1):
                X.append(scaled[i : i + look_back, 0])
            X = np.asarray(X, dtype=np.float32)
            X_t = torch.from_numpy(X).unsqueeze(-1)  # type: ignore[union-attr]
            X_t = X_t.to(_get_device())  # type: ignore[union-attr]
            with torch.no_grad():  # type: ignore[union-attr]
                pred_scaled = model(X_t).detach().cpu().numpy()  # type: ignore[union-attr]

            pred_raw = scaler.inverse_transform(pred_scaled.reshape(-1, 1)).reshape(-1, horizon)
            n_samples = int(pred_raw.shape[0])
            true_raw = np.zeros_like(pred_raw)
            for i in range(n_samples):
                true_raw[i, :] = arr[i + look_back : i + look_back + horizon, 0]

            diffs = pred_raw - true_raw
            rmse_by_step = [float(math.sqrt(float(np.mean(diffs[:, k] ** 2)))) for k in range(horizon)]
            mae_by_step = [float(np.mean(np.abs(diffs[:, k]))) for k in range(horizon)]

            ts1 = ts.iloc[look_back : look_back + n_samples].astype(str).to_numpy()
            out_df = pd.DataFrame(
                {
                    "timestamp": ts1,
                    "true_value": true_raw[:, 0],
                    "predicted_value": pred_raw[:, 0],
                }
            )
            out_df["error"] = out_df["predicted_value"] - out_df["true_value"]
            for k in range(1, horizon):
                out_df[f"ts_step{k+1}"] = ts.iloc[look_back + k : look_back + k + n_samples].astype(str).to_numpy()
                out_df[f"true_step{k+1}"] = true_raw[:, k]
                out_df[f"pred_step{k+1}"] = pred_raw[:, k]
        elif model_id == "lstm_trend":
            look_back = 40
            trend_window = 3
            model, scaler = _load_trend_model()
            raw_values = series.to_numpy(dtype=float).reshape(-1, 1)
            trend = (
                pd.Series(raw_values.flatten())
                .ewm(span=trend_window, adjust=False, min_periods=trend_window)
                .mean()
                .dropna()
                .to_numpy()
                .reshape(-1, 1)
            )
            ts_trunc = ts.iloc[trend_window - 1 :].reset_index(drop=True)
            raw_trunc = raw_values[trend_window - 1 :].reshape(-1)
            trend_scaled = scaler.transform(trend)
            if len(trend_scaled) <= look_back:
                return jsonify({"error": f"数据长度不足：需要 > {look_back + trend_window} 行"}), 400
            X = []
            Y = []
            for i in range(len(trend_scaled) - look_back):
                X.append(trend_scaled[i : i + look_back, 0])
                Y.append(trend_scaled[i + look_back, 0])
            X = torch.tensor(np.asarray(X, dtype=np.float32)).unsqueeze(-1)  # type: ignore[union-attr]
            X = X.to(_get_device())  # type: ignore[union-attr]
            with torch.no_grad():  # type: ignore[union-attr]
                pred_scaled = model(X).detach().cpu().numpy()  # type: ignore[union-attr]
            pred_trend = scaler.inverse_transform(pred_scaled).reshape(-1)
            true_trend = scaler.inverse_transform(np.asarray(Y, dtype=np.float32).reshape(-1, 1)).reshape(-1)
            out_df = pd.DataFrame(
                {
                    "Date": ts_trunc.iloc[look_back:].astype(str).to_numpy(),
                    "Raw_Value": raw_trunc[look_back:],
                    "True_Trend": true_trend,
                    "Pred_Trend": pred_trend,
                }
            )
            out_df["Error"] = out_df["Pred_Trend"] - out_df["True_Trend"]
        else:
            return jsonify({"error": f"unknown model: {model_id}"}), 400
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"inference failed: {e}"}), 500

    # stats
    if model_id.startswith("lstm_1step_") or model_id.startswith("lstm_5step_"):
        valid = out_df[["true_value", "predicted_value"]].dropna()
        diff = valid["predicted_value"] - valid["true_value"]
        stats = {
            "count_total": int(len(out_df)),
            "count_valid": int(len(valid)),
            "rmse": float(math.sqrt(float((diff * diff).mean()))) if len(valid) else None,
            "mae": float(diff.abs().mean()) if len(valid) else None,
            "mean_error": float(diff.mean()) if len(valid) else None,
        }
        columns = list(out_df.columns)
        if horizon > 1:
            try:
                horizon = _model_horizon(model_dir, horizon)
                cols = valid[["true_value", "predicted_value"]].to_numpy()
                # recompute by-step from stored columns to avoid keeping numpy arrays across branches
                rmse_by_step = []
                mae_by_step = []
                for k in range(horizon):
                    tcol = "true_value" if k == 0 else f"true_step{k+1}"
                    pcol = "predicted_value" if k == 0 else f"pred_step{k+1}"
                    vv = out_df[[tcol, pcol]].dropna()
                    if len(vv):
                        d = (vv[pcol] - vv[tcol]).to_numpy(dtype=float)
                        rmse_by_step.append(float(math.sqrt(float(np.mean(d * d)))))
                        mae_by_step.append(float(np.mean(np.abs(d))))
                    else:
                        rmse_by_step.append(None)
                        mae_by_step.append(None)
                stats["rmse_by_step"] = rmse_by_step
                stats["mae_by_step"] = mae_by_step
            except Exception:
                pass
    else:
        valid = out_df[["True_Trend", "Pred_Trend"]].dropna()
        diff = valid["Pred_Trend"] - valid["True_Trend"]
        stats = {
            "count_total": int(len(out_df)),
            "count_valid": int(len(valid)),
            "rmse": float(math.sqrt(float((diff * diff).mean()))) if len(valid) else None,
            "mae": float(diff.abs().mean()) if len(valid) else None,
            "mean_error": float(diff.mean()) if len(valid) else None,
        }
        columns = ["Date", "Raw_Value", "True_Trend", "Pred_Trend", "Error"]

    start = offset
    end = min(offset + preview_n, len(out_df))
    preview = out_df.iloc[start:end].copy()
    rows = [{k: _json_num(v) if k not in ("timestamp", "Date") else str(v) for k, v in r.items()} for r in preview[columns].to_dict(orient="records")]

    download_name = _infer_save_output_csv(out_df, f"infer_{model_id}")
    alarm_report = None
    if model_id.startswith("lstm_1step_") or model_id.startswith("lstm_5step_"):
        lsl, usl = get_spec_limits(col)
        if lsl is None or usl is None:
            alarm_report = {
                "missingSpec": True,
                "feature": col,
                "specLimitsPath": str(SPEC_LIMITS_PATH),
            }
        else:
            try:
                if horizon > 1:
                    df_sorted = _sort_df_by_date_time(df)
                    pvi_series = (
                        df_sorted["PVI"].astype(str).reset_index(drop=True) if "PVI" in df_sorted.columns else None
                    )
                    pvi_as_of = (
                        str(df_sorted["PVI"].iloc[-1]) if "PVI" in df_sorted.columns and len(df_sorted) else None
                    )
                    alarm_report = _create_alarm_report_from_multistep_prediction(
                        source_csv=csv_name
                        or (secure_filename(up.filename) if up and up.filename else CURRENT_CSV_PATH.name),
                        model_id=model_id,
                        feature_col=col,
                        out_df=out_df,
                        horizon=horizon,
                        lsl=float(lsl),
                        usl=float(usl),
                        pvi_series=pvi_series,
                        pvi_as_of=pvi_as_of,
                    )
                else:
                    alarm_report = _create_alarm_report_from_prediction(
                        source_csv=csv_name
                        or (secure_filename(up.filename) if up and up.filename else CURRENT_CSV_PATH.name),
                        model_id=model_id,
                        feature_col=col,
                        ts=out_df["timestamp"],
                        predicted=out_df["predicted_value"],
                        true_value=out_df.get("true_value"),
                        lsl=float(lsl),
                        usl=float(usl),
                    )
            except Exception as e:
                APP.logger.exception("alarm generation failed (model=%s, col=%s): %s", model_id, col, e)
                alarm_report = {
                    "error": str(e),
                    "feature": col,
                    "model": model_id,
                    "lsl": float(lsl),
                    "usl": float(usl),
                }
    ref_panel = None
    try:
        if model_id.startswith("lstm_5step_") and _ref_points_for_feature(col):
            # Show the reference-point panel when a 5-step alarm is actually triggered.
            # (The panel always reflects real measured values from the latest K rows.)
            n_pred_oos = int((alarm_report or {}).get("nPredOos") or 0) if isinstance(alarm_report, dict) else 0
            n_bc = int((alarm_report or {}).get("nBC") or 0) if isinstance(alarm_report, dict) else 0
            n_alarm = int((alarm_report or {}).get("nAlarm") or 0) if isinstance(alarm_report, dict) else 0
            if n_pred_oos > 0 or n_bc > 0 or n_alarm > 0:
                ref_panel = _build_ref_panel(df, features=[col], k=20)
    except Exception:
        ref_panel = None
    return jsonify(
        {
            "model": model_id,
            "col": col,
            "ref_points": _ref_points_for_feature(col),
            "ref_panel": ref_panel,
            "columns": columns,
            "rows": rows,
            "stats": stats,
            "downloadName": download_name,
            "alarm": alarm_report,
        }
    )


@APP.get("/api/infer/download")
def api_infer_download():
    name = (request.args.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    safe = Path(name).name
    path = (INFER_DIR / safe).resolve()
    try:
        path.relative_to(INFER_DIR)
    except ValueError:
        return jsonify({"error": "invalid name"}), 400
    if not path.exists():
        return jsonify({"error": "file not found"}), 404
    return send_file(str(path), as_attachment=True, download_name=safe)


@APP.get("/api/infer/page")
def api_infer_page():
    name = (request.args.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    n_raw = (request.args.get("n") or "").strip() or "20"
    offset_raw = (request.args.get("offset") or "").strip() or "0"
    try:
        n = max(1, min(200, int(n_raw)))
        offset = max(0, int(offset_raw))
    except Exception:
        return jsonify({"error": "invalid n/offset"}), 400

    safe = Path(name).name
    path = (INFER_DIR / safe).resolve()
    try:
        path.relative_to(INFER_DIR)
    except ValueError:
        return jsonify({"error": "invalid name"}), 400
    if not path.exists():
        return jsonify({"error": "file not found"}), 404

    try:
        df = pd.read_csv(path, low_memory=False)
    except Exception as e:
        return jsonify({"error": f"read csv failed: {e}"}), 400

    total = int(len(df))
    end = min(offset + n, total)
    page = df.iloc[offset:end].copy()
    cols = list(page.columns)
    rows = [{k: _json_num(v) if k not in ("timestamp", "Date") else str(v) for k, v in r.items()} for r in page[cols].to_dict(orient="records")]
    return jsonify({"columns": cols, "rows": rows, "total": total, "offset": offset, "n": n})


@APP.get("/api/alarms")
def api_alarm_reports():
    ensure_schema()
    limit_raw = (request.args.get("limit") or "").strip() or "200"
    try:
        limit = max(1, min(500, int(limit_raw)))
    except Exception:
        return jsonify({"error": "invalid limit"}), 400

    if NO_DB and NO_DB_STORE is not None:
        rows = NO_DB_STORE.list_alarm_reports(limit)
        out = []
        for r in rows:
            rid = int(r.get("id") or 0)
            if rid <= 0:
                continue
            confusion = r.get("confusion")
            out.append(
                {
                    "id": rid,
                    "created_at": r.get("created_at"),
                    "source_csv": r.get("source_csv"),
                    "model_id": r.get("model_id"),
                    "feature_col": r.get("feature_col"),
                    "lsl": _safe_float(r.get("lsl")),
                    "usl": _safe_float(r.get("usl")),
                    "n_total": int(r.get("n_total") or 0),
                    "n_alarm": int(r.get("n_alarm") or 0),
                    "report_csv": r.get("report_csv"),
                    "confusion": confusion if isinstance(confusion, dict) else None,
                    "ref_panel_available": bool(NO_DB_STORE.get_alarm_ref_panel(rid)),
                }
            )
        return jsonify({"reports": out, "spec_limits_path": str(SPEC_LIMITS_PATH)})

    with db_connect() as conn:
        rows = conn.execute(
            """
            SELECT id, created_at, source_csv, model_id, feature_col, lsl, usl, n_total, n_alarm, report_csv, confusion_json
            FROM alarm_reports
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        panel_rows = conn.execute("SELECT report_id FROM alarm_ref_panels").fetchall()
    panel_ids = {int(r["report_id"]) for r in panel_rows if r["report_id"] is not None}
    out = []
    for r in rows:
        confusion = None
        try:
            confusion = json.loads(r["confusion_json"]) if r["confusion_json"] else None
        except Exception:
            confusion = None
        out.append(
            {
                "id": int(r["id"]),
                "created_at": r["created_at"],
                "source_csv": r["source_csv"],
                "model_id": r["model_id"],
                "feature_col": r["feature_col"],
                "lsl": _safe_float(r["lsl"]),
                "usl": _safe_float(r["usl"]),
                "n_total": int(r["n_total"]),
                "n_alarm": int(r["n_alarm"]),
                "report_csv": r["report_csv"],
                "confusion": confusion,
                "ref_panel_available": int(r["id"]) in panel_ids,
            }
        )
    return jsonify({"reports": out, "spec_limits_path": str(SPEC_LIMITS_PATH)})


@APP.get("/api/alarms/<int:report_id>")
def api_alarm_report_detail(report_id: int):
    ensure_schema()
    if NO_DB and NO_DB_STORE is not None:
        r = NO_DB_STORE.get_alarm_report(int(report_id))
        if not r:
            return jsonify({"error": "not found"}), 404
        events = NO_DB_STORE.get_alarm_events(int(report_id))
        confusion = r.get("confusion") if isinstance(r.get("confusion"), dict) else None
        return jsonify(
            {
                "id": int(r.get("id") or report_id),
                "created_at": r.get("created_at"),
                "source_csv": r.get("source_csv"),
                "model_id": r.get("model_id"),
                "feature_col": r.get("feature_col"),
                "lsl": _safe_float(r.get("lsl")),
                "usl": _safe_float(r.get("usl")),
                "n_total": int(r.get("n_total") or 0),
                "n_alarm": int(r.get("n_alarm") or 0),
                "n_events": int(len(events)),
                "report_csv": r.get("report_csv"),
                "confusion": confusion,
            }
        )

    with db_connect() as conn:
        r = conn.execute(
            """
            SELECT id, created_at, source_csv, model_id, feature_col, lsl, usl, n_total, n_alarm, report_csv, confusion_json
            FROM alarm_reports
            WHERE id=?
            """,
            (report_id,),
        ).fetchone()
        if not r:
            return jsonify({"error": "not found"}), 404
        n_events = int(
            conn.execute("SELECT COUNT(*) AS n FROM alarm_events WHERE report_id=?", (report_id,)).fetchone()["n"]
        )
    try:
        confusion = json.loads(r["confusion_json"]) if r["confusion_json"] else None
    except Exception:
        confusion = None
    return jsonify(
        {
            "id": int(r["id"]),
            "created_at": r["created_at"],
            "source_csv": r["source_csv"],
            "model_id": r["model_id"],
            "feature_col": r["feature_col"],
            "lsl": _safe_float(r["lsl"]),
            "usl": _safe_float(r["usl"]),
            "n_total": int(r["n_total"]),
            "n_alarm": int(r["n_alarm"]),
            "n_events": n_events,
            "report_csv": r["report_csv"],
            "confusion": confusion,
        }
    )


@APP.get("/api/alarms/<int:report_id>/events")
def api_alarm_report_events(report_id: int):
    ensure_schema()
    n_raw = (request.args.get("n") or "").strip() or "20"
    offset_raw = (request.args.get("offset") or "").strip() or "0"
    kind = (request.args.get("kind") or "all").strip().lower()
    base_raw = (request.args.get("base") or "").strip()
    base_terms = [t.strip() for t in base_raw.split(",") if t.strip()]
    try:
        n = max(1, min(200, int(n_raw)))
        offset = max(0, int(offset_raw))
    except Exception:
        return jsonify({"error": "invalid n/offset"}), 400
    if kind not in ("all", "pred", "miss"):
        return jsonify({"error": "invalid kind"}), 400

    def _decode_event(
        status_raw: str, step_raw: Any, base_raw: Any, has_a_raw: Any, has_d_raw: Any, has_c_raw: Any, has_e_raw: Any
    ) -> Tuple[str, int, bool, bool, bool, bool]:
        status_raw = str(status_raw or "")
        base = str(base_raw or "").strip()
        step = _safe_float(step_raw)
        step_i = int(step) if step is not None else 0
        has_a = bool(has_a_raw in (1, True))
        has_d = bool(has_d_raw in (1, True))
        has_c = bool(has_c_raw in (1, True))
        has_e = bool(has_e_raw in (1, True))

        if not base:
            base = status_raw
            if "+A" in base:
                base = base.replace("+A", "")
                has_a = True
            if "+C" in base:
                base = base.replace("+C", "")
                has_c = True
            if "+E" in base:
                base = base.replace("+E", "")
                has_e = True
            m = re.search(r"_S(\d+)$", base)
            if m:
                try:
                    step_i = int(m.group(1))
                except Exception:
                    step_i = step_i
                base = re.sub(r"_S\d+$", "", base)

        if step_i <= 0:
            step_i = 1
        if base in ("AC", "AD", "AE"):
            has_a = True
            if base == "AC":
                has_c = True
            elif base == "AD":
                has_d = True
            elif base == "AE":
                has_e = True
            return (base, step_i, has_a, has_d, has_c, has_e)
        if base.startswith("BC"):
            has_c = True
            return (base, step_i, has_a, has_d, has_c, has_e)
        if base == "A":
            has_a = True
        if base == "D":
            has_d = True
        if base == "C":
            has_c = True
        if base == "E":
            has_e = True
        return (base, step_i, has_a, has_d, has_c, has_e)

    if NO_DB and NO_DB_STORE is not None:
        report = NO_DB_STORE.get_alarm_report(int(report_id))
        if not report:
            return jsonify({"error": "not found"}), 404
        lsl = _safe_float(report.get("lsl"))
        usl = _safe_float(report.get("usl"))
        rows_all = NO_DB_STORE.get_alarm_events(int(report_id))

        def _eff_status(row: Dict[str, Any]) -> str:
            return str(row.get("base_status") or row.get("status") or "").strip()

        filtered: List[Dict[str, Any]] = []
        for r in rows_all:
            eff = _eff_status(r)
            if kind == "pred":
                if not (
                    eff.startswith("BC")
                    or eff in ("AC", "AD", "AE", "A", "C", "D", "E")
                    or eff.startswith("HIGH")
                    or eff.startswith("LOW")
                ):
                    continue
            elif kind == "miss":
                if not eff.startswith("MISS_"):
                    continue

            if base_terms:
                ok = False
                for term in base_terms:
                    if term.endswith("*"):
                        if eff.startswith(term[:-1]):
                            ok = True
                            break
                    else:
                        if eff == term:
                            ok = True
                            break
                if not ok:
                    continue

            filtered.append(r)

        filtered.sort(key=lambda x: int(_safe_float(x.get("idx")) or 0))
        total = int(len(filtered))
        page = filtered[offset : offset + n]

        out_rows = []
        for r in page:
            base_status, step_i, has_a, has_d, has_c, has_e = _decode_event(
                r.get("status"),
                r.get("step"),
                r.get("base_status"),
                r.get("has_a"),
                r.get("has_d"),
                r.get("has_c"),
                r.get("has_e"),
            )
            label = ""
            tv = _safe_float(r.get("true_value"))
            if base_status in ("AC", "AD", "AE") or base_status.startswith("BC"):
                label = base_status.split("_", 1)[0]
            elif base_status == "A":
                label = "A"
            elif base_status == "C":
                label = "C"
            elif base_status == "D":
                label = "D"
            elif base_status == "E":
                label = "E"
            elif base_status.startswith("MISS_"):
                label = "FN"
            elif lsl is not None and usl is not None and tv is not None:
                label = "TP" if (tv < lsl or tv > usl) else "FP"

            out_rows.append(
                {
                    "idx": int(_safe_float(r.get("idx")) or 0),
                    "step": int(step_i),
                    "ts": r.get("ts"),
                    "pvi": None if r.get("pvi") is None else str(r.get("pvi")),
                    "predicted": _safe_float(r.get("predicted")),
                    "true_value": _safe_float(r.get("true_value")),
                    "base_status": base_status,
                    "has_a": bool(has_a),
                    "has_d": bool(has_d),
                    "has_c": bool(has_c),
                    "has_e": bool(has_e),
                    "status": base_status,
                    "label": label,
                }
            )
        return jsonify({"total": total, "offset": offset, "n": n, "rows": out_rows, "kind": kind, "base": base_raw})

    with db_connect() as conn:
        report = conn.execute("SELECT id, lsl, usl FROM alarm_reports WHERE id=?", (report_id,)).fetchone()
        if not report:
            return jsonify({"error": "not found"}), 404

        where = "report_id=?"
        params: List[Any] = [report_id]
        if kind == "pred":
            where += " AND (COALESCE(base_status, status) LIKE 'BC%' OR COALESCE(base_status, status) IN ('AC','AD','AE','A','C','D','E') OR COALESCE(base_status, status) LIKE 'HIGH%' OR COALESCE(base_status, status) LIKE 'LOW%')"
        elif kind == "miss":
            where += " AND COALESCE(base_status, status) LIKE 'MISS_%'"

        if base_terms:
            clauses: List[str] = []
            for term in base_terms:
                if term.endswith("*"):
                    clauses.append("COALESCE(base_status, status) LIKE ?")
                    params.append(term[:-1] + "%")
                else:
                    clauses.append("COALESCE(base_status, status) = ?")
                    params.append(term)
            if clauses:
                where += " AND (" + " OR ".join(clauses) + ")"

        total = int(conn.execute(f"SELECT COUNT(*) AS n FROM alarm_events WHERE {where}", params).fetchone()["n"])
        rows = conn.execute(
            f"""
            SELECT idx, step, ts, pvi, predicted, true_value, base_status, has_a, has_d, has_c, has_e, status
            FROM alarm_events
            WHERE {where}
            ORDER BY idx ASC
            LIMIT ? OFFSET ?
            """,
            (*params, n, offset),
        ).fetchall()
    lsl = _safe_float(report["lsl"])
    usl = _safe_float(report["usl"])
    out_rows = []
    for r in rows:
        base_status, step_i, has_a, has_d, has_c, has_e = _decode_event(
            r["status"], r["step"], r["base_status"], r["has_a"], r["has_d"], r["has_c"], r["has_e"]
        )
        label = ""
        tv = _safe_float(r["true_value"])
        if base_status in ("AC", "AD", "AE") or base_status.startswith("BC"):
            label = base_status.split("_", 1)[0]
        elif base_status == "A":
            label = "A"
        elif base_status == "C":
            label = "C"
        elif base_status == "D":
            label = "D"
        elif base_status == "E":
            label = "E"
        elif base_status.startswith("MISS_"):
            label = "FN"
        elif lsl is not None and usl is not None and tv is not None:
            label = "TP" if (tv < lsl or tv > usl) else "FP"
        out_rows.append(
            {
                "idx": int(r["idx"]),
                "step": int(step_i),
                "ts": r["ts"],
                "pvi": None if r["pvi"] is None else str(r["pvi"]),
                "predicted": _safe_float(r["predicted"]),
                "true_value": _safe_float(r["true_value"]),
                "base_status": base_status,
                "has_a": bool(has_a),
                "has_d": bool(has_d),
                "has_c": bool(has_c),
                "has_e": bool(has_e),
                "status": base_status,
                "label": label,
            }
        )
    return jsonify({"total": total, "offset": offset, "n": n, "rows": out_rows, "kind": kind, "base": base_raw})


@APP.get("/api/alarms/<int:report_id>/download")
def api_alarm_report_download(report_id: int):
    ensure_schema()
    if NO_DB and NO_DB_STORE is not None:
        r = NO_DB_STORE.get_alarm_report(int(report_id))
        if not r:
            return jsonify({"error": "not found"}), 404
        name = str(r.get("report_csv") or "")
        safe = Path(name).name
        path = (ALARM_DIR / safe).resolve()
        try:
            path.relative_to(ALARM_DIR)
        except ValueError:
            return jsonify({"error": "invalid name"}), 400
        if not path.exists():
            return jsonify({"error": "file not found"}), 404
        return send_file(str(path), as_attachment=True, download_name=safe)

    with db_connect() as conn:
        r = conn.execute("SELECT report_csv FROM alarm_reports WHERE id=?", (report_id,)).fetchone()
        if not r:
            return jsonify({"error": "not found"}), 404
        name = str(r["report_csv"])
    safe = Path(name).name
    path = (ALARM_DIR / safe).resolve()
    try:
        path.relative_to(ALARM_DIR)
    except ValueError:
        return jsonify({"error": "invalid name"}), 400
    if not path.exists():
        return jsonify({"error": "file not found"}), 404
    return send_file(str(path), as_attachment=True, download_name=safe)


@APP.post("/api/compute")
def api_compute():
    payload = request.get_json(force=True, silent=False) or {}
    col_a = payload.get("colA")
    col_b = payload.get("colB")
    op = payload.get("op", "sub")
    formula = (payload.get("formula") or "").strip()
    preview_n = int(payload.get("previewN", CONFIG.default_preview_n))
    offset = int(payload.get("offset", 0))
    limit_raw = payload.get("limit", None)
    limit = float(limit_raw) if limit_raw not in (None, "", "null") else None

    df = load_df()

    preview_n = max(1, min(CONFIG.max_preview_n, preview_n))
    offset = max(0, offset)

    try:
        ctx = evaluate_request(df, col_a, col_b, op, formula)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    r_stats = compute_stats(ctx.result, limit)

    start = offset
    end = min(offset + preview_n, df.shape[0])
    preview_rows: List[Dict[str, Any]] = []
    preview_cols: List[str] = []
    has_pvi = "PVI" in df.columns
    if has_pvi:
        preview_cols.append("PVI")
    preview_cols += ctx.input_order + ["Result"]
    slices = {name: series.iloc[start:end] for name, series in ctx.inputs.items()}
    result_slice = ctx.result.iloc[start:end]
    for i, idx in enumerate(range(start, end)):
        row: Dict[str, Any] = {}
        if has_pvi:
            row["PVI"] = str(df["PVI"].iloc[idx])
        for name in ctx.input_order:
            row[name] = _json_num(slices[name].iloc[i]) if name in slices else None
        row["Result"] = _json_num(result_slice.iloc[i])
        preview_rows.append(row)

    resp: Dict[str, Any] = {
        "mode": ctx.mode,
        "previewColumns": preview_cols,
        "previewRows": preview_rows,
        "stats": r_stats,
        "inputColumns": ctx.input_order,
    }
    if ctx.mode == "basic":
        resp.update({"colA": col_a, "colB": col_b, "op": op})
    else:
        resp["formula"] = ctx.formula
    return jsonify(resp)


@APP.post("/api/save")
def api_save():
    if NO_DB:
        return jsonify({"error": "disabled in demo mode (FY_NO_DB=1)"}), 503
    payload = request.get_json(force=True, silent=False) or {}
    col_a = payload.get("colA")
    col_b = payload.get("colB")
    op = payload.get("op", "sub")
    formula = (payload.get("formula") or "").strip()
    limit_raw = payload.get("limit", None)
    limit = float(limit_raw) if limit_raw not in (None, "", "null") else None

    df = load_df()

    try:
        ctx = evaluate_request(df, col_a, col_b, op, formula)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    stats = compute_stats(ctx.result, limit)
    created_at = datetime.now(timezone.utc).isoformat()

    with db_connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO runs (created_at, source_csv, col_a, col_b, op, limit_value, stats_json, formula)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                created_at,
                CURRENT_CSV_PATH.name,
                col_a or "",
                col_b or "",
                op,
                limit,
                json.dumps(stats, ensure_ascii=False),
                ctx.formula,
            ),
        )
        run_id = int(cur.lastrowid)

        pvi = df["PVI"] if "PVI" in df.columns else pd.Series([None] * df.shape[0])
        date = df["Date"] if "Date" in df.columns else pd.Series([None] * df.shape[0])
        time = df["Time"] if "Time" in df.columns else pd.Series([None] * df.shape[0])

        series_a = ctx.inputs.get(col_a) if ctx.mode == "basic" and col_a else None
        series_b = ctx.inputs.get(col_b) if ctx.mode == "basic" and col_b else None

        rows = []
        for idx in range(df.shape[0]):
            rows.append(
                (
                    run_id,
                    idx,
                    None if pd.isna(pvi.iloc[idx]) else str(pvi.iloc[idx]),
                    None if pd.isna(date.iloc[idx]) else str(date.iloc[idx]),
                    None if pd.isna(time.iloc[idx]) else str(time.iloc[idx]),
                    _safe_float(series_a.iloc[idx]) if series_a is not None else None,
                    _safe_float(series_b.iloc[idx]) if series_b is not None else None,
                    _safe_float(ctx.result.iloc[idx]),
                )
            )

        conn.executemany(
            """
            INSERT INTO run_values (run_id, idx, pvi, date, time, a, b, r)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    return jsonify({"runId": run_id, "createdAt": created_at, "stats": stats})


def _validate_template_payload(payload: Dict[str, Any]) -> Tuple[str, str, Optional[str]]:
    name = (payload.get("name") or "").strip()
    formula = (payload.get("formula") or "").strip()
    description = (payload.get("description") or "").strip() or None
    if not name:
        raise ValueError("name is required")
    if not formula:
        raise ValueError("formula is required")
    if len(name) > 120:
        raise ValueError("name is too long")
    if len(formula) > 4000:
        raise ValueError("formula is too long")
    if description is not None and len(description) > 4000:
        raise ValueError("description is too long")
    return name, formula, description


@APP.get("/api/formulas")
def api_formula_templates_list():
    if NO_DB:
        return jsonify({"templates": []})
    ensure_schema()
    with db_connect() as conn:
        rows = conn.execute(
            """
            SELECT id, name, formula, description, version, created_at, updated_at
            FROM formula_templates
            ORDER BY updated_at DESC, id DESC
            """
        ).fetchall()
    templates = [
        {
            "id": int(r["id"]),
            "name": r["name"],
            "formula": r["formula"],
            "description": r["description"],
            "version": int(r["version"]),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]
    return jsonify({"templates": templates})


@APP.post("/api/formulas")
def api_formula_templates_create():
    if NO_DB:
        return jsonify({"error": "disabled in demo mode (FY_NO_DB=1)"}), 503
    ensure_schema()
    payload = request.get_json(force=True, silent=False) or {}
    try:
        name, formula, description = _validate_template_payload(payload)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    now = datetime.now(timezone.utc).isoformat()
    with db_connect() as conn:
        try:
            cur = conn.execute(
                """
                INSERT INTO formula_templates (name, formula, description, version, created_at, updated_at)
                VALUES (?, ?, ?, 1, ?, ?)
                """,
                (name, formula, description, now, now),
            )
        except sqlite3.IntegrityError:
            return jsonify({"error": "template name already exists"}), 400
        tpl_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO formula_template_versions (template_id, version, formula, description, updated_at)
            VALUES (?, 1, ?, ?, ?)
            """,
            (tpl_id, formula, description, now),
        )
    return jsonify({"id": tpl_id})


@APP.put("/api/formulas/<int:tpl_id>")
def api_formula_templates_update(tpl_id: int):
    if NO_DB:
        return jsonify({"error": "disabled in demo mode (FY_NO_DB=1)"}), 503
    ensure_schema()
    payload = request.get_json(force=True, silent=False) or {}
    try:
        name, formula, description = _validate_template_payload(payload)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    now = datetime.now(timezone.utc).isoformat()
    with db_connect() as conn:
        old = conn.execute(
            "SELECT id, name, formula, description, version FROM formula_templates WHERE id=?",
            (tpl_id,),
        ).fetchone()
        if not old:
            return jsonify({"error": "template not found"}), 404

        new_version = int(old["version"])
        bump = str(old["formula"]) != formula
        if bump:
            new_version += 1

        try:
            conn.execute(
                """
                UPDATE formula_templates
                SET name=?, formula=?, description=?, version=?, updated_at=?
                WHERE id=?
                """,
                (name, formula, description, new_version, now, tpl_id),
            )
        except sqlite3.IntegrityError:
            return jsonify({"error": "template name already exists"}), 400

        if bump:
            conn.execute(
                """
                INSERT INTO formula_template_versions (template_id, version, formula, description, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (tpl_id, new_version, formula, description, now),
            )

    return jsonify({"id": tpl_id, "version": new_version})


@APP.delete("/api/formulas/<int:tpl_id>")
def api_formula_templates_delete(tpl_id: int):
    if NO_DB:
        return jsonify({"error": "disabled in demo mode (FY_NO_DB=1)"}), 503
    ensure_schema()
    with db_connect() as conn:
        old = conn.execute("SELECT id FROM formula_templates WHERE id=?", (tpl_id,)).fetchone()
        if not old:
            return jsonify({"error": "template not found"}), 404
        conn.execute("DELETE FROM formula_template_versions WHERE template_id=?", (tpl_id,))
        conn.execute("DELETE FROM formula_templates WHERE id=?", (tpl_id,))
    return jsonify({"ok": True})


@APP.get("/api/formulas/<int:tpl_id>/versions")
def api_formula_templates_versions(tpl_id: int):
    if NO_DB:
        return jsonify({"error": "disabled in demo mode (FY_NO_DB=1)"}), 503
    ensure_schema()
    with db_connect() as conn:
        old = conn.execute("SELECT id FROM formula_templates WHERE id=?", (tpl_id,)).fetchone()
        if not old:
            return jsonify({"error": "template not found"}), 404
        rows = conn.execute(
            """
            SELECT version, formula, description, updated_at
            FROM formula_template_versions
            WHERE template_id=?
            ORDER BY version DESC
            """,
            (tpl_id,),
        ).fetchall()
    versions = [
        {
            "version": int(r["version"]),
            "formula": r["formula"],
            "description": r["description"],
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]
    return jsonify({"template_id": tpl_id, "versions": versions})


@APP.get("/api/runs")
def api_runs():
    if NO_DB:
        return jsonify({"runs": []})
    limit = int(request.args.get("limit", "30"))
    limit = max(1, min(200, limit))
    with db_connect() as conn:
        rows = conn.execute(
            "SELECT id, created_at, source_csv, col_a, col_b, op, limit_value, stats_json, formula FROM runs ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()

    out = []
    for r in rows:
        out.append(
            {
                "id": r["id"],
                "created_at": r["created_at"],
                "source_csv": r["source_csv"],
                "colA": r["col_a"],
                "colB": r["col_b"],
                "op": r["op"],
                "limit": r["limit_value"],
                "formula": r["formula"],
                "stats": json.loads(r["stats_json"]),
            }
        )
    return jsonify({"runs": out})


@APP.get("/api/run/<int:run_id>")
def api_run(run_id: int):
    if NO_DB:
        return jsonify({"error": "disabled in demo mode (FY_NO_DB=1)"}), 503
    preview_n = int(request.args.get("previewN", str(CONFIG.default_preview_n)))
    offset = int(request.args.get("offset", "0"))
    preview_n = max(1, min(CONFIG.max_preview_n, preview_n))
    offset = max(0, offset)

    with db_connect() as conn:
        run = conn.execute(
            "SELECT id, created_at, source_csv, col_a, col_b, op, limit_value, stats_json, formula FROM runs WHERE id=?",
            (run_id,),
        ).fetchone()
        if run is None:
            return jsonify({"error": "run not found"}), 404

        rows = conn.execute(
            """
            SELECT idx, pvi, a, b, r FROM run_values
            WHERE run_id=?
            ORDER BY idx
            LIMIT ? OFFSET ?
            """,
            (run_id, preview_n, offset),
        ).fetchall()

    preview = [
        {"idx": row["idx"], "pvi": row["pvi"], "A": row["a"], "B": row["b"], "R": row["r"]}
        for row in rows
    ]
    return jsonify(
        {
            "id": run["id"],
            "created_at": run["created_at"],
            "source_csv": run["source_csv"],
            "colA": run["col_a"],
            "colB": run["col_b"],
            "op": run["op"],
            "limit": run["limit_value"],
             "formula": run["formula"],
            "stats": json.loads(run["stats_json"]),
            "preview": preview,
        }
    )


@APP.get("/api/run/<int:run_id>/download")
def api_run_download(run_id: int):
    if NO_DB:
        return jsonify({"error": "disabled in demo mode (FY_NO_DB=1)"}), 503
    with db_connect() as conn:
        run = conn.execute("SELECT id, col_a, col_b, op, formula FROM runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            return jsonify({"error": "run not found"}), 404

        rows = conn.execute(
            "SELECT idx, pvi, date, time, a, b, r FROM run_values WHERE run_id=? ORDER BY idx",
            (run_id,),
        ).fetchall()

    out = pd.DataFrame(rows, columns=["idx", "pvi", "date", "time", "a", "b", "r"])
    buf = io.StringIO()
    out.to_csv(buf, index=False)
    raw = buf.getvalue().encode("utf-8")
    if run["formula"]:
        name = f"run_{run_id}_formula"
    else:
        name = f"run_{run_id}_{run['col_a']}__{run['op']}__{run['col_b']}"
    return send_file(
        io.BytesIO(raw),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"{name}.csv",
    )


@APP.get("/api/download")
def api_download():
    col_a = request.args.get("colA")
    col_b = request.args.get("colB")
    op = request.args.get("op", "sub")
    formula = (request.args.get("formula") or "").strip()
    out_col = request.args.get("name", None)

    df = load_df()

    try:
        ctx = evaluate_request(df, col_a, col_b, op, formula)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    if ctx.mode == "basic":
        name = out_col or f"{col_a}__{op}__{col_b}"
    else:
        name = out_col or "formula_result"

    keep = []
    for k in ["PVI", "Date", "Time", "CYCLE MODE", "Process Id 1"]:
        if k in df.columns:
            keep.append(k)
    out = df[keep].copy() if keep else pd.DataFrame(index=df.index)
    for col_name in ctx.input_order:
        out[col_name] = ctx.inputs[col_name]
    out[name] = ctx.result

    buf = io.StringIO()
    out.to_csv(buf, index=False)
    raw = buf.getvalue().encode("utf-8")
    return send_file(
        io.BytesIO(raw),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"{name}.csv",
    )


@APP.get("/api/lstm/files")
def api_lstm_files():
    files = []
    if LSTM_DIR.exists():
        for p in sorted(LSTM_DIR.glob("*.csv")):
            files.append({"name": p.name})
    return jsonify({"dir": str(LSTM_DIR), "files": files})


@APP.get("/api/lstm/images")
def api_lstm_images():
    files = []
    if LSTM_DIR.exists():
        for p in sorted(LSTM_DIR.glob("*.png")):
            files.append({"name": p.name})
    return jsonify({"dir": str(LSTM_DIR), "files": files})


@APP.get("/api/lstm/image")
def api_lstm_image():
    name = request.args.get("name", "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    try:
        path = _resolve_lstm_asset_path(name)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not path.exists():
        return jsonify({"error": f"file not found: {name}"}), 404
    return send_file(str(path))


@APP.get("/api/lstm/data")
def api_lstm_data():
    name = request.args.get("name", "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400

    preview_n = int(request.args.get("previewN", str(CONFIG.default_preview_n)))
    offset = int(request.args.get("offset", "0"))
    preview_n = max(1, min(CONFIG.max_preview_n, preview_n))
    offset = max(0, offset)

    limit_raw = request.args.get("limit", None)
    limit = float(limit_raw) if limit_raw not in (None, "", "null") else None

    try:
        path = _resolve_lstm_asset_path(name)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not path.exists():
        return jsonify({"error": f"file not found: {name}"}), 404

    df = pd.read_csv(path, low_memory=False)
    required = ["timestamp", "true_value", "predicted_value"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        return jsonify({"error": f"missing columns: {', '.join(missing)}"}), 400

    ts = df["timestamp"].astype(str)
    true_v = pd.to_numeric(df["true_value"], errors="coerce")
    pred_v = pd.to_numeric(df["predicted_value"], errors="coerce")
    err = pred_v - true_v

    valid = pd.DataFrame({"true": true_v, "pred": pred_v}).dropna()
    stats: Dict[str, Any] = {
        "count_total": int(len(df)),
        "count_valid": int(len(valid)),
        "rmse": None,
        "mae": None,
        "mean_error": None,
        "limit": float(limit) if limit is not None else None,
    }
    if len(valid) > 0:
        diff = valid["pred"] - valid["true"]
        stats.update(
            {
                "rmse": float(math.sqrt(float((diff * diff).mean()))),
                "mae": float(diff.abs().mean()),
                "mean_error": float(diff.mean()),
            }
        )

    if limit is not None and len(valid) > 0:
        true_alarm = valid["true"].abs() > limit
        pred_alarm = valid["pred"].abs() > limit
        tp = int((true_alarm & pred_alarm).sum())
        tn = int((~true_alarm & ~pred_alarm).sum())
        fp = int((~true_alarm & pred_alarm).sum())
        fn = int((true_alarm & ~pred_alarm).sum())
        precision = tp / (tp + fp) if (tp + fp) else None
        recall = tp / (tp + fn) if (tp + fn) else None
        acc = (tp + tn) / (tp + tn + fp + fn) if (tp + tn + fp + fn) else None
        stats["confusion"] = {
            "tp": tp,
            "tn": tn,
            "fp": fp,
            "fn": fn,
            "precision": precision,
            "recall": recall,
            "accuracy": acc,
        }
    else:
        stats["confusion"] = None

    start = offset
    end = min(offset + preview_n, len(df))
    rows = []
    for i in range(start, end):
        rows.append(
            {
                "timestamp": str(ts.iloc[i]),
                "true_value": _json_num(true_v.iloc[i]),
                "predicted_value": _json_num(pred_v.iloc[i]),
                "error": _json_num(err.iloc[i]),
            }
        )

    return jsonify(
        {
            "name": name,
            "columns": ["timestamp", "true_value", "predicted_value", "error"],
            "rows": rows,
            "stats": stats,
        }
    )


@APP.get("/api/lstm_trend/files")
def api_lstm_trend_files():
    files = []
    if LSTM_TREND_DIR.exists():
        for p in sorted(LSTM_TREND_DIR.glob("*.csv")):
            files.append({"name": p.name})
    return jsonify({"dir": str(LSTM_TREND_DIR), "files": files})


@APP.get("/api/lstm_trend/images")
def api_lstm_trend_images():
    files = []
    if LSTM_TREND_DIR.exists():
        for p in sorted(LSTM_TREND_DIR.glob("*.png")):
            files.append({"name": p.name})
    return jsonify({"dir": str(LSTM_TREND_DIR), "files": files})


@APP.get("/api/lstm_trend/image")
def api_lstm_trend_image():
    name = request.args.get("name", "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    try:
        path = _resolve_lstm_trend_asset_path(name)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not path.exists():
        return jsonify({"error": f"file not found: {name}"}), 404
    return send_file(str(path))


@APP.get("/api/lstm_trend/data")
def api_lstm_trend_data():
    name = request.args.get("name", "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400

    preview_n = int(request.args.get("previewN", str(CONFIG.default_preview_n)))
    offset = int(request.args.get("offset", "0"))
    preview_n = max(1, min(CONFIG.max_preview_n, preview_n))
    offset = max(0, offset)

    try:
        path = _resolve_lstm_trend_asset_path(name)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not path.exists():
        return jsonify({"error": f"file not found: {name}"}), 404

    df = pd.read_csv(path, low_memory=False)
    required = ["Date", "Raw_Value", "True_Trend", "Pred_Trend"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        return jsonify({"error": f"missing columns: {', '.join(missing)}"}), 400

    ts = df["Date"].astype(str)
    raw_v = pd.to_numeric(df["Raw_Value"], errors="coerce")
    true_trend = pd.to_numeric(df["True_Trend"], errors="coerce")
    pred_trend = pd.to_numeric(df["Pred_Trend"], errors="coerce")
    err = pred_trend - true_trend

    valid = pd.DataFrame({"true": true_trend, "pred": pred_trend}).dropna()
    stats: Dict[str, Any] = {
        "count_total": int(len(df)),
        "count_valid": int(len(valid)),
        "rmse": None,
        "mae": None,
        "mean_error": None,
    }
    if len(valid) > 0:
        diff = valid["pred"] - valid["true"]
        stats.update(
            {
                "rmse": float(math.sqrt(float((diff * diff).mean()))),
                "mae": float(diff.abs().mean()),
                "mean_error": float(diff.mean()),
            }
        )

    start = offset
    end = min(offset + preview_n, len(df))
    rows = []
    for i in range(start, end):
        rows.append(
            {
                "Date": str(ts.iloc[i]),
                "Raw_Value": _json_num(raw_v.iloc[i]),
                "True_Trend": _json_num(true_trend.iloc[i]),
                "Pred_Trend": _json_num(pred_trend.iloc[i]),
                "Error": _json_num(err.iloc[i]),
            }
        )

    return jsonify(
        {
            "name": name,
            "columns": ["Date", "Raw_Value", "True_Trend", "Pred_Trend", "Error"],
            "rows": rows,
            "stats": stats,
        }
    )


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument(
        "--ingest-demo",
        action="store_true",
        help="Use ingest demo preset (incoming=uploads/incoming_demo_100s1, autorun=1, poll=100s).",
    )
    parser.add_argument(
        "--ingest-incoming-dir",
        default="",
        help="Override ingest incoming directory (defaults to env FY_INGEST_INCOMING_DIR).",
    )
    parser.add_argument("--ingest-poll-seconds", type=int, default=None)
    parser.add_argument("--ingest-stable-seconds", type=int, default=None)
    parser.add_argument("--ingest-max-per-cycle", type=int, default=None)
    models_group = parser.add_mutually_exclusive_group()
    models_group.add_argument("--ingest-run-models", action="store_true")
    models_group.add_argument("--ingest-skip-models", action="store_true")
    delete_group = parser.add_mutually_exclusive_group()
    delete_group.add_argument("--ingest-delete-on-success", action="store_true")
    delete_group.add_argument("--ingest-keep-on-success", action="store_true")
    args = parser.parse_args()

    _apply_ingest_cli_overrides(args)
    ensure_schema()
    _start_ingest_autorun(debug=args.debug)
    APP.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
