#!/usr/bin/env python3
"""Generate python/.env.example from the configuration table in python/README.md.

Run from anywhere: `python3 deployment/generate_env_example.py`.
The generated file contains dummy values only; optional feature blocks are
commented out so a copied example starts without FTPS/TSE/training setup.
"""
from __future__ import annotations

import ast
import re
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "python" / "README.md"
OUTPUT = ROOT / "python" / ".env.example"
DSFINVK_SOURCE = ROOT / "python" / "business" / "dsfinvk_export.py"
CONFIG_SOURCE = ROOT / "python" / "config.py"

OPTIONAL_PREFIXES = ("TRAINING_", "TSE_", "RECEIPT_PDF_")
OPTIONAL_NAMES = {
    "SECRET_KEY", "IMAGES_DIR", "VORLAGEN_DIR", "DSFINVK_EXPORT_DIR",
    "ABRECHNUNGEN_EXPORT_DIR", "ABRECHNUNGEN_EXPORT_NAME",
}

VALUES = {
    "DBHOST": "localhost",
    "DBNAME": "kasse",
    "DBUSER": "kassenadmin",
    "DBPASS": "change-me",
    "AUTH_SECRET": "change-me-generate-with-python-secrets",
    "AUTH_TOKEN_TTL": "3600",
    "CORS_ORIGINS": "http://localhost:5173,http://127.0.0.1:5173",
    "TRAINING_MODE": "0",
    "TRAINING_DB_URL": (
        "mariadb+mariadbconnector://kassenadmin:change-me@localhost/kasse_training"
    ),
    "TSE_DEVICE_PATH": "/dev/ttyACM0",
    "TSE_LIB_PATH": "/opt/wlkserver/libse-api-c.so",
    "TSE_TIME_ADMIN_PIN": "12345678",
    "TSE_ID": "1",
    "TSE_COMMISSIONING_LOG": "python/tse_commissioning.jsonl",
    "TSE_SERIAL": "0123456789abcdef",
    "TSE_SIG_ALGO": "ecdsa-plain-SHA256",
    "TSE_ZEITFORMAT": "unixTime",
    "TSE_PUBLIC_KEY": "base64-change-me",
    "VAT_ROUNDING_METHOD": "horizontal",
    "DSFINVK_EXPORT_DIR": "/var/lib/wlkserver/exporte",
    "ABRECHNUNGEN_EXPORT_DIR": "/var/lib/wlkserver/abrechnungen",
    "ABRECHNUNGEN_EXPORT_NAME": "WL_Bonn",
    "RECEIPT_NAME": "WELTLADEN MUSTERSTADT",
    "RECEIPT_PHONE": "Telefon: 0000 / 00 00 00",
    "RECEIPT_URL": "www.example.org",
    "RECEIPT_PDF_UPLOAD_ENABLED": "1",
    "RECEIPT_PDF_FTPS_HOST": "ftp.example.org",
    "RECEIPT_PDF_FTPS_PORT": "21",
    "RECEIPT_PDF_FTPS_USER": "change-me",
    "RECEIPT_PDF_FTPS_PASSWORD": "change-me",
    "RECEIPT_PDF_FTPS_DIR": "/Sites/www.example.org/quittung",
    "RECEIPT_PDF_PUBLIC_BASE_URL": "https://www.example.org/quittung",
    "RECEIPT_PDF_UPLOAD_FROM": "2026-01-01T00:00:00+01:00",
    "RECEIPT_PDF_UPLOAD_INTERVAL": "60",
    "RECEIPT_PDF_RETENTION_DAYS": "30",
    "RECEIPT_QR_VISIBLE_SECONDS": "120",
    "SOLL_MUENZ_KASSENSTAND": "50.00",
    "SOLL_SCHEIN_KASSENSTAND": "100.00",
    "IMAGES_DIR": "/var/lib/wlkserver/bilder",
    "VORLAGEN_DIR": "/opt/wlkserver/vorlagen",
    "DSFINVK_Z_KASSE_ID": "change-me",
    "DSFINVK_NAME": "Weltladen Musterstadt e.V.",
    "DSFINVK_STRASSE": "Musterstraße 1",
    "DSFINVK_PLZ": "12345",
    "DSFINVK_ORT": "Musterstadt",
    "DSFINVK_LAND": "DEU",
    "DSFINVK_STNR": "000/0000/0000",
    "DSFINVK_USTID": "DE000000000",
    "DSFINVK_LOC_NAME": "Weltladen Musterstadt",
    "DSFINVK_LOC_STRASSE": "Musterstraße 1",
    "DSFINVK_LOC_PLZ": "12345",
    "DSFINVK_LOC_ORT": "Musterstadt",
    "DSFINVK_LOC_LAND": "DEU",
    "DSFINVK_LOC_USTID": "DE000000000",
    "DSFINVK_KASSE_BASISWAEH_CODE": "EUR",
    "DSFINVK_KASSE_SW_BRAND": "Weltladenkasse",
    "DSFINVK_TERMINAL_SW_BRAND": "Weltladenkasse",
}

# Placeholders that are dangerous or meaningless should always be replaced.
SENSITIVE_SUFFIXES = (
    "_PASSWORD", "_PASS", "_SECRET", "_PIN", "_KEY_PASSPHRASE", "_TOKEN",
)


