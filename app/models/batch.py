from sqlalchemy import CheckConstraint, Column, Date, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
import uuid
from ..core.database import Base


class MedicineBatch(Base):
    """One lot of a medicine: its own batch number, expiry, MRP and purchase price.

    Every purchase line creates one. Billing takes stock from the batch that
    expires first (FEFO). medicines.stock_quantity is the sum of
    quantity_available over a medicine's batches."""
    __tablename__ = "medicine_batches"
    __table_args__ = (CheckConstraint("quantity_available >= 0", name="ck_medicine_batches_available_non_negative"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, index=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True)
    medicine_id = Column(UUID(as_uuid=True), ForeignKey("medicines.id", ondelete="CASCADE"), nullable=False, index=True)
    purchase_item_id = Column(UUID(as_uuid=True), ForeignKey("purchase_items.id", ondelete="SET NULL"), nullable=True, index=True)

    batch_number = Column(String(100), nullable=False)
    # Stored as the last day of the expiry month: a strip marked 03/2027 can be sold until 31 March 2027.
    expiry_date = Column(Date, nullable=True, index=True)

    mrp = Column(Numeric(10, 2), nullable=False)
    purchase_price = Column(Numeric(10, 2), nullable=True)

    quantity_received = Column(Integer, nullable=False, default=0)
    quantity_available = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    medicine = relationship("Medicine", back_populates="batches")
    # Not used to load data; tells SQLAlchemy to insert the purchase line before its batch.
    purchase_item = relationship("PurchaseItem")


class BillItemBatch(Base):
    """How much of one bill line came out of which batch. A line can span
    batches when the first one runs out. Used to put stock back exactly on
    cancel, refund or delete."""
    __tablename__ = "bill_item_batches"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, index=True)
    bill_item_id = Column(UUID(as_uuid=True), ForeignKey("bill_items.id", ondelete="CASCADE"), nullable=False, index=True)
    batch_id = Column(UUID(as_uuid=True), ForeignKey("medicine_batches.id"), nullable=False, index=True)
    quantity = Column(Integer, nullable=False)

    bill_item = relationship("BillItem", back_populates="allocations")
    batch = relationship("MedicineBatch")
