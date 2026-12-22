from sqlalchemy import Column, Date, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
import uuid
from ..core.database import Base


class StoreSettings(Base):
    """The shop's legal details, printed on every bill. One row per account."""
    __tablename__ = "store_settings"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, unique=True, index=True)

    shop_name = Column(String(255), nullable=False)
    address = Column(String(500), nullable=True)
    city = Column(String(100), nullable=True)
    state = Column(String(100), nullable=True)
    # 2-digit GST state code (e.g. "27" Maharashtra). Decides CGST+SGST vs IGST.
    state_code = Column(String(2), nullable=True)
    pincode = Column(String(10), nullable=True)
    phone = Column(String(20), nullable=True)
    email = Column(String(255), nullable=True)

    gstin = Column(String(15), nullable=True)
    drug_license_20 = Column(String(100), nullable=True)   # Form 20: non-Schedule-X drugs
    drug_license_21 = Column(String(100), nullable=True)   # Form 21: Schedule C/C1 drugs
    drug_license_expiry = Column(Date, nullable=True)

    pharmacist_name = Column(String(255), nullable=True)
    pharmacist_reg_no = Column(String(100), nullable=True)

    bill_prefix = Column(String(10), nullable=False, default="INV")
    bill_footer = Column(String(500), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class BillCounter(Base):
    """Last bill serial used, per account per financial year (April–March).
    Locked while a bill number is taken, so numbers never repeat or skip."""
    __tablename__ = "bill_counters"
    __table_args__ = (UniqueConstraint("user_id", "fy", name="uq_bill_counters_user_fy"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True)
    fy = Column(String(7), nullable=False)          # e.g. "2026-27"
    last_serial = Column(Integer, nullable=False, default=0)


class DocCounter(Base):
    """Last serial per account, per document series (CN = credit note,
    DN = debit note), per financial year. Same locking as bill numbers."""
    __tablename__ = "doc_counters"
    __table_args__ = (UniqueConstraint("user_id", "series", "fy", name="uq_doc_counters_user_series_fy"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True)
    series = Column(String(10), nullable=False)
    fy = Column(String(7), nullable=False)
    last_serial = Column(Integer, nullable=False, default=0)
