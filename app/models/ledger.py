from sqlalchemy import Column, DateTime, ForeignKey, Numeric, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
import uuid
from ..core.database import Base


class CustomerLedger(Base):
    """Every change to what a customer owes (udhaar). Positive amounts add to
    the dues, negative ones reduce them. customers.outstanding_balance is
    kept equal to the sum of a customer's entries.

    kind: opening | bill | payment | return
    Entries with a bill_id add up to that bill's current balance due."""
    __tablename__ = "customer_ledger"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True)
    customer_id = Column(UUID(as_uuid=True), ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    bill_id = Column(UUID(as_uuid=True), ForeignKey("bills.id"), nullable=True, index=True)
    sales_return_id = Column(UUID(as_uuid=True), ForeignKey("sales_returns.id"), nullable=True)

    entry_date = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    kind = Column(String(20), nullable=False)
    amount = Column(Numeric(12, 2), nullable=False)
    payment_method = Column(String(20), nullable=True)
    note = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
