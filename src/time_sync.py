import time


def local_ms() -> int:
    return int(time.time() * 1000)


def get_server_time_ms(client) -> int:
    response = client.get_server_time()
    return int(response["serverTime"])


def compute_time_offset_ms(client, logger) -> int:
    t0 = local_ms()
    server_ms = get_server_time_ms(client)
    t1 = local_ms()
    mid = (t0 + t1) // 2
    rtt = t1 - t0
    offset_ms = server_ms - mid
    logger.info("Binance time sync: t0=%s t1=%s rtt=%s offset=%s", t0, t1, rtt, offset_ms)
    return offset_ms
