"""Central configuration: the only module that reads environment variables.

Values are read on access (not cached at import), so tests and long-running
processes see environment changes, like the per-request VAT rounding method.
"""
import os
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv, dotenv_values
from sqlalchemy.engine import make_url

# Keys that came from python/.env; re-read below so edited secrets apply without a restart.
_REAL_ENV = set(os.environ)  # real environment variables take precedence
load_dotenv()
_DOTENV_KEYS = set(dotenv_values().keys()) - _REAL_ENV
# Values loaded from .env; a later change of os.environ (systemd, tests) must win.
_DOTENV_LOADED = {key: os.environ.get(key) for key in _DOTENV_KEYS}

TRAINING_VALUES = ("1", "true", "yes", "on")
DEFAULT_CORS_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173"
DEFAULT_AUTH_SECRET = "dev-secret-change-me-please-set-AUTH_SECRET-in-env"


def env(name: str, default: str | None = None) -> str | None:
    """Raw variable; used by the keyed groups below (`DSFINVK_*`, `SOLL_*`)."""
    return os.getenv(name, default)


def training_mode() -> bool:
    """True when this API instance runs against the disposable training database."""
    return (env("TRAINING_MODE", "") or "").strip().lower() in TRAINING_VALUES


def database_url() -> str:
    """Production MariaDB URL built from `DBHOST`/`DBNAME`/`DBUSER`/`DBPASS`."""
    # engine = create_engine("mariadb+mariadbconnector://<user>:<password>@<host>/<dbname>")
    return (
        f"mariadb+mariadbconnector://{env('DBUSER')}:{env('DBPASS')}"
        f"@{env('DBHOST')}/{env('DBNAME')}"
    )


def training_db_url() -> str:
    """Persistent sandbox database (a separate MariaDB database in production).

    Training receipts consume real TSE transaction numbers and signature
    counters, so their `tse_transaction` rows must survive restarts; an
    in-memory database would lose them.
    """
    url = env("TRAINING_DB_URL")
    if not url:
        raise RuntimeError(
            "TRAINING_MODE is enabled but TRAINING_DB_URL is not set "
            "(e.g. a separate MariaDB database)"
        )
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite" and parsed.database in (None, "", ":memory:"):
        raise RuntimeError(
            "TRAINING_DB_URL must be persistent: training receipts are signed on "
            "the real TSE, so their tse_transaction rows have to survive restarts "
            "(use a separate MariaDB database)"
        )
    return url


def auth_secret() -> str:
    return env("AUTH_SECRET") or env("SECRET_KEY") or DEFAULT_AUTH_SECRET


def auth_token_ttl() -> int:
    return int(env("AUTH_TOKEN_TTL", "3600"))


def cors_origins() -> list[str]:
    raw = env("CORS_ORIGINS", DEFAULT_CORS_ORIGINS) or ""
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def tse_id() -> int | None:
    """`bc.TSE_ID` of the Java POS: the TSE number stored in `abrechnung_tag_tse`."""
    value = env("TSE_ID")
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def tse_lib_path() -> str | None:
    return env("TSE_LIB_PATH")


def tse_device_path() -> str | None:
    return env("TSE_DEVICE_PATH")


def tse_client_id() -> bytes:
    """TSE client id (ERS mapping): the reported cash register id.

    Java uses `Z_KASSE_ID` as the TSE `clientId`, so the TSE mapping and the
    DSFinV-K register id cannot drift apart. The firmware accepts 1-30 bytes.
    """
    return dsfinvk_z_kasse_id().encode("utf-8")


def tse_time_admin_pin() -> bytes | None:
    """TimeAdmin PIN: the SE API needs a time update after every power-up.

    When the value came from `python/.env`, re-read the file: a corrected PIN
    must work for the next time sync without restarting the API. A value set in
    the process environment (systemd, tests) takes precedence.
    """
    value = env("TSE_TIME_ADMIN_PIN")
    if (
        "TSE_TIME_ADMIN_PIN" in _DOTENV_KEYS
        and value == _DOTENV_LOADED.get("TSE_TIME_ADMIN_PIN")
    ):
        fresh = dotenv_values().get("TSE_TIME_ADMIN_PIN")
        if fresh is not None:
            value = fresh
    return value.encode("utf-8") if value else None


def dsfinvk_export_dir() -> str | None:
    return env("DSFINVK_EXPORT_DIR")


def abrechnungen_export_dir() -> str | None:
    """Root directory of the settlement exports (Java `export()` save dialog)."""
    return env("ABRECHNUNGEN_EXPORT_DIR")


def abrechnungen_export_name() -> str:
    """Shop short name in the export filenames (hard-coded `WL_Bonn` in the Java POS)."""
    return env("ABRECHNUNGEN_EXPORT_NAME") or "WL_Bonn"


