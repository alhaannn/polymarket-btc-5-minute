"""
Dedicated Web Dashboard Server for the 24/7 Market Data Recorder.
Powered by Starlette + Uvicorn on a background daemon thread so HTTP polling
never blocks feed ingestion or WindowWriter disk I/O.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from polybot.dashboard.auth import AuthManager
from polybot.dashboard.server import get_client_ip

log = logging.getLogger("polybot.dashboard.recorder_server")

STATIC_DIR = Path(__file__).parent / "static"
RECORDER_COOKIE_NAME = "recorder_session_id"


def create_recorder_dashboard_app(
    recorder: Any,
    auth_mgr: Optional[AuthManager] = None,
) -> Starlette:
    """Builds the Starlette app for monitoring MarketRecorder."""

    def secure_response(resp: Response) -> Response:
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        resp.headers["X-XSS-Protection"] = "1; mode=block"
        return resp

    def _extract_token(request: Request) -> Optional[str]:
        token = request.cookies.get(RECORDER_COOKIE_NAME)
        if not token:
            auth_hdr = request.headers.get("authorization", "")
            if auth_hdr.startswith("Bearer "):
                token = auth_hdr[7:].strip()
        return token

    def check_auth(request: Request) -> Optional[Response]:
        if not (auth_mgr and auth_mgr.enabled):
            return None
        username = auth_mgr.validate_session(_extract_token(request))
        if not username:
            if request.url.path.startswith("/api/"):
                return secure_response(
                    JSONResponse({"status": "error", "message": "Authentication required"}, status_code=401)
                )
            return secure_response(RedirectResponse(url="./login", status_code=303))
        return None

    async def get_index(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        return secure_response(FileResponse(STATIC_DIR / "recorder.html"))

    async def get_login(request: Request) -> Response:
        if auth_mgr and auth_mgr.enabled:
            token = _extract_token(request)
            if token and auth_mgr.validate_session(token):
                return secure_response(RedirectResponse(url="./", status_code=303))
        return secure_response(FileResponse(STATIC_DIR / "login.html"))

    async def post_auth_login(request: Request) -> Response:
        if not (auth_mgr and auth_mgr.enabled):
            return secure_response(JSONResponse({"status": "ok", "message": "Authentication disabled"}))
        try:
            body = await request.json()
        except Exception:
            return secure_response(JSONResponse({"status": "error", "message": "Invalid request body"}, status_code=400))

        username = body.get("username", "")
        password = body.get("password", "")
        ip = get_client_ip(request)
        ok, err = auth_mgr.verify_login(username, password, ip=ip)
        if not ok:
            return secure_response(JSONResponse({"status": "error", "message": err}, status_code=401))

        token = auth_mgr.create_session(username)
        resp = JSONResponse({"status": "ok", "username": username})
        is_secure = (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto") == "https"
        )
        resp.set_cookie(
            key=RECORDER_COOKIE_NAME,
            value=token,
            max_age=auth_mgr.session_expiry_sec,
            httponly=True,
            samesite="lax",
            secure=is_secure,
            path="/",
        )
        return secure_response(resp)

    async def post_auth_logout(request: Request) -> Response:
        token = _extract_token(request)
        if token and auth_mgr:
            auth_mgr.invalidate_session(token)
        resp = JSONResponse({"status": "ok", "message": "Logged out successfully"})
        resp.delete_cookie(RECORDER_COOKIE_NAME, path="/")
        return secure_response(resp)

    async def get_auth_me(request: Request) -> Response:
        if not (auth_mgr and auth_mgr.enabled):
            return secure_response(JSONResponse({
                "authenticated": True,
                "auth_enabled": False,
                "pin_required": False,
                "username": "anonymous",
            }))
        username = auth_mgr.validate_session(_extract_token(request))
        if username:
            return secure_response(JSONResponse({
                "authenticated": True,
                "auth_enabled": True,
                "pin_required": bool(auth_mgr.pin_hash),
                "username": username,
            }))
        return secure_response(JSONResponse({
            "authenticated": False,
            "auth_enabled": True,
            "pin_required": bool(auth_mgr.pin_hash),
        }, status_code=401))

    async def get_recorder_state(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        snap = recorder.get_dashboard_snapshot()
        return secure_response(JSONResponse(snap))

    async def get_recorder_logs(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        try:
            limit = max(1, min(150, int(request.query_params.get("limit", 100))))
        except ValueError:
            limit = 100
        return secure_response(JSONResponse(recorder.get_recent_logs(limit=limit)))

    async def post_recorder_stop(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        recorder.request_stop("Stopped manually from Recorder Dashboard")
        return secure_response(JSONResponse({"status": "ok", "message": "Graceful stop initiated"}))

    async def post_s3_refresh(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        await asyncio.to_thread(recorder._refresh_s3_live_usage_cache, True)
        snapshot = recorder.get_dashboard_snapshot()
        return secure_response(JSONResponse({
            "status": "ok",
            "s3_backup": snapshot.get("s3_backup", {}),
        }))

    routes = [
        Route("/", get_index, methods=["GET"]),
        Route("/login", get_login, methods=["GET"]),
        Route("/api/auth/login", post_auth_login, methods=["POST"]),
        Route("/api/auth/logout", post_auth_logout, methods=["POST"]),
        Route("/api/auth/me", get_auth_me, methods=["GET"]),
        Route("/api/recorder/state", get_recorder_state, methods=["GET"]),
        Route("/api/recorder/logs", get_recorder_logs, methods=["GET"]),
        Route("/api/recorder/stop", post_recorder_stop, methods=["POST"]),
        Route("/api/recorder/s3/refresh", post_s3_refresh, methods=["POST"]),
        Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ]
    return Starlette(debug=False, routes=routes)


class RecorderDashboardServer:
    """Runs the Recorder Dashboard in a lightweight Uvicorn daemon thread."""

    def __init__(
        self,
        recorder: Any,
        auth_mgr: Optional[AuthManager] = None,
        host: str = "127.0.0.1",
        port: int = 8084,
    ):
        self.recorder = recorder
        self.auth_mgr = auth_mgr
        self.host = host
        self.port = port
        self.app = create_recorder_dashboard_app(recorder, auth_mgr=auth_mgr)
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None

    def _run_server(self) -> None:
        config = uvicorn.Config(
            app=self.app,
            host=self.host,
            port=self.port,
            log_level="warning",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._server.run()

    def start_sync(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run_server,
            daemon=True,
            name="RecorderDashboardServerThread",
        )
        self._thread.start()
        time.sleep(0.15)
        log.info("Recorder Dashboard running at http://%s:%d", self.host, self.port)

    async def start(self) -> None:
        self.start_sync()

    def stop_sync(self) -> None:
        if self._server:
            self._server.should_exit = True
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        log.info("Recorder Dashboard server stopped.")

    async def stop(self) -> None:
        self.stop_sync()
