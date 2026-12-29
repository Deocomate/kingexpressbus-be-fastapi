"""When a customer has to be at the pick-up point, as printed on the ticket.

Every ticket, email and page takes the time from here, so they never disagree.
"""

from __future__ import annotations

import unicodedata
from datetime import time

EARLY_MINUTES = 30
# Buses from Hà Nội passing Ninh Bình: the trip time already is the pick-up time.
_ALREADY_PICKUP_FROM = "ninhbinh"
_ALREADY_PICKUP_TO = {"phongnha", "hue", "danang", "hoian"}
# (stop name, departure): minutes, where the owner asked for something else.
_BY_STOP = {("hangthiec", time(22, 0)): 60}


def _key(name: str | None) -> str:
    plain = unicodedata.normalize("NFD", (name or "").replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in plain.lower() if c.isascii() and c.isalnum())


def pickup_time(
    start: time | None, route_from: str | None, route_to: str | None, stop: str | None
) -> time | None:
    if start is None:
        return None
    if _key(route_from) == _ALREADY_PICKUP_FROM and _key(route_to) in _ALREADY_PICKUP_TO:
        return start
    early = next(
        (
            minutes
            for (name, at), minutes in _BY_STOP.items()
            if at == start and name in _key(stop)
        ),
        EARLY_MINUTES,
    )
    total = start.hour * 60 + start.minute - early
    # Just after midnight it would be the day before, which the ticket date cannot show.
    return start if total < 0 else time(total // 60, total % 60)
