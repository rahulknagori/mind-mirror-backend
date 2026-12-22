from datetime import datetime
from decimal import Decimal
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel


class SalesReturnLine(BaseModel):
    bill_item_id: UUID
    quantity: int = 0          # packs
    loose_quantity: int = 0    # extra units
    restock: bool = True       # False if damaged and not going back on the shelf


class SalesReturnCreate(BaseModel):
    bill_id: UUID
    return_date: Optional[datetime] = None
    reason: Optional[str] = None
    # What happens to money beyond what is still due on the bill:
    # cash = paid back now; credit = kept on the customer's account.
    refund_mode: str = "cash"
    items: List[SalesReturnLine]


class PurchaseReturnLine(BaseModel):
    batch_id: UUID
    quantity: int = 0          # packs
    loose_quantity: int = 0
    rate: Optional[Decimal] = None      # per pack before GST; defaults to the batch's cost
    tax_rate: Optional[Decimal] = None  # defaults to the purchase line's GST rate


class PurchaseReturnCreate(BaseModel):
    supplier_id: UUID
    return_date: Optional[datetime] = None
    reason: str = "expiry"     # expiry | damaged | other
    note: Optional[str] = None
    items: List[PurchaseReturnLine]
