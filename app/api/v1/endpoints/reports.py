"""Compliance reports: the Schedule H1 register and the monthly GST summary."""
import csv
import io
import logging
import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ....api.deps import get_current_user
from ....core.database import get_db
from ....core.enums import BillStatus, PurchaseStatus
from ....core.exceptions import ErrorDetail, InternalServerError, ValidationError
from ....core.response import success_response
from ....models.bill import Bill
from ....models.bill_item import BillItem
from ....models.purchase import Purchase
from ....models.purchase_item import PurchaseItem
from ....models.returns import PurchaseReturn, PurchaseReturnItem, SalesReturn, SalesReturnItem
from ....models.user import User
from ....services.bill_number_service import IST
from ....services.gst_service import ZERO, money

logger = logging.getLogger(__name__)
router = APIRouter()

SOLD = [BillStatus.PENDING.value, BillStatus.PARTIAL.value, BillStatus.COMPLETED.value]


def ist_range(start: date, end_inclusive: date):
    """[start 00:00 IST, day after end 00:00 IST) as aware datetimes."""
    return (datetime.combine(start, time.min, IST),
            datetime.combine(end_inclusive + timedelta(days=1), time.min, IST))


def to_ist(dt: datetime) -> datetime:
    return dt.astimezone(IST) if dt.tzinfo else dt


def fmt_qty(packs: int, loose: int) -> str:
    return f"{packs} + {loose} loose" if loose else str(packs)


def bad(field: str, message: str) -> ValidationError:
    return ValidationError(message=message, details=[ErrorDetail(field=field, message=message)])


# ---------------------------------------------------------------------------
# Schedule H1 register
# ---------------------------------------------------------------------------

H1_COLUMNS = [
    ("date", "Date"), ("bill_number", "Bill No."), ("patient_name", "Patient"),
    ("patient_address", "Patient address"), ("doctor_name", "Prescriber"),
    ("doctor_reg_no", "Prescriber reg. no."), ("medicine_name", "Drug"),
    ("batch_number", "Batch"), ("quantity", "Quantity"), ("units", "Units"),
    ("schedule", "Schedule"),
]