def _dict_defaults(source: Path, name: str) -> dict[str, str]:
    """Read a literal dict assignment (e.g. `_LEXWARE_DEFAULTS`) without importing."""
    tree = ast.parse(source.read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
        ):
            return {
                key.value: value.value
                for key, value in zip(node.value.keys, node.value.values)
            }
    return {}


def _dsfinvk_spec() -> tuple[list[str], dict[str, str]]:
    """Read `_CONFIG_KEYS`/`_DEFAULTS` from dsfinvk_export.py without importing it."""
    tree = ast.parse(DSFINVK_SOURCE.read_text(encoding="utf-8"))
    keys: list[str] = []
    defaults: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        if target.id == "_CONFIG_KEYS":
            keys = [elt.value for elt in node.value.elts]
        elif target.id == "_DEFAULTS":
            defaults = {
                key.value: value.value
                for key, value in zip(node.value.keys, node.value.values)
            }
    return keys, defaults


def _table_rows() -> list[list[str]]:
    """Rows of the first Markdown table in the `## Configuration` section."""
    text = README.read_text(encoding="utf-8")
    start = text.index("## Configuration")
    table = text[start:].split("\n## ", 1)[0]
    rows = []
    for line in table.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            if rows:
                break
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 3 or set(cells[0]) <= {"-", " "}:
            continue
        if cells[0].lower() == "variable":
            continue
        # The meaning cell may contain a literal pipe (e.g. "jpg|png|webp").
        rows.append(cells[:2] + ["|".join(cells[2:])])
    return rows


def _names(cell: str) -> list[str]:
    tokens = re.findall(r"`([^`]+)`", cell)
    if not tokens:
        return []
    base = tokens[0].rsplit("_", 1)[0]
    names = []
    for token in tokens:
        if token.startswith("_"):
            token = base + token
        names.append(token)
    return names


def _concrete_default(value: str) -> str | None:
    value = value.strip().strip("`")
    if not value or value in {"—", "-", "unset", "off"}:
        return None
    if " " in value or value.startswith("see "):
        return None
    return value


def _dummy(
    name: str,
    default: str,
    dsfinvk_defaults: dict[str, str],
    lexware_defaults: dict[str, str],
) -> str:
    if name in VALUES:
        value = VALUES[name]
        if value.startswith(name + "="):
            value = value.split("=", 1)[1]
        return value
    if name.startswith("DSFINVK_"):
        key = name[len("DSFINVK_"):]
        if key in dsfinvk_defaults and dsfinvk_defaults[key]:
            return dsfinvk_defaults[key]
    if name.startswith("LEXWARE_") and name[len("LEXWARE_"):] in lexware_defaults:
        return lexware_defaults[name[len("LEXWARE_"):]]
    concrete = _concrete_default(default)
    if concrete is not None:
        return concrete
    if name.endswith(SENSITIVE_SUFFIXES):
        return "change-me"
    if name.endswith("_HOST"):
        return "localhost"
    if name.endswith("_DIR"):
        return "/var/lib/wlkserver"
    if name.endswith("_URL"):
        return "https://www.example.org"
    return "change-me"


def _quote(value: str) -> str:
    """Quote shell/dotenv values that would otherwise split or expand."""
    if not re.search(r"""[\s#"'$`\\]""", value):
        return value
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
    )
    return f'"{escaped}"'


def _optional(name: str) -> bool:
    return name in OPTIONAL_NAMES or name.startswith(OPTIONAL_PREFIXES)


def _comment(text: str) -> str:
    text = text.replace("**", "").replace("`", "")
    return "\n".join("# " + line for line in textwrap.wrap(text, 100))


def generate() -> str:
    dsfinvk_keys, dsfinvk_defaults = _dsfinvk_spec()
    lexware_defaults = _dict_defaults(CONFIG_SOURCE, "_LEXWARE_DEFAULTS")
    lines = [
        "# Generated from python/README.md by "
        "deployment/generate_env_example.py.",
        "# Copy to python/.env and replace every change-me/example value.",
        "# Optional feature blocks are commented out; uncomment and configure them.",
        "",
    ]
    for variable_cell, default_cell, meaning_cell in _table_rows():
        names = _names(variable_cell)
        if not names:
            continue
        if "DSFINVK_<KEY>" in variable_cell:
            names = [f"DSFINVK_{key}" for key in dsfinvk_keys]
            meaning_cell = "DSFinV-K Stammdaten (see python/README.md)"
        elif "LEXWARE_<NAME>" in variable_cell:
            names = [f"LEXWARE_{key}" for key in lexware_defaults]
            meaning_cell = (
                "Lexware Buchhaltung plus import file (see python/README.md); "
                "defaults are the Java POS config.properties values"
            )
        lines.append(_comment(meaning_cell))
        for name in names:
            value = _quote(_dummy(name, default_cell, dsfinvk_defaults, lexware_defaults))
            prefix = "# " if _optional(name) else ""
            lines.append(f"{prefix}{name}={value}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> None:
    text = generate()
    OUTPUT.write_text(text, encoding="utf-8")
    print(f"Wrote {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
