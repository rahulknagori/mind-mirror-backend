from pydantic import BaseModel, EmailStr
from typing import Optional
from datetime import datetime
from decimal import Decimal
from uuid import UUID


class CustomerBase(BaseModel):
    name: str
    phone: Optional[str] = None
    email: Optional[EmailStr] = None
    address: Optional[str] = None
    age: Optional[int] = None
    gender: Optional[str] = None
    credit_limit: Decimal = 0
    outstanding_balance: Decimal = 0
    is_active: bool = True


class CustomerCreate(CustomerBase):
    # outstanding_balance here is the opening balance (old udhaar from before
    # this system). After that it changes only through bills, payments and returns.
    pass


class CustomerUpdate(BaseModel):
    """outstanding_balance can't be edited; record a payment instead."""
    name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[EmailStr] = None
    address: Optional[str] = None
    age: Optional[int] = None
    gender: Optional[str] = None
    credit_limit: Optional[Decimal] = None   # 0 = no limit
    is_active: Optional[bool] = None


class CustomerPayment(BaseModel):
    amount: Decimal
    payment_method: str = "cash"
    note: Optional[str] = None
    payment_date: Optional[datetime] = None


class CustomerResponse(CustomerBase):
    id: UUID
    user_id: UUID
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    
    class Config:
        from_attributes = True
