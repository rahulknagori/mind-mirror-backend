import re
from datetime import date, datetime
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, field_validator, model_validator

GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")


def _blank_to_none(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


class StoreSettingsIn(BaseModel):
    shop_name: str
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    state_code: Optional[str] = None
    pincode: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    gstin: Optional[str] = None
    drug_license_20: Optional[str] = None
    drug_license_21: Optional[str] = None
    drug_license_expiry: Optional[date] = None
    pharmacist_name: Optional[str] = None
    pharmacist_reg_no: Optional[str] = None
    bill_prefix: str = "INV"
    bill_footer: Optional[str] = None

    @field_validator("*", mode="before")
    @classmethod
    def strip_blanks(cls, v):
        return _blank_to_none(v)

    @field_validator("shop_name")
    @classmethod
    def shop_name_needed(cls, v):
        if not v:
            raise ValueError("Shop name is required")
        return v

    @field_validator("gstin")
    @classmethod
    def check_gstin(cls, v):
        if v is None:
            return v
        v = v.upper()
        if not GSTIN_RE.match(v):
            raise ValueError("GSTIN must be 15 characters, like 27ABCDE1234F1Z5")
        return v

    @field_validator("state_code")
    @classmethod
    def check_state_code(cls, v):
        if v is None:
            return v
        if not re.fullmatch(r"\d{2}", v) or not 1 <= int(v) <= 38:
            raise ValueError("State code is the 2-digit GST code, e.g. 27 for Maharashtra")
        return v

    @field_validator("pincode")
    @classmethod
    def check_pincode(cls, v):
        if v is not None and not re.fullmatch(r"[1-9]\d{5}", v):
            raise ValueError("Pincode must be 6 digits")
        return v

    @field_validator("bill_prefix", mode="before")
    @classmethod
    def check_prefix(cls, v):
        v = (_blank_to_none(v) or "INV").upper()
        if not re.fullmatch(r"[A-Z0-9-]{1,10}", v):
            raise ValueError("Bill prefix: up to 10 letters, digits or dashes")
        return v

    @model_validator(mode="after")
    def state_code_matches_gstin(self):
        if self.gstin:
            from_gstin = self.gstin[:2]
            if self.state_code and self.state_code != from_gstin:
                raise ValueError(f"State code {self.state_code} does not match GSTIN (starts with {from_gstin})")
            self.state_code = from_gstin
        return self


class StoreSettingsOut(StoreSettingsIn):
    id: UUID
    user_id: UUID
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# Fields a bill legally needs. Missing ones are reported, not blocked, so a
# new shop can start entering data before every licence number is at hand.
REQUIRED_FOR_BILLING = {
    "shop_name": "Shop name",
    "address": "Address",
    "drug_license_20": "Drug licence (Form 20)",
    "drug_license_21": "Drug licence (Form 21)",
    "pharmacist_name": "Pharmacist name",
    "pharmacist_reg_no": "Pharmacist registration number",
    "gstin": "GSTIN",
}


def missing_fields(settings) -> List[str]:
    if settings is None:
        return list(REQUIRED_FOR_BILLING.values())
    return [label for field, label in REQUIRED_FOR_BILLING.items() if not getattr(settings, field, None)]
