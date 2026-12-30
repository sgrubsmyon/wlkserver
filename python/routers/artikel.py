"""Artikel catalogue: search, CRUD, versioning and article pictures.

Updates never overwrite a row: changes to versioned fields deactivate the old
article and create a new version, keeping sales history intact. Pictures are
files next to the DB, keyed by article id and validated by magic bytes.
"""
from datetime import datetime, timezone

import importlib.util
import os
from functools import lru_cache
from pathlib import Path

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from sqlalchemy import func
from sqlmodel import Session, select

# from ..dependencies import get_token_header

from .. import config
from ..models import (
    Artikel,
    Lieferant,
    Produktgruppe,
)
from ..schemas import (
    ArtikelPublic,
    ArtikelCreate,
    ArtikelUpdate,
)
from ..session import SessionDep
from ..utils.pagination import paginate


router = APIRouter(
    prefix="/artikel",
    tags=["artikel"],
    # dependencies=[Depends(get_token_header)],
    responses={404: {"description": "Not found"}},
)


# Article pictures are files next to the DB, named `<artikel_id>.<ext>`.
# JPEG, PNG and WebP are accepted; the type comes from the magic bytes, never
# from the client-provided filename.
MAX_BILD_BYTES = 5 * 1024 * 1024
BILD_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def _bild_dir() -> Path:
    """Return the configured picture folder, creating it if needed."""
    folder = config.images_dir()
    if not folder:
        raise HTTPException(status_code=503, detail="IMAGES_DIR is not configured")
    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
    except OSError:
        raise HTTPException(status_code=503, detail="IMAGES_DIR is not writable")
    return Path(folder)


def _bild_path(artikel_id: int) -> Path | None:
    """Return the picture file of an article, or None if it has none."""
    folder = _bild_dir()
    for ext in BILD_TYPES:
        path = folder / f"{artikel_id}{ext}"
        if path.is_file():
            return path
    return None


def _bild_extension(data: bytes) -> str | None:
    """Detect the picture type from magic bytes; None if unsupported."""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _speichere_bild(artikel_id: int, data: bytes) -> None:
    """Write a picture as `<artikel_id>.<ext>`, replacing other formats."""
    folder = _bild_dir()
    ext = _bild_extension(data)
    if ext is None:
        raise HTTPException(status_code=415, detail="Only JPEG, PNG or WebP pictures")
    # Write next to the target and rename, so a failed upload never leaves half a file.
    tmp = folder / f".{artikel_id}.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, folder / f"{artikel_id}{ext}")
    for other in BILD_TYPES:
        if other != ext:
            (folder / f"{artikel_id}{other}").unlink(missing_ok=True)


