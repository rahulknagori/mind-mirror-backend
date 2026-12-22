"""Returns.

Sales returns (credit notes): a customer brings back medicines from a bill.
- Only from a sold bill, and never more than was sold minus earlier returns.
- The stock goes back into the batches it was sold from (unless damaged).
- The value is the line's price share, GST included, and GST is split out
  the same way as on the bill.
- The money first reduces what is still due on the bill. Anything beyond
  that is paid back in cash or kept as credit on the customer's account.
- A bill with returns can no longer be cancelled.

Purchase returns (debit notes): stock sent back to a supplier, mostly
expired. The stock leaves its batch and the value is the batch's cost plus
GST (IGST for an out-of-state supplier).
"""
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from .... import schemas
from ....api.deps import get_current_user
from ....core.database import get_db
from ....core.exceptions import ErrorDetail, InternalServerError, NotFoundError, ValidationError
from ....core.response import paginated_response, success_response
from ....models.batch import MedicineBatch
from ....models.bill import Bill
from ....models.bill_item import BillItem
from ....models.medicine import Medicine
from ....models.purchase import Purchase
from ....models.purchase_item import PurchaseItem
from ....models.returns import PurchaseReturn, PurchaseReturnItem, SalesReturn, SalesReturnItem
from ....models.store import StoreSettings
from ....models.supplier import Supplier
from ....models.user import User
from ....services.bill_number_service import take_doc_number
from ....services.gst_service import HUNDRED, ZERO, is_interstate, money, split_tax, valid_rate
from ....services.ledger_service import LedgerService, bill_due, bill_is_sold, payment_status, set_balance
from ....services.stock_service import StockService, describe_units, is_expired
from ....services.supplier_service import SupplierService

logger = logging.getLogger(__name__)
router = APIRouter()


def fail(details) -> ValidationError:
    return ValidationError(message="Validation failed", details=details)


def iso(v):
    return v.isoformat() if v is not None else None


def sales_return_dict(r: SalesReturn, items) -> dict:
    return {
        "id": str(r.id), "return_number": r.return_number, "bill_id": str(r.bill_id),
        "customer_id": str(r.customer_id) if r.customer_id else None,
        "return_date": iso(r.return_date), "reason": r.reason,
        "taxable_amount": str(r.taxable_amount), "cgst_amount": str(r.cgst_amount),
        "sgst_amount": str(r.sgst_amount), "igst_amount": str(r.igst_amount),
        "tax_amount": str(r.tax_amount), "total_amount": str(r.total_amount),
        "adjusted_amount": str(r.adjusted_amount), "refund_amount": str(r.refund_amount),
        "refund_mode": r.refund_mode,
        "items": [{
            "id": str(i.id), "bill_item_id": str(i.bill_item_id), "medicine_id": str(i.medicine_id),
            "medicine_name": i.medicine_name, "batch_number": i.batch_number, "hsn_code": i.hsn_code,
            "quantity": i.quantity, "loose_quantity": i.loose_quantity, "units": i.units,
            "restocked": i.restocked, "tax_rate": str(i.tax_rate), "taxable_amount": str(i.taxable_amount),
            "cgst_amount": str(i.cgst_amount), "sgst_amount": str(i.sgst_amount), "amount": str(i.amount),
        } for i in items],
    }


def purchase_return_dict(r: PurchaseReturn, items) -> dict:
    return {
        "id": str(r.id), "return_number": r.return_number, "supplier_id": str(r.supplier_id),
        "return_date": iso(r.return_date), "reason": r.reason, "note": r.note,
        "is_interstate": r.is_interstate,
        "taxable_amount": str(r.taxable_amount), "cgst_amount": str(r.cgst_amount),
        "sgst_amount": str(r.sgst_amount), "igst_amount": str(r.igst_amount),
        "tax_amount": str(r.tax_amount), "total_amount": str(r.total_amount),
        "items": [{
            "id": str(i.id), "batch_id": str(i.batch_id), "medicine_id": str(i.medicine_id),
            "medicine_name": i.medicine_name, "batch_number": i.batch_number, "expiry_date": iso(i.expiry_date),
            "quantity": i.quantity, "loose_quantity": i.loose_quantity, "units": i.units, "rate": str(i.rate),
            "tax_rate": str(i.tax_rate), "taxable_amount": str(i.taxable_amount),
            "cgst_amount": str(i.cgst_amount), "sgst_amount": str(i.sgst_amount),
            "igst_amount": str(i.igst_amount), "line_total": str(i.line_total),
        } for i in items],
    }


