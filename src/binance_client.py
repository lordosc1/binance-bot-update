import os

from binance.client import Client

from .config import Settings
from .logger import get_logger
from .time_sync import compute_time_offset_ms, local_ms


def get_client(settings: Settings) -> Client:
    logger = get_logger("binance_client")
    logger.info("Timestamp safety margin: %s ms", settings.timestamp_safety_ms)

    api_key = os.getenv("BINANCE_API_KEY", "")
    api_secret = os.getenv("BINANCE_API_SECRET", "")
    use_testnet = settings.testnet or os.getenv("BINANCE_TESTNET", "").strip().lower() == "true"
    proxy_http = os.getenv("BINANCE_HTTP_PROXY", "").strip()
    proxy_https = os.getenv("BINANCE_HTTPS_PROXY", "").strip()
    use_proxy = bool(proxy_http or proxy_https)

    if not settings.dry_run:
        missing = []
        if not api_key:
            missing.append("BINANCE_API_KEY")
        if not api_secret:
            missing.append("BINANCE_API_SECRET")
        if missing:
            missing_str = ", ".join(missing)
            message = (
                f"Missing required API credentials: {missing_str}. "
                "Set them in your .env file when dry_run is false."
            )
            logger.error(message)
            raise ValueError(message)

    requests_params = None
    proxies = {}
    if proxy_http:
        proxies["http"] = proxy_http
    if proxy_https:
        proxies["https"] = proxy_https
    if proxies:
        requests_params = {"proxies": proxies, "trust_env": False}

    client = Client(
        api_key,
        api_secret,
        requests_params=requests_params,
        testnet=use_testnet,
        ping=False,
    )
    client.session.trust_env = False
    if proxies:
        client.session.proxies = proxies
    else:
        client.session.proxies = {}

    _log_proxy_status(logger, proxies)

    if use_testnet:
        logger.info("Using Binance testnet base URL")
        client.API_URL = "https://testnet.binance.vision/api"
    else:
        logger.info("Using Binance live base URL")
    if not settings.dry_run:
        if not _connectivity_check(client, logger):
            raise SystemExit(1)
        _sync_time_if_needed(client, settings, logger)
    return client


def _sync_time_if_needed(client: Client, settings: Settings, logger) -> None:
    client._time_offset_ms = 0
    client._timestamp_safety_ms = settings.timestamp_safety_ms
    if settings.time_sync_on_start:
        logger.info("Syncing Binance server time on start")
        best_offset = 0
        best_rtt = None
        for attempt in range(1, settings.time_sync_retries + 1):
            t0 = local_ms()
            offset_ms = compute_time_offset_ms(client, logger)
            t1 = local_ms()
            rtt = t1 - t0
            if best_rtt is None or rtt < best_rtt:
                best_rtt = rtt
                best_offset = offset_ms
            logger.info(
                "Time sync attempt %s/%s: rtt=%s offset=%s",
                attempt,
                settings.time_sync_retries,
                rtt,
                offset_ms,
            )
        if best_rtt is not None and best_rtt > settings.time_sync_max_rtt_ms:
            logger.warning(
                "High time sync RTT: %s ms (max %s ms). Using best offset anyway.",
                best_rtt,
                settings.time_sync_max_rtt_ms,
            )
        client._time_offset_ms = best_offset


def _log_proxy_status(logger, proxies: dict) -> None:
    if not proxies:
        logger.info("Proxy disabled (trust_env=false)")
        return
    masked = {key: _mask_proxy_url(value) for key, value in proxies.items()}
    logger.info("Proxy enabled (trust_env=false): %s", masked)


def _mask_proxy_url(url: str) -> str:
    if "://" not in url:
        return "***"
    scheme, rest = url.split("://", 1)
    if "@" in rest:
        rest = rest.split("@", 1)[1]
    return f"{scheme}://{rest}"


def _connectivity_check(client: Client, logger) -> bool:
    try:
        client.ping()
        client.get_server_time()
        info = client.get_symbol_info("BTCUSDT")
        if info is None:
            logger.error("Connectivity check failed: BTCUSDT symbol info missing; verify testnet URL.")
            return False
    except Exception as exc:
        logger.error("Connectivity check failed: %s", exc)
        return False
    return True


def now_ms(client: Client) -> int:
    offset_ms = int(getattr(client, "_time_offset_ms", 0))
    safety_ms = int(getattr(client, "_timestamp_safety_ms", 0))
    return local_ms() + offset_ms - safety_ms
