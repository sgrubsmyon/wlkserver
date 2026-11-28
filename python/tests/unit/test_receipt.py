"""Receipt formatting: stored UTC times are shown in the shop's local time."""
import time
from datetime import datetime, timezone

from python.business.receipt import _datetime, _tse_datetime


def _berlin(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()


def test_sale_time_is_shown_in_local_time(monkeypatch):
    _berlin(monkeypatch)
    try:
        value = datetime(2026, 11, 28, 21, 19, 5, tzinfo=timezone.utc)
        assert _datetime(value) == "28.11.2026, 22:19:05 Uhr"
    finally:
        monkeypatch.delenv("TZ", raising=False)
        time.tzset()


def test_tse_time_is_converted_to_local_time(monkeypatch):
    _berlin(monkeypatch)
    try:
        assert (
            _tse_datetime("2026-11-28T21:19:06.680Z")
            == "2026-11-28T22:19:06.680"
        )
    finally:
        monkeypatch.delenv("TZ", raising=False)
        time.tzset()
