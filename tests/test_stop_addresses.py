"""Stops show a real address instead of their name twice (migration 0027)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from app.infrastructure.mail.mail_formatters import format_pickup_info

_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "migration_0027", _ROOT / "alembic/versions/0027_stop_addresses.py"
)
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)


def test_repeated_name_becomes_the_address() -> None:
    name = "Mr Khanh Travel Agency Ninh Bình"
    assert migration.changes_for(name, name, 20.2, 105.9, None) == {
        "address": "Số 2a đường 27/7, Hoa Lư, Ninh Bình"
    }


def test_missing_coordinates_are_filled() -> None:
    changes = migration.changes_for("Tam Cốc Boat Station", None, None, None, None)
    assert (changes["latitude"], changes["longitude"]) == (20.2163242, 105.9374664)


def test_admin_edits_and_unknown_stops_are_kept() -> None:
    assert migration.changes_for("19 Hàng Thiếc", "Số 19, tầng 1", 21.0, 105.8, None) == {}
    assert migration.changes_for("Điểm mới", None, None, None, None) == {}


def test_tam_coc_agency_is_mikes() -> None:
    changes = migration.changes_for("Travel Agency Tam Cốc", None, None, None, None)
    assert "Mike's" in changes["address"]
    assert (changes["latitude"], changes["longitude"]) == (20.2169487, 105.9446682)
    assert changes["map_url"].endswith("7CHNKdxAHuCrDpgS7")


def test_seed_already_has_the_changes() -> None:
    path = _ROOT / "app/infrastructure/persistence/seed_data/stops.json"
    for s in json.loads(path.read_text(encoding="utf-8")):
        assert not migration.changes_for(
            s["name"], s["address"], s["latitude"], s["longitude"], s["map_url"]
        ), s["name"]


@pytest.mark.parametrize(
    ("name", "address", "expected"),
    [
        ("19 Hàng Thiếc", "19 Hàng Thiếc, Hà Nội", "19 Hàng Thiếc, Hà Nội"),
        ("19 Hàng Thiếc", "19 Hàng Thiếc", "19 Hàng Thiếc"),
        ("Mr Khanh", "Số 2a đường 27/7", "Mr Khanh - Số 2a đường 27/7"),
    ],
)
def test_mail_does_not_repeat_the_name(name, address, expected) -> None:
    info = format_pickup_info(
        pickup_stop_id=1, pickup_name=name, pickup_address=address, hotel_address=None
    )
    assert info == expected
