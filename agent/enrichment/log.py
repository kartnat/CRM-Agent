"""Central logging configuration for the enrichment agent.

Console → INFO  (key milestones)
File    → DEBUG (full tool I/O, LLM messages, API payloads)

Call setup_logging() once at startup (run.py and poller.py both do this).
Every other module just does:  logger = logging.getLogger(__name__)
"""

import logging
import os
from pathlib import Path

LOG_DIR  = Path(__file__).resolve().parents[2] / "logs"
LOG_FILE = LOG_DIR / "enrichment.log"

FMT = "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s"
DATE_FMT = "%Y-%m-%d %H:%M:%S"


def setup_logging(level_console: int = logging.INFO, level_file: int = logging.DEBUG) -> None:
    LOG_DIR.mkdir(exist_ok=True)

    root = logging.getLogger()
    if root.handlers:
        return  # already configured

    root.setLevel(logging.DEBUG)

    # Console — INFO by default
    ch = logging.StreamHandler()
    ch.setLevel(level_console)
    ch.setFormatter(logging.Formatter(FMT, DATE_FMT))
    root.addHandler(ch)

    # Rotating file — DEBUG so nothing is lost
    from logging.handlers import RotatingFileHandler
    fh = RotatingFileHandler(LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setLevel(level_file)
    fh.setFormatter(logging.Formatter(FMT, DATE_FMT))
    root.addHandler(fh)

    # Quiet noisy third-party loggers
    for noisy in ("httpx", "httpcore", "openai", "langchain", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
