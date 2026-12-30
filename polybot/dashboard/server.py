"""
Local Web Dashboard Server powered by Starlette and Uvicorn.
Provides real-time REST endpoints, authentication, and serves the light-themed financial workstation UI.
Runs non-blockingly alongside the trading bot in the asyncio event loop.
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
from pathlib import Path
from typing import Any, Dict, Optional

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from polybot.dashboard.auth import AuthManager
from polybot.dashboard.state import DashboardState
from polybot.execution.ledger import TradeLedger

log = logging.getLogger("polybot.dashboard.server")

STATIC_DIR = Path(__file__).parent / "static"


def get_client_ip(request: Request) -> str:
    """Extracts client IP from proxy headers or direct socket connection."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    if request.client:
        return request.client.host
    return "127.0.0.1"


def create_dashboard_app(
    state: DashboardState,
    ledger: TradeLedger,
    capital_mgr: Optional[Any] = None,
    reconciler: Optional[Any] = None,
    auth_mgr: Optional[AuthManager] = None,
    cell_coord: Optional[Any] = None,
    viewer_cell_id: Optional[str] = None,
    snapshot_path: Optional[Path] = None,
) -> Starlette:
    """Builds Starlette application for the trading dashboard."""

    def secure_response(resp: Response) -> Response:
        """Injects defense-in-depth security headers on all responses."""
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        resp.headers["X-XSS-Protection"] = "1; mode=block"
        return resp

    def check_auth(request: Request) -> Optional[Response]:
        """Validates active session when auth_mgr is enabled."""
        if not (auth_mgr and auth_mgr.enabled):
            return None
        token = request.cookies.get("session_id")
        if not token:
            auth_hdr = request.headers.get("authorization", "")
            if auth_hdr.startswith("Bearer "):
                token = auth_hdr[7:].strip()
        username = auth_mgr.validate_session(token)
        if not username:
            if request.url.path.startswith("/api/"):
                return secure_response(JSONResponse({"status": "error", "message": "Authentication required"}, status_code=401))
            return secure_response(RedirectResponse(url="/login", status_code=303))
        return None

    async def get_index(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        index_file = STATIC_DIR / "index.html"
        resp = secure_response(FileResponse(index_file))
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp

    async def get_login(request: Request) -> Response:
        if auth_mgr and auth_mgr.enabled:
            token = request.cookies.get("session_id")
            if token and auth_mgr.validate_session(token):
                return secure_response(RedirectResponse(url="/", status_code=303))
        login_file = STATIC_DIR / "login.html"
        return secure_response(FileResponse(login_file))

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
            key="session_id",
            value=token,
            max_age=auth_mgr.session_expiry_sec,
            httponly=True,
            samesite="lax",
            secure=is_secure,
            path="/",
        )
        return secure_response(resp)

    async def post_auth_logout(request: Request) -> Response:
        token = request.cookies.get("session_id")
        if not token:
            auth_hdr = request.headers.get("authorization", "")
            if auth_hdr.startswith("Bearer "):
                token = auth_hdr[7:].strip()
        if token and auth_mgr:
            auth_mgr.invalidate_session(token)
        resp = JSONResponse({"status": "ok", "message": "Logged out successfully"})
        resp.delete_cookie("session_id", path="/")
        return secure_response(resp)

    async def get_auth_me(request: Request) -> JSONResponse:
        if not (auth_mgr and auth_mgr.enabled):
            return secure_response(JSONResponse({
                "authenticated": True,
                "auth_enabled": False,
                "pin_required": False,
                "username": "anonymous",
            }))
        token = request.cookies.get("session_id")
        if not token:
            auth_hdr = request.headers.get("authorization", "")
            if auth_hdr.startswith("Bearer "):
                token = auth_hdr[7:].strip()
        username = auth_mgr.validate_session(token)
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

    async def get_state(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        state_dict = state.to_dict()
        snap_prime_hours: Optional[bool] = None
        if snapshot_path is not None and snapshot_path.exists():
            try:
                import json as _json
                snap = _json.loads(snapshot_path.read_text(encoding="utf-8"))
                if isinstance(snap, dict):
                    state_dict.update(snap)
                    if "prime_hours_only" in snap:
                        snap_prime_hours = bool(snap["prime_hours_only"])
            except Exception:
                pass

        if cell_coord is not None and viewer_cell_id:
            cell = cell_coord.get_cell(viewer_cell_id)
            recent_trades = cell_coord.get_cell_trades(viewer_cell_id, limit=500)
            if cell:
                state_dict["bot_status"] = "PAUSED" if int(cell.get("paused") or 0) else "RUNNING"
                state_dict["bot_label"] = str(cell.get("label") or viewer_cell_id)
                state_dict["starting_equity_usd"] = round(int(cell.get("seed_cents") or 0) / 100.0, 2)
                state_dict["stake_usd"] = cell_coord.get_cell_next_stake_usd(viewer_cell_id)
                state_dict["sizing_mode"] = "ratchet_split" if cell.get("mode") == "ratchet" else "regime_kelly"
                state_dict["execution_mode"] = "live"
                state_dict["session_shutdown_active"] = bool(cell.get("stopped_today"))
                state_dict["session_shutdown_reason"] = (
                    f"1L Daily Stop hit ({cell.get('daily_day_ist')}; unlocks 00:00 IST)"
                    if cell.get("stopped_today") else ""
                )
            state_dict["capital"] = cell_coord.get_cell_capital_payload(
                viewer_cell_id, execution_mode=str(state_dict.get("execution_mode", "live"))
            )
            shutdown_active = bool(cell and cell.get("stopped_today"))
            shutdown_until = None
            session_sd = shutdown_active
            session_sd_reason = state_dict.get("session_shutdown_reason", "")
        else:
            session_sd = bool(getattr(state, "session_shutdown_active", False))
            session_sd_reason = getattr(state, "session_shutdown_reason", "")
            shutdown_active = capital_mgr.is_daily_shutdown_active() if capital_mgr else False
            shutdown_until = capital_mgr.state.shutdown_until_ts if capital_mgr else None
            recent_trades = ledger.get_recent_trades(limit=500) if ledger else None
        from polybot.tz import compute_schedule_state
        sched = compute_schedule_state(
            prime_hours_only=(snap_prime_hours if snap_prime_hours is not None else getattr(state, "prime_hours_only", True)),
            shutdown_active=shutdown_active,
            shutdown_until_ts=shutdown_until,
            trades=recent_trades,
            session_shutdown_active=session_sd,
            session_shutdown_reason=session_sd_reason,
            baseline_ts=getattr(state, "session_baseline_ts", None),
            cooldown_until_ts=getattr(state, "cooldown_until_ts", None),
            cooldown_reason=getattr(state, "cooldown_reason", ""),
        )
        state_dict["schedule"] = sched
        state.update_schedule_state(sched)
        return secure_response(JSONResponse(state_dict))

    async def get_performance(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        if cell_coord is not None and viewer_cell_id:
            return secure_response(JSONResponse(cell_coord.get_cell_performance(viewer_cell_id)))
        baseline_ts = (
            capital_mgr.ledger.get_latest_equity_reset_ts()
            if (capital_mgr and hasattr(capital_mgr, "ledger"))
            else getattr(state, "session_baseline_ts", None)
        )
        summary = ledger.get_performance_summary(min_ts=baseline_ts)
        return secure_response(JSONResponse(summary))

    async def get_trades(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        limit = int(request.query_params.get("limit", 1000))
        if cell_coord is not None and viewer_cell_id:
            return secure_response(JSONResponse(cell_coord.get_cell_trades(viewer_cell_id, limit=limit)))
        trades = ledger.get_recent_trades(limit=limit)
        return secure_response(JSONResponse(trades))

    async def get_logs(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        limit = int(request.query_params.get("limit", 1000))
        return secure_response(JSONResponse(list(state.logs)[:limit]))

    async def export_trades_csv(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        if cell_coord is not None and viewer_cell_id:
            trades = cell_coord.get_cell_trades(viewer_cell_id, limit=1000)
        else:
            trades = ledger.get_recent_trades(limit=1000)
        output = io.StringIO()
        if trades:
            writer = csv.DictWriter(output, fieldnames=list(trades[0].keys()))
            writer.writeheader()
            writer.writerows(trades)
        else:
            output.write("order_id,slug,status,pnl_usd\n")

        resp = Response(
            content=output.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=paper_trades.csv"},
        )
        return secure_response(resp)

    async def get_capital(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        if cell_coord is not None and viewer_cell_id:
            return secure_response(
                JSONResponse(
                    cell_coord.get_cell_capital_payload(
                        viewer_cell_id,
                        execution_mode=getattr(state, "execution_mode", "live"),
                    )
                )
            )
        cap_dict = dict(state.capital_state)
        if capital_mgr:
            cap_dict.update(capital_mgr.state.to_dict())
            mgr_mode = getattr(capital_mgr, "sizing_mode", getattr(state, "sizing_mode", "canonical"))
            if mgr_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk"):
                telem = getattr(state, "edge_telemetry", None) or {}
                vr = telem.get("vol_regime") or "low"
                er_val = float(telem.get("er_120s") if telem.get("er_120s") is not None else 1.0)
                vol_ratio = float(telem.get("vol_spike_ratio") or 1.0)
                sides = telem.get("sides") or {}
                m_prob = 0.94
                best_p = max(
                    float((sides.get("Up") or {}).get("p_cal") or 0.0),
                    float((sides.get("Down") or {}).get("p_cal") or 0.0),
                )
                if best_p > 0.5:
                    m_prob = best_p
                init_b = round(
                    capital_mgr.get_dynamic_edge_stake_usd(
                        vol_regime=vr,
                        er_120s=er_val,
                        vol_ratio=vol_ratio,
                        model_prob=m_prob,
                    ),
                    2,
                )
                rev_b = 0.0
            else:
                init_b, rev_b = capital_mgr.get_trade_budgets()
                if getattr(state, "strategy_name", "") == "edge":
                    init_b = float(getattr(state, "stake_usd", init_b) or init_b)
                    rev_b = 0.0
            open_exp = float(cap_dict.get("open_exposure") or 0.0)
            if reconciler and getattr(reconciler, "engine", None) and hasattr(reconciler.engine, "get_open_exposure"):
                open_exp = float(reconciler.engine.get_open_exposure())
            cap_dict["current_initial_budget"] = init_b
            cap_dict["current_reversal_budget"] = rev_b
            cap_dict["sizing_mode"] = mgr_mode
            cap_dict["risk_overlay"] = getattr(capital_mgr, "risk_overlay", "none")
            cap_dict["open_exposure"] = round(open_exp, 2)
            cap_dict["active_funds_reserved"] = round(open_exp, 2)
            cap_dict["spendable_active_funds"] = max(0.0, round(capital_mgr.state.active_capital - open_exp, 2))
            cap_dict["protected_funds"] = capital_mgr.state.protected_capital
            cap_dict["unsettled_funds"] = round(open_exp, 2)
            if hasattr(capital_mgr, "get_c10_status"):
                cap_dict["c10_status"] = capital_mgr.get_c10_status()
            if hasattr(capital_mgr, "get_sprint_status"):
                cap_dict["sprint_status"] = capital_mgr.get_sprint_status()
        cap_dict["execution_mode"] = getattr(state, "execution_mode", "paper")
        return secure_response(JSONResponse(cap_dict))

    async def get_capital_transactions(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        limit = int(request.query_params.get("limit", 1000))
        if cell_coord is not None and viewer_cell_id:
            return secure_response(JSONResponse(cell_coord.get_cell_transactions(viewer_cell_id, limit=limit)))
        if capital_mgr and hasattr(capital_mgr, "ledger"):
            txs = capital_mgr.ledger.get_recent_transactions(limit=limit)
            return secure_response(JSONResponse(txs))
        return secure_response(JSONResponse([]))

    async def get_capital_withdrawals(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        limit = int(request.query_params.get("limit", 100))
        if cell_coord is not None and hasattr(cell_coord, "get_withdrawals"):
            return secure_response(JSONResponse(cell_coord.get_withdrawals(limit=limit)))
        return secure_response(JSONResponse([]))

    async def get_capital_reconciliations(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        limit = int(request.query_params.get("limit", 50))
        if capital_mgr and hasattr(capital_mgr, "ledger"):
            recons = capital_mgr.ledger.get_recent_reconciliations(limit=limit)
            return secure_response(JSONResponse(recons))
        return secure_response(JSONResponse([]))

    async def post_capital_reconcile(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        if reconciler:
            report = reconciler.reconcile()
            if capital_mgr:
                recon_cap = capital_mgr.state.to_dict()
                recon_cap.update({
                    "sizing_mode": getattr(capital_mgr, "sizing_mode", getattr(state, "sizing_mode", "canonical")),
                    "risk_overlay": getattr(capital_mgr, "risk_overlay", "none"),
                    "c10_status": capital_mgr.get_c10_status() if hasattr(capital_mgr, "get_c10_status") else {},
                    "open_exposure": report.locked_collateral_usd,
                    "active_funds_reserved": report.locked_collateral_usd,
                    "spendable_active_funds": report.spendable_active_usd,
                    "protected_funds": capital_mgr.state.protected_capital,
                    "unsettled_funds": report.locked_collateral_usd,
                })
                state.update_capital(recon_cap)
            return secure_response(JSONResponse({"status": "ok", "report": report.to_dict()}))
        return secure_response(JSONResponse({"status": "ok", "message": "No standalone reconciler attached"}))

    async def post_control(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        try:
            body = await request.json()
            action = body.get("action", "")
            if not action:
                return secure_response(JSONResponse({"status": "error", "message": "Missing action parameter"}, status_code=400))

            # Security Action PIN Verification
            if auth_mgr and auth_mgr.enabled and auth_mgr.pin_hash:
                pin = str(body.get("pin", "")).strip()
                if not pin:
                    return secure_response(JSONResponse({"status": "error", "message": "Security PIN required for bot control"}, status_code=403))
                if not auth_mgr.verify_pin(pin):
                    return secure_response(JSONResponse({"status": "error", "message": "Invalid Security PIN"}, status_code=403))

            if cell_coord is not None and viewer_cell_id:
                act_u = str(action).strip().upper()
                if act_u == "PAUSE":
                    cell_coord.set_cell_paused(viewer_cell_id, True)
                    state.set_bot_status("PAUSED")
                    state.add_log("CONTROL", f"Live Cell {viewer_cell_id} PAUSED via dashboard")
                    return secure_response(JSONResponse({"status": "ok", "action": action, "cell_id": viewer_cell_id}))
                if act_u in ("RESUME", "START", "UNHALT", "RESET_SHUTDOWN"):
                    cell_coord.set_cell_paused(viewer_cell_id, False)
                    state.set_bot_status("RUNNING")
                    state.add_log("CONTROL", f"Live Cell {viewer_cell_id} RESUMED via dashboard")
                    return secure_response(JSONResponse({"status": "ok", "action": action, "cell_id": viewer_cell_id}))

            state.request_control(action)
            return secure_response(JSONResponse({"status": "ok", "action": action}))
        except Exception as e:
            return secure_response(JSONResponse({"status": "error", "message": str(e)}, status_code=400))

    async def get_multi_market(request: Request) -> Response:
        auth_err = check_auth(request)
        if auth_err:
            return auth_err
        mm_state = getattr(state, "multi_market", None) or {}
        return secure_response(JSONResponse(mm_state))

    routes = [
        Route("/", endpoint=get_index, methods=["GET"]),
        Route("/dashboard", endpoint=get_index, methods=["GET"]),
        Route("/login", endpoint=get_login, methods=["GET"]),
        Route("/api/auth/login", endpoint=post_auth_login, methods=["POST"]),
        Route("/api/auth/logout", endpoint=post_auth_logout, methods=["POST"]),
        Route("/api/auth/me", endpoint=get_auth_me, methods=["GET"]),
        Route("/api/state", endpoint=get_state, methods=["GET"]),
        Route("/api/multi_market", endpoint=get_multi_market, methods=["GET"]),
        Route("/api/performance", endpoint=get_performance, methods=["GET"]),
        Route("/api/trades", endpoint=get_trades, methods=["GET"]),
        Route("/api/logs", endpoint=get_logs, methods=["GET"]),
        Route("/api/trades/csv", endpoint=export_trades_csv, methods=["GET"]),
        Route("/api/capital", endpoint=get_capital, methods=["GET"]),
        Route("/api/capital/transactions", endpoint=get_capital_transactions, methods=["GET"]),
        Route("/api/capital/withdrawals", endpoint=get_capital_withdrawals, methods=["GET"]),
        Route("/api/capital/reconciliations", endpoint=get_capital_reconciliations, methods=["GET"]),
        Route("/api/capital/reconcile", endpoint=post_capital_reconcile, methods=["POST"]),
        Route("/api/control", endpoint=post_control, methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ]

    return Starlette(debug=False, routes=routes)


class DashboardServer:
    """Manages the background Uvicorn server in a dedicated thread."""

    def __init__(
        self,
        state: DashboardState,
        ledger: TradeLedger,
        capital_mgr: Optional[Any] = None,
        reconciler: Optional[Any] = None,
        auth_mgr: Optional[AuthManager] = None,
        host: str = "127.0.0.1",
        port: int = 8080,
        cell_coord: Optional[Any] = None,
        viewer_cell_id: Optional[str] = None,
        snapshot_path: Optional[Path] = None,
    ):
        import threading
        self.state = state
        self.ledger = ledger
        self.capital_mgr = capital_mgr
        self.reconciler = reconciler
        self.auth_mgr = auth_mgr
        self.host = host
        self.port = port
        self.app = create_dashboard_app(
            state,
            ledger,
            capital_mgr=capital_mgr,
            reconciler=reconciler,
            auth_mgr=auth_mgr,
            cell_coord=cell_coord,
            viewer_cell_id=viewer_cell_id,
            snapshot_path=snapshot_path,
        )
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

    async def start(self) -> None:
        self.start_sync()

    def start_sync(self) -> None:
        import threading
        import time
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run_server, daemon=True, name="DashboardServerThread")
        self._thread.start()
        time.sleep(0.15)
        log.info("Live Dashboard workstation running at http://%s:%d", self.host, self.port)

    async def stop(self) -> None:
        self.stop_sync()

    def stop_sync(self) -> None:
        if self._server:
            self._server.should_exit = True
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        log.info("Dashboard workstation server stopped.")