@lru_cache
def _download_images_module():
    """The supplier shop lookups live in the standalone download script."""
    path = Path(__file__).resolve().parents[2] / "scripts" / "download_images.py"
    if not path.is_file():
        raise HTTPException(status_code=503, detail="download_images.py not available")
    spec = importlib.util.spec_from_file_location("wlk_download_images", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _online_bild_funktion(lieferant: Lieferant | None):
    """The shop lookup for the supplier, or None if there is no source."""
    module = _download_images_module()
    name = (lieferant.lieferant_name or "").strip().casefold() if lieferant else ""
    kurzname = (lieferant.lieferant_kurzname or "").strip().casefold() if lieferant else ""
    for key, aliases in module.ALIASES.items():
        if name in aliases or (kurzname and kurzname in aliases):
            return module.BILD_FUNKTIONEN[key]
    return None


def _hole_online_bild(funktion, artikel_nr: str) -> bytes:
    """Fetch a picture from the supplier shop; shop failures become HTTP errors."""
    try:
        url = funktion(artikel_nr)
        data = _download_images_module().fetch(url) if url else b""
    except Exception as fehler:  # the shops fail in many ways (HTTP, JSON, timeout)
        raise HTTPException(status_code=502, detail=f"Online-Bildsuche fehlgeschlagen: {fehler}")
    if not data:
        raise HTTPException(status_code=404, detail="Kein Bild im Online-Shop gefunden")
    return data


def _link_bild(old_id: int, new_id: int) -> None:
    """Share the picture of a versioned article: a hardlink, not a copy."""
    if not config.images_dir():
        return  # pictures not configured here; versioning must still work
    old = _bild_path(old_id)
    if old is None or _bild_path(new_id) is not None:
        return
    try:
        os.link(old, old.with_name(f"{new_id}{old.suffix}"))
    except OSError:
        pass  # no hardlink support here; the picture can be uploaded again


@router.get("/{artikel_id}/bild")
def read_artikel_bild(artikel_id: int):
    """Serve the article picture; 404 if the article has none."""
    path = _bild_path(artikel_id)
    if path is None:
        raise HTTPException(status_code=404, detail="No picture for this artikel")
    # Starlette adds ETag/Last-Modified from the file and answers 304 itself.
    return FileResponse(
        path, media_type=BILD_TYPES[path.suffix], headers={"Cache-Control": "no-store"}
    )


@router.put("/{artikel_id}/bild")
def upload_artikel_bild(artikel_id: int, bild: UploadFile, session: SessionDep):
    """Replace the picture of an article (JPEG, PNG or WebP, max. 5 MB).

    Raises 404 for an unknown article, 413 for oversized uploads and 415 for
    other formats. The type comes from the content; the old file is removed.
    """
    if not session.get(Artikel, artikel_id):
        raise HTTPException(status_code=404, detail="Artikel not found")
    data = bild.file.read(MAX_BILD_BYTES + 1)
    if len(data) > MAX_BILD_BYTES:
        raise HTTPException(status_code=413, detail="Bild too large (max. 5 MB)")
    _speichere_bild(artikel_id, data)
    return {"bild": f"/artikel/{artikel_id}/bild"}


@router.post("/{artikel_id}/bild/online")
def download_artikel_bild(artikel_id: int, session: SessionDep):
    """Fetch the picture from the supplier's online shop and store it.

    Raises 400 when no shop lookup exists for the supplier, 404 when the shop
    has no picture and 502 when the shop cannot be reached or parsed.
    """
    artikel = session.get(Artikel, artikel_id)
    if not artikel:
        raise HTTPException(status_code=404, detail="Artikel not found")
    funktion = _online_bild_funktion(artikel.lieferant)
    if funktion is None:
        raise HTTPException(status_code=400, detail="Keine Online-Bild-Quelle bekannt")
    _speichere_bild(artikel_id, _hole_online_bild(funktion, artikel.artikel_nr))
    return {"bild": f"/artikel/{artikel_id}/bild"}


@router.post("/bild/online")
def fetch_online_bild(artikel_nr: str, lieferant_id: int, session: SessionDep):
    """Return the supplier shop picture without storing it.

    Used by the client's new-article form, which only knows the article id
    after saving and stores the picture itself via `PUT /artikel/{id}/bild`.
    """
    funktion = _online_bild_funktion(session.get(Lieferant, lieferant_id))
    if funktion is None:
        raise HTTPException(status_code=400, detail="Keine Online-Bild-Quelle bekannt")
    data = _hole_online_bild(funktion, artikel_nr)
    ext = _bild_extension(data)
    if ext is None:
        raise HTTPException(status_code=415, detail="Only JPEG, PNG or WebP pictures")
    return Response(content=data, media_type=BILD_TYPES[ext])


@router.delete("/{artikel_id}/bild")
def delete_artikel_bild(artikel_id: int, session: SessionDep):
    """Delete the picture of an article; 404 if there is none."""
    if not session.get(Artikel, artikel_id):
        raise HTTPException(status_code=404, detail="Artikel not found")
    path = _bild_path(artikel_id)
    if path is None:
        raise HTTPException(status_code=404, detail="No picture for this artikel")
    path.unlink()
    return {"message": "Bild deleted"}


def _artikel_public(a: Artikel) -> ArtikelPublic:
    """Add the joined product group, supplier and Pfand data to an article."""
    return ArtikelPublic.model_validate(a, update={
        "produktgruppen_name": a.produktgruppe.produktgruppen_name if a.produktgruppe else None,
        "lieferant_name": a.lieferant.lieferant_name if a.lieferant else None,
        "lieferant_kurzname": a.lieferant.lieferant_kurzname if a.lieferant else None,
        "pfand_artikel_id": a.produktgruppe.pfand.artikel_id if a.produktgruppe and a.produktgruppe.pfand else None,
        "pfand_wert": a.produktgruppe.pfand.artikel.vk_preis \
            if a.produktgruppe and a.produktgruppe.pfand and \
                a.produktgruppe.pfand.artikel else None
    })


def _search_conditions(search_string: str):
    """One condition per term: every term must match one of the search fields."""
    conditions = []
    for term in search_string.split():
        condition = (
            Artikel.artikel_name.contains(term) |
            Artikel.kurzname.contains(term) |
            Artikel.artikel_nr.contains(term) |
            Lieferant.lieferant_name.contains(term) |
            Lieferant.lieferant_kurzname.contains(term) |
            Artikel.barcode.contains(term) |
            Artikel.herkunft.contains(term) |
            Artikel.kommentare.contains(term)
        )
        # A numeric term also matches the exact article id.
        if term.isdigit():
            condition = condition | (Artikel.artikel_id == int(term))
        conditions.append(condition)
    return conditions


# Sortable columns of the article table. The client sends the field name, so an
# arbitrary attribute can never reach the query.
ARTIKEL_SORT = {
    "artikel_id": Artikel.artikel_id,
    "artikel_nr": Artikel.artikel_nr,
    "artikel_name": Artikel.artikel_name,
    "kurzname": Artikel.kurzname,
    "menge": Artikel.menge,
    "einheit": Artikel.einheit,
    "barcode": Artikel.barcode,
    "herkunft": Artikel.herkunft,
    "vpe": Artikel.vpe,
    "setgroesse": Artikel.setgroesse,
    "vk_preis": Artikel.vk_preis,
    "empf_vk_preis": Artikel.empf_vk_preis,
    "ek_rabatt": Artikel.ek_rabatt,
    "ek_preis": Artikel.ek_preis,
    "variabler_preis": Artikel.variabler_preis,
    "sortiment": Artikel.sortiment,
    "lieferbar": Artikel.lieferbar,
    "beliebtheit": Artikel.beliebtheit,
    "bestand": Artikel.bestand,
    "bio": Artikel.bio,
    "vegan": Artikel.vegan,
    "kommentare": Artikel.kommentare,
    "von": Artikel.von,
    "bis": Artikel.bis,
    "aktiv": Artikel.aktiv,
    "produktgruppen_name": Produktgruppe.produktgruppen_name,
    "lieferant_name": Lieferant.lieferant_name,
    "lieferant_kurzname": Lieferant.lieferant_kurzname,
}


@router.get("/")
def read_artikel(
    session: SessionDep, aktiv_only: bool = True,
    search_string: str = "",
    barcode: str = "", artikel_nr: str = "", artikel_name: str = "",
    lieferant_id: int = 0, produktgruppen_id: int = 0,
    offset: int = 0, limit: Annotated[int, Query(le=100)] = 100
    ) -> list[ArtikelPublic]:
    """List articles with filters and pagination.

    `aktiv_only` (default) hides deactivated versions. Filters are applied in
    this precedence: `search_string` (all space separated terms must match),
    `barcode`, `artikel_nr` (plus `lieferant_id`), `lieferant_id`,
    `produktgruppen_id`, `artikel_name`.
    """
    selection = select(Artikel).join(Produktgruppe).join(Lieferant)
    if aktiv_only:
        selection = selection.where(Artikel.aktiv == True)
    if search_string:
        for condition in _search_conditions(search_string):
            selection = selection.where(condition)
    elif barcode:
        selection = selection.where(Artikel.barcode == barcode)
    elif artikel_nr and lieferant_id:
        selection = selection.where(Artikel.artikel_nr == artikel_nr).where(Artikel.lieferant_id == lieferant_id)
    elif artikel_nr:
        selection = selection.where(Artikel.artikel_nr.contains(artikel_nr))
    elif lieferant_id:
        selection = selection.where(Artikel.lieferant_id == lieferant_id)
    elif produktgruppen_id:
        selection = selection.where(Artikel.produktgruppen_id == produktgruppen_id)
    elif artikel_name:
        # Space separated terms must all match (in any order), e.g.
        # "bio apfel" finds "Apfel bio" and "Bio-Apfel".
        for term in artikel_name.split():
            selection = selection.where(
                Artikel.artikel_name.contains(term) | Artikel.kurzname.contains(term))
    artikel = paginate(session, selection, offset, limit, Artikel.artikel_name, Artikel.lieferant_id)
    return [_artikel_public(a) for a in artikel]


def _gruppe_und_untergruppen(session: Session, produktgruppen_id: int) -> list[int]:
    """The group itself plus its subgroups, using the (toplevel, sub, subsub) path."""
    gruppe = session.get(Produktgruppe, produktgruppen_id)
    if not gruppe:
        raise HTTPException(status_code=404, detail="Produktgruppe not found")
    if gruppe.subsub_id is not None:
        return [produktgruppen_id]
    selection = select(Produktgruppe.produktgruppen_id).where(
        Produktgruppe.toplevel_id == gruppe.toplevel_id)
    if gruppe.sub_id is not None:
        selection = selection.where(Produktgruppe.sub_id == gruppe.sub_id)
    return list(session.exec(selection).all())


def zaehle_neu(session: Session, produktgruppen_id: int, lieferant_id: int) -> None:
    """Recount `n_artikel`/`n_artikel_rekursiv` for the group, its parents and the supplier.

    Same values the client shows as badges in the product group tree, cached in
    the DB so the tree does not count on every request.
    """
    gruppe = session.get(Produktgruppe, produktgruppen_id)
    gruppen = [gruppe]
    if gruppe and gruppe.sub_id is not None:
        gruppen.append(session.exec(select(Produktgruppe).where(
            Produktgruppe.toplevel_id == gruppe.toplevel_id,
            Produktgruppe.sub_id.is_(None))).first())
        if gruppe.subsub_id is not None:
            gruppen.append(session.exec(select(Produktgruppe).where(
                Produktgruppe.toplevel_id == gruppe.toplevel_id,
                Produktgruppe.sub_id == gruppe.sub_id,
                Produktgruppe.subsub_id.is_(None))).first())
    for g in gruppen:
        if g is None:
            continue
        g.n_artikel = session.exec(select(func.count(Artikel.artikel_id)).where(
            Artikel.produktgruppen_id == g.produktgruppen_id,
            Artikel.aktiv == True)).one()
        g.n_artikel_rekursiv = session.exec(select(func.count(Artikel.artikel_id)).where(
            Artikel.produktgruppen_id.in_(_gruppe_und_untergruppen(session, g.produktgruppen_id)),
            Artikel.aktiv == True)).one()
        session.add(g)

    lieferant = session.get(Lieferant, lieferant_id)
    if lieferant:
        lieferant.n_artikel = session.exec(select(func.count(Artikel.artikel_id)).where(
            Artikel.lieferant_id == lieferant_id, Artikel.aktiv == True)).one()
        session.add(lieferant)


@router.get("/uebersicht")
def read_artikel_uebersicht(
    session: SessionDep, aktiv_only: bool = True,
    sortiment_only: bool = False,
    search_string: str = "", produktgruppen_id: int = 0,
    rekursiv: bool = False,
    offset: int = 0, limit: Annotated[int, Query(le=100)] = 100,
    order_by: str = "artikel_name", order_dir: str = "asc"
    ) -> dict:
    """One page of the article table plus the total count, for DataTables.

    `search_string` and `produktgruppen_id` are combined here (the plain list
    endpoint treats them as alternatives), so the client can search inside a
    product group. `rekursiv` also includes the articles of the subgroups.
    """
    conditions = []
    if aktiv_only:
        conditions.append(Artikel.aktiv == True)
    if sortiment_only:
        conditions.append(Artikel.sortiment == True)
    if produktgruppen_id:
        if rekursiv:
            conditions.append(Artikel.produktgruppen_id.in_(
                _gruppe_und_untergruppen(session, produktgruppen_id)))
        else:
            conditions.append(Artikel.produktgruppen_id == produktgruppen_id)
    conditions.extend(_search_conditions(search_string))

    gesamt = session.exec(
        select(func.count(Artikel.artikel_id))
        .join(Produktgruppe).join(Lieferant).where(*conditions)
    ).one()
    column = ARTIKEL_SORT.get(order_by, Artikel.artikel_name)
    direction = column.desc() if order_dir == "desc" else column.asc()
    artikel = session.exec(
        select(Artikel).join(Produktgruppe).join(Lieferant).where(*conditions)
        .order_by(direction, Artikel.artikel_id).offset(offset).limit(limit)
    ).all()
    return {"artikel": [_artikel_public(a) for a in artikel], "gesamt": gesamt}


@router.get("/{artikel_id}")
def read_single_artikel(artikel_id: int, session: SessionDep) -> ArtikelPublic:
    """Read one article incl. product group, supplier and Pfand details."""
    artikel = session.get(Artikel, artikel_id)
    if not artikel:
        raise HTTPException(status_code=404, detail="Artikel not found")
    artikel = ArtikelPublic.model_validate(artikel, update={
            "produktgruppen_name": artikel.produktgruppe.produktgruppen_name if artikel.produktgruppe else None,
            "lieferant_name": artikel.lieferant.lieferant_name if artikel.lieferant else None,
        "lieferant_kurzname": artikel.lieferant.lieferant_kurzname if artikel.lieferant else None,
            "pfand_artikel_id": artikel.produktgruppe.pfand.artikel_id if artikel.produktgruppe and artikel.produktgruppe.pfand else None,
            "pfand_wert": artikel.produktgruppe.pfand.artikel.vk_preis \
                if artikel.produktgruppe and artikel.produktgruppe.pfand and \
                    artikel.produktgruppe.pfand.artikel else None
        })
    return artikel


@router.post("/", response_model=ArtikelPublic)
def create_artikel(artikel: ArtikelCreate, session: SessionDep):
    """Create an article; 400 if supplier and artikel_nr already exist."""
    new_artikel = Artikel.model_validate(artikel)

    # Check if this article already exists (combination of lieferant_id and artikel_nr)
    # artikel = session.get(Artikel, (new_artikel.lieferant_id, new_artikel.artikel_nr))
    # if artikel:
    #     raise HTTPException(status_code=400, detail="Artikel already exists")
    artikel_list = read_artikel(
        session,
        aktiv_only=True,
        artikel_nr=new_artikel.artikel_nr, lieferant_id=new_artikel.lieferant_id
    )
    if len(artikel_list) > 0:
        raise HTTPException(status_code=400, detail="Artikel already exists")

    new_artikel.artikel_id = None # whatever has been set here, unset it so that the ID will be set by the DB
    new_artikel.von = datetime.now(timezone.utc)
    new_artikel.bis = None
    new_artikel.aktiv = True

    session.add(new_artikel)
    zaehle_neu(session, new_artikel.produktgruppen_id, new_artikel.lieferant_id)
    session.commit()
    session.refresh(new_artikel)
    new_artikel = ArtikelPublic.model_validate(new_artikel, update={
        "produktgruppen_name": new_artikel.produktgruppe.produktgruppen_name if new_artikel.produktgruppe else None,
        "lieferant_name": new_artikel.lieferant.lieferant_name if new_artikel.lieferant else None,
        "lieferant_kurzname": new_artikel.lieferant.lieferant_kurzname if new_artikel.lieferant else None,
        "pfand_artikel_id": new_artikel.produktgruppe.pfand.artikel_id if new_artikel.produktgruppe and new_artikel.produktgruppe.pfand else None,
        "pfand_wert": new_artikel.produktgruppe.pfand.artikel.vk_preis \
            if new_artikel.produktgruppe and new_artikel.produktgruppe.pfand and \
                new_artikel.produktgruppe.pfand.artikel else None
    })
    return new_artikel


def delete_artikel_intern(artikel_id: int, session: SessionDep):
    """Deactivate an article and set its `bis` date (used by versioning).

    Raises 404 if missing and 400 if already deactivated. Articles are never
    deleted, so old sales keep their reference.
    """
    artikel = session.get(Artikel, artikel_id)
    if not artikel:
        raise HTTPException(status_code=404, detail="Artikel not found")
    if artikel.aktiv == False:
        raise HTTPException(status_code=400, detail="Artikel already deactivated")
    artikel.aktiv = False
    artikel.bis = datetime.now(timezone.utc)
    session.add(artikel)
    zaehle_neu(session, artikel.produktgruppen_id, artikel.lieferant_id)
    session.commit()
    session.refresh(artikel) # needed, or returned article will be empty
    return artikel


@router.delete("/{artikel_id}")
def delete_artikel(artikel_id: int, session: SessionDep):
    """Deactivate an article instead of deleting the row."""
    delete_artikel_intern(artikel_id, session)
    return {"message": "Artikel deactivated"}


@router.patch("/{artikel_id}", response_model=ArtikelPublic)
def update_artikel(artikel_id: int, artikel: ArtikelUpdate, session: SessionDep):
    """Update an article, creating a new version when needed.

    Changes to `bestand`, `beliebtheit`, `lieferbar` and `sortiment` are applied
    in place. Any other change deactivates the row and creates a new version
    that shares the picture. Raises 400 for deactivated articles or no changes.
    """
    print("Update artikel:", artikel_id, artikel)

    old_artikel = session.get(Artikel, artikel_id)
    if not old_artikel:
        raise HTTPException(status_code=404, detail="Artikel not found")
    if old_artikel.aktiv == False:
        raise HTTPException(status_code=400, detail="Cannot update deactivated artikel")
    artikel_data = artikel.model_dump(exclude_unset=True)

    changed_keys = []
    for key, value in artikel_data.items():
        if value is not None:
            print(f"  {key} = {value}")
            old_value = old_artikel.__dict__.get(key, None)
            print(f"    old value: {old_value}")
            if old_value != value:
                print("    value of", key, "changed")
                changed_keys.append(key)

    # If there are no changes, just return the old article
    if len(changed_keys) == 0:
        # return old_artikel
        raise HTTPException(status_code=400, detail="No changes to artikel")

    # If the changes were only to fields that do not require a new article, just update the article
    non_versioned_fields = ['bestand', 'beliebtheit', 'lieferbar', 'sortiment']
    if all(key in non_versioned_fields for key in changed_keys):
        for key, value in artikel_data.items():
            setattr(old_artikel, key, value)
        session.add(old_artikel)
        session.commit()
        session.refresh(old_artikel)
        old_artikel = ArtikelPublic.model_validate(old_artikel, update={
            "produktgruppen_name": old_artikel.produktgruppe.produktgruppen_name if old_artikel.produktgruppe else None,
            "lieferant_name": old_artikel.lieferant.lieferant_name if old_artikel.lieferant else None,
            "lieferant_kurzname": old_artikel.lieferant.lieferant_kurzname if old_artikel.lieferant else None,
            "pfand_artikel_id": old_artikel.produktgruppe.pfand.artikel_id if old_artikel.produktgruppe and old_artikel.produktgruppe.pfand else None,
            "pfand_wert": old_artikel.produktgruppe.pfand.artikel.vk_preis \
                if old_artikel.produktgruppe and old_artikel.produktgruppe.pfand and \
                    old_artikel.produktgruppe.pfand.artikel else None
        })
        return old_artikel
    
    # Instead we just deactivate the article and create a new one
    old_artikel = delete_artikel_intern(artikel_id, session)
    old_artikel_data = old_artikel.model_dump(exclude_unset=False)
    for key, value in artikel_data.items():
        old_artikel_data[key] = value
    new_artikel = create_artikel(old_artikel_data, session)
    _link_bild(artikel_id, new_artikel.artikel_id)

    return new_artikel
