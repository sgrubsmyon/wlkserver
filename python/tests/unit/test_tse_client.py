import ctypes
import json
import threading
import time

import pytest

from python.utils import tse_client as tse_module
from python.utils.tse_client import _first_serial_number, _log_time, _oid_from_asn1, now_iso


@pytest.fixture(autouse=True)
def _commissioning_log(tmp_path, monkeypatch):
    monkeypatch.setenv("TSE_COMMISSIONING_LOG", str(tmp_path / "commissioning.jsonl"))


@pytest.fixture(autouse=True)
def _synced_clock(monkeypatch):
    monkeypatch.setattr(tse_module, "_clock_error", lambda: None)

# ASN.1 dump of a cryptovision TSE (TSEUntar.java:89): algorithm=ecdsa-plain-SHA256.
_SHA256_OID_TLV = bytes.fromhex("060a04007f00070101040103")
_SHA256_OID_CONTENT = bytes.fromhex("04007f00070101040103")


def test_oid_from_asn1_full_tlv():
    assert _oid_from_asn1(_SHA256_OID_TLV) == "0.4.0.127.0.7.1.1.4.1.3"


def test_oid_from_asn1_raw_content():
    assert _oid_from_asn1(_SHA256_OID_CONTENT) == "0.4.0.127.0.7.1.1.4.1.3"


def test_oid_from_asn1_empty():
    assert _oid_from_asn1(b"") is None


def test_first_serial_number_offset():
    # Mirrors the vendor test / Java offset: 04 20 <32 bytes> at index 4/6.
    serial = bytes(range(32))
    data = bytes([0x30, 0x24, 0x00, 0x00, 0x04, 0x20]) + serial
    assert _first_serial_number(data) == serial


def test_first_serial_number_rejects_other_encoding():
    assert _first_serial_number(bytes([0x30, 5, 0x04, 0x01, 1, 2, 3])) is None


def test_serial_number_reads_the_first_key_serial(monkeypatch):
    serial = bytes(range(32))
    data = bytes([0x30, 0x24, 0x00, 0x00, 0x04, 0x20]) + serial

    class FakeLib:
        buffer = (ctypes.c_ubyte * len(data))(*data)

        def se_exportSerialNumbers(self, out, length):
            ctypes.cast(out, ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)))[0] = ctypes.cast(
                self.buffer, ctypes.POINTER(ctypes.c_ubyte)
            )
            length._obj.value = len(data)
            return 0

        def se_free(self, pointer):
            pass

    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", FakeLib())
    monkeypatch.setattr(client, "_open", lambda: True)

    assert client.serial_number() == serial.hex()


def test_tse_timestamps_are_utc_with_z():
    # DSFinV-K: TSE log times as "YYYY-MM-DDThh:mm:ss.fffZ" (UTC).
    assert _log_time(0) == "1970-01-01T00:00:00.000Z"
    assert now_iso().endswith("Z")


