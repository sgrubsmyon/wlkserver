"""CSV and DSFinV-K import/export endpoints.

Imports decode the uploaded file as UTF-8 and delegate the row handling to
`utils.csv_import`; exports stream generated CSV as a download. The DSFinV-K
export bundles one Tagesabschluss as a ZIP archive. The FHZ price list is read
straight from its ODS: a preview reports the planned changes, applying writes
the approved rows.
"""
from typing import Annotated, Literal, Optional
from urllib.parse import quote
import hashlib
import json

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile, File
from fastapi.responses import Response
from sqlmodel import Session, select

from ..business.fhz_import import GRUPPEN_TRENNER, apply_plan, parse_fhz_template, plan_import
from ..dependencies import require_admin
from ..models import (
    Artikel,
    Bestellung,
    BestellungDetails,
    AbrechnungTag,
    User,
)
from ..session import SessionDep
from ..utils.csv_import import import_artikel_from_csv, import_bestellung_from_csv
from ..utils.csv_export import (
    export_artikel_to_csv,
    export_abrechnung_to_csv,
    export_bestellung_to_csv,
    export_inventur_to_csv,
)

router = APIRouter(tags=["import_export"])


@router.post("/import/artikel")
def import_artikel(session: SessionDep, file: UploadFile = File(...)):
    """Import articles from an uploaded CSV and report how many were created."""
    content = file.file.read().decode("utf-8", errors="replace")
    created = import_artikel_from_csv(content, session)
    return {"imported": len(created)}