def units_of(quantity: int, loose: int, pack: int, field: str, name: str, errors: list) -> int:
    pack = max(int(pack or 1), 1)
    if quantity < 0 or loose < 0:
        errors.append(ErrorDetail(field=field, message="Quantity can't be negative"))
        return 0
    if loose and loose >= pack:
        errors.append(ErrorDetail(field=field, message=f"{name}: loose quantity must be less than a pack ({pack})"))
        return 0
    units = quantity * pack + loose
    if units < 1:
        errors.append(ErrorDetail(field=field, message="Quantity must be at least 1"))
    return units


# ---------------------------------------------------------------------------
# Sales returns
# ---------------------------------------------------------------------------

@router.post("/sales")
async def create_sales_return(
    body: schemas.returns.SalesReturnCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        bill = (await db.execute(select(Bill).where(Bill.id == body.bill_id, Bill.user_id == current_user.id))).scalar_one_or_none()
        if not bill:
            raise NotFoundError(resource="Bill", resource_id=str(body.bill_id))
        if not bill_is_sold(bill):
            raise fail([ErrorDetail(field="bill_id", message=f"Only sold bills can have returns (this one is {bill.status})")])
        mode = (body.refund_mode or "cash").strip().lower()
        errors = []
        if mode not in ("cash", "credit"):
            errors.append(ErrorDetail(field="refund_mode", message="refund_mode must be cash or credit"))
        elif mode == "credit" and not bill.customer_id:
            errors.append(ErrorDetail(field="refund_mode", message="Credit needs a customer on the bill; refund in cash instead"))
        if not body.items:
            errors.append(ErrorDetail(field="items", message="Pick at least one item to return"))

        lines = {i.id: i for i in (await db.execute(select(BillItem).where(BillItem.bill_id == bill.id))).scalars().all()}
        # Lock in the usual order (medicines, customer, bill) before reading
        # what was already returned and before inserting anything, so two
        # returns of the same bill go one after the other and can't deadlock.
        medicines = await StockService.lock_medicines(db, current_user.id, [i.medicine_id for i in lines.values()])
        if bill.customer_id:
            await LedgerService.lock_customer(db, current_user.id, bill.customer_id)
        bill = (await db.execute(
            select(Bill).where(Bill.id == bill.id).with_for_update().execution_options(populate_existing=True)
        )).scalar_one()
        if not bill_is_sold(bill):
            raise fail([ErrorDetail(field="bill_id", message=f"This bill is {bill.status} now")])
        done = {bid: (int(u or 0), Decimal(a or 0)) for bid, u, a in (await db.execute(
            select(SalesReturnItem.bill_item_id, func.sum(SalesReturnItem.units), func.sum(SalesReturnItem.amount))
            .where(SalesReturnItem.bill_item_id.in_(list(lines) or [uuid4()]))
            .group_by(SalesReturnItem.bill_item_id)
        )).all()}

        wanted = []
        seen = set()
        for n, req in enumerate(body.items):
            field = f"items[{n}]"
            item = lines.get(req.bill_item_id)
            if item is None:
                errors.append(ErrorDetail(field=field, message="This item isn't on the bill"))
                continue
            if item.id in seen:
                errors.append(ErrorDetail(field=field, message=f"{item.medicine_name} is listed twice"))
                continue
            seen.add(item.id)
            units = units_of(req.quantity, req.loose_quantity, item.pack_size, field, item.medicine_name, errors)
            sold = item.units if item.units is not None else item.quantity * (item.pack_size or 1)
            back, back_amount = done.get(item.id, (0, ZERO))
            left = sold - back
            if units and units > left:
                errors.append(ErrorDetail(
                    field=field,
                    message=f"{item.medicine_name}: only {describe_units(left, item.pack_size)} can still be returned",
                ))
                continue
            if units:
                wanted.append((req, item, units, sold, left, back_amount))
        if errors:
            raise fail(errors)

        when = body.return_date or datetime.now(timezone.utc)
        number, fy, serial = await take_doc_number(db, current_user.id, "CN", when)
        sr = SalesReturn(
            id=uuid4(), user_id=current_user.id, bill_id=bill.id, customer_id=bill.customer_id,
            return_number=number, fy=fy, serial=serial, return_date=when,
            reason=(body.reason or "").strip()[:500] or None, refund_mode=mode,
        )
        db.add(sr)
        await db.flush()  # the note before its lines

        totals = defaultdict(lambda: ZERO)
        rows = []
        for req, item, units, sold, left, back_amount in wanted:
            # The last units of a line take whatever amount is left, so
            # rounding never makes the returns add up to more than the sale.
            amount = (item.line_total - back_amount) if units == left else money(item.line_total * units / sold)
            rate = Decimal(item.tax_rate or 0)
            taxable = money(amount * HUNDRED / (HUNDRED + rate))
            split = split_tax(amount - taxable, interstate=False)
            batches = await StockService.return_sold_units(db, current_user.id, item, units, req.restock, medicines[item.medicine_id])
            row = SalesReturnItem(
                sales_return_id=sr.id, bill_item_id=item.id, medicine_id=item.medicine_id,
                medicine_name=item.medicine_name, batch_number=", ".join(batches)[:255] or None,
                hsn_code=item.hsn_code, quantity=req.quantity, loose_quantity=req.loose_quantity,
                units=units, restocked=req.restock, tax_rate=rate, taxable_amount=taxable,
                amount=amount, **split,
            )
            db.add(row)
            rows.append(row)
            totals["taxable_amount"] += taxable
            totals["total_amount"] += amount
            for k, v in split.items():
                totals[k] += v
        for k in ("taxable_amount", "cgst_amount", "sgst_amount", "igst_amount", "total_amount"):
            setattr(sr, k, money(totals[k]))
        sr.tax_amount = sr.cgst_amount + sr.sgst_amount + sr.igst_amount

        # Money: first off what's still due on the bill, the rest refunded.
        due_before = bill_due(bill)
        bill.returned_amount = money((bill.returned_amount or ZERO) + sr.total_amount)
        set_balance(bill)
        if bill.status.strip().lower() in ("pending", "partial"):
            bill.status = payment_status(bill)
        sr.adjusted_amount = money(min(sr.total_amount, due_before))
        sr.refund_amount = sr.total_amount - sr.adjusted_amount
        await db.flush()
        await LedgerService.sync_bill(db, bill)
        if mode == "credit" and sr.refund_amount > 0:
            customer = await LedgerService.lock_customer(db, current_user.id, bill.customer_id)
            LedgerService.add(db, customer, "return", -sr.refund_amount, sales_return_id=sr.id,
                              note=f"Credit note {number}", when=when)

        await db.commit()
        return success_response(data=sales_return_dict(sr, rows), message="Return recorded", request=request)
    except (NotFoundError, ValidationError):
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while recording sales return: {e}", exc_info=True)
        raise InternalServerError(message="Failed to record the return due to a database error")


@router.get("/sales")
async def list_sales_returns(
    request: Request,
    bill_id: Optional[UUID] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    cond = [SalesReturn.user_id == current_user.id]
    if bill_id:
        cond.append(SalesReturn.bill_id == bill_id)
    total = (await db.execute(select(func.count()).select_from(SalesReturn).where(*cond))).scalar_one()
    rows = (await db.execute(
        select(SalesReturn).where(*cond).order_by(SalesReturn.return_date.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    items = defaultdict(list)
    if rows:
        for i in (await db.execute(select(SalesReturnItem).where(SalesReturnItem.sales_return_id.in_([r.id for r in rows])))).scalars().all():
            items[i.sales_return_id].append(i)
    return paginated_response(
        data=[sales_return_dict(r, items[r.id]) for r in rows], page=page, page_size=page_size,
        total_items=total, message="Returns retrieved successfully", request=request,
    )


@router.get("/sales/{id}")
async def get_sales_return(id: UUID, request: Request, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    r = (await db.execute(select(SalesReturn).where(SalesReturn.id == id, SalesReturn.user_id == current_user.id))).scalar_one_or_none()
    if not r:
        raise NotFoundError(resource="Sales return", resource_id=str(id))
    items = (await db.execute(select(SalesReturnItem).where(SalesReturnItem.sales_return_id == id))).scalars().all()
    return success_response(data=sales_return_dict(r, items), message="Return retrieved successfully", request=request)


# ---------------------------------------------------------------------------
# Purchase (expiry) returns
# ---------------------------------------------------------------------------

@router.get("/expiry-candidates")
async def expiry_candidates(
    request: Request,
    days: int = Query(30, ge=0, le=365, description="Also include batches expiring within this many days"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Batches in stock that are expired or about to expire, grouped by the
    supplier they were bought from, ready to send back."""
    today = date.today()
    rows = (await db.execute(
        select(MedicineBatch, Medicine.name, Medicine.pack_size, Supplier.id, Supplier.supplier_name)
        .join(Medicine, Medicine.id == MedicineBatch.medicine_id)
        .outerjoin(PurchaseItem, PurchaseItem.id == MedicineBatch.purchase_item_id)
        .outerjoin(Purchase, Purchase.id == PurchaseItem.purchase_id)
        .outerjoin(Supplier, Supplier.id == Purchase.supplier_id)
        .where(
            MedicineBatch.user_id == current_user.id,
            MedicineBatch.quantity_available > 0,
            MedicineBatch.expiry_date.isnot(None),
            MedicineBatch.expiry_date <= today + timedelta(days=days),
        )
        .order_by(MedicineBatch.expiry_date, Medicine.name)
    )).all()
    groups = {}
    for b, name, pack, sid, sname in rows:
        key = str(sid) if sid else "unknown"
        g = groups.setdefault(key, {"supplier_id": str(sid) if sid else None, "supplier_name": sname or "Unknown supplier",
                                    "value": ZERO, "batches": []})
        value = money((b.purchase_price or ZERO) * b.quantity_available / max(pack or 1, 1))
        g["value"] += value
        g["batches"].append({
            "batch_id": str(b.id), "medicine_id": str(b.medicine_id), "medicine_name": name,
            "batch_number": b.batch_number, "expiry_date": iso(b.expiry_date),
            "is_expired": is_expired(b, today), "units": b.quantity_available,
            "quantity": describe_units(b.quantity_available, pack), "cost_value": str(value),
        })
    out = sorted(groups.values(), key=lambda g: g["supplier_name"])
    for g in out:
        g["value"] = str(money(g["value"]))
    return success_response(data={"as_of": today.isoformat(), "suppliers": out},
                            message="Expiry return candidates retrieved successfully", request=request)


@router.post("/purchase")
async def create_purchase_return(
    body: schemas.returns.PurchaseReturnCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        supplier = await SupplierService.validate_supplier_exists(db=db, supplier_id=body.supplier_id, user_id=current_user.id)
        reason = (body.reason or "expiry").strip().lower()
        errors = []
        if reason not in ("expiry", "damaged", "other"):
            errors.append(ErrorDetail(field="reason", message="reason must be expiry, damaged or other"))
        if not body.items:
            errors.append(ErrorDetail(field="items", message="Pick at least one batch to return"))
        if errors:
            raise fail(errors)

        ids = {i.batch_id for i in body.items}
        found = (await db.execute(
            select(MedicineBatch).where(MedicineBatch.id.in_(ids), MedicineBatch.user_id == current_user.id)
        )).scalars().all()
        missing = ids - {b.id for b in found}
        if missing:
            raise NotFoundError(resource="Batch", resource_id=str(next(iter(missing))))
        medicines = await StockService.lock_medicines(db, current_user.id, {b.medicine_id for b in found})
        batches = {b.id: b for b in (await db.execute(
            select(MedicineBatch).where(MedicineBatch.id.in_(ids)).execution_options(populate_existing=True)
        )).scalars().all()}
        line_rates = dict((await db.execute(
            select(PurchaseItem.id, PurchaseItem.tax_rate)
            .where(PurchaseItem.id.in_([b.purchase_item_id for b in batches.values() if b.purchase_item_id] or [uuid4()]))
        )).all())
        state_code = (await db.execute(
            select(StoreSettings.state_code).where(StoreSettings.user_id == current_user.id)
        )).scalar_one_or_none()
        interstate = is_interstate(supplier.gst_number, state_code)

        taking = defaultdict(int)
        plan = []
        for n, req in enumerate(body.items):
            field = f"items[{n}]"
            b = batches[req.batch_id]
            med = medicines[b.medicine_id]
            units = units_of(req.quantity, req.loose_quantity, med.pack_size, field, med.name, errors)
            if not units:
                continue
            taking[b.id] += units
            if taking[b.id] > b.quantity_available:
                errors.append(ErrorDetail(
                    field=field,
                    message=f"{med.name} batch {b.batch_number}: only {describe_units(b.quantity_available, med.pack_size)} in stock",
                ))
                continue
            rate = req.rate if req.rate is not None else b.purchase_price
            if rate is None or rate < 0:
                errors.append(ErrorDetail(field=f"{field}.rate", message=f"{med.name}: give the rate per pack (no purchase price on this batch)"))
                continue
            tax_rate = req.tax_rate
            if tax_rate is None:
                tax_rate = line_rates.get(b.purchase_item_id)
            if tax_rate is None:
                tax_rate = med.gst_rate if med.gst_rate is not None else ZERO
            if not valid_rate(tax_rate):
                errors.append(ErrorDetail(field=f"{field}.tax_rate", message="GST rate must be 0, 5, 12, 18, 28 or 40"))
                continue
            plan.append((req, b, med, units, Decimal(rate), Decimal(tax_rate)))
        if errors:
            raise fail(errors)

        when = body.return_date or datetime.now(timezone.utc)
        number, fy, serial = await take_doc_number(db, current_user.id, "DN", when)
        pr = PurchaseReturn(
            id=uuid4(), user_id=current_user.id, supplier_id=supplier.id, return_number=number, fy=fy,
            serial=serial, return_date=when, reason=reason, note=(body.note or "").strip()[:500] or None,
            is_interstate=interstate,
        )
        db.add(pr)
        await db.flush()  # the note before its lines
        totals = defaultdict(lambda: ZERO)
        rows = []
        for req, b, med, units, rate, tax_rate in plan:
            taxable = money(rate * units / max(med.pack_size or 1, 1))
            tax = money(taxable * tax_rate / HUNDRED)
            split = split_tax(tax, interstate)
            b.quantity_available -= units
            med.stock_quantity -= units
            row = PurchaseReturnItem(
                purchase_return_id=pr.id, batch_id=b.id, medicine_id=med.id, medicine_name=med.name,
                batch_number=b.batch_number, expiry_date=b.expiry_date, quantity=req.quantity,
                loose_quantity=req.loose_quantity, units=units, rate=rate, tax_rate=tax_rate,
                taxable_amount=taxable, line_total=taxable + tax, **split,
            )
            db.add(row)
            rows.append(row)
            totals["taxable_amount"] += taxable
            totals["total_amount"] += taxable + tax
            for k, v in split.items():
                totals[k] += v
        for k in ("taxable_amount", "cgst_amount", "sgst_amount", "igst_amount", "total_amount"):
            setattr(pr, k, money(totals[k]))
        pr.tax_amount = pr.cgst_amount + pr.sgst_amount + pr.igst_amount

        await db.commit()
        return success_response(data=purchase_return_dict(pr, rows), message="Debit note created", request=request)
    except (NotFoundError, ValidationError):
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while recording purchase return: {e}", exc_info=True)
        raise InternalServerError(message="Failed to record the return due to a database error")


@router.get("/purchase")
async def list_purchase_returns(
    request: Request,
    supplier_id: Optional[UUID] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    cond = [PurchaseReturn.user_id == current_user.id]
    if supplier_id:
        cond.append(PurchaseReturn.supplier_id == supplier_id)
    total = (await db.execute(select(func.count()).select_from(PurchaseReturn).where(*cond))).scalar_one()
    rows = (await db.execute(
        select(PurchaseReturn).where(*cond).order_by(PurchaseReturn.return_date.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    items = defaultdict(list)
    if rows:
        for i in (await db.execute(select(PurchaseReturnItem).where(PurchaseReturnItem.purchase_return_id.in_([r.id for r in rows])))).scalars().all():
            items[i.purchase_return_id].append(i)
    return paginated_response(
        data=[purchase_return_dict(r, items[r.id]) for r in rows], page=page, page_size=page_size,
        total_items=total, message="Debit notes retrieved successfully", request=request,
    )


@router.get("/purchase/{id}")
async def get_purchase_return(id: UUID, request: Request, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    r = (await db.execute(select(PurchaseReturn).where(PurchaseReturn.id == id, PurchaseReturn.user_id == current_user.id))).scalar_one_or_none()
    if not r:
        raise NotFoundError(resource="Purchase return", resource_id=str(id))
    items = (await db.execute(select(PurchaseReturnItem).where(PurchaseReturnItem.purchase_return_id == id))).scalars().all()
    return success_response(data=purchase_return_dict(r, items), message="Debit note retrieved successfully", request=request)