@router.get("/h1-register")
async def h1_register(
    request: Request,
    date_from: date = Query(..., description="First day, YYYY-MM-DD (IST)"),
    date_to: date = Query(..., description="Last day, YYYY-MM-DD (IST)"),
    schedules: str = Query("H1", description="Comma-separated: H1, or H,H1"),
    format: str = Query("json", pattern="^(json|csv)$"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Every sale of a Schedule H1 drug (or H, if asked) in the date range:
    who prescribed it, who it was for, which batch and how much. Cancelled
    bills are left out. Sold bills can't be deleted, so the register is kept
    for as long as the bills are (the rule asks for 3 years)."""
    if date_to < date_from:
        raise bad("date_to", "date_to is before date_from")
    wanted = sorted({s.strip().upper() for s in schedules.split(",") if s.strip()})
    if not wanted or not set(wanted) <= {"H", "H1", "X"}:
        raise bad("schedules", "schedules must be H1, H or X (comma-separated)")
    start, end = ist_range(date_from, date_to)
    try:
        rows = (await db.execute(
            select(Bill, BillItem)
            .join(BillItem, BillItem.bill_id == Bill.id)
            .where(
                Bill.user_id == current_user.id,
                func.lower(Bill.status).in_(SOLD),
                Bill.bill_date >= start, Bill.bill_date < end,
                BillItem.schedule.in_(wanted),
            )
            .order_by(Bill.bill_date, Bill.serial, BillItem.medicine_name)
        )).all()
    except SQLAlchemyError as e:
        logger.error(f"Database error while building H1 register: {e}", exc_info=True)
        raise InternalServerError(message="Failed to build the H1 register")

    entries = [{
        "date": to_ist(b.bill_date).date().isoformat(),
        "bill_number": b.bill_number,
        "patient_name": b.patient_name,
        "patient_address": b.patient_address,
        "doctor_name": b.docter_name,
        "doctor_reg_no": b.doctor_reg_no,
        "medicine_name": i.medicine_name,
        "batch_number": i.batch_number,
        "quantity": fmt_qty(i.quantity, i.loose_quantity or 0),
        "units": i.units if i.units is not None else i.quantity,
        "schedule": i.schedule,
    } for b, i in rows]

    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([title for _, title in H1_COLUMNS])
        for e in entries:
            w.writerow([e[k] if e[k] is not None else "" for k, _ in H1_COLUMNS])
        name = f"h1-register_{date_from.isoformat()}_{date_to.isoformat()}.csv"
        return StreamingResponse(
            iter([buf.getvalue()]), media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )
    return success_response(
        data={"date_from": date_from.isoformat(), "date_to": date_to.isoformat(),
              "schedules": wanted, "count": len(entries), "entries": entries},
        message="H1 register retrieved successfully",
        request=request,
    )


# ---------------------------------------------------------------------------
# Monthly GST summary
# ---------------------------------------------------------------------------

def _bucket():
    return {"taxable_amount": ZERO, "cgst_amount": ZERO, "sgst_amount": ZERO,
            "igst_amount": ZERO, "total_tax": ZERO, "invoice_value": ZERO}


def _add(bucket: dict, taxable, cgst, sgst, igst, value) -> None:
    bucket["taxable_amount"] += taxable
    bucket["cgst_amount"] += cgst
    bucket["sgst_amount"] += sgst
    bucket["igst_amount"] += igst
    bucket["total_tax"] += cgst + sgst + igst
    bucket["invoice_value"] += value


def _split(item, total):
    """(taxable, cgst, sgst, igst) for a line. Lines saved before the GST
    split existed only have tax_amount; treat it as CGST + SGST."""
    if item.taxable_amount is not None:
        return (item.taxable_amount, item.cgst_amount or ZERO, item.sgst_amount or ZERO, item.igst_amount or ZERO)
    tax = item.tax_amount or ZERO
    half = money(tax / 2)
    taxable = total - tax
    return (taxable, half, tax - half, ZERO)


def _rate_key(rate) -> str:
    return f"{Decimal(rate or 0).normalize():f}"


def _rows(groups: dict, key_names) -> list:
    out = []
    for key, b in sorted(groups.items()):
        row = dict(zip(key_names, key if isinstance(key, tuple) else (key,)))
        row.update({k: str(money(v)) if isinstance(v, Decimal) else v for k, v in b.items()})
        out.append(row)
    return out


@router.get("/gst-summary")
async def gst_summary(
    request: Request,
    month: str = Query(..., description="YYYY-MM"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """GST for one month (IST): output tax on sales by rate and by HSN,
    input tax on received purchases by rate, and the difference.
    Cancelled bills and purchases that weren't received are left out."""
    m = re.fullmatch(r"(\d{4})-(\d{2})", month.strip())
    if not m or not 1 <= int(m.group(2)) <= 12:
        raise bad("month", "month must look like 2026-12")
    first = date(int(m.group(1)), int(m.group(2)), 1)
    last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    start, end = ist_range(first, last)

    try:
        sales = (await db.execute(
            select(Bill, BillItem)
            .join(BillItem, BillItem.bill_id == Bill.id)
            .where(
                Bill.user_id == current_user.id,
                func.lower(Bill.status).in_(SOLD),
                Bill.bill_date >= start, Bill.bill_date < end,
            )
        )).all()
        purchases = (await db.execute(
            select(Purchase, PurchaseItem)
            .join(PurchaseItem, PurchaseItem.purchase_id == Purchase.id)
            .where(
                Purchase.user_id == current_user.id,
                func.lower(Purchase.status) == PurchaseStatus.RECEIVED.value,
                Purchase.purchase_date >= start, Purchase.purchase_date < end,
            )
        )).all()
        credit_notes = (await db.execute(
            select(SalesReturn, SalesReturnItem)
            .join(SalesReturnItem, SalesReturnItem.sales_return_id == SalesReturn.id)
            .where(SalesReturn.user_id == current_user.id,
                   SalesReturn.return_date >= start, SalesReturn.return_date < end)
        )).all()
        debit_notes = (await db.execute(
            select(PurchaseReturn, PurchaseReturnItem)
            .join(PurchaseReturnItem, PurchaseReturnItem.purchase_return_id == PurchaseReturn.id)
            .where(PurchaseReturn.user_id == current_user.id,
                   PurchaseReturn.return_date >= start, PurchaseReturn.return_date < end)
        )).all()
    except SQLAlchemyError as e:
        logger.error(f"Database error while building GST summary: {e}", exc_info=True)
        raise InternalServerError(message="Failed to build the GST summary")

    out_total, out_rate, out_hsn = _bucket(), defaultdict(_bucket), defaultdict(lambda: {**_bucket(), "units": 0})
    bills = set()
    for bill, item in sales:
        bills.add(bill.id)
        taxable, c, s_, i_ = _split(item, item.line_total)
        rate = _rate_key(item.tax_rate)
        for bucket in (out_total, out_rate[rate], out_hsn[(item.hsn_code or "", rate)]):
            _add(bucket, taxable, c, s_, i_, item.line_total)
        out_hsn[(item.hsn_code or "", rate)]["units"] += item.units if item.units is not None else item.quantity

    in_total, in_rate = _bucket(), defaultdict(_bucket)
    invoices = set()
    for purchase, item in purchases:
        invoices.add(purchase.id)
        taxable, c, s_, i_ = _split(item, item.line_total)
        rate = _rate_key(item.tax_rate)
        for bucket in (in_total, in_rate[rate]):
            _add(bucket, taxable, c, s_, i_, item.line_total)

    cn_total, cn_rate, cn_hsn, cns = _bucket(), defaultdict(_bucket), defaultdict(lambda: {**_bucket(), "units": 0}), set()
    for note, item in credit_notes:
        cns.add(note.id)
        rate = _rate_key(item.tax_rate)
        for bucket in (cn_total, cn_rate[rate], cn_hsn[(item.hsn_code or "", rate)]):
            _add(bucket, item.taxable_amount, item.cgst_amount, item.sgst_amount, item.igst_amount, item.amount)
        cn_hsn[(item.hsn_code or "", rate)]["units"] += item.units

    dn_total, dn_rate, dns = _bucket(), defaultdict(_bucket), set()
    for note, item in debit_notes:
        dns.add(note.id)
        rate = _rate_key(item.tax_rate)
        for bucket in (dn_total, dn_rate[rate]):
            _add(bucket, item.taxable_amount, item.cgst_amount, item.sgst_amount, item.igst_amount, item.line_total)

    # (sales - credit notes) - (purchases - debit notes)
    net = {k: str(money((out_total[k] - cn_total[k]) - (in_total[k] - dn_total[k])))
           for k in ("cgst_amount", "sgst_amount", "igst_amount", "total_tax")}
    as_str = lambda b: {k: str(money(v)) for k, v in b.items()}
    return success_response(
        data={
            "month": month,
            "period": {"from": first.isoformat(), "to": last.isoformat()},
            "sales": {
                "bills": len(bills),
                "totals": as_str(out_total),
                "by_rate": _rows(out_rate, ["gst_rate"]),
                "by_hsn": _rows(out_hsn, ["hsn_code", "gst_rate"]),
            },
            "purchases": {
                "invoices": len(invoices),
                "totals": as_str(in_total),
                "by_rate": _rows(in_rate, ["gst_rate"]),
            },
            # Customer returns: reduce output tax.
            "credit_notes": {
                "notes": len(cns),
                "totals": as_str(cn_total),
                "by_rate": _rows(cn_rate, ["gst_rate"]),
                "by_hsn": _rows(cn_hsn, ["hsn_code", "gst_rate"]),
            },
            # Returns to suppliers: reduce input tax credit.
            "debit_notes": {
                "notes": len(dns),
                "totals": as_str(dn_total),
                "by_rate": _rows(dn_rate, ["gst_rate"]),
            },
            # Output tax minus input tax credit, after returns. Negative means credit to carry forward.
            "net_payable": net,
        },
        message="GST summary retrieved successfully",
        request=request,
    )
