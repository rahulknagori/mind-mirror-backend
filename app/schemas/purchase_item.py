from pydantic import BaseModel
from typing import Optional
from uuid import UUID
from decimal import Decimal


class PurchaseItemBase(BaseModel):
    medicine_id: UUID
    medicine_name: str
    batch_number: Optional[str] = None
    expiry_date: Optional[str] = None
    mrp: Optional[Decimal] = None
    purchase_price: Decimal
    quantity: int
    free_quantity: int = 0
    ptr: Optional[Decimal] = None
    pack_size: Optional[int] = None
    hsn_code: Optional[str] = None
    discount_amount: Decimal = 0
    tax_rate: Decimal = 0
    tax_amount: Decimal = 0
    line_total: Decimal
    taxable_amount: Optional[Decimal] = None
    cgst_amount: Optional[Decimal] = None
    sgst_amount: Optional[Decimal] = None
    igst_amount: Optional[Decimal] = None


class PurchaseItemCreate(BaseModel):
    """Schema for creating a purchase item. tax_amount and line_total are calculated by backend."""
    medicine_id: UUID
    medicine_name: str
    batch_number: Optional[str] = None
    expiry_date: Optional[str] = None
    mrp: Optional[Decimal] = None
    purchase_price: Decimal      # per pack, before GST
    quantity: int                # packs billed
    free_quantity: int = 0       # free packs on a scheme, e.g. 1 for "10+1"
    ptr: Optional[Decimal] = None  # price to retailer per pack before GST; defaults to purchase_price
    hsn_code: Optional[str] = None  # defaults to the medicine's
    discount_amount: Decimal = 0
    tax_rate: Decimal = 0        # GST %, added on top
    # tax_amount and line_total are calculated by backend, not sent from frontend


class PurchaseItemResponse(PurchaseItemBase):
    id: UUID
    purchase_id: UUID

    class Config:
        from_attributes = True