@router.get("/export/artikel")
def export_artikel(session: SessionDep):
    """Download all articles as a CSV file."""
    csv = export_artikel_to_csv(session)
    return Response(content=csv, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=artikel.csv"})


@router.post("/import/bestellung")
def import_bestellung(session: SessionDep, file: UploadFile = File(...)):
    """Import orders from an uploaded CSV and report how many were created."""
    content = file.file.read().decode("utf-8", errors="replace")
    created = import_bestellung_from_csv(content, session)
    return {"imported": len(created)}


@router.get("/export/abrechnung")
def export_abrechnung(session: SessionDep):
    """Download the settlements as a CSV file."""
    csv = export_abrechnung_to_csv(session)
    return Response(content=csv, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=abrechnung.csv"})


@router.get("/export/bestellung")
def export_bestellung(session: SessionDep):
    """Download the orders as a CSV file."""
    csv = export_bestellung_to_csv(session)
    return Response(content=csv, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=bestellung.csv"})


@router.get("/export/inventur")
def export_inventur(session: SessionDep):
    """Download the stock-taking (Inventur) list as a CSV file."""
    csv = export_inventur_to_csv(session)
    return Response(content=csv, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=inventur.csv"})


@router.get("/export/dsfinvk/{abrechnung_tag_id}")
def export_dsfinvk_zip(abrechnung_tag_id: int, session: SessionDep):
    """DSFinV-K export of one Tagesabschluss as a ZIP archive."""
    from ..business.dsfinvk_export import export_dsfinvk

    data = export_dsfinvk(session, abrechnung_tag_id)
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename=dsfinvk_{abrechnung_tag_id}.zip"},
    )


ODS_MEDIA_TYPE = "application/vnd.oasis.opendocument.spreadsheet"


@router.get("/export/bestellung/{bestell_nr}/ods")
def export_bestellung_ods(
    bestell_nr: int,
    session: SessionDep,
    typ: Annotated[str, Query(pattern="^(LM|KHW|FHZ)$")] = "LM",
):
    """Fill the ODS order template (`Bestellvorlage_<typ>.ods`) for one order."""
    from ..business.template_export import export_bestellung, export_bestellung_fhz

    if typ == "FHZ":
        data, missing = export_bestellung_fhz(session, bestell_nr)
        return Response(
            content=data,
            media_type=ODS_MEDIA_TYPE,
            headers={
                "Content-Disposition": f"attachment; filename=Bestellvorlage_{typ}_{bestell_nr}.ods",
                "X-Missing-Articles": quote(json.dumps(missing, ensure_ascii=False)),
            },
        )
    data = export_bestellung(session, bestell_nr, typ)
    return Response(
        content=data,
        media_type=ODS_MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename=Bestellvorlage_{typ}_{bestell_nr}.ods"},
    )


@router.get("/export/inventur/{bestell_nr}/ods")
def export_inventur_ods(bestell_nr: int, session: SessionDep):
    """Fill `Inventur.ods` with the counted stock of one inventory order."""
    from ..business.template_export import export_inventur

    data = export_inventur(session, bestell_nr, "IVT")
    return Response(
        content=data,
        media_type=ODS_MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename=Inventur_{bestell_nr}.ods"},
    )


@router.get("/export/abrechnung/{kind}/{settlement_id}/ods")
def export_abrechnung_ods(kind: Literal["tag", "monat", "jahr"], settlement_id: int, session: SessionDep):
    """Fill Tages-/Monats-/Jahresabrechnung.ods for one settlement."""
    from ..business.template_export import export_settlement

    data, name = export_settlement(session, kind, settlement_id)
    return Response(
        content=data,
        media_type=ODS_MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename={name}.ods"},
    )


# ---------------------------------------------------------------------------
# FHZ price list (the same ODS the order export fills)
# ---------------------------------------------------------------------------

def _planzeile(eintrag) -> dict:
    """One plan entry as the client and the script display it."""
    return {
        "zeile": eintrag.zeile,
        "status": eintrag.status,
        "artikel_id": eintrag.artikel_id,
        "artikel_nr": eintrag.artikel_nr,
        "artikel_name": eintrag.artikel_name,
        "lieferant": eintrag.lieferant,
        "lieferant_id": eintrag.lieferant_id,
        "produktgruppen_id": eintrag.produktgruppen_id,
        "gruppe": GRUPPEN_TRENNER.join(eintrag.gruppe),
        "webshop_url": eintrag.webshop_url,
        "aenderungen": [
            {"feld": aenderung.feld, "alt": aenderung.alt, "neu": aenderung.neu}
            for aenderung in eintrag.aenderungen
        ],
        "hinweise": eintrag.hinweise,
    }


def _fhz_zeilen(data: bytes):
    try:
        return parse_fhz_template(data)
    except RuntimeError as error:  # no header row, not an ODS, ...
        raise HTTPException(status_code=400, detail=f"Vorlage nicht lesbar: {error}")


@router.post("/import/fhz/vorschau")
def import_fhz_vorschau(
    session: SessionDep,
    _admin: User = Depends(require_admin),
    file: UploadFile = File(...),
):
    """Read an FHZ price list and report what the import would change (no writes)."""
    data = file.file.read()
    plan = plan_import(session, _fhz_zeilen(data))
    return {
        "hash": hashlib.sha256(data).hexdigest(),
        "zeilen": [_planzeile(eintrag) for eintrag in plan.zeilen],
        "verschwunden": [_planzeile(eintrag) for eintrag in plan.verschwunden],
        "zusammenfassung": plan.zaehlung(),
    }


@router.post("/import/fhz/anwenden")
def import_fhz_anwenden(
    session: SessionDep,
    _admin: User = Depends(require_admin),
    file: UploadFile = File(...),
    preview_hash: str = Form("", alias="hash"),
    freigaben: str = Form("{}"),
    auslisten: str = Form("[]"),
):
    """Apply the approved rows: `freigaben` maps the template row to its decision."""
    data = file.file.read()
    if preview_hash and hashlib.sha256(data).hexdigest() != preview_hash:
        raise HTTPException(status_code=400, detail="Die Datei gehört nicht zur Vorschau")
    try:
        entscheidungen = {int(zeile): wahl for zeile, wahl in json.loads(freigaben).items()}
        zu_auslisten = [int(artikel_id) for artikel_id in json.loads(auslisten)]
    except (ValueError, AttributeError):
        raise HTTPException(status_code=400, detail="freigaben/auslisten sind kein gültiges JSON")

    ergebnisse = apply_plan(session, _fhz_zeilen(data), entscheidungen, zu_auslisten)
    return {"ergebnisse": ergebnisse}
