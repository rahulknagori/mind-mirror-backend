from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
import uuid
from ..core.database import Base


class SalesReturn(Base):
    """A customer returning medicines from a bill. Its number (CN/FY/serial)
    is the credit note. The amount first reduces what is still due on the
    bill; the rest is refunded in cash or kept as credit for the customer."""
    __tablename__ = "sales_returns"
    __table_args__ = (UniqueConstraint("user_id", "return_number", name="uq_sales_returns_user_number"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True)
    bill_id = Column(UUID(as_uuid=True), ForeignKey("bills.id"), nullable=False, index=True)
    customer_id = Column(UUID(as_uuid=True), ForeignKey("customers.id"), nullable=True, index=True)

    return_number = Column(String(50), nullable=False, index=True)
    fy = Column(String(7), nullable=False)
    serial = Column(Integer, nullable=False)
    return_date = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    reason = Column(String(500), nullable=True)

    taxable_amount = Column(Numeric(12, 2), nullable=False, default=0)
    cgst_amount = Column(Numeric(12, 2), nullable=False, default=0)
    sgst_amount = Column(Numeric(12, 2), nullable=False, default=0)
    igst_amount = Column(Numeric(12, 2), nullable=False, default=0)
    tax_amount = Column(Numeric(12, 2), nullable=False, default=0)
    total_amount = Column(Numeric(12, 2), nullable=False, default=0)

    adjusted_amount = Column(Numeric(12, 2), nullable=False, default=0)  # taken off the bill's balance due
    refund_amount = Column(Numeric(12, 2), nullable=False, default=0)    # paid back or credited
    refund_mode = Column(String(10), nullable=False, default="cash")     # cash | credit

    created_at = Column(DateTime(timezone=True), server_default=func.now())

    items = relationship("SalesReturnItem", back_populates="sales_return", cascade="all, delete-orphan")


class SalesReturnItem(Base):
    __tablename__ = "sales_return_items"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sales_return_id = Column(UUID(as_uuid=True), ForeignKey("sales_returns.id", ondelete="CASCADE"), nullable=False, index=True)
    bill_item_id = Column(UUID(as_uuid=True), ForeignKey("bill_items.id"), nullable=False, index=True)
    medicine_id = Column(UUID(as_uuid=True), ForeignKey("medicines.id"), nullable=False)
    medicine_name = Column(String(255), nullable=False)
    batch_number = Column(String(255), nullable=True)
    hsn_code = Column(String(8), nullable=True)

    quantity = Column(Integer, nullable=False, default=0)        # packs
    loose_quantity = Column(Integer, nullable=False, default=0)
    units = Column(Integer, nullable=False)
    restocked = Column(Boolean, nullable=False, default=True)    # False: damaged, not put back on the shelf

    tax_rate = Column(Numeric(5, 2), nullable=False, default=0)
    taxable_amount = Column(Numeric(12, 2), nullable=False, default=0)
    cgst_amount = Column(Numeric(10, 2), nullable=False, default=0)
    sgst_amount = Column(Numeric(10, 2), nullable=False, default=0)
    igst_amount = Column(Numeric(10, 2), nullable=False, default=0)
    amount = Column(Numeric(12, 2), nullable=False)              # GST included

    sales_return = relationship("SalesReturn", back_populates="items")


class PurchaseReturn(Base):
    """Stock sent back to a supplier (mostly expired). Its number
    (DN/FY/serial) is the debit note."""
    __tablename__ = "purchase_returns"
    __table_args__ = (UniqueConstraint("user_id", "return_number", name="uq_purchase_returns_user_number"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True)
    supplier_id = Column(UUID(as_uuid=True), ForeignKey("suppliers.id"), nullable=False, index=True)

    return_number = Column(String(50), nullable=False, index=True)
    fy = Column(String(7), nullable=False)
    serial = Column(Integer, nullable=False)
    return_date = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    reason = Column(String(20), nullable=False, default="expiry")   # expiry | damaged | other
    note = Column(String(500), nullable=True)

    is_interstate = Column(Boolean, nullable=False, default=False)
    taxable_amount = Column(Numeric(12, 2), nullable=False, default=0)
    cgst_amount = Column(Numeric(12, 2), nullable=False, default=0)
    sgst_amount = Column(Numeric(12, 2), nullable=False, default=0)
    igst_amount = Column(Numeric(12, 2), nullable=False, default=0)
    tax_amount = Column(Numeric(12, 2), nullable=False, default=0)
    total_amount = Column(Numeric(12, 2), nullable=False, default=0)

    created_at = Column(DateTime(timezone=True), server_default=func.now())

    items = relationship("PurchaseReturnItem", back_populates="purchase_return", cascade="all, delete-orphan")


class PurchaseReturnItem(Base):
    __tablename__ = "purchase_return_items"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    purchase_return_id = Column(UUID(as_uuid=True), ForeignKey("purchase_returns.id", ondelete="CASCADE"), nullable=False, index=True)
    batch_id = Column(UUID(as_uuid=True), ForeignKey("medicine_batches.id"), nullable=False, index=True)
    medicine_id = Column(UUID(as_uuid=True), ForeignKey("medicines.id"), nullable=False)
    medicine_name = Column(String(255), nullable=False)
    batch_number = Column(String(100), nullable=True)
    expiry_date = Column(Date, nullable=True)

    quantity = Column(Integer, nullable=False, default=0)        # packs
    loose_quantity = Column(Integer, nullable=False, default=0)
    units = Column(Integer, nullable=False)
    rate = Column(Numeric(10, 2), nullable=False)                # per pack, before GST

    tax_rate = Column(Numeric(5, 2), nullable=False, default=0)
    taxable_amount = Column(Numeric(12, 2), nullable=False, default=0)
    cgst_amount = Column(Numeric(10, 2), nullable=False, default=0)
    sgst_amount = Column(Numeric(10, 2), nullable=False, default=0)
    igst_amount = Column(Numeric(10, 2), nullable=False, default=0)
    line_total = Column(Numeric(12, 2), nullable=False)

    purchase_return = relationship("PurchaseReturn", back_populates="items")