# Java POS defaults (`config.properties`), overridable via `LEXWARE_<NAME>`.
_LEXWARE_DEFAULTS = {
    "BELEGDATUM_FORMAT": "dd.MM.yyyy",
    "BELEGNUMMERNKREIS": "K",
    "BUCHUNGSTEXT_ERLOESE": "Erlöse {{MWST}} USt.",
    "BUCHUNGSTEXT_ERLOESE_OHNE_STEUER": "Erlöse ohne Steuer",
    "BUCHUNGSTEXT_GELDTRANSIT_KARTE": "Geldtransit Kartenzahlung Ausgang",
    "BUCHUNGSTEXT_GELDTRANSIT_KASSE": "Geldtransit Kasse Ausgang",
    "BUCHUNGSTEXT_KASSENDIFFERENZ": "Kassendifferenz",
    "SOLL_KONTO_ERLOESE": "1600",
    "SOLL_KONTO_GELDTRANSIT_KARTE": "1460",
    "SOLL_KONTO_GELDTRANSIT_KASSE": "1461",
    "SOLL_KONTO_KASSENDIFFERENZ": "1600",
    "HABEN_KONTO_ERLOESE_OHNE_STEUER": "4200",
    "HABEN_KONTO_ERLOESE_REDUZIERTE_STEUER": "4300",
    "HABEN_KONTO_ERLOESE_NORMALE_STEUER": "4400",
    "HABEN_KONTO_GELDTRANSIT_KARTE": "1600",
    "HABEN_KONTO_GELDTRANSIT_KASSE": "1600",
    "HABEN_KONTO_KASSENDIFFERENZ": "6969",
    "STEUERSCHLUESSEL_OHNE_STEUER": "",
    "STEUERSCHLUESSEL_REDUZIERTE_STEUER": "2",
    "STEUERSCHLUESSEL_NORMALE_STEUER": "3",
    "KOSTENSTELLE_1": "",
    "KOSTENSTELLE_2": "",
    "ZUSATZANGABEN": "",
}


def lexware(name: str) -> str:
    """Lexware import metadata, e.g. `lexware("BELEGNUMMERNKREIS")`."""
    return env(f"LEXWARE_{name}", _LEXWARE_DEFAULTS[name]) or ""


def dsfinvk_z_kasse_id() -> str:
    """Cash register ID of the settlement and DSFinV-K export (`DSFINVK_Z_KASSE_ID`)."""
    return env("DSFINVK_Z_KASSE_ID") or "YLUE036019"


def receipt_pdf_retention_days() -> int:
    return max(0, int(env("RECEIPT_PDF_RETENTION_DAYS", "30")))


def receipt_qr_visible_seconds() -> int:
    """How long the local receipt QR page shows a receipt; then it goes black."""
    return max(0, int(env("RECEIPT_QR_VISIBLE_SECONDS", "120")))


def receipt_pdf_settings() -> dict | None:
    """FTPS upload settings; None when receipt upload is not configured.

    A partially configured upload raises at startup instead of silently leaving
    receipts unpublished. Credentials must come from `.env`, never from git.
    `RECEIPT_PDF_UPLOAD_ENABLED=0` is the explicit off switch.
    """
    if (env("RECEIPT_PDF_UPLOAD_ENABLED", "1") or "").strip().lower() in (
        "0", "false", "no", "off",
    ):
        return None
    host = env("RECEIPT_PDF_FTPS_HOST")
    if not host:
        return None
    required = (
        "RECEIPT_PDF_FTPS_USER",
        "RECEIPT_PDF_FTPS_PASSWORD",
        "RECEIPT_PDF_FTPS_DIR",
        "RECEIPT_PDF_PUBLIC_BASE_URL",
        "RECEIPT_PDF_UPLOAD_FROM",
    )
    missing = [name for name in required if not env(name)]
    if missing:
        raise RuntimeError(
            "Receipt PDF upload is configured but incomplete: " + ", ".join(missing)
        )
    try:
        upload_from = datetime.fromisoformat(env("RECEIPT_PDF_UPLOAD_FROM"))
    except ValueError as exc:
        raise RuntimeError(
            "RECEIPT_PDF_UPLOAD_FROM must be an ISO 8601 timestamp, "
            "e.g. 2026-12-01T00:00:00+01:00"
        ) from exc
    if upload_from.tzinfo is None:
        upload_from = upload_from.replace(tzinfo=timezone.utc)
    # MariaDB/TIMESTAMP comparison drops tzinfo; bind it as naive UTC instead
    # of letting "+01:00" be interpreted as UTC midnight.
    upload_from = upload_from.astimezone(timezone.utc).replace(tzinfo=None)
    return {
        "host": host,
        "port": int(env("RECEIPT_PDF_FTPS_PORT", "21")),
        "user": env("RECEIPT_PDF_FTPS_USER"),
        "password": env("RECEIPT_PDF_FTPS_PASSWORD"),
        "remote_dir": env("RECEIPT_PDF_FTPS_DIR"),
        "public_base_url": env("RECEIPT_PDF_PUBLIC_BASE_URL").rstrip("/"),
        "upload_from": upload_from,
        "interval": max(5, int(env("RECEIPT_PDF_UPLOAD_INTERVAL", "60"))),
        "retention_days": receipt_pdf_retention_days(),
    }


def images_dir() -> str | None:
    """Directory with the article pictures, one file named `<artikel_id>.<ext>`."""
    return env("IMAGES_DIR")


def templates_dir() -> str:
    """ODS/ODT templates of the Java POS (`vorlagen`), editable in LibreOffice."""
    return env("VORLAGEN_DIR") or str(
        Path(__file__).resolve().parents[1] / ".." / "git" / "vorlagen"
    )


def tse_commissioning_log() -> str:
    """JSONL file with commissioning progress (which fields were set; never secrets)."""
    return env("TSE_COMMISSIONING_LOG") or os.path.join(
        os.path.dirname(__file__), "tse_commissioning.jsonl"
    )
