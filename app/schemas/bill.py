from datetime import datetime
from typing import Optional, List
from uuid import UUID
from decimal import Decimal
from pydantic import BaseModel
from .bill_item import BillItemCreate, BillItemResponse


class BillBase(BaseModel):
    customer_id: Optional[UUID] = None
    bill_number: str
    bill_date: datetime
    sub_total: Decimal
    discount_amount: Decimal
    discount_percentage: Decimal
    tax_amount: Decimal
    total_amount: Decimal
    payment_method: str
    paid_amount: Decimal
    balance_amount: Decimal
    returned_amount: Decimal = 0
    status: Optional[str] = "completed"
    notes: Optional[str] = None
    docter_name: Optional[str] = None
    doctor_reg_no: Optional[str] = None
    patient_name: Optional[str] = None
    patient_address: Optional[str] = None
    taxable_amount: Optional[Decimal] = None
    cgst_amount: Optional[Decimal] = None
    sgst_amount: Optional[Decimal] = None
    igst_amount: Optional[Decimal] = None
    fy: Optional[str] = None
    serial: Optional[int] = None
    cancel_reason: Optional[str] = None
    cancelled_at: Optional[datetime] = None

class BillCreate(BaseModel):
    """Schema for creating a bill. Totals are calculated by backend."""
    customer_id: Optional[UUID] = None
    # Ignored: the server assigns the number (PREFIX/FY/serial). Kept optional
    # so older clients that still send it keep working.
    bill_number: Optional[str] = None
    bill_date: datetime
    payment_method: str
    paid_amount: Decimal
    # Ignored: worked out as total_amount - paid_amount.
    balance_amount: Optional[Decimal] = None
    status: Optional[str] = "completed"
    notes: Optional[str] = None
    docter_name: Optional[str] = None
    # Needed when a Schedule H or H1 medicine is sold. patient_name falls
    # back to the customer's name.
    doctor_reg_no: Optional[str] = None
    patient_name: Optional[str] = None
    patient_address: Optional[str] = None
    bill_items: List[BillItemCreate]  # Nested bill items
    # sub_total, discount_amount, discount_percentage, tax_amount, total_amount are calculated by backend

class BillUpdate(BaseModel):
    """Limited update: business fields only. Items and totals are immutable after creation."""
    payment_method: Optional[str] = None
    paid_amount: Optional[Decimal] = None
    balance_amount: Optional[Decimal] = None
    status: Optional[str] = None
    notes: Optional[str] = None
    docter_name: Optional[str] = None
    doctor_reg_no: Optional[str] = None
    patient_name: Optional[str] = None
    patient_address: Optional[str] = None
    # Required when status changes to cancelled or refunded.
    cancel_reason: Optional[str] = None


class BillCancel(BaseModel):
    reason: str

class BillResponse(BillBase):
    id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class BillDetailResponse(BillResponse):
    """One bill with its lines. The line ids are needed to record returns."""
    bill_items: List[BillItemResponse] = []
