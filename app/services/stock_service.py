"""Batch-wise stock: every stock movement goes through here.

Rules
- Stock lives in medicine_batches. medicines.stock_quantity is kept equal to
  the sum of quantity_available of the medicine's batches.
- Billing takes the batch that expires first (FEFO). Expired batches are
  never billed. Expiry is the last day of the month printed on the strip.
- A bill line may not be priced above the MRP of the batch it is sold from.
- Every change locks the medicine rows first (in id order), so two counters
  selling at the same moment cannot both take the last strip.
"""
import calendar
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.exceptions import ErrorDetail, NotFoundError, ValidationError
from ..models.batch import BillItemBatch, MedicineBatch
from ..models.bill_item import BillItem
from ..models.medicine import Medicine


def end_of_month(d: date) -> date:
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def parse_expiry(value) -> Optional[date]:
    """Accepts a date, 'YYYY-MM-DD', 'YYYY-MM', 'MM/YY', 'MM/YYYY' or 'MM-YYYY'
    (and ISO datetimes). Returns the last day of that month, or None if empty.
    Raises ValueError if it can't be read."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return end_of_month(value.date())
    if isinstance(value, date):
        return end_of_month(value)
    text = str(value).strip()
    if not text:
        return None
    m = re.fullmatch(r"(\d{4})-(\d{1,2})(?:-(\d{1,2}))?(?:[T ].*)?", text)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
    else:
        m = re.fullmatch(r"(\d{1,2})[/-](\d{2}|\d{4})", text)
        if not m:
            raise ValueError(f"Unreadable expiry date: {text!r}")
        month, year = int(m.group(1)), int(m.group(2))
        if year < 100:
            year += 2000
    if not 1 <= month <= 12:
        raise ValueError(f"Unreadable expiry date: {text!r}")
    return end_of_month(date(year, month, 1))


def describe_units(units: int, pack_size: int) -> str:
    """34 units with pack_size 10 -> '3 packs + 4 loose (34 units)'."""
    pack_size = max(int(pack_size or 1), 1)
    if pack_size == 1:
        return str(units)
    packs, loose = divmod(units, pack_size)
    return f"{packs} packs + {loose} loose ({units} units)"


def is_expired(batch: MedicineBatch, today: Optional[date] = None) -> bool:
    return batch.expiry_date is not None and batch.expiry_date < (today or date.today())


def _fefo_key(batch: MedicineBatch):
    # Earliest expiry first; batches without expiry last; then oldest first.
    created = batch.created_at.timestamp() if batch.created_at else 0.0
    return (batch.expiry_date is None, batch.expiry_date or date.max, created)


@dataclass
class SaleLine:
    medicine_id: UUID
    quantity: int  # units
    selling_price: Decimal
    batch_id: Optional[UUID] = None
    label: str = "bill_items"


class StockService:

    # ---------- locking and loading ----------

    @staticmethod
    async def lock_medicines(db: AsyncSession, user_id: UUID, medicine_ids: Iterable[UUID]) -> Dict[UUID, Medicine]:
        ids = sorted(set(medicine_ids), key=str)
        if not ids:
            return {}
        result = await db.execute(
            select(Medicine)
            .where(Medicine.id.in_(ids), Medicine.user_id == user_id)
            .order_by(Medicine.id)
            .with_for_update()
            # Re-read even if already loaded in this session: a stale
            # stock_quantity would be written back over another counter's sale.
            .execution_options(populate_existing=True)
        )
        medicines = {m.id: m for m in result.scalars().all()}
        for mid in ids:
            if mid not in medicines:
                raise NotFoundError(resource="Medicine", resource_id=str(mid))
        return medicines

    @staticmethod
    async def batches_for(db: AsyncSession, user_id: UUID, medicine_ids: Iterable[UUID]) -> Dict[UUID, List[MedicineBatch]]:
        ids = list(set(medicine_ids))
        out: Dict[UUID, List[MedicineBatch]] = defaultdict(list)
        if not ids:
            return out
        result = await db.execute(
            select(MedicineBatch)
            .where(MedicineBatch.medicine_id.in_(ids), MedicineBatch.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        for b in result.scalars().all():
            out[b.medicine_id].append(b)
        for lst in out.values():
            lst.sort(key=_fefo_key)
        return out

    # ---------- stock in ----------

    @staticmethod
    def add_batch(
        db: AsyncSession,
        medicine: Medicine,
        *,
        batch_number: Optional[str],
        expiry_date: Optional[date],
        mrp: Decimal,
        quantity: int,
        purchase_price: Optional[Decimal] = None,
        purchase_item_id: Optional[UUID] = None,
    ) -> MedicineBatch:
        """Caller must hold the lock on `medicine`."""
        batch = MedicineBatch(
            user_id=medicine.user_id,
            medicine_id=medicine.id,
            purchase_item_id=purchase_item_id,
            batch_number=(batch_number or "").strip() or "NA",
            expiry_date=expiry_date,
            mrp=mrp,
            purchase_price=purchase_price,
            quantity_received=quantity,
            quantity_available=quantity,
            created_at=datetime.now(),
        )
        db.add(batch)
        medicine.stock_quantity = (medicine.stock_quantity or 0) + quantity
        return batch

    # ---------- stock out: billing ----------

    @staticmethod
    async def allocate_sale(db: AsyncSession, user_id: UUID, lines: List[SaleLine]) -> List[List[Tuple[MedicineBatch, int]]]:
        """Pick batches for each line (FEFO, or the batch asked for), check
        expiry and MRP, and take the stock out. Returns, per line, the
        (batch, quantity) pairs used. Raises ValidationError and changes
        nothing if any line can't be filled."""
        medicines = await StockService.lock_medicines(db, user_id, [l.medicine_id for l in lines])
        batches = await StockService.batches_for(db, user_id, medicines.keys())
        today = date.today()

        left = {b.id: b.quantity_available for lst in batches.values() for b in lst}
        plan: List[List[Tuple[MedicineBatch, int]]] = []
        errors: List[ErrorDetail] = []

        for line in lines:
            med = medicines[line.medicine_id]
            if line.batch_id:
                candidates = [b for b in batches[med.id] if b.id == line.batch_id]
                if not candidates:
                    errors.append(ErrorDetail(field=line.label, message=f"Batch not found for {med.name}"))
                    plan.append([])
                    continue
                if is_expired(candidates[0], today):
                    errors.append(ErrorDetail(field=line.label, message=f"{med.name} batch {candidates[0].batch_number} expired on {candidates[0].expiry_date.isoformat()} and cannot be sold"))
                    plan.append([])
                    continue
            else:
                candidates = [b for b in batches[med.id] if not is_expired(b, today)]

            need, used = line.quantity, []
            for b in candidates:
                if need == 0:
                    break
                take = min(need, left[b.id])
                if take > 0:
                    used.append((b, take))
                    left[b.id] -= take
                    need -= take

            if need > 0:
                sellable = line.quantity - need
                expired = sum(b.quantity_available for b in batches[med.id] if is_expired(b, today))
                msg = (f"Not enough stock for {med.name}: {describe_units(sellable, med.pack_size)} available, "
                       f"{describe_units(line.quantity, med.pack_size)} requested")
                if expired and not line.batch_id:
                    msg += f" ({expired} more are expired and cannot be sold)"
                errors.append(ErrorDetail(field=line.label, message=msg))

            for b, _ in used:
                if line.selling_price > b.mrp:
                    errors.append(ErrorDetail(
                        field=line.label,
                        message=f"{med.name}: price {line.selling_price} is above the MRP {b.mrp} of batch {b.batch_number}",
                    ))
                    break
            plan.append(used)

        if errors:
            raise ValidationError(message="Cannot bill these items", details=errors)

        for used in plan:
            for b, q in used:
                b.quantity_available -= q
                medicines[b.medicine_id].stock_quantity -= q
        return plan

    @staticmethod
    def attach_allocations(db: AsyncSession, bill_item: BillItem, used: List[Tuple[MedicineBatch, int]]) -> None:
        """Record which batches a bill line came from, and print the real
        batch number(s) and earliest expiry on the line."""
        if bill_item.id is None:
            bill_item.id = uuid4()
        for b, q in used:
            db.add(BillItemBatch(bill_item_id=bill_item.id, batch_id=b.id, quantity=q))
        if used:
            bill_item.batch_number = ", ".join(dict.fromkeys(b.batch_number for b, _ in used))[:255]
            first_expiry = used[0][0].expiry_date
            bill_item.expiry_date = first_expiry.isoformat() if first_expiry else None

    # ---------- stock back: cancel / refund / delete ----------

    @staticmethod
    async def release_bill(db: AsyncSession, user_id: UUID, bill_id: UUID) -> None:
        """Put a bill's stock back into the batches it came from and forget
        the allocations (so re-completing the bill allocates afresh)."""
        items = (await db.execute(select(BillItem).where(BillItem.bill_id == bill_id))).scalars().all()
        if not items:
            return
        medicines = await StockService.lock_medicines(db, user_id, [i.medicine_id for i in items])

        allocs = (await db.execute(
            select(BillItemBatch).where(BillItemBatch.bill_item_id.in_([i.id for i in items]))
        )).scalars().all()
        by_item: Dict[UUID, List[BillItemBatch]] = defaultdict(list)
        for a in allocs:
            by_item[a.bill_item_id].append(a)

        batch_ids = {a.batch_id for a in allocs}
        batch_map: Dict[UUID, MedicineBatch] = {}
        if batch_ids:
            rows = (await db.execute(select(MedicineBatch).where(MedicineBatch.id.in_(batch_ids)))).scalars().all()
            batch_map = {b.id: b for b in rows}

        legacy = [i for i in items if not by_item.get(i.id)]
        legacy_batches = await StockService.batches_for(db, user_id, [i.medicine_id for i in legacy]) if legacy else {}

        for item in items:
            med = medicines[item.medicine_id]
            if by_item.get(item.id):
                for a in by_item[item.id]:
                    batch_map[a.batch_id].quantity_available += a.quantity
                    med.stock_quantity += a.quantity
                    await db.delete(a)
            else:
                # Bill made before batches existed: return to the batch with the
                # same number if there is one, else the latest-expiring batch.
                lst = legacy_batches.get(item.medicine_id, [])
                target = next((b for b in lst if b.batch_number == (item.batch_number or "").strip()), None)
                target = target or (lst[-1] if lst else None)
                if target is None:
                    target = StockService.add_batch(
                        db, med, batch_number=item.batch_number or "RETURNED",
                        expiry_date=parse_expiry_safe(item.expiry_date), mrp=item.mrp, quantity=0,
                    )
                    legacy_batches.setdefault(item.medicine_id, []).append(target)
                # Bills from before loose sales counted whole packs.
                units = item.units if item.units is not None else item.quantity * (med.pack_size or 1)
                target.quantity_available += units
                med.stock_quantity += units

    # ---------- customer returns ----------

    @staticmethod
    async def return_sold_units(db: AsyncSession, user_id: UUID, item: BillItem, units: int,
                                restock: bool, med: Medicine) -> List[str]:
        """A customer returns `units` from a bill line. They come off the
        line's batch allocations (latest expiry first), so a later return
        can't take more than was sold. If restock, they go back into those
        batches. Returns the batch numbers used. Caller holds the lock on `med`."""
        allocs = (await db.execute(
            select(BillItemBatch).where(BillItemBatch.bill_item_id == item.id)
            .execution_options(populate_existing=True)
        )).scalars().all()
        touched: List[str] = []
        left = units
        if allocs:
            batches = {b.id: b for b in (await db.execute(
                select(MedicineBatch).where(MedicineBatch.id.in_([a.batch_id for a in allocs]))
                .execution_options(populate_existing=True)
            )).scalars().all()}
            allocs = sorted(allocs, key=lambda a: _fefo_key(batches[a.batch_id]), reverse=True)
            for a in allocs:
                if left == 0:
                    break
                take = min(left, a.quantity)
                if take <= 0:
                    continue
                a.quantity -= take
                if a.quantity == 0:
                    await db.delete(a)
                b = batches[a.batch_id]
                if restock:
                    b.quantity_available += take
                    med.stock_quantity += take
                touched.append(b.batch_number)
                left -= take
        if left > 0:
            # Sold before batches were tracked: same rule as cancelling such a bill.
            if restock:
                lst = (await StockService.batches_for(db, user_id, [med.id])).get(med.id, [])
                target = next((b for b in lst if b.batch_number == (item.batch_number or "").strip()), None)
                target = target or (lst[-1] if lst else None)
                if target is None:
                    target = StockService.add_batch(
                        db, med, batch_number=item.batch_number or "RETURNED",
                        expiry_date=parse_expiry_safe(item.expiry_date), mrp=item.mrp, quantity=0,
                    )
                target.quantity_available += left
                med.stock_quantity += left
                touched.append(target.batch_number)
            elif item.batch_number:
                touched.append(item.batch_number)
        return list(dict.fromkeys(touched))

    # ---------- purchases ----------

    @staticmethod
    async def remove_purchase_batches(db: AsyncSession, user_id: UUID, purchase_item_ids: List[UUID]) -> None:
        """Take a received purchase's stock back out (purchase deleted or
        cancelled). Refused if any of it has already been sold."""
        if not purchase_item_ids:
            return
        rows = (await db.execute(
            select(MedicineBatch).where(MedicineBatch.purchase_item_id.in_(purchase_item_ids), MedicineBatch.user_id == user_id)
        )).scalars().all()
        medicines = await StockService.lock_medicines(db, user_id, [b.medicine_id for b in rows])
        # Re-read under the lock.
        for b in rows:
            await db.refresh(b)
        sold = [b for b in rows if b.quantity_available < b.quantity_received]
        if sold:
            raise ValidationError(
                message="Some of this purchase's stock has already been sold",
                details=[ErrorDetail(
                    field="purchase_items",
                    message=f"{medicines[b.medicine_id].name} batch {b.batch_number}: "
                            f"{b.quantity_received - b.quantity_available} of {b.quantity_received} already sold",
                ) for b in sold],
            )
        for b in rows:
            medicines[b.medicine_id].stock_quantity -= b.quantity_available
            used = (await db.execute(select(BillItemBatch.id).where(BillItemBatch.batch_id == b.id).limit(1))).first()
            if used:
                # Sold and then returned: keep the row for the bill's history.
                b.quantity_available = 0
                b.quantity_received = 0
                b.purchase_item_id = None
            else:
                await db.delete(b)

    # ---------- pack size ----------

    @staticmethod
    async def change_pack_size(db: AsyncSession, medicine: Medicine, new_size: int) -> None:
        """Change units per pack and keep the number of packs the same: a
        medicine with 5 strips counted as pack_size 1 (5 units) becomes
        50 units at pack_size 10. Every batch and every past allocation is
        re-counted, so cancelling an old bill returns the right amount.
        Refused if a count would not come out whole (e.g. 7 units from
        packs of 2 into packs of 3). Caller must hold the lock on `medicine`."""
        old = max(int(medicine.pack_size or 1), 1)
        if new_size == old:
            return
        batches = (await StockService.batches_for(db, medicine.user_id, [medicine.id])).get(medicine.id, [])
        allocs = []
        if batches:
            allocs = (await db.execute(
                select(BillItemBatch).where(BillItemBatch.batch_id.in_([b.id for b in batches]))
            )).scalars().all()
        counts = [b.quantity_available for b in batches] + [b.quantity_received for b in batches] + [a.quantity for a in allocs]
        if any((c * new_size) % old for c in counts):
            raise ValidationError(
                message="Pack size can't be changed",
                details=[ErrorDetail(
                    field="pack_size",
                    message=f"{medicine.name} has loose stock that doesn't fit packs of {new_size}. "
                            f"Sell or adjust the loose units first.",
                )],
            )
        for b in batches:
            b.quantity_available = b.quantity_available * new_size // old
            b.quantity_received = b.quantity_received * new_size // old
        for a in allocs:
            a.quantity = a.quantity * new_size // old
        medicine.stock_quantity = sum(b.quantity_available for b in batches)
        medicine.pack_size = new_size

    # ---------- manual correction (stock count) ----------

    @staticmethod
    async def set_total(db: AsyncSession, medicine: Medicine, new_total: int) -> None:
        """Make the medicine's total stock equal new_total (edit form / stock
        count). Extra stock goes into a batch with the medicine's own batch
        number; missing stock is taken from expired batches first, then FEFO.
        Caller must hold the lock on `medicine`."""
        batches = (await StockService.batches_for(db, medicine.user_id, [medicine.id])).get(medicine.id, [])
        current = sum(b.quantity_available for b in batches)
        medicine.stock_quantity = current
        diff = new_total - current
        if diff > 0:
            expiry = end_of_month(medicine.expiry_date) if medicine.expiry_date else None
            number = (medicine.batch_number or "").strip() or "OPENING"
            same = next((b for b in batches if b.batch_number == number and b.expiry_date == expiry and b.mrp == medicine.mrp), None)
            if same:
                same.quantity_available += diff
                same.quantity_received += diff
                medicine.stock_quantity += diff
            else:
                StockService.add_batch(db, medicine, batch_number=number, expiry_date=expiry, mrp=medicine.mrp, quantity=diff)
        elif diff < 0:
            need = -diff
            today = date.today()
            order = [b for b in batches if is_expired(b, today)] + [b for b in batches if not is_expired(b, today)]
            for b in order:
                take = min(need, b.quantity_available)
                b.quantity_available -= take
                medicine.stock_quantity -= take
                need -= take
                if need == 0:
                    break


def parse_expiry_safe(value) -> Optional[date]:
    try:
        return parse_expiry(value)
    except ValueError:
        return None
