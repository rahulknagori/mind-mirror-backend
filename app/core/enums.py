from enum import Enum
from decimal import Decimal


class BillStatus(str, Enum):
    DRAFT = "draft"
    PENDING = "pending"      # sold, nothing paid yet
    PARTIAL = "partial"      # sold, part paid
    COMPLETED = "completed"  # sold, fully paid
    CANCELLED = "cancelled"
    REFUNDED = "refunded"

    @classmethod
    def is_valid(cls, value) -> bool:
        """Case-insensitive: the frontend sends "Completed", "Cancelled", etc."""
        return isinstance(value, str) and value.strip().lower() in {s.value for s in cls}


class PurchaseStatus(str, Enum):
    DRAFT = "draft"
    ORDERED = "ordered"
    PARTIALLY_RECEIVED = "partially_received"
    RECEIVED = "received"
    CANCELLED = "cancelled"
    RETURNED = "returned"


# 12 and 28 stay for older invoices; 40 is the post-2025 top slab.
GST_RATES = [Decimal("0"), Decimal("5"), Decimal("12"), Decimal("18"), Decimal("28"), Decimal("40")]


class DrugSchedule(str, Enum):
    OTC = "OTC"
    G = "G"
    H = "H"
    H1 = "H1"
    X = "X"


# Schedules that need a doctor and patient on the bill.
PRESCRIPTION_SCHEDULES = {DrugSchedule.H.value, DrugSchedule.H1.value, DrugSchedule.X.value}
