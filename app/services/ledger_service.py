"""Udhaar: what each customer owes.

- Every change goes into customer_ledger; customers.outstanding_balance is
  the running sum and is only changed here, under a row lock.
- A sold bill's balance due is mirrored by ledger entries carrying its
  bill_id: whenever the balance changes (sale, payment, return, cancel),
  sync_bill adds the difference.
- Collections pay off the oldest bills first; the rest goes on account
  (pays the opening balance, or becomes an advance: a negative balance).
"""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.enums import BillStatus
from ..core.exceptions import ErrorDetail, NotFoundError, ValidationError
from ..models.bill import Bill
from ..models.customer import Customer
from ..models.ledger import CustomerLedger
from .gst_service import ZERO, money

SOLD = {BillStatus.PENDING.value, BillStatus.PARTIAL.value, BillStatus.COMPLETED.value}


def bill_is_sold(bill: Bill) -> bool:
    return (bill.status or "").strip().lower() in SOLD


def bill_due(bill: Bill) -> Decimal:
    """What the customer still owes on this bill."""
    total = bill.total_amount or ZERO
    paid = bill.paid_amount or ZERO
    returned = bill.returned_amount or ZERO
    return max(total - paid - returned, ZERO)


def set_balance(bill: Bill) -> None:
    bill.balance_amount = bill_due(bill)


def payment_status(bill: Bill) -> str:
    """Title Case, as the frontend sends it."""
    if bill.balance_amount <= 0:
        return "Completed"
    paid = (bill.paid_amount or ZERO) + (bill.returned_amount or ZERO)
    return "Partial" if paid > 0 else "Pending"


class LedgerService:

    @staticmethod
    async def lock_customer(db: AsyncSession, user_id: UUID, customer_id: UUID) -> Customer:
        customer = (await db.execute(
            select(Customer).where(Customer.id == customer_id, Customer.user_id == user_id)
            .with_for_update().execution_options(populate_existing=True)
        )).scalar_one_or_none()
        if not customer:
            raise NotFoundError(resource="Customer", resource_id=str(customer_id))
        return customer

    @staticmethod
    def add(db: AsyncSession, customer: Customer, kind: str, amount: Decimal, *, bill_id=None,
            sales_return_id=None, payment_method: Optional[str] = None, note: Optional[str] = None,
            when: Optional[datetime] = None) -> None:
        """Caller holds the lock on `customer`."""
        amount = money(amount)
        if amount == 0:
            return
        db.add(CustomerLedger(
            user_id=customer.user_id, customer_id=customer.id, bill_id=bill_id,
            sales_return_id=sales_return_id, kind=kind, amount=amount,
            payment_method=payment_method, note=note,
            entry_date=when or datetime.now(timezone.utc),
        ))
        customer.outstanding_balance = money((customer.outstanding_balance or ZERO) + amount)

    @staticmethod
    async def sync_bill(db: AsyncSession, bill: Bill, *, check_limit: bool = False) -> None:
        """Make the ledger match the bill's balance due. Bills without a
        customer aren't tracked. With check_limit, refuse a rise that takes
        the customer past their credit limit (0 = no limit)."""
        if not bill.customer_id:
            return
        target = bill_due(bill) if bill_is_sold(bill) else ZERO
        current = (await db.execute(
            select(func.coalesce(func.sum(CustomerLedger.amount), 0)).where(CustomerLedger.bill_id == bill.id)
        )).scalar_one()
        delta = money(target - Decimal(current))
        if delta == 0:
            return
        customer = await LedgerService.lock_customer(db, bill.user_id, bill.customer_id)
        limit = customer.credit_limit or ZERO
        if check_limit and delta > 0 and limit > 0 and (customer.outstanding_balance or ZERO) + delta > limit:
            raise ValidationError(
                message="Credit limit exceeded",
                details=[ErrorDetail(
                    field="paid_amount",
                    message=f"{customer.name} already owes {money(customer.outstanding_balance or 0)}; "
                            f"another {delta} would pass their credit limit of {money(limit)}",
                )],
            )
        note = "Bill" if delta > 0 else "Bill balance reduced"
        LedgerService.add(db, customer, "bill", delta, bill_id=bill.id, note=note)

    @staticmethod
    async def collect(db: AsyncSession, user_id: UUID, customer_id: UUID, amount: Decimal,
                      payment_method: str, note: Optional[str], when: Optional[datetime]):
        """Take a payment: oldest bills first, the rest on account.
        Returns (customer, [(bill, applied)], on_account)."""
        customer = await LedgerService.lock_customer(db, user_id, customer_id)
        bills = (await db.execute(
            select(Bill)
            .where(Bill.user_id == user_id, Bill.customer_id == customer_id, Bill.balance_amount > 0,
                   func.lower(Bill.status).in_(SOLD))
            .order_by(Bill.bill_date, Bill.serial)
            .with_for_update().execution_options(populate_existing=True)
        )).scalars().all()
        left, applied = money(amount), []
        for bill in bills:
            if left <= 0:
                break
            take = min(left, bill_due(bill))
            if take <= 0:
                continue
            bill.paid_amount = money((bill.paid_amount or ZERO) + take)
            set_balance(bill)
            bill.status = payment_status(bill)
            LedgerService.add(db, customer, "payment", -take, bill_id=bill.id,
                              payment_method=payment_method, note=note, when=when)
            applied.append((bill, take))
            left -= take
        if left > 0:
            # Not tied to a bill: pays off the opening balance, or becomes an
            # advance if it is more than everything owed.
            LedgerService.add(db, customer, "payment", -left, payment_method=payment_method,
                              note=note or "On account", when=when)
        return customer, applied, left
