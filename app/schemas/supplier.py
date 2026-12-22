from pydantic import BaseModel, EmailStr, field_validator
from .store import GSTIN_RE
from typing import Optional
from datetime import datetime, date
from decimal import Decimal
from uuid import UUID

class SupplierBase(BaseModel):
    supplier_name: str
    contact_person: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[EmailStr] = None
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    gst_number: Optional[str] = None
    drug_license_number: Optional[str] = None
    drug_license_expiry: Optional[date] = None
    credit_days: int = 15
    opening_balance: Decimal = 0
    is_active: bool = True

def check_gstin(v):
    if v is None:
        return None
    v = str(v).strip().upper()
    if not v:
        return None
    if not GSTIN_RE.match(v):
        raise ValueError("GSTIN must be 15 characters, like 27ABCDE1234F1Z5")
    return v


def blank_none(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


class SupplierCreate(SupplierBase):
    _gstin = field_validator("gst_number", mode="before")(classmethod(lambda cls, v: check_gstin(v)))
    _dl = field_validator("drug_license_number", mode="before")(classmethod(lambda cls, v: blank_none(v)))


class SupplierUpdate(BaseModel):
    supplier_name: Optional[str] = None
    contact_person: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[EmailStr] = None
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    gst_number: Optional[str] = None
    drug_license_number: Optional[str] = None
    drug_license_expiry: Optional[date] = None
    credit_days: Optional[int] = None
    is_active: Optional[bool] = None

    _gstin = field_validator("gst_number", mode="before")(classmethod(lambda cls, v: check_gstin(v)))
    _dl = field_validator("drug_license_number", mode="before")(classmethod(lambda cls, v: blank_none(v)))

class SupplierResponse(SupplierBase):
    id: UUID
    user_id: UUID
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    
    class Config:
        from_attributes = True