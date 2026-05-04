import argparse
import atexit
import json
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from dotenv import load_dotenv

from .binance_client import get_client
from .config import get_settings
from .execution import ExecutionService
from .exchange_filters import load_exchange_filters
from .logger import get_logger
from .market_data import get_klines, get_last_price
from .preflight import run_preflight
from .risk import RiskManager
from .state import BotState, state_summary
from .strategy import generate_signal

# ---- ANTI-RESPAWN GUARD
_ORIG_RUN = subprocess.run
_ORIG_CALL = subprocess.call
_ORIG_CHECK_CALL = subprocess.check_call
_ORIG_CHECK_OUTPUT = subprocess.check_output
_ORIG_POPEN = subprocess.Popen
_ORIG_OS_SPAWN: dict[str, object] = {}
_ORIG_CREATEPROCESS = None
_WINAPI_MODULE = None

try:
    import _winapi  # type: ignore[attr-defined]

    _WINAPI_MODULE = _winapi
    _ORIG_CREATEPROCESS = _winapi.CreateProcess
except Exception:
    _WINAPI_MODULE = None
    _ORIG_CREATEPROCESS = None


def _normalize_cmd_parts(cmd) -> list[str]:
    parts: list[str] = []

    def _append(value) -> None:
        if value is None:
            return
        if isinstance(value, bytes):
            parts.append(value.decode(errors="ignore"))
            return
        if isinstance(value, str):
            parts.append(value)
            return
        if isinstance(value, (list, tuple)):
            for item in value:
                _append(item)
            return
        parts.append(str(value))

    _append(cmd)
    return parts


def _is_bot_spawn(cmd) -> bool:
    if cmd is None:
        return False
    parts = _normalize_cmd_parts(cmd)
    lowered = [
        part.strip().strip("\"'").lower().replace("/", "\\")
        for part in parts
        if part is not None and str(part).strip()
    ]
    if not lowered:
        return False
    joined = " ".join(lowered)
    if " -m src.main" in f" {joined}":
        return True
    if any("src.main" in part or "src\\main.py" in part for part in lowered):
        return True
    for i, part in enumerate(lowered[:-1]):
        next_part = lowered[i + 1]
        if part == "-m" and ("src.main" in next_part or "src\\main.py" in next_part):
            return True
    return False


def _render_cmd(cmd) -> str:
    if cmd is None:
        return "None"
    if isinstance(cmd, str):
        return cmd
    if isinstance(cmd, (list, tuple)):
        return " ".join(str(part) for part in cmd)
    return str(cmd)


def _log_blocked_respawn(cmd) -> None:
    sys.stderr.write(f"BLOCKED respawn attempt: {_render_cmd(cmd)}\n")
    sys.stderr.write("Stacktrace:\n")
    sys.stderr.write("".join(traceback.format_stack()))
    sys.stderr.flush()


def _guarded_run(*args, **kwargs):
    cmd = args[0] if args else kwargs.get("args")
    if _is_bot_spawn(cmd):
        _log_blocked_respawn(cmd)
        raise RuntimeError("Blocked respawn attempt")
    return _ORIG_RUN(*args, **kwargs)


def _guarded_call(*args, **kwargs):
    cmd = args[0] if args else kwargs.get("args")
    if _is_bot_spawn(cmd):
        _log_blocked_respawn(cmd)
        raise RuntimeError("Blocked respawn attempt")
    return _ORIG_CALL(*args, **kwargs)


def _guarded_check_call(*args, **kwargs):
    cmd = args[0] if args else kwargs.get("args")
    if _is_bot_spawn(cmd):
        _log_blocked_respawn(cmd)
        raise RuntimeError("Blocked respawn attempt")
    return _ORIG_CHECK_CALL(*args, **kwargs)


def _guarded_check_output(*args, **kwargs):
    cmd = args[0] if args else kwargs.get("args")
    if _is_bot_spawn(cmd):
        _log_blocked_respawn(cmd)
        raise RuntimeError("Blocked respawn attempt")
    return _ORIG_CHECK_OUTPUT(*args, **kwargs)


def _guarded_popen(*args, **kwargs):
    cmd = args[0] if args else kwargs.get("args")
    if _is_bot_spawn(cmd):
        _log_blocked_respawn(cmd)
        raise RuntimeError("Blocked respawn attempt")
    return _ORIG_POPEN(*args, **kwargs)


def _build_spawn_cmd(name: str, args: tuple, kwargs: dict) -> list[object]:
    program = args[1] if len(args) > 1 else (kwargs.get("path") or kwargs.get("file"))
    if name in {"spawnv", "spawnve", "spawnvp", "spawnvpe"}:
        argv = args[2] if len(args) > 2 else kwargs.get("args")
        cmd = [program]
        if isinstance(argv, (list, tuple)):
            cmd.extend(list(argv))
        elif argv is not None:
            cmd.append(argv)
        return cmd

    cmd_args = list(args[2:])
    kwargs_args = kwargs.get("args")
    if isinstance(kwargs_args, (list, tuple)):
        cmd_args.extend(list(kwargs_args))
    elif kwargs_args is not None:
        cmd_args.append(kwargs_args)
    if name in {"spawnle", "spawnlpe"} and cmd_args and isinstance(cmd_args[-1], dict):
        cmd_args = cmd_args[:-1]
    return [program, *cmd_args]


def _make_spawn_guard(name: str, orig):
    def _guarded_spawn(*args, **kwargs):
        cmd = _build_spawn_cmd(name, args, kwargs)
        if _is_bot_spawn(cmd):
            _log_blocked_respawn(cmd)
            raise RuntimeError("Blocked respawn attempt")
        return orig(*args, **kwargs)

    return _guarded_spawn


def _guarded_createprocess(*args, **kwargs):
    cmd = kwargs.get("command_line")
    if cmd is None and len(args) > 1:
        cmd = args[1]
    if isinstance(cmd, bytes):
        cmd = cmd.decode(errors="ignore")
    if _is_bot_spawn(cmd):
        _log_blocked_respawn(cmd)
        raise RuntimeError("Blocked respawn attempt (_winapi.CreateProcess)")
    return _ORIG_CREATEPROCESS(*args, **kwargs)


subprocess.run = _guarded_run
subprocess.call = _guarded_call
subprocess.check_call = _guarded_check_call
subprocess.check_output = _guarded_check_output
subprocess.Popen = _guarded_popen

for _spawn_name in (
    "spawnv",
    "spawnve",
    "spawnvp",
    "spawnvpe",
    "spawnl",
    "spawnle",
    "spawnlp",
    "spawnlpe",
):
    if hasattr(os, _spawn_name):
        _orig_spawn = getattr(os, _spawn_name)
        _ORIG_OS_SPAWN[_spawn_name] = _orig_spawn
        setattr(os, _spawn_name, _make_spawn_guard(_spawn_name, _orig_spawn))

_guard_targets = "subprocess run/call/check_*/Popen + os.spawn*"
if _WINAPI_MODULE is not None and _ORIG_CREATEPROCESS is not None:
    _WINAPI_MODULE.CreateProcess = _guarded_createprocess
    _guard_targets += " + _winapi.CreateProcess"

sys.stderr.write(
    f"Respawn guard active: {_guard_targets}\n"
)
sys.stderr.flush()

_LOCK_FH = None


def acquire_single_instance_lock(lock_path: str) -> object:
    global _LOCK_FH
    fh = open(lock_path, "a+", encoding="utf-8", buffering=1)
    if os.name == "nt":
        import msvcrt

        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            fh.close()
            sys.stderr.write("Another bot instance is already running. Exiting.\n")
            sys.stderr.flush()
            sys.exit(2)
    fh.seek(0, os.SEEK_END)
    fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()}\n")
    fh.flush()
    _LOCK_FH = fh
    return fh


def _release_single_instance_lock() -> None:
    global _LOCK_FH
    fh = _LOCK_FH
    if fh is None:
        return
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    try:
        fh.close()
    except OSError:
        pass
    _LOCK_FH = None


_PROJECT_ROOT = Path(__file__).resolve().parents[1]
acquire_single_instance_lock(str(_PROJECT_ROOT / "run.lock"))
atexit.register(_release_single_instance_lock)


_STATE_PATH = Path(os.getenv("STATE_FILE", "state.json"))
_STATE_LOCK = threading.Lock()


