import logging
import os
import time
from colorama import just_fix_windows_console

_LOG_PATH: str | None = None
_LOG_INITIALIZED = False
just_fix_windows_console()


def _get_log_path() -> str:
    global _LOG_PATH
    if _LOG_PATH is None:
        log_dir = os.path.join(os.getcwd(), "logs")
        os.makedirs(log_dir, exist_ok=True)
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        pid = os.getpid()
        _LOG_PATH = os.path.join(log_dir, f"run_{timestamp}_{pid}.log")
    return _LOG_PATH


class ColorFormatter(logging.Formatter):
    GREEN = "\033[92m"
    RED = "\033[91m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    MAGENTA = "\033[95m"
    RESET = "\033[0m"

    def format(self, record):
        msg = super().format(record)

        if "FORCE EXIT" in msg:
            msg = f"{self.MAGENTA}{msg}{self.RESET}"
        elif "HEARTBEAT" in msg:
            msg = f"{self.BLUE}{msg}{self.RESET}"
        elif "BLOCKED" in msg or "PROTECTION" in msg or "KILL SWITCH" in msg:
            msg = f"{self.YELLOW}{msg}{self.RESET}"
        elif "FILL side=BUY" in msg or "placed BUY order" in msg:
            msg = f"{self.GREEN}{msg}{self.RESET}"
        elif "FILL side=SELL" in msg or "placed SELL order" in msg:
            msg = f"{self.RED}{msg}{self.RESET}"
        elif "STAND_ASIDE" in msg or "HOLD" in msg:
            msg = f"{self.YELLOW}{msg}{self.RESET}"

        return msg


def get_logger(name: str = "bot", level: int = logging.INFO) -> logging.Logger:
    global _LOG_INITIALIZED
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger

    logger.setLevel(level)

    log_path = _get_log_path()

    formatter = logging.Formatter(
        "[%(asctime)s] %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(ColorFormatter(
        "[%(asctime)s] %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))
    console_handler.setLevel(level)
    logger.addHandler(console_handler)

    file_handler = logging.FileHandler(
        log_path,
        encoding="utf-8",
        delay=True,
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(level)
    logger.addHandler(file_handler)

    if not _LOG_INITIALIZED:
        logger.info("Logging to %s", log_path)
        _LOG_INITIALIZED = True

    return logger
