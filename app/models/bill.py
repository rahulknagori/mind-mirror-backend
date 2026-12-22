from sqlalchemy import Column, DateTime, ForeignKey, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
import uuid
from ..core.database import Base

class Bill(Base):
    __tablename__ = "bills"
    __table_args__ = (UniqueConstraint("user_id", "bill_number", name="uq_bills_user_bill_number"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, index=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True)
    customer_id = Column(UUID(as_uuid=True), ForeignKey('customers.id'), nullable=True, index=True)

    # Server-assigned: PREFIX/FY/serial, e.g. INV/2026-27/00042. Unique per account.
    # Drafts carry DRAFT-xxxxxxxx and get a real number when completed.
    bill_number = Column(String(50), nullable=False, index=True)
    fy = Column(String(7), nullable=True)
    serial = Column(Integer, nullable=True)
    bill_date = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    sub_total = Column(Numeric(12, 2), nullable=False, default=0)
    discount_amount = Column(Numeric(12, 2), nullable=False, default=0)
    discount_percentage = Column(Numeric(5, 2), nullable=False, default=0)
    tax_amount = Column(Numeric(12, 2), nullable=False, default=0)
    total_amount = Column(Numeric(12, 2), nullable=False, default=0)

    payment_method = Column(String(20), nullable=False)
    paid_amount = Column(Numeric(12,2), nullable=False, default=0)
    balance_amount = Column(Numeric(12,2), nullable=False, default=0)  # total - paid - returned, never below 0
    returned_amount = Column(Numeric(12, 2), nullable=False, default=0, server_default="0")  # sum of credit notes

    status = Column(String(20), nullable=False, default="completed")

    notes = Column(String(500), nullable=True)
    docter_name = Column(String(255), nullable=True)
    doctor_reg_no = Column(String(100), nullable=True)
    patient_name = Column(String(255), nullable=True)
    patient_address = Column(String(500), nullable=True)

    taxable_amount = Column(Numeric(12, 2), nullable=True)
    cgst_amount = Column(Numeric(12, 2), nullable=True)
    sgst_amount = Column(Numeric(12, 2), nullable=True)
    igst_amount = Column(Numeric(12, 2), nullable=True)

    cancel_reason = Column(String(500), nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    bill_items = relationship("BillItem", back_populates="bill", cascade="all, delete-orphan")
    customer = relationship("Customer", back_populates="bills")