def _load_state(logger) -> BotState:
    if not _STATE_PATH.exists():
        logger.info("State file missing; initialized new state")
        return BotState()
    try:
        data = json.loads(_STATE_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("Failed to load state, using defaults: %s", exc)
        return BotState()

    state = BotState()
    state.position_qty = float(data.get("position_qty", 0.0))
    state.avg_entry_price = float(data.get("avg_entry_price", 0.0))
    state.realized_pnl = float(data.get("realized_pnl", 0.0))
    state.last_trade_time_unix = int(data.get("last_trade_time_unix", 0))
    open_order_id = data.get("open_order_id")
    state.open_order_id = int(open_order_id) if open_order_id is not None else None
    state.open_client_order_id = data.get("open_client_order_id")
    state.open_order_side = data.get("open_order_side")
    state.open_order_created_unix = int(data.get("open_order_created_unix", 0))
    state.position_open_unix = int(
        data.get("position_open_unix", data.get("position_opened_unix", 0))
    )
    state.start_time_unix = int(data.get("start_time_unix", 0))
    state.report_printed = bool(data.get("report_printed", False))
    state.force_exit_last_action_unix = int(data.get("force_exit_last_action_unix", 0))
    state.force_exit_cooldown_until_unix = int(
        data.get("force_exit_cooldown_until_unix", 0)
    )
    state.last_block_reason = data.get("last_block_reason", "")
    state.last_block_log_unix = int(data.get("last_block_log_unix", 0))
    state.last_cooldown_log_unix = int(data.get("last_cooldown_log_unix", 0))
    logger.info("Loaded state from disk")
    return state


def _save_state(logger, state: BotState) -> None:
    with _STATE_LOCK:
        payload = {
            "position_qty": state.position_qty,
            "avg_entry_price": state.avg_entry_price,
            "realized_pnl": state.realized_pnl,
            "last_trade_time_unix": state.last_trade_time_unix,
            "open_order_id": state.open_order_id,
            "open_client_order_id": state.open_client_order_id,
            "open_order_side": state.open_order_side,
            "open_order_created_unix": state.open_order_created_unix,
            "position_open_unix": state.position_open_unix,
            "start_time_unix": state.start_time_unix,
            "report_printed": state.report_printed,
            "force_exit_last_action_unix": state.force_exit_last_action_unix,
            "force_exit_cooldown_until_unix": state.force_exit_cooldown_until_unix,
            "last_block_reason": state.last_block_reason,
            "last_block_log_unix": state.last_block_log_unix,
            "last_cooldown_log_unix": state.last_cooldown_log_unix,
        }

        tmp_path = None
        try:
            _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)

            pid = os.getpid()
            ts = int(time.time() * 1000)
            tmp_path = _STATE_PATH.with_name(f"{_STATE_PATH.name}.{pid}.{ts}.tmp")

            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(json.dumps(payload))
                f.flush()
                os.fsync(f.fileno())

            last_exc = None
            for attempt in range(1, 31):
                try:
                    os.replace(tmp_path, _STATE_PATH)
                    last_exc = None
                    if attempt > 1:
                        logger.info("State save succeeded after %s retries", attempt - 1)
                    break
                except PermissionError as exc:
                    last_exc = exc
                    if attempt >= 3:
                        logger.warning(
                            "State save rename failed (attempt %d/30): %s",
                            attempt,
                            exc,
                        )
                    time.sleep(0.1)

            if last_exc is not None:
                logger.error(
                    "State save failed after retries; using in-place write fallback: %s",
                    last_exc,
                )
                try:
                    with open(_STATE_PATH, "w", encoding="utf-8") as f:
                        json.dump(payload, f)
                        f.flush()
                        os.fsync(f.fileno())
                except Exception as exc:
                    logger.error("Failed to save state (fallback): %s", exc)
                    try:
                        if tmp_path and tmp_path.exists():
                            tmp_path.unlink()
                    except Exception:
                        pass

        except Exception as exc:
            logger.error("Failed to save state: %s", exc)
        finally:
            try:
                if tmp_path and tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass


def _log_manual_order_response(logger, order: dict) -> None:
    logger.info(
        "Manual test order response: orderId=%s status=%s price=%s origQty=%s",
        order.get("orderId"),
        order.get("status"),
        order.get("price"),
        order.get("origQty"),
    )


def _log_binance_order_error(logger, exc: Exception) -> None:
    message = getattr(exc, "error_message", None) or getattr(exc, "message", None) or str(exc)
    if "LOT_SIZE" in message or "minQty" in message or "stepSize" in message:
        logger.error("Order rejected by LOT_SIZE filter (minQty/stepSize): %s", message)
        return
    logger.error("Manual test order failed: %s", message)


def _log_testnet_open_orders(logger, execution: ExecutionService, symbol: str) -> None:
    orders = execution.get_open_orders(symbol)
    if not orders:
        logger.debug("No open orders on Binance testnet")
        return
    for order in orders:
        logger.debug(
            "Open order: orderId=%s status=%s price=%s origQty=%s side=%s",
            order.get("orderId"),
            order.get("status"),
            order.get("price"),
            order.get("origQty"),
            order.get("side"),
        )


def _fetch_open_orders(execution: ExecutionService, symbol: str) -> list[dict]:
    try:
        return execution.get_open_orders(symbol)
    except Exception:
        return []


def _log_blocked(logger, state: BotState | None, reason: str, now_unix: int) -> None:
    interval_sec = 60 if reason == "KILL_SWITCH" else 30
    if state is None:
        logger.warning("Order blocked: %s", reason)
        return
    if reason != state.last_block_reason or (now_unix - state.last_block_log_unix) >= interval_sec:
        logger.warning("Order blocked: %s", reason)
        state.last_block_reason = reason
        state.last_block_log_unix = now_unix


def _looks_like_ms_timestamp(value: int) -> bool:
    return value >= 1_000_000_000_000