def test_se_api_calls_are_serialized(monkeypatch):
    """Two requests must not interleave their SE-API calls (gap G7)."""
    active = 0
    peak = 0
    guard = threading.Lock()

    class FakeLib:
        def se_getPinStatus(self, state):
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with guard:
                active -= 1
            state._obj.value = 0
            return 0

    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", FakeLib())
    threads = [threading.Thread(target=client.pin_state) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak == 1


def test_signing_registers_a_changed_client_id(monkeypatch):
    """A server replacement changes the client id; signing maps it first."""
    calls = []

    class FakeLib:
        def se_registerClient(self, client_id, client_id_len):
            calls.append(("register", bytes(client_id)))
            return 0

        def se_startTransaction(self, client_id, client_id_len, process_data, pd_len,
                                process_type, pt_len, additional, ad_len, result):
            calls.append(("start", bytes(client_id)))
            result._obj.transactionNumber = 7
            return 0

        def se_free(self, pointer):
            pass

    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", FakeLib())
    monkeypatch.setattr(client, "_open", lambda: True)
    monkeypatch.setattr(client, "_ensure_open", lambda: True)
    monkeypatch.setattr(client, "client_registered", None)

    assert client.start_transaction()["transaction_number"] == 7
    assert client.start_transaction()["transaction_number"] == 7
    assert calls == [
        ("register", tse_module.CLIENT_ID),
        ("start", tse_module.CLIENT_ID),
        ("start", tse_module.CLIENT_ID),
    ]


def test_ensure_ready_registers_the_client_id(monkeypatch):
    """`POST /tse/init` without a body also (re-)maps the client id."""
    calls = []

    class FakeLib:
        def se_registerClient(self, client_id, client_id_len):
            calls.append(bytes(client_id))
            return tse_module.ERS_ALREADY_MAPPED

    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", FakeLib())
    monkeypatch.setattr(client, "_open", lambda: True)
    monkeypatch.setattr(client, "_ensure_time", lambda **kwargs: True)
    monkeypatch.setattr(client, "life_cycle_state", lambda: tse_module.LCS_ACTIVE)
    monkeypatch.setattr(client, "status", lambda: {})
    monkeypatch.setattr(client, "client_registered", None)

    assert client.ensure_ready(force=True)["status"] == "initialized"
    assert calls == [tse_module.CLIENT_ID]


def test_commissioning_uses_v3_puk_and_unblock(monkeypatch, tmp_path):
    """SE-API v3.1 first boot: `se_initializePuk` + `se_unblockUser` per user.

    `se_initializePinValues` is deprecated in v3.1 (communication timeouts), so
    it must not be used for a brand-new TSE.
    """
    calls = []

    class FakeLib:
        def se_initializePuk(self, user, user_len, puk, puk_len):
            calls.append(("initializePuk", user, puk))
            return 0

        def se_unblockUser(self, user, user_len, puk, puk_len, pin, pin_len, result):
            calls.append(("unblockUser", user, puk, pin))
            result._obj.value = 0
            return 0

        def se_authenticateUser(self, user, user_len, pin, pin_len, result, retries):
            result._obj.value = 0
            return 0

        def se_initialize(self):
            return 0

        def se_updateTime(self, now):
            return 0

        def se_getTimeSyncInterval(self, interval):
            interval._obj.value = 0
            return 0

        def se_registerClient(self, client_id, client_id_len):
            return 0

        def se_logOut(self, user, user_len):
            return 0

    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", FakeLib())
    monkeypatch.setattr(client, "_open", lambda: True)
    monkeypatch.setattr(client, "status", lambda: {})
    monkeypatch.setattr(client, "_next_sync", 0)
    # all four PIN/PUK flags set (transport state), then initialized
    states = iter([0x0F, 0])
    monkeypatch.setattr(client, "pin_state", lambda: next(states, 0))
    lcs = iter([tse_module.LCS_NOT_INITIALIZED])
    monkeypatch.setattr(client, "life_cycle_state", lambda: next(lcs, tse_module.LCS_NO_TIME))

    result = client.initialize(
        b"12345678", b"1234567890", b"87654321", b"0987654321"
    )

    assert result["status"] == "initialized"
    assert calls == [
        ("initializePuk", b"Admin", b"1234567890"),
        ("unblockUser", b"Admin", b"1234567890", b"12345678"),
        ("initializePuk", b"TimeAdmin", b"0987654321"),
        ("unblockUser", b"TimeAdmin", b"0987654321", b"87654321"),
    ]
    # Every step is recorded, without any PIN or PUK (gap G9).
    log = (tmp_path / "commissioning.jsonl").read_text()
    assert [json.loads(line)["event"] for line in log.splitlines()] == [
        "commissioning_started", "puk_set", "pin_set", "puk_set", "pin_set",
        "tse_initialized", "time_set", "client_registered", "commissioning_finished",
    ]
    for secret in ("12345678", "1234567890", "87654321", "0987654321"):
        assert secret not in log


def _first_boot_fake(calls, unblock_result=0, auth_ok=True, remaining=2):
    state = {"pin": 0x0F}

    class FakeLib:
        def se_getPinStatus(self, out):
            out._obj.value = state["pin"]
            return 0

        def se_initializePuk(self, user, user_len, puk, puk_len):
            calls.append(("initializePuk", user))
            return 0

        def se_unblockUser(self, user, user_len, puk, puk_len, pin, pin_len, result):
            calls.append(("unblockUser", user))
            result._obj.value = unblock_result
            if unblock_result == 0 and user == b"TimeAdmin":
                state["pin"] = 0
            return 0

        def se_getLifeCycleState(self, out):
            out._obj.value = tse_module.LCS_NOT_INITIALIZED
            return 0

        def se_authenticateUser(self, user, user_len, pin, pin_len, result, remaining_out):
            calls.append(("authenticateUser", user))
            result._obj.value = 0 if auth_ok else 1
            remaining_out._obj.value = remaining
            return 0

        def se_initialize(self):
            calls.append("initialize")
            return 0

    return FakeLib()


def test_unblock_failure_reports_result_and_stops(monkeypatch):
    """unblockResult must be reported and used, not just the rc (gap G8)."""
    calls = []
    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", _first_boot_fake(calls, unblock_result=2))
    monkeypatch.setattr(client, "_open", lambda: True)

    result = client.initialize(
        b"12345678", b"1234567890", b"87654321", b"0987654321"
    )

    assert result["unblock_result"] == "unblockPinIsBlocked"
    assert "unblockPinIsBlocked" in result["status"]
    assert calls == [("initializePuk", b"Admin"), ("unblockUser", b"Admin")]


def test_authentication_failure_reports_remaining_retries(monkeypatch):
    calls = []
    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", _first_boot_fake(calls, auth_ok=False, remaining=2))
    monkeypatch.setattr(client, "_open", lambda: True)

    result = client.initialize(
        b"12345678", b"1234567890", b"87654321", b"0987654321"
    )

    assert result["remaining_retries"] == 2
    assert "2 retries left" in result["status"]
    assert "initialize" not in calls


def test_unblock_user_repairs_pin_with_puk(monkeypatch):
    calls = []

    class FakeLib:
        def se_unblockUser(self, user, user_len, puk, puk_len, pin, pin_len, result):
            calls.append((user, puk, pin))
            result._obj.value = 0
            return 0

    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", FakeLib())
    monkeypatch.setattr(client, "_open", lambda: True)

    result = client.unblock_user("Admin", b"1234567890", b"87654321")

    assert result == {"user": "Admin", "unblock_result": "unblockOk", "status": "unblocked"}
    assert calls == [(b"Admin", b"1234567890", b"87654321")]


def test_unblock_user_reports_failed_unblock(monkeypatch):
    class FakeLib:
        def se_unblockUser(self, user, user_len, puk, puk_len, pin, pin_len, result):
            result._obj.value = 2
            return 0

    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", FakeLib())
    monkeypatch.setattr(client, "_open", lambda: True)

    result = client.unblock_user("TimeAdmin", b"0987654321", b"87654321")

    assert result["unblock_result"] == "unblockPinIsBlocked"
    assert result["status"].startswith("failed: se_unblockUser (TimeAdmin")


def test_commissioning_refuses_unsynchronised_clock(monkeypatch):
    """A skewed host clock must not be written into the TSE (gap G11)."""
    calls = []
    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", _first_boot_fake(calls))
    monkeypatch.setattr(client, "_open", lambda: True)
    monkeypatch.setattr(
        tse_module, "_clock_error", lambda: "server clock is not NTP-synchronised"
    )

    result = client.initialize(
        b"12345678", b"1234567890", b"87654321", b"0987654321"
    )

    assert result["status"] == "failed: server clock is not NTP-synchronised"
    assert calls == []


def test_preflight_reports_clock_error(monkeypatch):
    calls = []
    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", _first_boot_fake(calls))
    monkeypatch.setattr(client, "_open", lambda: True)
    monkeypatch.setattr(
        tse_module, "_clock_error", lambda: "server clock is not NTP-synchronised"
    )

    result = client.preflight()

    assert result["clock_error"] == "server clock is not NTP-synchronised"
    assert result["can_commission"] is False
    assert result["status"] == "failed: server clock is not NTP-synchronised"


def test_preflight_reports_expected_writes_without_writing(monkeypatch):
    """Preflight lists the writes init would make and writes nothing (gap G10)."""
    calls = []
    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", _first_boot_fake(calls))
    monkeypatch.setattr(client, "_open", lambda: True)

    result = client.preflight()

    assert result["pin_state"] == 0x0F
    assert result["life_cycle_state"] == tse_module.LCS_NOT_INITIALIZED
    assert result["serial_number"] is None
    assert result["can_commission"] is True
    assert result["expected_writes"] == [
        "set Admin PUK", "set Admin PIN", "set TimeAdmin PUK", "set TimeAdmin PIN",
        "se_initialize", "se_updateTime",
        f"se_registerClient ({tse_module.CLIENT_ID.decode()})",
    ]
    assert calls == []


def test_preflight_reports_already_commissioned_tse(monkeypatch):
    class FakeLib:
        def se_getPinStatus(self, out):
            out._obj.value = 0
            return 0

        def se_getLifeCycleState(self, out):
            out._obj.value = tse_module.LCS_ACTIVE
            return 0

    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", FakeLib())
    monkeypatch.setattr(client, "_open", lambda: True)

    result = client.preflight()

    assert result["can_commission"] is False
    assert result["expected_writes"] == []
    assert "already commissioned" in result["status"]


def test_recommissioning_an_initialized_tse_is_refused(monkeypatch):
    """A re-run must not authenticate TimeAdmin with the request PIN (gap G4)."""
    calls = []

    class FakeLib:
        def se_getPinStatus(self, state):
            state._obj.value = tse_module.PIN_STATE_INITIALIZED
            return 0

        def se_getLifeCycleState(self, state):
            state._obj.value = tse_module.LCS_ACTIVE
            return 0

        def se_authenticateUser(self, *args):
            calls.append("authenticateUser")
            return 0

        def se_updateTime(self, now):
            calls.append("updateTime")
            return 0

    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", FakeLib())
    monkeypatch.setattr(client, "_open", lambda: True)

    result = client.initialize(
        b"12345678", b"1234567890", b"87654321", b"0987654321"
    )

    assert result["status"].startswith("failed: already commissioned")
    assert calls == []


def _partial_admin_puk_fake(calls):
    class FakeLib:
        def se_getPinStatus(self, state):
            # Admin PUK already set, Admin PIN and both TimeAdmin fields in transport state
            state._obj.value = 0x0D
            return 0

        def se_initializePuk(self, user, user_len, puk, puk_len):
            calls.append(("initializePuk", user, puk))
            return 0

        def se_unblockUser(self, user, user_len, puk, puk_len, pin, pin_len, result):
            calls.append(("unblockUser", user, puk, pin))
            result._obj.value = 0
            return 0

    return FakeLib()


def test_partial_state_refuses_unverified_puk(monkeypatch):
    """Never unblock a PIN with a PUK this request did not just install (gap G6)."""
    calls = []
    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", _partial_admin_puk_fake(calls))
    monkeypatch.setattr(client, "_open", lambda: True)

    result = client.initialize(
        b"12345678", b"1234567890", b"87654321", b"0987654321"
    )

    assert result["status"].startswith("failed: PUK already set for Admin")
    assert result["already_set"] == ["Admin PIN", "TimeAdmin PUK", "TimeAdmin PIN"]
    assert calls == []


def test_partial_state_unblocks_with_confirmed_stored_puk(monkeypatch):
    calls = []
    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", _partial_admin_puk_fake(calls))
    monkeypatch.setattr(client, "_open", lambda: True)

    client.initialize(
        b"12345678", b"1234567890", b"87654321", b"0987654321",
        confirm_stored_puks=True,
    )

    assert ("unblockUser", b"Admin", b"1234567890", b"12345678") in calls


def _time_fake(pin_state, lcs, calls):
    class FakeLib:
        def se_getPinStatus(self, state):
            calls.append("pin_state")
            state._obj.value = pin_state
            return 0

        def se_getLifeCycleState(self, state):
            calls.append("lcs")
            state._obj.value = lcs
            return 0

        def se_authenticateUser(self, user, user_len, pin, pin_len, result, retries):
            calls.append("auth")
            result._obj.value = 0
            return 0

        def se_updateTime(self, now):
            calls.append("updateTime")
            return 0

        def se_getTimeSyncInterval(self, interval):
            interval._obj.value = 0
            return 0

        def se_logOut(self, user, user_len):
            return 0

    return FakeLib()


def test_ensure_time_skips_uncommissioned_tse(monkeypatch):
    """No TimeAdmin authentication before the PINs are set (would burn retries)."""
    calls = []
    client = tse_module.tse_client
    monkeypatch.setattr(
        client,
        "lib",
        _time_fake(0x0F, tse_module.LCS_NOT_INITIALIZED, calls),
    )
    monkeypatch.setattr(client, "_next_sync", 0)
    monkeypatch.setattr(client, "time_error", None)

    assert client._ensure_time(b"12345678") is False
    assert calls == ["pin_state", "lcs"]
    assert "not ready" in client.time_error


def test_ensure_time_updates_commissioned_tse(monkeypatch):
    calls = []
    client = tse_module.tse_client
    monkeypatch.setattr(
        client,
        "lib",
        _time_fake(0, tse_module.LCS_ACTIVE, calls),
    )
    monkeypatch.setattr(client, "_next_sync", 0)

    assert client._ensure_time(b"12345678") is True
    assert calls == ["pin_state", "lcs", "auth", "updateTime"]


def test_ensure_time_does_not_touch_the_tse_before_the_interval(monkeypatch):
    class ExplodingLib:
        def __getattr__(self, name):
            raise AssertionError(f"{name} must not be called before the interval")

    client = tse_module.tse_client
    monkeypatch.setattr(client, "lib", ExplodingLib())
    monkeypatch.setattr(client, "_next_sync", 2**62)

    assert client._ensure_time(b"12345678") is True
