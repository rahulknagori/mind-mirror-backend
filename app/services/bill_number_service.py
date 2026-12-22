"""Bill numbers: one unbroken serial per account per financial year.

Format PREFIX/FY/serial, e.g. INV/2026-27/00042. The financial year runs
1 April to 31 March (Indian time) and the serial restarts at 1 each April.
A number is taken only when a bill is actually sold (not for drafts), and a
sold bill is never deleted (only cancelled), so the series has no gaps.
"""
import uuid
from datetime import date, datetime
from typing import Tuple
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.store import BillCounter, DocCounter, StoreSettings

IST = ZoneInfo("Asia/Kolkata")


def financial_year(when) -> str:
    """'2026-27' for any date from 1 Apr 2026 to 31 Mar 2027."""
    if isinstance(when, datetime):
        d = when.astimezone(IST).date() if when.tzinfo else when.date()
    elif isinstance(when, date):
        d = when
    else:
        d = datetime.now(IST).date()
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def draft_number() -> str:
    return f"DRAFT-{uuid.uuid4().hex[:8].upper()}"


async def take_bill_number(db: AsyncSession, user_id: UUID, bill_date) -> Tuple[str, str, int]:
    """Reserve the next number. Returns (bill_number, fy, serial). Must run
    inside the transaction that saves the bill: if that rolls back, the
    counter rolls back with it and the number is not lost."""
    fy = financial_year(bill_date)

    dialect = db.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    await db.execute(
        insert(BillCounter)
        .values(id=uuid.uuid4(), user_id=user_id, fy=fy, last_serial=0)
        .on_conflict_do_nothing(index_elements=["user_id", "fy"])
    )
    counter = (await db.execute(
        select(BillCounter).where(BillCounter.user_id == user_id, BillCounter.fy == fy).with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one()
    counter.last_serial += 1

    prefix = (await db.execute(
        select(StoreSettings.bill_prefix).where(StoreSettings.user_id == user_id)
    )).scalar_one_or_none() or "INV"

    return f"{prefix}/{fy}/{counter.last_serial:05d}", fy, counter.last_serial


async def take_doc_number(db: AsyncSession, user_id: UUID, series: str, when) -> Tuple[str, str, int]:
    """Next number in a document series, e.g. CN/2026-27/00001 for credit
    notes or DN/... for debit notes. Same rules as bill numbers."""
    fy = financial_year(when)
    dialect = db.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    await db.execute(
        insert(DocCounter)
        .values(id=uuid.uuid4(), user_id=user_id, series=series, fy=fy, last_serial=0)
        .on_conflict_do_nothing(index_elements=["user_id", "series", "fy"])
    )
    counter = (await db.execute(
        select(DocCounter).where(DocCounter.user_id == user_id, DocCounter.series == series, DocCounter.fy == fy)
        .with_for_update().execution_options(populate_existing=True)
    )).scalar_one()
    counter.last_serial += 1
    return f"{series}/{fy}/{counter.last_serial:05d}", fy, counter.last_serial
