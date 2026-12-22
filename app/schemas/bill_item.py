from pydantic import BaseModel
from typing import Optional
from uuid import UUID
from decimal import Decimal


class BillItemBase(BaseModel):
    medicine_id: UUID
    medicine_name: str
    batch_number: Optional[str] = None
    expiry_date: Optional[str] = None
    mrp: Decimal
    selling_price: Decimal
    quantity: int
    loose_quantity: int = 0
    pack_size: int = 1
    units: Optional[int] = None
    schedule: Optional[str] = None
    hsn_code: Optional[str] = None
    discount_amount: Decimal = 0
    tax_rate: Decimal = 0
    tax_amount: Decimal = 0
    line_total: Decimal
    taxable_amount: Optional[Decimal] = None
    cgst_amount: Optional[Decimal] = None
    sgst_amount: Optional[Decimal] = None
    igst_amount: Optional[Decimal] = None


class BillItemCreate(BaseModel):
    """Schema for creating a bill item. tax_amount and line_total are calculated by backend."""
    medicine_id: UUID
    medicine_name: str
    batch_number: Optional[str] = None
    expiry_date: Optional[str] = None
    mrp: Decimal
    selling_price: Decimal       # per pack, GST included
    quantity: int                # full packs (strips)
    loose_quantity: int = 0      # extra loose units (tablets), fewer than a pack
    discount_amount: Decimal = 0
    # Used only when the medicine has no gst_rate set.
    tax_rate: Decimal = 0
    # Optional: sell from this exact batch. If left out, the batch that expires first is used (FEFO).
    batch_id: Optional[UUID] = None
    # tax_amount and line_total are calculated by backend, not sent from frontend


class BillItemResponse(BillItemBase):
    id: UUID
    bill_id: UUID
    
    class Config:
        from_attributes = True
