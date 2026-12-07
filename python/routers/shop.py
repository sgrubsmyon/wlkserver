"""Shop master data for customer-facing output (customer display, receipt)."""
from fastapi import APIRouter

from ..business.receipt import shop_lines

router = APIRouter(prefix="/shop", tags=["shop"])


@router.get("/")
def read_shop() -> dict:
    """Shop name and contact data from the environment (`RECEIPT_*`, `DSFINVK_*`).

    Same source as the receipt header, so the customer display can greet with the
    shop name without duplicating it in the client config.
    """
    name, address, phone, url = shop_lines()
    return {"name": name, "address": address, "phone": phone, "url": url}
