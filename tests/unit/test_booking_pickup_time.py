"""Pick-up time printed on tickets, emails and pages."""

from datetime import time

import pytest

from app.application.booking.pickup_time import pickup_time


@pytest.mark.parametrize(
    ("start", "origin", "destination", "stop", "expected"),
    [
        (time(18, 0), "Hà Nội", "Đà Nẵng", "208 Trần Quang Khải", time(17, 30)),
        (time(11, 0), "Sapa", "Hà Nội", "Đối diện 468 Điện Biên Phủ", time(10, 30)),
        (time(22, 0), "Hà Nội", "Sapa", None, time(21, 30)),  # hotel pickup
        # Asked for by the owner.
        (time(22, 0), "Hà Nội", "Sapa", "19 Hàng Thiếc", time(21, 0)),
        (time(7, 0), "Hà Nội", "Sapa", "19 Hàng Thiếc", time(6, 30)),
        (time(20, 30), "Ninh Bình", "Huế", "Tam Cốc", time(20, 30)),
        (time(20, 30), "Ninh Bình", "Hội An", None, time(20, 30)),
        (time(6, 40), "Ninh Bình", "Hà Nội", "Tam Cốc", time(6, 10)),
        (time(0, 10), "Hà Nội", "Sapa", None, time(0, 10)),
        (None, None, None, None, None),
    ],
)
def test_pickup_time(start, origin, destination, stop, expected) -> None:
    assert pickup_time(start, origin, destination, stop) == expected
