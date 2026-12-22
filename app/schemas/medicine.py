import re
from pydantic import BaseModel, computed_field, field_validator
from typing import Optional
from datetime import datetime, date
from decimal import Decimal
from uuid import UUID

from ..core.enums import DrugSchedule, GST_RATES

SCHEDULES = [s.value for s in DrugSchedule]


def check_schedule(v):
    if v is None:
        return v
    v = str(v).strip().upper().replace("SCHEDULE", "").strip() or "OTC"
    if v not in SCHEDULES:
        raise ValueError(f"Schedule must be one of: {', '.join(SCHEDULES)}")
    return v


def check_hsn(v):
    if v is None:
        return v
    v = str(v).strip()
    if not v:
        return None
    if not re.fullmatch(r"\d{4}|\d{6}|\d{8}", v):
        raise ValueError("HSN code must be 4, 6 or 8 digits (medicines are usually 3004xxxx)")
    return v


def check_gst_rate(v):
    if v is None:
        return v
    if Decimal(v) not in GST_RATES:
        raise ValueError(f"GST rate must be one of: {', '.join(str(r) for r in GST_RATES)}")
    return Decimal(v)


def check_pack_size(v):
    if v is not None and not 1 <= v <= 1000:
        raise ValueError("Pack size must be between 1 and 1000")
    return v


class MedicineBase(BaseModel):
    name: str
    type: str
    brand_name: Optional[str] = None
    composition: Optional[str] = None
    batch_number: Optional[str] = None
    expiry_date: Optional[date] = None
    mrp: Decimal                    # per pack, GST included
    selling_price: Decimal          # per pack, GST included
    stock_quantity: int = 0         # in units: packs * pack_size + loose
    pack_size: int = 1              # units per pack, e.g. 10 tablets in a strip
    schedule: str = "OTC"           # OTC, G, H, H1 or X
    hsn_code: Optional[str] = None
    gst_rate: Optional[Decimal] = None

    _v_schedule = field_validator("schedule", mode="before")(classmethod(lambda cls, v: check_schedule(v)))
    _v_hsn = field_validator("hsn_code", mode="before")(classmethod(lambda cls, v: check_hsn(v)))
    _v_gst = field_validator("gst_rate")(classmethod(lambda cls, v: check_gst_rate(v)))
    _v_pack = field_validator("pack_size")(classmethod(lambda cls, v: check_pack_size(v)))


class MedicineCreate(MedicineBase):
    pass


class MedicineUpdate(BaseModel):
    name: Optional[str] = None
    type: Optional[str] = None
    brand_name: Optional[str] = None
    composition: Optional[str] = None
    batch_number: Optional[str] = None
    expiry_date: Optional[date] = None
    mrp: Optional[Decimal] = None
    selling_price: Optional[Decimal] = None
    stock_quantity: Optional[int] = None
    pack_size: Optional[int] = None
    schedule: Optional[str] = None
    hsn_code: Optional[str] = None
    gst_rate: Optional[Decimal] = None

    _v_schedule = field_validator("schedule", mode="before")(classmethod(lambda cls, v: check_schedule(v)))
    _v_hsn = field_validator("hsn_code", mode="before")(classmethod(lambda cls, v: check_hsn(v)))
    _v_gst = field_validator("gst_rate")(classmethod(lambda cls, v: check_gst_rate(v)))
    _v_pack = field_validator("pack_size")(classmethod(lambda cls, v: check_pack_size(v)))


class MedicineResponse(MedicineBase):
    id: UUID
    user_id: UUID
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @computed_field
    @property
    def stock_packs(self) -> int:
        return self.stock_quantity // max(self.pack_size or 1, 1)

    @computed_field
    @property
    def stock_loose(self) -> int:
        return self.stock_quantity % max(self.pack_size or 1, 1)

    class Config:
        from_attributes = True
