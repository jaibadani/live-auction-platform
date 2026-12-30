"""What every background process needs: logging and a clean stop."""

import logging
import signal
import threading


def start(name: str) -> threading.Event:
    """Configure logging and return an event that is set on SIGTERM or SIGINT."""
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s {name} %(levelname)s %(message)s")
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    return stop