def _is_order_not_found(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    message = getattr(exc, "error_message", None) or getattr(exc, "message", None) or str(exc)
    return code == -2013 or "does not exist" in message.lower()


def _is_filled_order(order: dict) -> bool:
    if order.get("status") == "FILLED":
        return True
    executed_qty = _to_float(order.get("executedQty"))
    orig_qty = _to_float(order.get("origQty"))
    return orig_qty > 0 and abs(executed_qty - orig_qty) < 1e-9


def _clear_invalid_open_order_id(logger, state: BotState) -> bool:
    if state.open_order_id is None:
        return False
    if state.open_order_id <= 10_000_000_000:
        return False
    # If we have a clientOrderId, reconciliation can use it.
    # Do not clear state just because orderId "looks like" a timestamp.
    if state.open_client_order_id:
        return False
    logger.warning("Invalid open_order_id looks like timestamp; clearing")     
    state.open_order_id = None
    state.open_client_order_id = None
    state.open_order_side = None
    state.open_order_created_unix = 0
    _save_state(logger, state)
    return True


def reconcile_open_order(
    logger,
    state: BotState,
    execution: ExecutionService,
    symbol: str,
) -> str:
    if state.open_order_id is None and not state.open_client_order_id:
        return "SKIP"
    use_client_id = False
    if state.open_client_order_id:
        if state.open_order_id is None or _looks_like_ms_timestamp(state.open_order_id):
            use_client_id = True
    try:
        if use_client_id:
            order_status = execution.get_order_by_client_id(
                symbol, state.open_client_order_id
            )
        else:
            order_status = execution.get_order(symbol, state.open_order_id)
    except Exception as exc:
        if _is_order_not_found(exc):
            return "NOT_FOUND"
        logger.warning("RECONCILE: get_order failed: %s", exc)
        return "SKIP"

    status = order_status.get("status", "UNKNOWN")
    if status in {"FILLED", "CANCELED", "EXPIRED", "REJECTED"}:
        return status
    if status in {"NEW", "PARTIALLY_FILLED"}:
        return status
    return "SKIP"


def _has_open_sell_order(
    execution: ExecutionService, symbol: str, *, exclude_order_id: int | None = None
) -> bool:
    orders = _fetch_open_orders(execution, symbol)
    for order in orders:
        if order.get("side") != "SELL":
            continue
        order_id = order.get("orderId")
        if exclude_order_id is not None and order_id == exclude_order_id:
            continue
        return True
    return False


def _can_place_order(
    logger,
    state: BotState | None,
    execution: ExecutionService,
    settings,
    *,
    allow_existing_order_id: int | None = None,
) -> bool:
    try:
        open_orders = _fetch_open_orders(execution, settings.symbol)
    except Exception as exc:
        logger.warning("Protection: failed to fetch open orders in _can_place_order: %s", exc)
        _log_blocked(logger, state, "OPEN_ORDER_CHECK_FAILED", int(time.time()))
        return False
    if len(open_orders) >= settings.max_open_orders_per_symbol:
        reason = (
            f"open_orders={len(open_orders)} >= MAX_OPEN_ORDERS_PER_SYMBOL="
            f"{settings.max_open_orders_per_symbol}"
        )
        _log_blocked(logger, state, reason, int(time.time()))
        return False
    if allow_existing_order_id is None:
        if open_orders:
            _log_blocked(logger, state, "OPEN_ORDER_EXISTS", int(time.time()))
            return False
        return True
    for order in open_orders:
        if order.get("orderId") != allow_existing_order_id:
            _log_blocked(logger, state, "OPEN_ORDER_EXISTS", int(time.time()))
            return False
    return True


def _fetch_startup_balances(logger, client) -> None:
    try:
        account = client.get_account()
    except Exception as exc:
        logger.warning("Startup balances unavailable: %s", exc)
        return

    balances = account.get("balances", [])
    btc_balance = next(
        (balance for balance in balances if balance.get("asset") == "BTC"),
        None,
    )
    if btc_balance is None:
        logger.info("Startup balance: BTC not found in account balances")
        return

    logger.info(
        "Startup balance: BTC free=%s locked=%s",
        btc_balance.get("free"),
        btc_balance.get("locked"),
    )


def _get_symbol_base_asset(symbol: str) -> str:
    if symbol.endswith("USDC"):
        return symbol[:-4]
    if symbol.endswith("USDT"):
        return symbol[:-4]
    if symbol.endswith("BUSD"):
        return symbol[:-4]
    return symbol[:-3]


def _fetch_base_balance(client, symbol: str) -> float:
    try:
        account = client.get_account()
    except Exception:
        return 0.0
    balances = account.get("balances", [])
    base_asset = _get_symbol_base_asset(symbol)
    for balance in balances:
        if balance.get("asset") == base_asset:
            free = _to_float(balance.get("free"))
            locked = _to_float(balance.get("locked"))
            return free + locked
    return 0.0


def can_mutate_orders(
    state: BotState,
    settings,
    logger,
    *,
    allow_force_exit: bool = False,
) -> bool:
    if allow_force_exit:
        return True
    trades_last_hour = getattr(state, "trades_last_hour", 0)
    if settings.kill_switch:
        logger.info("Protection gate: blocking before order mutation")
        return False
    if state.realized_pnl <= -settings.max_daily_loss_usdt:
        logger.info("Protection gate: blocking before order mutation")
        return False
    if trades_last_hour >= settings.max_trades_per_hour:
        logger.info("Protection gate: blocking before order mutation")
        return False
    return True


def _reconcile_startup_state(
    logger,
    state: BotState,
    execution: ExecutionService,
    symbol: str,
) -> list[dict]:
    try:
        open_orders = execution.get_open_orders(symbol)
    except Exception as exc:
        logger.warning("Startup reconciliation failed to fetch open orders: %s", exc)
        return []

    if not open_orders:
        if state.open_order_id is not None:
            logger.warning(
                "Startup reconciliation: state had open_order_id=%s but Binance has none; resetting",
                state.open_order_id,
            )
            state.open_order_id = None
            state.open_client_order_id = None
            state.open_order_side = None
            state.open_order_created_unix = 0
            logger.warning("Reconcile cleared stale open_order_id")
            _save_state(logger, state)
        return open_orders

    open_order_ids = {order.get("orderId") for order in open_orders}
    if state.open_order_id in open_order_ids:
        return open_orders

    adopted = open_orders[0]
    adopted_order_id = adopted.get("orderId")
    state.open_order_id = int(adopted_order_id) if adopted_order_id is not None else None
    state.open_client_order_id = adopted.get("clientOrderId")
    state.open_order_side = adopted.get("side")
    order_time_ms = adopted.get("time") or adopted.get("updateTime")
    if order_time_ms:
        state.open_order_created_unix = int(int(order_time_ms) / 1000)
    else:
        state.open_order_created_unix = int(time.time())
    logger.warning(
        "Startup reconciliation: adopting Binance open order orderId=%s side=%s",
        state.open_order_id,
        state.open_order_side,
    )
    return open_orders


def _to_float(value: object, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _handle_filled_order(logger, state: BotState, order: dict) -> dict:
    prev_qty = state.position_qty
    executed_qty = _to_float(order.get("executedQty"))
    quote_qty = _to_float(order.get("cummulativeQuoteQty"))
    side = order.get("side") or state.open_order_side or "UNKNOWN"
    fill_price = (quote_qty / executed_qty) if executed_qty > 0 else 0.0
    fills = order.get("fills") or []
    if fills:
        first_price = _to_float(fills[0].get("price"))
        logger.info("INSTANT FILL detail: fills[0].price=%.4f", first_price)
    pnl_delta = 0.0
    opened = False
    closed = False
    if side == "BUY":
        effective_fill_price = fill_price
        if effective_fill_price <= 0:
            order_price = _to_float(order.get("price"))
            if order_price > 0:
                effective_fill_price = order_price
            elif fills:
                fallback_price = _to_float(fills[0].get("price"))
                if fallback_price > 0:
                    effective_fill_price = fallback_price
        new_qty = state.position_qty + executed_qty
        if new_qty > 0:
            state.avg_entry_price = (
                (state.avg_entry_price * state.position_qty)
                + (effective_fill_price * executed_qty)
            ) / new_qty
        state.position_qty = new_qty
        opened = prev_qty == 0 and state.position_qty > 0
        if state.position_open_unix == 0 and state.position_qty > 0:
            state.position_open_unix = int(time.time())
    elif side == "SELL":
        entry_price_for_pnl = state.avg_entry_price if state.avg_entry_price > 0 else fill_price
        pnl_delta = (fill_price - entry_price_for_pnl) * executed_qty
        state.position_qty = max(0.0, state.position_qty - executed_qty)
        if side == "SELL":
            state.realized_pnl += (fill_price - entry_price_for_pnl) * executed_qty
        if state.position_qty == 0:
            state.avg_entry_price = 0.0
            state.position_open_unix = 0
            closed = True
    state.last_fill_price = fill_price
    logger.info(
        "==== FILL side=%s executedQty=%.6f fill_price=%.4f new_position_qty=%.6f avg_entry=%.4f realized_pnl=%.2f ====",
        side,
        executed_qty,
        fill_price,
        state.position_qty,
        state.avg_entry_price,
        state.realized_pnl,
    )
    return {"pnl_delta": pnl_delta, "opened": opened, "closed": closed}


def _adopt_reconciled_buy_fill(
    logger,
    state: BotState,
    order: dict,
    now_unix: int,
) -> bool:
    order_for_fill = dict(order or {})
    order_for_fill["side"] = "BUY"

    executed_qty = _to_float(order_for_fill.get("executedQty"))
    if executed_qty <= 0:
        fallback_qty = _to_float(order_for_fill.get("origQty"))
        if fallback_qty > 0:
            executed_qty = fallback_qty
            order_for_fill["executedQty"] = str(fallback_qty)

    quote_qty = _to_float(order_for_fill.get("cummulativeQuoteQty"))
    if quote_qty <= 0 and executed_qty > 0:
        fills = order_for_fill.get("fills") or []
        derived_quote = 0.0
        derived_qty = 0.0
        for fill in fills:
            fill_price = _to_float(fill.get("price"))
            fill_qty = _to_float(fill.get("qty"))
            if fill_price > 0 and fill_qty > 0:
                derived_quote += fill_price * fill_qty
                derived_qty += fill_qty
        if executed_qty <= 0 and derived_qty > 0:
            executed_qty = derived_qty
            order_for_fill["executedQty"] = str(derived_qty)
        if derived_quote > 0 and executed_qty > 0:
            quote_qty = derived_quote
            order_for_fill["cummulativeQuoteQty"] = str(derived_quote)

    if quote_qty <= 0 and executed_qty > 0:
        avg_price = _to_float(order_for_fill.get("price"))
        if avg_price <= 0:
            fills = order_for_fill.get("fills") or []
            for fill in fills:
                fill_price = _to_float(fill.get("price"))
                if fill_price > 0:
                    avg_price = fill_price
                    break
        if avg_price > 0:
            order_for_fill["cummulativeQuoteQty"] = str(avg_price * executed_qty)

    if executed_qty <= 0:
        logger.warning("RECONCILE BUY FILLED: missing executedQty; cannot adopt position")
        return False

    _handle_filled_order(logger, state, order_for_fill)

    fill_unix = now_unix
    fill_time_ms = (
        order_for_fill.get("transactTime")
        or order_for_fill.get("updateTime")
        or order_for_fill.get("time")
    )
    if fill_time_ms:
        try:
            fill_unix = int(int(fill_time_ms) / 1000)
        except (TypeError, ValueError):
            fill_unix = now_unix
    if state.position_qty > 0:
        state.position_open_unix = fill_unix
    state.last_trade_time_unix = fill_unix
    logger.info(
        "RECONCILE BUY FILLED -> adopted position qty=%.6f avg_entry=%.4f",
        state.position_qty,
        state.avg_entry_price,
    )
    return True


def _update_cycle_stats(stats: dict, fill_info: dict) -> None:
    if fill_info["opened"]:
        stats["cycle_pnl"] = 0.0


def _log_summary_if_due(logger, stats: dict, now_unix: int, last_summary_unix: int) -> int:
    if now_unix - last_summary_unix < 300:
        return last_summary_unix
    cycles_closed = stats["cycles_closed"]
    avg_cycle_pnl = stats["pnl_total"] / cycles_closed if cycles_closed else 0.0
    logger.info(
        "SUMMARY cycles_closed=%s wins=%s losses=%s pnl_total=%.2f avg_cycle_pnl=%.2f",
        cycles_closed,
        stats["wins"],
        stats["losses"],
        stats["pnl_total"],
        avg_cycle_pnl,
    )
    return now_unix


def force_exit_step(
    state: BotState,
    settings,
    filters,
    market_price: float,
    order_status: dict,
    now_unix: int,
) -> dict:
    order_price = _to_float(order_status.get("price"))
    if filters is not None:
        force_qty = filters.round_qty(state.position_qty)
        force_price = filters.round_price(
            market_price * (1 - settings.force_exit_bps / 10000.0)
        )
    else:
        force_qty = state.position_qty
        force_price = market_price * (1 - settings.force_exit_bps / 10000.0)

    order_age = int(time.time()) - state.open_order_created_unix
    if force_price > 0 and order_price > 0:
        deviation_bps = abs(order_price - force_price) / force_price * 10000.0
    else:
        deviation_bps = -1.0
    price_deviation = deviation_bps / 10000.0 if deviation_bps >= 0 else 0.0
    stale_or_deviated = (
        order_price <= 0
        or order_age >= settings.cycle_max_order_age_sec
        or price_deviation >= (settings.force_exit_reprice_dev_bps / 10000.0)
    )
    throttle_active = (now_unix - state.force_exit_last_action_unix) < (
        settings.force_exit_reprice_min_sec
    )
    if force_qty <= 0:
        return {"action": "skip", "reason": "qty_too_small"}
    if throttle_active or not stale_or_deviated:
        return {
            "action": "throttle",
            "order_age": order_age,
            "order_price": order_price,
            "force_price": force_price,
            "deviation_bps": deviation_bps,
            "stale_or_deviated": stale_or_deviated,
            "force_qty": force_qty,
        }
    return {
        "action": "replace",
        "order_age": order_age,
        "order_price": order_price,
        "force_price": force_price,
        "deviation_bps": deviation_bps,
        "stale_or_deviated": stale_or_deviated,
        "force_qty": force_qty,
    }


def _force_close_position(
    logger,
    settings,
    execution: ExecutionService,
    filters,
    state: BotState,
    last_price: float,
    now_unix: int,
) -> None:
    force_exit_cooldown_sec = 15 * 60  # default cooldown after force-exit
    open_orders = _fetch_open_orders(execution, settings.symbol)
    logger.warning(
        "FORCE EXIT: starting cancel+exit; open_order_id=%s open_orders=%d",
        state.open_order_id if state.open_order_id is not None else "none",
        len(open_orders),
    )
    if not can_mutate_orders(state, settings, logger, allow_force_exit=True):
        logger.warning("FORCE EXIT blocked by protection gate")
        state.last_action = "FORCE_EXIT"
        return
    if (
        state.force_exit_last_action_unix > 0
        and (now_unix - state.force_exit_last_action_unix) < 3600
    ):
        state.force_exit_cooldown_until_unix = state.force_exit_last_action_unix + 3600
        logger.warning(
            "ENTRY LOCKOUT: 2nd force-exit within 1h; entries blocked until %s",
            state.force_exit_cooldown_until_unix,
        )
    else:
        state.force_exit_cooldown_until_unix = now_unix + force_exit_cooldown_sec
        logger.warning(
            "ENTRY LOCKOUT: post-force-exit cooldown 15m; entries blocked until %s",
            state.force_exit_cooldown_until_unix,
        )
    state.last_cooldown_log_unix = 0
    state.force_exit_last_action_unix = now_unix
    open_order_ids = {order.get("orderId") for order in open_orders}
    if state.open_order_id is not None and state.open_order_id not in open_order_ids:
        logger.warning(
            "FORCE EXIT: state.open_order_id=%s not found in open orders; clearing",
            state.open_order_id,
        )
        state.open_order_id = None
        state.open_client_order_id = None
        state.open_order_side = None
        state.open_order_created_unix = 0
    if state.open_order_id is not None or open_orders:
        for order in open_orders:
            order_id = order.get("orderId")
            if order_id is None:
                continue
            try:
                execution.cancel_order(settings.symbol, order_id)
                logger.info("FORCE EXIT canceled open order orderId=%s", order_id)
            except Exception as exc:
                logger.warning(
                    "FORCE EXIT cancel failed orderId=%s err=%s",
                    order_id,
                    exc,
                )
        state.open_order_id = None
        state.open_client_order_id = None
        state.open_order_side = None
        state.open_order_created_unix = 0

    close_qty = (
        filters.round_qty(state.position_qty) if (filters is not None) else state.position_qty
    )
    if close_qty <= 0:
        logger.warning(
            "FORCE EXIT skipped: close_qty too small (position_qty=%.6f)",
            state.position_qty,
        )
        state.position_qty = 0.0
        state.avg_entry_price = 0.0
        state.position_open_unix = 0
        return

    try:
        if hasattr(execution, "place_market_sell"):
            order = execution.place_market_sell(settings.symbol, close_qty)
        else:
            close_price = last_price * 0.999
            if settings.cycle_mode and filters is not None:
                close_price = filters.round_price(close_price)
            order = execution.place_limit_sell(settings.symbol, close_qty, close_price)
    except Exception as exc:
        message = str(exc)
        if "formatted_qty=0" in message:
            logger.warning("FORCE EXIT detected phantom position; clearing state: %s", exc)
            state.position_qty = 0.0
            state.avg_entry_price = 0.0
            state.position_open_unix = 0
            state.open_order_id = None
            state.open_client_order_id = None
            state.open_order_side = None
            state.open_order_created_unix = 0
            state.last_action = "FORCE_EXIT_PHANTOM_POSITION_CLEARED"
            _save_state(logger, state)
            return
        raise
    logger.info("Order response: %s", order)
    if _is_filled_order(order):
        fill_info = _handle_filled_order(logger, state, order)
        state.open_order_id = None
        state.open_client_order_id = None
        state.open_order_side = None
        state.open_order_created_unix = 0
        state.last_action = "FORCE_EXIT"
        logger.info("Order FILLED immediately; clearing open_order_id")
        _save_state(logger, state)
    else:
        state.open_order_id = int(order_id) if (order_id := order.get("orderId")) is not None else None
        state.open_client_order_id = order.get("clientOrderId")
        state.open_order_side = "SELL"
        state.open_order_created_unix = now_unix
        state.last_action = "FORCE_EXIT"
        logger.warning(
            "FORCE EXIT order placed orderId=%s qty=%.6f",
            state.open_order_id,
            close_qty,
        )


def _log_end_of_hour_report(
    logger,
    settings,
    state: BotState,
    stats: dict,
    last_order_status: dict | None,
) -> None:
    runtime_min = (int(time.time()) - state.start_time_unix) / 60.0
    order_id = state.open_order_id if state.open_order_id is not None else "none"
    order_side = state.open_order_side or "none"
    order_price = "n/a"
    order_status = "n/a"
    if last_order_status:
        order_price = last_order_status.get("price", "n/a")
        order_status = last_order_status.get("status", "n/a")
    logger.info("===== 1H REPORT =====")
    logger.info("runtime_min=%.1f", runtime_min)
    logger.info("symbol=%s testnet=%s", settings.symbol, settings.testnet)
    logger.info("realized_pnl=%.2f", state.realized_pnl)
    logger.info(
        "position_qty=%.6f avg_entry=%.4f",
        state.position_qty,
        state.avg_entry_price,
    )
    logger.info(
        "open_order=%s side=%s price=%s status=%s",
        order_id,
        order_side,
        order_price,
        order_status,
    )
    logger.info(
        "cycles_closed=%s wins=%s losses=%s",
        stats["cycles_closed"],
        stats["wins"],
        stats["losses"],
    )
    logger.info("last_cycle_pnl=%.2f", stats["cycle_pnl"])
    logger.info("=====================")


def _should_log(last_log_ts: float, every_sec: int, now_ts: float) -> tuple[bool, float]:
    if last_log_ts <= 0 or (now_ts - last_log_ts) >= every_sec:
        return True, now_ts
    return False, last_log_ts


def _place_tp_sell_after_buy_fill(
    logger,
    settings,
    execution: ExecutionService,
    filters,
    state: BotState,
    stats: dict,
    now_unix: int,
    trade_times: list[int],
) -> None:
    if state.open_order_id is not None or state.position_qty <= 0:
        return
    if not settings.profit_floor:
        return
    if filters is None:
        logger.info("TP ORDER skipped: filters unavailable")
        return
    target_price = state.avg_entry_price * (1 + settings.cycle_target_bps / 10000.0)
    target_price = filters.round_price(target_price)
    qty = filters.round_qty(state.position_qty)
    if qty <= 0:
        logger.info("TP ORDER skipped: qty too small")
        return
    if not filters.validate_notional(target_price, qty):
        logger.info("TP ORDER skipped: notional too small")
        return
    if not _can_place_order(logger, state, execution, settings):
        return
    if not can_mutate_orders(state, settings, logger, allow_force_exit=True):
        return
    order = execution.place_limit_sell(settings.symbol, qty, target_price)
    logger.info("Order response: %s", order)
    fill_info = {"pnl_delta": 0.0, "closed": False}
    if _is_filled_order(order):
        fill_info = _handle_filled_order(logger, state, order)
        _update_cycle_stats(stats, fill_info)
        state.open_order_id = None
        state.open_client_order_id = None
        state.open_order_side = None
        state.open_order_created_unix = 0
        logger.info("Order FILLED immediately; clearing open_order_id")
        _save_state(logger, state)
    else:
        state.open_order_id = int(order_id) if (order_id := order.get("orderId")) is not None else None
        state.open_client_order_id = order.get("clientOrderId")
        state.open_order_side = "SELL"
        state.open_order_created_unix = now_unix
        logger.info(
            "TP ORDER placed after BUY fill orderId=%s price=%.4f qty=%.6f",
            state.open_order_id,
            target_price,
            qty,
        )
    if fill_info["pnl_delta"] != 0.0:
        stats["cycle_pnl"] += fill_info["pnl_delta"]
    if fill_info["closed"]:
        stats["cycles_closed"] += 1
        stats["pnl_total"] += stats["cycle_pnl"]
        if stats["cycle_pnl"] > 0:
            stats["wins"] += 1
        elif stats["cycle_pnl"] < 0:
            stats["losses"] += 1
        stats["cycle_pnl"] = 0.0


def main() -> None:
    parser = argparse.ArgumentParser(description="Binance trading bot")
    parser.add_argument("--once", action="store_true", help="run exactly one loop and exit")
    parser.add_argument("--seconds", type=int, default=0, help="run for N seconds then exit")
    parser.add_argument(
        "--reset-state", action="store_true", help="reset state file before starting"
    )
    args = parser.parse_args()

    load_dotenv()
    logger = get_logger()

    settings = get_settings()

    if not run_preflight(logger):
        raise SystemExit(1)

    state_path = _STATE_PATH.resolve()
    logger.info("State file path: %s", state_path)
    if not state_path.exists():
        logger.info("State file does not exist")
    if args.reset_state:
        if state_path.exists():
            backup_path = state_path.with_name(
                f"{state_path.stem}.bak-{int(time.time())}{state_path.suffix}"
            )
            state_path.rename(backup_path)
            logger.warning("State reset: renamed to %s", backup_path)
        else:
            logger.warning("State reset requested but no state file found")

    missing = []
    if os.getenv("FORCE_EXIT_BPS") is None:
        missing.append("FORCE_EXIT_BPS")
    if os.getenv("HOLD_MAX_MINUTES") is None:
        missing.append("HOLD_MAX_MINUTES")
    if os.getenv("TRADE_QTY") is None:
        missing.append("TRADE_QTY")
    invalid = []
    if settings.force_exit_bps <= 0:
        invalid.append("FORCE_EXIT_BPS")
    if settings.hold_max_minutes <= 0:
        invalid.append("HOLD_MAX_MINUTES")
    if settings.trade_qty <= 0:
        invalid.append("TRADE_QTY")
    if missing or invalid:
        if missing:
            logger.error("Missing required env: %s", ", ".join(missing))
        if invalid:
            logger.error("Invalid required env: %s", ", ".join(invalid))
        raise SystemExit(1)

    logger.info("Binance bot starting")
    logger.info(
        "testnet=%s symbol=%s timeframe=%s dry_run=%s",
        settings.testnet,
        settings.symbol,
        settings.timeframe,
        settings.dry_run,
    )
    logger.info("FORCE_EXIT_BPS=%.2f", settings.force_exit_bps)
    logger.info(
        "Config: trade_qty=%.6f hold_max_minutes=%s max_open_position_minutes=%s "
        "max_trades_per_hour=%s max_open_orders_per_symbol=%s force_exit_reprice_min_sec=%s "
        "force_exit_reprice_dev_bps=%.2f cycle_mode=%s profit_floor=%s use_market_orders_for_cycle=%s "
        "kill_switch=%s",
        settings.trade_qty,
        settings.hold_max_minutes,
        settings.max_open_position_minutes,
        settings.max_trades_per_hour,
        settings.max_open_orders_per_symbol,
        settings.force_exit_reprice_min_sec,
        settings.force_exit_reprice_dev_bps,
        str(settings.cycle_mode).lower(),
        str(settings.profit_floor).lower(),
        str(settings.use_market_orders_for_cycle).lower(),
        str(settings.kill_switch).lower(),
    )
    ready_for_live = (not settings.testnet) and (not settings.dry_run)
    logger.info("READY_FOR_LIVE = %s", str(ready_for_live).lower())

    if settings.manual_test_order:
        logger.info("Manual test order mode enabled")
        client = get_client(settings)
        execution = ExecutionService(client, logger, settings)
        try:
            last_price = get_last_price(client, "BTCUSDT")
            qty = 0.0001
            price = round(last_price * 0.99, 2)
            diff_percent = ((last_price - price) / last_price) * 100 if last_price > 0 else 0.0
            logger.info("Manual test order pricing: last_price=%.4f", last_price)
            logger.info("Manual test order pricing: chosen_limit_price=%.4f", price)
            logger.info("Manual test order pricing: diff_percent=%.4f", diff_percent)
            order = execution.place_limit_buy("BTCUSDT", qty, price)
            _log_manual_order_response(logger, order)
            logger.info(
                "Manual test order accepted: orderId=%s status=%s",
                order.get("orderId"),
                order.get("status"),
            )
        except Exception as exc:
            _log_binance_order_error(logger, exc)

    state = _load_state(logger)
    if not settings.dry_run:
        _clear_invalid_open_order_id(logger, state)
    if state.start_time_unix == 0:
        state.start_time_unix = int(time.time())
        logger.info("State start_time_unix initialized")
    if state.position_qty > 0 and state.position_open_unix == 0:
        state.position_open_unix = int(time.time())
        logger.info("Position open time missing; initialized to now")

    client = get_client(settings)
    execution = ExecutionService(client, logger, settings)
    open_orders = _reconcile_startup_state(logger, state, execution, settings.symbol)
    if state.open_order_id is None and open_orders:
        if len(open_orders) == 1:
            adopted = open_orders[0]
            state.open_order_id = int(adopted_order_id) if (adopted_order_id := adopted.get("orderId")) is not None else None
            state.open_client_order_id = adopted.get("clientOrderId")
            state.open_order_side = adopted.get("side")
            order_time_ms = adopted.get("time") or adopted.get("updateTime")
            if order_time_ms:
                state.open_order_created_unix = int(int(order_time_ms) / 1000)
            else:
                state.open_order_created_unix = int(time.time())
            logger.warning(
                "Startup reconciliation: adopted single open order orderId=%s side=%s",
                state.open_order_id,
                state.open_order_side,
            )
        elif settings.cancel_all_orders_on_start:
            pass
        else:
            for order in open_orders:
                order_id = order.get("orderId")
                if order_id is None:
                    continue
                if can_mutate_orders(state, settings, logger):
                    execution.cancel_order(settings.symbol, order_id)
            state.open_order_id = None
            state.open_client_order_id = None
            state.open_order_side = None
            state.open_order_created_unix = 0
            logger.warning(
                "Startup reconciliation: multiple open orders found; canceled extras"
            )
    if state.open_order_id is not None:
        open_order_ids = {order.get("orderId") for order in open_orders}
        if state.open_order_id not in open_order_ids:
            logger.warning(
                "Startup sanity: open_order_id=%s not found on Binance; resetting",
                state.open_order_id,
            )
            state.open_order_id = None
            state.open_client_order_id = None
            state.open_order_side = None
            state.open_order_created_unix = 0
    base_balance = _fetch_base_balance(client, settings.symbol)
    if base_balance <= 0 and state.position_qty > 0:
        logger.warning(
            "Startup sanity: position_qty=%.6f but no %s balance; resetting position",
            state.position_qty,
            _get_symbol_base_asset(settings.symbol),
        )
        state.position_qty = 0.0
        state.avg_entry_price = 0.0
        state.position_open_unix = 0
    elif base_balance > 0 and state.position_qty == 0:
        state.position_qty = base_balance
        if state.position_open_unix == 0:
            state.position_open_unix = int(time.time())
        state.avg_entry_price = 0.0
        logger.warning(
            "Startup reconciliation: adopted position from balance qty=%.6f; entries blocked",
            base_balance,
        )
    _fetch_startup_balances(logger, client)
    _save_state(logger, state)
    filters = None
    exchange_filters = None
    if settings.cycle_mode or not settings.dry_run:
        try:
            exchange_filters = load_exchange_filters(client, settings.symbol, logger)
        except Exception as exc:
            if settings.cycle_mode:
                raise
            logger.warning("Exchange filters unavailable for execution rounding: %s", exc)
        else:
            try:
                execution.set_symbol_filters(
                    exchange_filters.tick_size, exchange_filters.step_size
                )
            except Exception as exc:
                logger.warning("Could not set symbol filters on execution: %s", exc)
    if exchange_filters is not None:
        filters = exchange_filters
        if not open_orders:
            open_orders = execution.get_open_orders(settings.symbol)
        if settings.cancel_all_orders_on_start:
            canceled = 0
            for order in open_orders:
                order_id = order.get("orderId")
                if order_id is None:
                    continue
                if can_mutate_orders(state, settings, logger):
                    execution.cancel_order(settings.symbol, order_id)
                else:
                    continue
                canceled += 1
            logger.info("Canceled %s open orders on start", canceled)
            state.open_order_id = None
            state.open_client_order_id = None
            state.open_order_side = None
            state.open_order_created_unix = 0
        elif len(open_orders) > 1:
            logger.warning(
                "Multiple open orders on account (%s). Continuing with state.open_order_id only.",
                len(open_orders),
            )
    if settings.testnet:
        _log_testnet_open_orders(logger, execution, settings.symbol)
    risk = RiskManager(max_order_usdt=25.0, logger=logger)

    trade_times: list[int] = []
    stats = {"cycles_closed": 0, "wins": 0, "losses": 0, "pnl_total": 0.0, "cycle_pnl": 0.0}
    last_summary_unix = 0
    last_order_status: dict | None = None
    last_dry_run_skip_log_unix = 0
    status_log_interval_sec = max(1, settings.status_log_interval_sec)
    cooldown_status_log_interval_sec = max(1, settings.cooldown_status_log_interval_sec)
    kill_switch_log_interval_sec = 60
    last_status_log_ts = 0.0
    last_cooldown_log_ts = 0.0
    last_kill_switch_log_ts = 0.0
    main_loop_sleep_sec = 1
    stop_event = threading.Event()

    def _log_dry_run_skip(now_unix: int) -> None:
        nonlocal last_dry_run_skip_log_unix
        if (now_unix - last_dry_run_skip_log_unix) >= 30:
            logger.info(
                "DRY_RUN: skipping order placement because open_order_id=%s",
                state.open_order_id,
            )
            last_dry_run_skip_log_unix = now_unix

    def _request_stop(*_args) -> None:
        stop_event.set()

    def _log_cooldown_if_due(now_unix: int, now_ts: float) -> None:
        nonlocal last_cooldown_log_ts
        if now_unix >= state.force_exit_cooldown_until_unix:
            return
        should_log, last_cooldown_log_ts = _should_log(
            last_cooldown_log_ts,
            cooldown_status_log_interval_sec,
            now_ts,
        )
        if should_log:
            remaining_sec = max(0, state.force_exit_cooldown_until_unix - now_unix)
            logger.warning(
                "ENTRY BLOCKED: cooldown active (until=%s, remaining_sec=%s)",
                state.force_exit_cooldown_until_unix,
                remaining_sec,
            )

    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)

    cooldown_active_prev = False
    now_unix = int(time.time())
    if now_unix < state.force_exit_cooldown_until_unix:
        cooldown_active_prev = True
        _log_cooldown_if_due(now_unix, time.time())

    start_time = int(time.time())
    shutdown_logged = False
    try:
        while not stop_event.is_set():
            try:
                open_order_id_before = state.open_order_id
                now_ts = time.time()
                now_unix = int(now_ts)
                cooldown_active = now_unix < state.force_exit_cooldown_until_unix
                if cooldown_active_prev and not cooldown_active:
                    logger.info("COOLDOWN ENDED: entries allowed")
                    last_cooldown_log_ts = 0.0
                cooldown_active_prev = cooldown_active
                if cooldown_active:
                    _log_cooldown_if_due(now_unix, now_ts)
                if args.seconds > 0 and (now_unix - start_time) >= args.seconds:
                    stop_event.set()
                    continue
                if not settings.dry_run:
                    _clear_invalid_open_order_id(logger, state)

                reconcile_status = reconcile_open_order(
                    logger, state, execution, settings.symbol
                )
                if reconcile_status in {
                    "FILLED",
                    "CANCELED",
                    "EXPIRED",
                    "REJECTED",
                    "NOT_FOUND",
                }:
                    if reconcile_status == "FILLED":
                        reconciled_order = None
                        try:
                            if (
                                state.open_order_id is not None
                                and not _looks_like_ms_timestamp(state.open_order_id)
                            ):
                                reconciled_order = execution.get_order(
                                    settings.symbol,
                                    state.open_order_id,
                                )
                            elif state.open_client_order_id:
                                reconciled_order = execution.get_order_by_client_id(
                                    settings.symbol,
                                    state.open_client_order_id,
                                )
                        except Exception as exc:
                            logger.warning(
                                "RECONCILE: failed to fetch FILLED order details: %s",
                                exc,
                            )

                        if reconciled_order is not None:
                            reconciled_side = (
                                reconciled_order.get("side") or state.open_order_side or ""
                            ).upper()
                            if reconciled_side == "BUY":
                                _adopt_reconciled_buy_fill(
                                    logger,
                                    state,
                                    reconciled_order,
                                    now_unix,
                                )
                            elif reconciled_side == "SELL":
                                _handle_filled_order(logger, state, reconciled_order)
                                trade_times.append(now_unix)
                    logger.info(
                        "RECONCILE: clearing open order because status=%s",
                        reconcile_status,
                    )
                    state.open_order_id = None
                    state.open_client_order_id = None
                    state.open_order_side = None
                    state.open_order_created_unix = 0
                    state.last_action = "ORDER_CLEARED"
                trade_times = [t for t in trade_times if (now_unix - t) < 3600]
                trades_last_hour = len(trade_times)
                state.trades_last_hour = trades_last_hour
                try:
                    last_price = get_last_price(client, settings.symbol)
                    candles = get_klines(
                        client,
                        settings.symbol,
                        interval=settings.timeframe,
                        limit=200,
                    )
                except Exception as exc:
                    logger.warning(
                        "Protection: failed to fetch market data for symbol=%s: %s",
                        settings.symbol,
                        exc,
                    )
                    _log_blocked(
                        logger,
                        state,
                        "MARKET_DATA_FETCH_FAILED",
                        now_unix,
                    )
                    state.last_action = "BLOCKED_BY_PROTECTION"
                    continue

                state.last_price = last_price

                if settings.cycle_mode:
                    trade_signal = {"signal": "CYCLE", "reason": "cycle mode enabled"}
                else:
                    trade_signal = generate_signal(client, settings.symbol, candles=candles)
                logger.debug(
                    "Signal: %s reason=%s",
                    trade_signal.get("signal", "n/a"),
                    trade_signal.get("reason", "n/a"),
                )
                debug_reason = trade_signal.get("debug_reason")
                debug_flags = trade_signal.get("debug_flags")
                if debug_reason is not None or debug_flags is not None:
                    logger.info(
                        "STRATEGY DEBUG signal=%s debug_reason=%s flags=%s",
                        trade_signal.get("signal", "n/a"),
                        debug_reason if debug_reason is not None else "n/a",
                        debug_flags if debug_flags is not None else {},
                    )
                state.last_signal = trade_signal.get("signal", "")
                state.last_action = ""
                logger.debug(
                    "Position: qty=%.6f avg_entry=%.4f realized_pnl=%.2f",
                    state.position_qty,
                    state.avg_entry_price,
                    state.realized_pnl,
                )

                force_exit_active = False
                force_exit_due = (
                    state.position_qty > 0
                    and state.position_open_unix > 0
                    and (now_unix - state.position_open_unix)
                    > (settings.hold_max_minutes * 60)
                )
                force_exit_reason = (
                    "HOLD_MAX_MINUTES exceeded" if force_exit_due else "n/a"
                )
                if state.open_order_id is not None:
                    try:
                        order_status = execution.get_order(settings.symbol, state.open_order_id)
                    except Exception as exc:
                        logger.warning(
                            "Protection: failed to fetch order status for open_order_id=%s: %s",
                            state.open_order_id,
                            exc,
                        )
                        _log_blocked(
                            logger,
                            state,
                            "ORDER_STATUS_CHECK_FAILED",
                            now_unix,
                        )
                        state.last_action = "BLOCKED_BY_PROTECTION"
                        continue
                    last_order_status = order_status
                    status = order_status.get("status", "UNKNOWN")
                    executed_qty = _to_float(order_status.get("executedQty"))
                    logger.debug(
                        "Order: orderId=%s status=%s executedQty=%.6f",
                        state.open_order_id,
                        status,
                        executed_qty,
                    )
                    if status in {"NEW", "PARTIALLY_FILLED"}:
                        target_price = None
                        if settings.cycle_mode and state.position_qty > 0:
                            target_price = state.avg_entry_price * (
                                1 + settings.cycle_target_bps / 10000.0
                            )
                            if filters is not None:
                                target_price = filters.round_price(target_price)
                        if force_exit_due:
                            force_exit_active = True
                            if settings.dry_run and state.open_order_id is not None:
                                _log_dry_run_skip(now_unix)
                                state.last_action = "DRY_RUN_SKIP_OPEN_ORDER"
                            else:
                                _force_close_position(
                                    logger,
                                    settings,
                                    execution,
                                    filters,
                                    state,
                                    last_price,
                                    now_unix,
                                )
                                state.last_action = "FORCE_EXIT"
                            continue
                        if not force_exit_active:
                            order_age = int(time.time()) - state.open_order_created_unix
                            order_side = order_status.get("side") or state.open_order_side or "UNKNOWN"
                            order_price = _to_float(order_status.get("price"))
                            if (
                                settings.profit_floor
                                and order_side == "SELL"
                                and state.position_qty > 0
                                and filters is not None
                                and abs(
                                    order_price
                                    - filters.round_price(
                                        state.avg_entry_price
                                        * (1 + settings.cycle_target_bps / 10000.0)
                                    )
                                ) < 1e-8
                            ):
                                state.last_action = "WAIT_TP_FILL"
                            elif order_age > settings.cycle_max_order_age_sec:
                                if settings.dry_run and state.open_order_id is not None:
                                    _log_dry_run_skip(now_unix)
                                    state.last_action = "DRY_RUN_SKIP_OPEN_ORDER"
                                elif not can_mutate_orders(state, settings, logger):
                                    state.last_action = "PROTECTION_BLOCKED"
                                else:
                                    execution.cancel_order(settings.symbol, state.open_order_id)
                                    logger.info("STALE ORDER -> canceled")
                                    side = order_side
                                    orig_qty = _to_float(order_status.get("origQty"))
                                    qty = (
                                        filters.round_qty(orig_qty)
                                        if (settings.cycle_mode and filters is not None)
                                        else orig_qty
                                    )
                                    if qty <= 0:
                                        state.open_order_id = None
                                        state.open_client_order_id = None
                                        state.open_order_side = None
                                        state.open_order_created_unix = 0
                                    else:
                                        if side == "BUY":
                                            state.open_order_id = None
                                            state.open_client_order_id = None
                                            state.open_order_side = None
                                            state.open_order_created_unix = 0
                                            _save_state(logger, state)
                                            continue
                                        if side == "BUY":
                                            new_price = last_price * (1 + settings.entry_bps / 10000.0)
                                        else:
                                            new_price = target_price if target_price is not None else last_price * (1 - settings.exit_bps / 10000.0)
                                        if settings.cycle_mode and filters is not None:
                                            new_price = filters.round_price(new_price)
                                        if settings.cycle_mode and filters is not None:
                                            if not filters.validate_notional(new_price, qty):
                                                state.open_order_id = None
                                                state.open_client_order_id = None
                                                state.open_order_side = None
                                                state.open_order_created_unix = 0
                                                logger.info(
                                                    "REPRICE: notional too small, cleared open order"
                                                )
                                            elif not can_mutate_orders(state, settings, logger):
                                                state.last_action = "PROTECTION_BLOCKED"
                                            else:
                                                if side == "BUY":
                                                    if not _can_place_order(
                                                        logger, state, execution, settings
                                                    ):
                                                        state.last_action = "PROTECTION_BLOCKED"
                                                        continue
                                                    order = execution.place_limit_buy(
                                                        settings.symbol,
                                                        qty,
                                                        new_price,
                                                    )
                                                else:
                                                    if settings.profit_floor and target_price is not None:
                                                        new_price = max(new_price, target_price)
                                                    if not _can_place_order(
                                                        logger, state, execution, settings
                                                    ):
                                                        state.last_action = "WAIT_TP_FILL"
                                                        continue
                                                    order = execution.place_limit_sell(
                                                        settings.symbol,
                                                        qty,
                                                        new_price,
                                                    )
                                                state.open_order_id = int(order_id) if (order_id := order.get("orderId")) is not None else None
                                                state.open_client_order_id = order.get("clientOrderId")
                                                state.open_order_side = side
                                                state.open_order_created_unix = int(time.time())
                                                logger.info(
                                                    "REPRICE: canceled old and placed new order orderId=%s side=%s price=%.4f qty=%.6f",
                                                    state.open_order_id,
                                                    side,
                                                    new_price,
                                                    qty,
                                                )
                                        elif not can_mutate_orders(state, settings, logger):
                                            state.last_action = "PROTECTION_BLOCKED"
                                        else:
                                            if side == "BUY":
                                                if not _can_place_order(
                                                    logger, state, execution, settings
                                                ):
                                                    state.last_action = "PROTECTION_BLOCKED"
                                                    continue
                                                order = execution.place_limit_buy(
                                                    settings.symbol,
                                                    qty,
                                                    new_price,
                                                )
                                            else:
                                                if settings.profit_floor and target_price is not None:
                                                    new_price = max(new_price, target_price)
                                                if not _can_place_order(
                                                    logger, state, execution, settings
                                                ):
                                                    state.last_action = "WAIT_TP_FILL"
                                                    continue
                                                order = execution.place_limit_sell(
                                                    settings.symbol,
                                                    qty,
                                                    new_price,
                                                )
                                            state.open_order_id = int(order_id) if (order_id := order.get("orderId")) is not None else None
                                            state.open_client_order_id = order.get("clientOrderId")
                                            state.open_order_side = side
                                            state.open_order_created_unix = int(time.time())
                                            logger.info(
                                                "REPRICE: canceled old and placed new order orderId=%s side=%s price=%.4f qty=%.6f",
                                                state.open_order_id,
                                                side,
                                                new_price,
                                                qty,
                                            )
                            else:
                                state.last_action = "WAIT_TP_FILL"
                    if status == "FILLED":
                        fill_info = _handle_filled_order(logger, state, order_status)
                        _update_cycle_stats(stats, fill_info)
                        if (order_status.get("side") or "").upper() == "SELL":
                            trade_times.append(now_unix)
                    if status in {"FILLED", "CANCELED", "REJECTED", "EXPIRED"}:
                        state.open_order_id = None
                        state.open_client_order_id = None
                        state.open_order_side = None
                        state.open_order_created_unix = 0
                        if (
                            status == "FILLED"
                            and order_status.get("side") == "BUY"
                            and not force_exit_active
                        ):
                            _place_tp_sell_after_buy_fill(
                                logger,
                                settings,
                                execution,
                                filters,
                                state,
                                stats,
                                now_unix,
                                trade_times,
                            )
                else:
                    logger.debug("Order: No open order")
                if force_exit_due and state.position_qty > 0:
                    force_exit_active = True
                    if settings.dry_run and state.open_order_id is not None:
                        _log_dry_run_skip(now_unix)
                        state.last_action = "DRY_RUN_SKIP_OPEN_ORDER"
                    else:
                        _force_close_position(
                            logger,
                            settings,
                            execution,
                            filters,
                            state,
                            last_price,
                            now_unix,
                        )
                        state.last_action = "FORCE_EXIT"
                    continue

                runtime_sec = now_unix - state.start_time_unix
                if runtime_sec >= 3600 and not state.report_printed:
                    _log_end_of_hour_report(
                        logger,
                        settings,
                        state,
                        stats,
                        last_order_status,
                    )
                    state.report_printed = True
                    _save_state(logger, state)
                trades_last_hour = len(trade_times)
                block_new_trades = False
                if settings.kill_switch:
                    should_log_kill_switch, last_kill_switch_log_ts = _should_log(
                        last_kill_switch_log_ts,
                        kill_switch_log_interval_sec,
                        now_ts,
                    )
                    if should_log_kill_switch:
                        logger.warning("KILL SWITCH ENABLED")
                    block_new_trades = True
                if state.realized_pnl <= -settings.max_daily_loss_usdt:
                    logger.warning(
                        "Protection triggered: daily loss %.2f <= -%.2f",
                        state.realized_pnl,
                        settings.max_daily_loss_usdt,
                    )
                    block_new_trades = True
                if trades_last_hour >= settings.max_trades_per_hour:
                    logger.warning(
                        "Protection triggered: trades_last_hour %s >= %s",
                        trades_last_hour,
                        settings.max_trades_per_hour,
                    )
                    block_new_trades = True
                adopted_position = state.position_qty > 0 and state.avg_entry_price <= 0
                block_entries = adopted_position
                if state.position_qty > 0 and state.position_open_unix > 0 and not force_exit_active:
                    open_minutes = (now_unix - state.position_open_unix) / 60.0
                    if open_minutes >= settings.max_open_position_minutes:
                        logger.warning(
                            "Protection triggered: position open %.1f min >= %s last_action=%s open_order_id=%s",
                            open_minutes,
                            settings.max_open_position_minutes,
                            state.last_action or "n/a",
                            state.open_order_id if state.open_order_id is not None else "none",
                        )
                        if settings.dry_run and state.open_order_id is not None:
                            _log_dry_run_skip(now_unix)
                            state.last_action = "DRY_RUN_SKIP_OPEN_ORDER"
                        else:
                            _force_close_position(
                                logger,
                                settings,
                                execution,
                                filters,
                                state,
                                last_price,
                                now_unix,
                            )
                        block_new_trades = True
                if force_exit_active and not state.last_action:
                    state.last_action = "FORCE_EXIT"
                if settings.dry_run and state.open_order_id is not None:
                    _log_dry_run_skip(now_unix)
                    state.last_action = "DRY_RUN_SKIP_OPEN_ORDER"
                elif state.open_order_id is not None and not state.last_action:
                    state.last_action = "WAIT_TP_FILL"
                elif block_new_trades and not force_exit_active:
                    state.last_action = "BLOCKED_BY_PROTECTION"
                elif force_exit_active:
                    logger.info("FORCE EXIT active: skipping new orders")
                elif settings.cycle_mode and not force_exit_active:
                    if filters is None:
                        state.last_action = "CYCLE_MODE_UNAVAILABLE"
                    elif state.position_qty == 0:
                        if now_unix < state.force_exit_cooldown_until_unix:
                            _log_cooldown_if_due(now_unix, now_ts)
                            state.last_action = "FORCE_EXIT_COOLDOWN"
                        elif block_entries:
                            state.last_action = "ADOPTED_POSITION_BLOCKED"
                        else:
                            qty = filters.round_qty(settings.trade_qty)
                            if qty <= 0:
                                state.last_action = "BLOCKED"
                            else:
                                if settings.use_market_orders_for_cycle:
                                    price_for_checks = last_price
                                    if not _can_place_order(logger, state, execution, settings):
                                        if state.last_action != "BLOCKED":
                                            state.last_action = "BLOCKED"
                                        continue
                                    ok, reason = risk.validate_order(
                                        side="BUY",
                                        price=price_for_checks,
                                        qty=qty,
                                        position_value=state.position_qty * last_price,
                                        daily_pnl=state.realized_pnl,
                                    )
                                    allowed = ok and filters.validate_notional(price_for_checks, qty)
                                    if settings.kill_switch:
                                        allowed = False
                                        reason = "KILL_SWITCH"
                                    if allowed:
                                        if can_mutate_orders(state, settings, logger):
                                            order = execution.place_market_buy(settings.symbol, qty)
                                        else:
                                            order = {}
                                        logger.info("Order response: %s", order)
                                        if _is_filled_order(order):
                                            trade_times.append(now_unix)
                                            fill_info = _handle_filled_order(logger, state, order)
                                            _update_cycle_stats(stats, fill_info)
                                            state.open_order_id = None
                                            state.open_client_order_id = None
                                            state.open_order_side = None
                                            state.open_order_created_unix = 0
                                            logger.info("Order FILLED immediately; clearing open_order_id")
                                            _save_state(logger, state)
                                            _place_tp_sell_after_buy_fill(
                                                logger,
                                                settings,
                                                execution,
                                                filters,
                                                state,
                                                stats,
                                                now_unix,
                                                trade_times,
                                            )
                                        else:
                                            state.open_order_id = int(order_id) if (order_id := order.get("orderId")) is not None else None
                                            state.open_client_order_id = order.get("clientOrderId")
                                            state.open_order_side = "BUY"
                                            state.open_order_created_unix = now_unix
                                            trade_times.append(now_unix)
                                            state.last_action = (
                                                f"cycle BUY orderId={state.open_order_id} qty={qty:.6f}"
                                            )
                                            logger.info(
                                                "CYCLE ACTION: placed BUY order orderId=%s qty=%.6f",
                                                state.open_order_id,
                                                qty,
                                            )
                                    else:
                                        _log_blocked(logger, state, reason, now_unix)
                                        state.last_action = "BLOCKED"
                                else:
                                    limit_price = last_price * (1 + settings.entry_bps / 10000.0)
                                    limit_price = filters.round_price(limit_price)
                                    if not _can_place_order(logger, state, execution, settings):
                                        state.last_action = "BLOCKED"
                                        continue
                                    ok, reason = risk.validate_order(
                                        side="BUY",
                                        price=limit_price,
                                        qty=qty,
                                        position_value=state.position_qty * last_price,
                                        daily_pnl=state.realized_pnl,
                                    )
                                    allowed = ok and filters.validate_notional(limit_price, qty)
                                    if settings.kill_switch:
                                        allowed = False
                                        reason = "KILL_SWITCH"
                                    if allowed:
                                        if can_mutate_orders(state, settings, logger):
                                            order = execution.place_limit_buy(
                                                settings.symbol,
                                                qty,
                                                limit_price,
                                            )
                                        else:
                                            order = {}
                                        logger.info("Order response: %s", order)
                                        if _is_filled_order(order):
                                            trade_times.append(now_unix)
                                            fill_info = _handle_filled_order(logger, state, order)
                                            _update_cycle_stats(stats, fill_info)
                                            state.open_order_id = None
                                            state.open_client_order_id = None
                                            state.open_order_side = None
                                            state.open_order_created_unix = 0
                                            logger.info("Order FILLED immediately; clearing open_order_id")
                                            _save_state(logger, state)
                                        else:
                                            state.open_order_id = int(order_id) if (order_id := order.get("orderId")) is not None else None
                                            state.open_client_order_id = order.get("clientOrderId")
                                            state.open_order_side = "BUY"
                                            state.open_order_created_unix = now_unix
                                            trade_times.append(now_unix)
                                            state.last_action = (
                                                f"cycle BUY orderId={state.open_order_id} qty={qty:.6f} "
                                                f"price={limit_price:.4f}"
                                            )
                                            logger.info(
                                                "CYCLE ACTION: placed BUY order orderId=%s qty=%.6f price=%.4f",
                                                state.open_order_id,
                                                qty,
                                                limit_price,
                                            )
                                    else:
                                        _log_blocked(logger, state, reason, now_unix)
                                        state.last_action = "BLOCKED"
                    else:
                        target_price = state.avg_entry_price * (1 + settings.cycle_target_bps / 10000.0)
                        qty = filters.round_qty(state.position_qty)
                        if qty <= 0:
                            state.last_action = "BLOCKED"
                        else:
                            if state.open_order_id is not None:
                                state.last_action = "WAIT_TP_FILL"
                                continue
                            target_price = filters.round_price(target_price)
                            if not _can_place_order(logger, state, execution, settings):
                                state.last_action = "WAIT_TP_FILL"
                                continue
                            ok, reason = risk.validate_order(
                                side="SELL",
                                price=target_price,
                                qty=qty,
                                position_value=state.position_qty * last_price,
                                daily_pnl=state.realized_pnl,
                            )
                            allowed = ok and filters.validate_notional(target_price, qty)
                            if settings.kill_switch:
                                allowed = False
                                reason = "KILL_SWITCH"
                            if allowed:
                                if can_mutate_orders(state, settings, logger, allow_force_exit=True):
                                    order = execution.place_limit_sell(
                                        settings.symbol,
                                        qty,
                                        target_price,
                                    )
                                else:
                                    order = {}
                                logger.info("Order response: %s", order)
                                if _is_filled_order(order):
                                    fill_info = _handle_filled_order(logger, state, order)
                                    _update_cycle_stats(stats, fill_info)
                                    state.open_order_id = None
                                    state.open_client_order_id = None
                                    state.open_order_side = None
                                    state.open_order_created_unix = 0
                                    logger.info("Order FILLED immediately; clearing open_order_id")
                                    _save_state(logger, state)
                                else:
                                    state.open_order_id = int(order_id) if (order_id := order.get("orderId")) is not None else None
                                    state.open_client_order_id = order.get("clientOrderId")
                                    state.open_order_side = "SELL"
                                    state.open_order_created_unix = now_unix
                                    logger.info(
                                        "TP ORDER placed orderId=%s price=%.4f qty=%.6f",
                                        state.open_order_id,
                                        target_price,
                                        qty,
                                    )
                                    state.last_action = "WAIT_TP_FILL"
                            else:
                                _log_blocked(logger, state, reason, now_unix)
                                state.last_action = "BLOCKED"
                elif (
                    state.position_qty == 0
                    and state.open_order_id is None
                    and (now_unix - state.last_trade_time_unix) < settings.cooldown_seconds
                ):
                    state.last_action = "COOLDOWN"
                    signal_value = str(trade_signal.get("signal", "STAND_ASIDE")).upper()
                    if (
                        now_unix >= state.force_exit_cooldown_until_unix
                        and signal_value in {"HOLD", "STAND_ASIDE"}
                    ):
                        state.last_action = "STAND_ASIDE"
                else:
                    signal_value = str(trade_signal.get("signal", "STAND_ASIDE")).upper()
                    if state.position_qty == 0 and signal_value in {"HOLD", "SELL"}:
                        signal_value = "STAND_ASIDE"
                    if state.position_qty == 0:
                        if signal_value == "BUY":
                            if now_unix < state.force_exit_cooldown_until_unix:
                                _log_cooldown_if_due(now_unix, now_ts)
                                state.last_action = "FORCE_EXIT_COOLDOWN"
                            elif block_entries:
                                state.last_action = "ADOPTED_POSITION_BLOCKED"
                            else:
                                limit_price = last_price * (1 + settings.entry_bps / 10000.0)
                                qty = settings.trade_qty
                                if not _can_place_order(logger, state, execution, settings):
                                    state.last_action = "BLOCKED"
                                    continue
                                ok, reason = risk.validate_order(
                                    side="BUY",
                                    price=limit_price,
                                    qty=qty,
                                    position_value=state.position_qty * last_price,
                                    daily_pnl=state.realized_pnl,
                                )
                                if ok and qty > 0:
                                    if can_mutate_orders(state, settings, logger):
                                        order = execution.place_limit_buy(
                                            settings.symbol,
                                            qty,
                                            limit_price,
                                        )
                                    else:
                                        order = {}
                                    logger.info("Order response: %s", order)
                                    if _is_filled_order(order):
                                        trade_times.append(now_unix)
                                        fill_info = _handle_filled_order(logger, state, order)
                                        _update_cycle_stats(stats, fill_info)
                                        state.open_order_id = None
                                        state.open_client_order_id = None
                                        state.open_order_side = None
                                        state.open_order_created_unix = 0
                                        logger.info("Order FILLED immediately; clearing open_order_id")
                                        _save_state(logger, state)
                                        _place_tp_sell_after_buy_fill(
                                            logger,
                                            settings,
                                            execution,
                                            filters,
                                            state,
                                            stats,
                                            now_unix,
                                            trade_times,
                                        )
                                    else:
                                        state.open_order_id = int(order_id) if (order_id := order.get("orderId")) is not None else None
                                        state.open_client_order_id = order.get("clientOrderId")
                                        state.open_order_side = "BUY"
                                        state.last_action = (
                                            f"placed BUY orderId={state.open_order_id} qty={qty:.6f} "
                                            f"price={limit_price:.4f}"
                                        )
                                        state.last_trade_time_unix = now_unix
                                        state.open_order_created_unix = now_unix
                                        trade_times.append(now_unix)
                                else:
                                    _log_blocked(logger, state, reason, now_unix)
                                    state.last_action = "BLOCKED"
                        else:
                            state.last_action = (
                                signal_value
                                if signal_value in {"HOLD", "SELL", "STAND_ASIDE"}
                                else "STAND_ASIDE"
                            )
                    else:
                        if signal_value == "SELL":
                            if adopted_position:
                                state.last_action = "ADOPTED_POSITION_BLOCKED"
                                continue
                            limit_price = last_price * 1.001
                            qty = state.position_qty
                            if not _can_place_order(logger, state, execution, settings):
                                state.last_action = "WAIT_TP_FILL"
                                continue
                            ok, reason = risk.validate_order(
                                side="SELL",
                                price=limit_price,
                                qty=qty,
                                position_value=state.position_qty * last_price,
                                daily_pnl=state.realized_pnl,
                            )
                            if ok and qty > 0:
                                if can_mutate_orders(state, settings, logger, allow_force_exit=True):
                                    order = execution.place_limit_sell(
                                        settings.symbol,
                                        qty,
                                        limit_price,
                                    )
                                else:
                                    order = {}
                                logger.info("Order response: %s", order)
                                if _is_filled_order(order):
                                    fill_info = _handle_filled_order(logger, state, order)
                                    _update_cycle_stats(stats, fill_info)
                                    state.open_order_id = None
                                    state.open_client_order_id = None
                                    state.open_order_side = None
                                    state.open_order_created_unix = 0
                                    logger.info("Order FILLED immediately; clearing open_order_id")
                                    _save_state(logger, state)
                                else:
                                    state.open_order_id = int(order_id) if (order_id := order.get("orderId")) is not None else None
                                    state.open_client_order_id = order.get("clientOrderId")
                                    state.open_order_side = "SELL"
                                    state.last_action = (
                                        f"placed SELL orderId={state.open_order_id} qty={qty:.6f} "
                                        f"price={limit_price:.4f}"
                                    )
                                    state.last_trade_time_unix = now_unix
                                    state.open_order_created_unix = now_unix
                            else:
                                _log_blocked(logger, state, reason, now_unix)
                                state.last_action = "BLOCKED"
                        elif signal_value == "HOLD":
                            state.last_action = "HOLD"
                        else:
                            state.last_action = "STAND_ASIDE"

                open_order_id_after = state.open_order_id
                if open_order_id_after == open_order_id_before:
                    open_order_id_reason = "no_change"
                elif open_order_id_after is None:
                    open_order_id_reason = "cleared"
                else:
                    open_order_id_reason = "placed_order"
                logger.debug(
                    "open_order_id(before)=%s open_order_id(after)=%s reason=%s",
                    open_order_id_before if open_order_id_before is not None else "none",
                    open_order_id_after if open_order_id_after is not None else "none",
                    open_order_id_reason,
                )
                last_summary_unix = _log_summary_if_due(
                    logger, stats, now_unix, last_summary_unix
                )
                if args.once:
                    stop_event.set()
                if stop_event.is_set():
                    continue
                _save_state(logger, state)
                is_cooldown_status = cooldown_active or state.last_action in {
                    "COOLDOWN",
                    "FORCE_EXIT_COOLDOWN",
                    "BLOCKED_BY_PROTECTION",
                }
                if is_cooldown_status:
                    should_log_status, last_cooldown_log_ts = _should_log(
                        last_cooldown_log_ts,
                        cooldown_status_log_interval_sec,
                        now_ts,
                    )
                else:
                    should_log_status, last_status_log_ts = _should_log(
                        last_status_log_ts,
                        status_log_interval_sec,
                        now_ts,
                    )
                if should_log_status:
                    logger.info(
                        "Cycle state: position_qty=%.6f avg_entry=%.4f open_order_id=%s open_order_side=%s last_action=%s",
                        state.position_qty,
                        state.avg_entry_price,
                        state.open_order_id if state.open_order_id is not None else "none",
                        state.open_order_side or "none",
                        state.last_action or "n/a",
                    )
                    if state.position_open_unix > 0:
                        open_minutes = (now_unix - state.position_open_unix) / 60.0
                        logger.info("Position open minutes: %.1f", open_minutes)
                    logger.info(
                        "force_exit_active=%s reason=%s open_order_id=%s",
                        str(force_exit_active).lower(),
                        force_exit_reason,
                        state.open_order_id if state.open_order_id is not None else "none",
                    )
                    cooldown_remaining = max(
                        0,
                        state.force_exit_cooldown_until_unix - now_unix,
                    )
                    logger.info(
                        "HEARTBEAT state=%s price=%.2f pos_qty=%.6f open_order=%s cooldown_remaining=%s",
                        state.last_action or "n/a",
                        last_price,
                        state.position_qty,
                        state.open_order_id if state.open_order_id is not None else "none",
                        cooldown_remaining,
                    )
                    logger.info("Action: %s", state.last_action or "n/a")
                    logger.info("State: %s", state_summary(state))
                    logger.info(
                        "DASH price=%.4f pos=%.6f@%.4f pnl=%.2f open=%s action=%s target=%.4f open_min=%.1f",
                        state.last_price or 0.0,
                        state.position_qty,
                        state.avg_entry_price,
                        state.realized_pnl,
                        state.open_order_id if state.open_order_id is not None else "none",
                        state.last_action or "n/a",
                        state.avg_entry_price * (1 + settings.cycle_target_bps / 10000.0)
                        if state.position_qty > 0
                        else 0.0,
                        (now_unix - state.position_open_unix) / 60.0
                        if state.position_open_unix > 0
                        else 0.0,
                    )
                    if settings.testnet:
                        _log_testnet_open_orders(logger, execution, settings.symbol)
                time.sleep(main_loop_sleep_sec)
            except Exception as exc:
                logger.error("Loop error: %s", exc)
                _save_state(logger, state)
                time.sleep(main_loop_sleep_sec)
    except KeyboardInterrupt:
        stop_event.set()
        if not shutdown_logged:
            logger.info("Shutdown requested, exiting cleanly.")
            shutdown_logged = True
    finally:
        if not shutdown_logged:
            logger.info("Shutdown requested, exiting cleanly.")
            shutdown_logged = True
        _save_state(logger, state)
        logger.info("Shutdown complete")


if __name__ == "__main__":
    main()
