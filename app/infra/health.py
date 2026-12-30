"""Is this worker still working, or only still running?

Each main loop reports that it came round. If one has not for a minute, the health check fails
and the process is started again. A loop that waits for work also comes round.
"""

import time

_LIMIT = 60
_beats: dict[str, float] = {}


def beat(loop: str = "main") -> None:
    _beats[loop] = time.monotonic()


def stuck() -> list[str]:
    now = time.monotonic()
    return [loop for loop, last in list(_beats.items()) if now - last > _LIMIT]
