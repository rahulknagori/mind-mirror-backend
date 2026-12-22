from sqlalchemy import CheckConstraint, Column, Integer, String, Numeric, Date, DateTime, func, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
import uuid
from ..core.database import Base

class Medicine(Base):
    __tablename__ = "medicines"
    __table_args__ = (CheckConstraint("pack_size >= 1", name="ck_medicines_pack_size"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, index=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True) 
    name = Column(String(255), nullable=False)
    type = Column(String(50), nullable=False)
    brand_name = Column(String(255))
    composition = Column(String(255))
    batch_number = Column(String(255))
    expiry_date = Column(Date)
    mrp = Column(Numeric(10, 2), nullable=False)
    selling_price = Column(Numeric(10, 2), nullable=False)
    # Counted in units (tablets/capsules). A strip of 10 is pack_size=10, so
    # 3 strips + 4 loose = 34. With pack_size=1 a unit is the whole pack.
    stock_quantity = Column(Integer, nullable=False, default=0)  # Sum of batches' quantity_available
    pack_size = Column(Integer, nullable=False, default=1, server_default="1")
    # OTC, G, H, H1 or X. H/H1 need doctor and patient on the bill; H1 goes
    # in the H1 register; X can't be billed yet.
    schedule = Column(String(5), nullable=False, default="OTC", server_default="OTC")
    hsn_code = Column(String(8), nullable=True)
    gst_rate = Column(Numeric(5, 2), nullable=True)  # GST %, included in the MRP
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    batches = relationship("MedicineBatch", back_populates="medicine", cascade="all, delete-orphan", passive_deletes=True)
