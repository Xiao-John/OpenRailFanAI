"""iOS standalone Python entry point (embedded via Python.xcframework).

Mirrors android/app/src/main/python/server.py:
- Installs pure-Python compatibility shims (jiter / pydantic_settings)
- Configures all SQLite / profile / personality / memory / raillog paths inside iOS Application Support
- Reuses a stable loopback port on 127.0.0.1 so WKWebView localStorage persists across launches
- Runs FastAPI (app.main:app) via uvicorn in a background thread
"""
from __future__ import annotations

import asyncio
import http.client
import logging
import os
import shutil
import socket
import sys
import threading
import time
import traceback

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
_log = logging.getLogger("railfan.ios")

HOST = "127.0.0.1"
_STATE = {"port": 0, "ready": False, "error": ""}
_LOCK = threading.Lock()


def _can_bind(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((HOST, port))
            return True
        except OSError:
            return False


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return int(s.getsockname()[1])


def _stable_port(data_dir: str) -> int:
    marker = os.path.join(data_dir, ".local_port")
    try:
        with open(marker, encoding="utf-8") as f:
            port = int(f.read().strip())
        if 1024 < port < 65536 and _can_bind(port):
            return port
    except (OSError, ValueError):
        pass
    port = _pick_free_port()
    try:
        with open(marker, "w", encoding="utf-8") as f:
            f.write(str(port))
    except OSError:
        pass
    return port


def _wait_health(port: int, timeout_s: float = 45.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            conn = http.client.HTTPConnection(HOST, port, timeout=2.0)
            conn.request("GET", "/health")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            if resp.status == 200:
                return True
        except Exception:
            pass
        time.sleep(0.15)
    return False


def _run_server(webapp_dir: str, data_dir: str, dict_src: str, cert_file: str) -> None:
    try:
        os.makedirs(data_dir, exist_ok=True)
        if cert_file and os.path.isfile(cert_file):
            os.environ["SSL_CERT_FILE"] = cert_file
            os.environ["REQUESTS_CA_BUNDLE"] = cert_file

        dict_dst = os.path.join(data_dir, "dict.db")
        if dict_src and os.path.isfile(dict_src) and not os.path.isfile(dict_dst):
            shutil.copy2(dict_src, dict_dst)

        os.environ["RAILFAN_DATA_DIR"] = data_dir
        os.environ["RAILFAN_FRONTEND_DIR"] = webapp_dir
        os.environ["DICT_DB_PATH"] = dict_dst
        os.environ["MEMORY_DB_PATH"] = os.path.join(data_dir, "memory_v2.db")
        os.environ["RAILLOG_DB_PATH"] = os.path.join(data_dir, "raillog.db")
        os.environ["ASSISTANT_PROFILE_PATH"] = os.path.join(data_dir, "assistant_profile.db")
        os.environ["ASSISTANT_PERSONALITY_PATH"] = os.path.join(data_dir, "personality.md")
        os.environ["LLM_MOCK"] = "false"

        # Install pure-Python compatibility shims before importing app.main
        import app._compat  # noqa: F401
        import uvicorn
        from app.main import app as fastapi_app

        port = _stable_port(data_dir)
        with _LOCK:
            _STATE["port"] = port

        config = uvicorn.Config(
            fastapi_app,
            host=HOST,
            port=port,
            log_level="warning",
            access_log=False,
            loop="asyncio",
            http="h11",
        )
        server = uvicorn.Server(config)
        # Signal handlers cannot be registered outside the main thread on iOS.
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        def _probe_ready() -> None:
            if _wait_health(port):
                with _LOCK:
                    _STATE["ready"] = True
            else:
                with _LOCK:
                    if not _STATE["error"]:
                        _STATE["error"] = "本地服务健康检查超时"

        threading.Thread(target=_probe_ready, daemon=True).start()
        asyncio.run(server.serve())
    except Exception as exc:  # noqa: BLE001
        tb = traceback.format_exc()
        _log.error("iOS backend failed: %s\n%s", exc, tb)
        with _LOCK:
            _STATE["error"] = f"{type(exc).__name__}: {exc}"


def start(webapp_dir: str, data_dir: str, dict_src: str = "", cert_file: str = "") -> None:
    with _LOCK:
        if _STATE["port"] > 0 and not _STATE["error"]:
            return
        _STATE["port"] = 0
        _STATE["ready"] = False
        _STATE["error"] = ""
    t = threading.Thread(
        target=_run_server,
        args=(webapp_dir, data_dir, dict_src, cert_file),
        name="railfan-uvicorn",
        daemon=True,
    )
    t.start()


def status_json() -> str:
    import json
    with _LOCK:
        return json.dumps(_STATE, ensure_ascii=False)
