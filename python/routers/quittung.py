"""Public receipt PDFs addressed by their random token."""
from fastapi import APIRouter, HTTPException, Response
from sqlmodel import select

from ..business.receipt import build_receipt, render_pdf
from ..models import Verkauf, VerkaufPdf
from ..session import SessionDep

router = APIRouter(prefix="/quittung", tags=["quittung"])


@router.get("/{token}.pdf")
def read_quittung_pdf(token: str, session: SessionDep) -> Response:
    """Render the stored receipt as PDF; the unguessable token is the capability."""
    row = session.exec(select(VerkaufPdf).where(VerkaufPdf.token == token)).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Quittung not found")
    verkauf = session.get(Verkauf, row.rechnungs_nr)
    if verkauf is None:
        raise HTTPException(status_code=404, detail="Verkauf not found")
    pdf = render_pdf(build_receipt(session, verkauf))
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{token}.pdf"',
            "Cache-Control": "no-store",
            "X-Robots-Tag": "noindex, nofollow",
            "Referrer-Policy": "no-referrer",
        },
    )
