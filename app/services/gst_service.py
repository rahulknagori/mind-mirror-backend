"""Prices, loose quantities and GST.

Sales (bills)
- The selling price is per pack and already includes GST (Indian MRP is
  GST-inclusive). GST is taken out of the price, not added on top:
      taxable = line_total * 100 / (100 + rate);  GST = line_total - taxable
- Counter sales are inside the shop's state, so GST splits into equal CGST
  and SGST.
- A line can sell full packs plus loose units: 2 strips + 3 tablets of a
  strip of 10 is quantity=2, loose_quantity=3. Loose units are priced at
  price / pack_size.

Purchases
- The purchase price excludes GST; GST is added on top, as on the supplier's
  invoice. A supplier whose GSTIN is from another state charges IGST.
"""
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Dict, List, Optional, Sequence

from ..core.enums import GST_RATES

ZERO = Decimal("0")
HUNDRED = Decimal("100")
PAISA = Decimal("0.01")


def money(x) -> Decimal:
    return Decimal(x).quantize(PAISA, rounding=ROUND_HALF_UP)


def valid_rate(rate) -> bool:
    try:
        return Decimal(rate) in GST_RATES
    except Exception:
        return False


def split_tax(tax: Decimal, interstate: bool) -> Dict[str, Decimal]:
    if interstate:
        return {"cgst_amount": ZERO, "sgst_amount": ZERO, "igst_amount": tax}
    cgst = money(tax / 2)
    return {"cgst_amount": cgst, "sgst_amount": tax - cgst, "igst_amount": ZERO}


@dataclass
class PricedLine:
    gross: Decimal          # price * packs + loose units, before discount
    discount: Decimal
    line_total: Decimal     # what the customer pays (GST inside)
    taxable_amount: Decimal
    tax_amount: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    tax_rate: Decimal
    units: int
    pack_size: int


def price_sale_line(selling_price: Decimal, quantity: int, loose: int, pack_size: int,
                    discount: Decimal, rate: Decimal) -> PricedLine:
    pack_size = max(int(pack_size or 1), 1)
    gross = money(Decimal(selling_price) * quantity + Decimal(selling_price) * loose / pack_size)
    discount = min(max(money(discount or 0), ZERO), gross)
    total = gross - discount
    rate = Decimal(rate or 0)
    taxable = money(total * HUNDRED / (HUNDRED + rate))
    tax = total - taxable
    return PricedLine(
        gross=gross, discount=discount, line_total=total, taxable_amount=taxable,
        tax_amount=tax, tax_rate=rate, units=quantity * pack_size + loose, pack_size=pack_size,
        **split_tax(tax, interstate=False),
    )


def price_purchase_line(purchase_price: Decimal, quantity: int, discount: Decimal,
                        rate: Decimal, interstate: bool) -> Dict[str, Decimal]:
    gross = money(Decimal(purchase_price) * quantity)
    discount = min(max(money(discount or 0), ZERO), gross)
    taxable = gross - discount
    tax = money(taxable * Decimal(rate or 0) / HUNDRED)
    return {
        "gross": gross, "discount": discount, "taxable_amount": taxable,
        "tax_amount": tax, "line_total": taxable + tax, **split_tax(tax, interstate),
    }


def sum_lines(lines: Sequence, gross_key: str = "gross") -> Dict[str, Decimal]:
    """Header totals from priced lines (PricedLine objects or dicts)."""
    def get(l, k):
        return getattr(l, k) if not isinstance(l, dict) else l[k]
    sub_total = sum((get(l, gross_key) for l in lines), ZERO)
    discount = sum((get(l, "discount") for l in lines), ZERO)
    out = {
        "sub_total": sub_total,
        "discount_amount": discount,
        "discount_percentage": money(discount * HUNDRED / sub_total) if sub_total > 0 else ZERO,
        "total_amount": sum((get(l, "line_total") for l in lines), ZERO),
    }
    for k in ("tax_amount", "taxable_amount", "cgst_amount", "sgst_amount", "igst_amount"):
        out[k] = sum((get(l, k) for l in lines), ZERO)
    return out


def is_interstate(supplier_gstin: Optional[str], store_state_code: Optional[str]) -> bool:
    """True only when both are known and the supplier's state differs."""
    code = (supplier_gstin or "").strip()[:2]
    return bool(code.isdigit() and store_state_code and code != store_state_code)
