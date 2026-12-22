

import logging
from typing import Optional
from sqlalchemy import func, or_, select
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import schemas
from app.api.deps import get_current_user
from pydantic import ValidationError as PydanticValidationError
from app.core.database import get_db
from app.core.enums import BillStatus
from app.core.exceptions import ErrorDetail, InternalServerError, NotFoundError, ValidationError
from app.core.response import paginated_response, success_response
from app.models.bill import Bill
from app.models.bill_item import BillItem
from app.models.user import User
from app.core.enums import DrugSchedule
from app.models.customer import Customer
from app.models.medicine import Medicine
from app.services.customer_service import CustomerService
from app.services.gst_service import ZERO, price_sale_line, sum_lines, valid_rate
from app.services.ledger_service import LedgerService, payment_status, set_balance
from app.models.returns import SalesReturn
from uuid import uuid4
from app.services.medicine_service import MedicineService
from app.services.stock_service import SaleLine, StockService
from app.services.bill_number_service import draft_number, take_bill_number
from datetime import datetime, timezone

logger = logging.getLogger(__name__)
router = APIRouter();


SOLD_STATUSES = {BillStatus.PENDING.value, BillStatus.PARTIAL.value, BillStatus.COMPLETED.value}
CLOSED_STATUSES = {BillStatus.CANCELLED.value, BillStatus.REFUNDED.value}


def norm(status: Optional[str]) -> str:
    return (status or "").strip().lower()


def bad(field: str, message: str) -> ValidationError:
    return ValidationError(message=message, details=[ErrorDetail(field=field, message=message)])


# Schedules whose sale needs a doctor's name and the patient's name on the bill.
RX_SCHEDULES = {DrugSchedule.H.value, DrugSchedule.H1.value}


def blank(v) -> bool:
    return not (v or "").strip()


async def check_prescription(db: AsyncSession, db_bill: Bill, schedules) -> None:
    """Schedule H/H1 sales need the doctor and patient named (Drugs and
    Cosmetics Rules). The customer's name is used if no patient name is given."""
    if not (set(schedules) & RX_SCHEDULES):
        return
    if blank(db_bill.patient_name) and db_bill.customer_id:
        customer = (await db.execute(select(Customer).where(Customer.id == db_bill.customer_id))).scalar_one_or_none()
        if customer:
            db_bill.patient_name = customer.name
    errors = []
    if blank(db_bill.docter_name):
        errors.append(ErrorDetail(field="docter_name", message="Schedule H/H1 medicines need the prescribing doctor's name"))
    if blank(db_bill.patient_name):
        errors.append(ErrorDetail(field="patient_name", message="Schedule H/H1 medicines need the patient's name"))
    if errors:
        raise ValidationError(message="Prescription details missing", details=errors)


def line_rule_errors(index: int, med: Medicine, quantity: int, loose: int) -> list:
    """Quantity and schedule rules for one bill line."""
    errors = []
    field = f"bill_items[{index}]"
    pack = med.pack_size or 1
    if quantity < 0 or loose < 0:
        errors.append(ErrorDetail(field=f"{field}.quantity", message="Quantity can't be negative"))
    elif quantity * pack + loose < 1:
        errors.append(ErrorDetail(field=f"{field}.quantity", message="Quantity must be at least 1"))
    elif loose and loose >= pack:
        msg = (f"{med.name} is sold only in whole packs" if pack == 1
               else f"{med.name}: loose quantity must be less than a pack ({pack}); bill a full pack instead")
        errors.append(ErrorDetail(field=f"{field}.loose_quantity", message=msg))
    if (med.schedule or "").upper() == DrugSchedule.X.value:
        errors.append(ErrorDetail(field=field, message=f"{med.name} is Schedule X and can't be billed here"))
    return errors


async def build_lines(db: AsyncSession, user_id: UUID, items_in: list):
    """Load each line's medicine, check it, and price it (GST taken out of
    the price). Returns (BillItem rows, header totals). Raises
    ValidationError with every problem found."""
    errors, rows, priced = [], [], []
    for i, item in enumerate(items_in):
        med = await MedicineService.validate_medicine_exists(db=db, medicine_id=item.medicine_id, user_id=user_id)
        errors += line_rule_errors(i, med, item.quantity, item.loose_quantity)
        rate = med.gst_rate if med.gst_rate is not None else item.tax_rate
        if not valid_rate(rate):
            errors.append(ErrorDetail(field=f"bill_items[{i}].tax_rate", message="GST rate must be 0, 5, 12, 18, 28 or 40"))
            continue
        p = price_sale_line(item.selling_price, item.quantity, item.loose_quantity, med.pack_size, item.discount_amount, rate)
        priced.append(p)
        rows.append(BillItem(
            medicine_id=item.medicine_id,
            medicine_name=item.medicine_name,
            batch_number=item.batch_number,
            expiry_date=item.expiry_date,
            mrp=item.mrp,
            selling_price=item.selling_price,
            quantity=item.quantity,
            loose_quantity=item.loose_quantity,
            pack_size=p.pack_size,
            units=p.units,
            schedule=med.schedule,
            hsn_code=med.hsn_code,
            discount_amount=p.discount,
            tax_rate=p.tax_rate,
            tax_amount=p.tax_amount,
            taxable_amount=p.taxable_amount,
            cgst_amount=p.cgst_amount,
            sgst_amount=p.sgst_amount,
            igst_amount=p.igst_amount,
            line_total=p.line_total,
        ))
    if errors:
        raise ValidationError(message="Validation failed", details=errors)
    return rows, sum_lines(priced)


async def recheck_draft_lines(db: AsyncSession, user_id: UUID, items: list) -> None:
    """Before a draft is sold: the medicine may have changed since the draft
    was saved (pack size, schedule)."""
    meds = {m.id: m for m in (await db.execute(
        select(Medicine).where(Medicine.id.in_({i.medicine_id for i in items}), Medicine.user_id == user_id)
    )).scalars().all()}
    errors = []
    for i, item in enumerate(items):
        med = meds.get(item.medicine_id)
        if med is None:
            raise NotFoundError(resource="Medicine", resource_id=str(item.medicine_id))
        if (med.pack_size or 1) != (item.pack_size or 1):
            errors.append(ErrorDetail(field=f"bill_items[{i}]", message=f"{med.name}'s pack size changed since this draft was saved. Delete the draft and bill again."))
            continue
        errors += line_rule_errors(i, med, item.quantity, item.loose_quantity or 0)
        item.schedule = med.schedule
        if item.units is None:
            item.units = item.quantity * (item.pack_size or 1) + (item.loose_quantity or 0)
    if errors:
        raise ValidationError(message="Cannot bill these items", details=errors)


async def lock_bill(db: AsyncSession, user_id: UUID, bill_id: UUID, with_medicines: bool) -> Bill:
    """Lock what a bill change may touch, always in the same order
    (medicines, then customer, then the bill) so two counters can't deadlock.
    Medicines are only needed when stock may move (status changes)."""
    db_bill = (await db.execute(select(Bill).where(Bill.id == bill_id, Bill.user_id == user_id))).scalar_one_or_none()
    if not db_bill:
        raise NotFoundError(resource="Bill", resource_id=str(bill_id))
    if with_medicines:
        med_ids = (await db.execute(select(BillItem.medicine_id).where(BillItem.bill_id == bill_id))).scalars().all()
        await StockService.lock_medicines(db, user_id, med_ids)
    if db_bill.customer_id:
        await LedgerService.lock_customer(db, user_id, db_bill.customer_id)
    return (await db.execute(
        select(Bill).where(Bill.id == bill_id).with_for_update().execution_options(populate_existing=True)
    )).scalar_one()


def require_customer_for_due(db_bill: Bill) -> None:
    """Udhaar needs a name: a sold bill with money still due must have a customer."""
    if db_bill.balance_amount and db_bill.balance_amount > 0 and not db_bill.customer_id:
        raise bad("customer_id", f"{db_bill.balance_amount} is still due on this bill. Pick a customer to sell on credit, or take full payment.")


async def change_status(db: AsyncSession, user_id: UUID, db_bill: Bill, new_status: str, reason: Optional[str]) -> None:
    """The only way a bill's status changes. Rules:
    - draft -> pending/partial/completed: takes stock and a real bill number
    - between pending/partial/completed: payment only, nothing else moves
    - sold -> cancelled/refunded: needs a reason; stock goes back
    - cancelled/refunded are final; nothing goes back to draft"""
    old, new = norm(db_bill.status), norm(new_status)
    if old == new:
        db_bill.status = new_status
        return
    if old in CLOSED_STATUSES:
        raise bad("status", f"This bill is {old} and can't be changed")
    if new == BillStatus.DRAFT.value:
        raise bad("status", "A numbered bill can't go back to draft")
    if old == BillStatus.DRAFT.value and new in CLOSED_STATUSES:
        raise bad("status", "Delete the draft instead of cancelling it")

    if new in CLOSED_STATUSES:
        reason = (reason or "").strip()
        if len(reason) < 3:
            raise bad("cancel_reason", f"Give a reason for marking this bill {new}")
        has_returns = (await db.execute(select(SalesReturn.id).where(SalesReturn.bill_id == db_bill.id).limit(1))).first()
        if has_returns:
            raise bad("status", "This bill already has returns. Return the remaining items instead of cancelling it.")
        await StockService.release_bill(db, user_id, db_bill.id)
        db_bill.cancel_reason = reason[:500]
        db_bill.cancelled_at = datetime.now(timezone.utc)
    elif old == BillStatus.DRAFT.value and new in SOLD_STATUSES:
        items = list((await db.execute(select(BillItem).where(BillItem.bill_id == db_bill.id))).scalars().all())
        await recheck_draft_lines(db, user_id, items)
        await check_prescription(db, db_bill, [i.schedule for i in items])
        await take_stock_for_items(db, user_id, items)
        db_bill.bill_number, db_bill.fy, db_bill.serial = await take_bill_number(db, user_id, db_bill.bill_date)
        require_customer_for_due(db_bill)
    db_bill.status = new_status
    await LedgerService.sync_bill(db, db_bill, check_limit=(old == BillStatus.DRAFT.value))


def status_error() -> ErrorDetail:
    return ErrorDetail(field="status", message=f"Status must be one of: {', '.join(s.value for s in BillStatus)}")


async def take_stock_for_items(db: AsyncSession, user_id: UUID, items: list, request_items: list = None) -> None:
    """Allocate batches (FEFO) for bill lines and record the allocations.
    `items` are BillItem rows; `request_items` the incoming lines (for batch_id)."""
    lines = [
        SaleLine(
            medicine_id=item.medicine_id,
            quantity=item.units if item.units is not None else item.quantity,
            selling_price=item.selling_price,
            batch_id=getattr(request_items[i], "batch_id", None) if request_items else None,
            label=f"bill_items[{i}]",
        )
        for i, item in enumerate(items)
    ]
    plan = await StockService.allocate_sale(db, user_id, lines)
    for item, used in zip(items, plan):
        StockService.attach_allocations(db, item, used)


@router.post("/")
async def createBill(
    bill: schemas.bill.BillCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):

    try:
        errors = []
        if not BillStatus.is_valid(bill.status):
            errors.append(status_error())
        if not bill.bill_items:
            errors.append(ErrorDetail(field="bill_items", message="A bill needs at least one item"))
        if norm(bill.status) in CLOSED_STATUSES:
            errors.append(ErrorDetail(field="status", message="A new bill can't start as cancelled or refunded"))
        if errors:
            raise ValidationError(message="Validation failed", details=errors)

        # Validate customer_id if provided
        if bill.customer_id:
            await CustomerService.validate_customer_exists(
                db=db,
                customer_id=bill.customer_id,
                user_id=current_user.id
            )

        bill_items, bill_totals = await build_lines(db, current_user.id, bill.bill_items)

        db_bill = Bill(
            id=uuid4(),
            user_id=current_user.id,
            customer_id=bill.customer_id,
            bill_number=draft_number(),
            bill_date=bill.bill_date,
            sub_total=bill_totals["sub_total"],
            discount_amount=bill_totals["discount_amount"],
            discount_percentage=bill_totals["discount_percentage"],
            tax_amount=bill_totals["tax_amount"],
            taxable_amount=bill_totals["taxable_amount"],
            cgst_amount=bill_totals["cgst_amount"],
            sgst_amount=bill_totals["sgst_amount"],
            igst_amount=bill_totals["igst_amount"],
            total_amount=bill_totals["total_amount"],
            payment_method=bill.payment_method,
            paid_amount=bill.paid_amount,
            status=bill.status,
            notes=bill.notes,
            docter_name=bill.docter_name,
            doctor_reg_no=bill.doctor_reg_no,
            patient_name=bill.patient_name,
            patient_address=bill.patient_address,
            bill_items=bill_items
        )
        set_balance(db_bill)

        if norm(bill.status) in SOLD_STATUSES:
            # Pending / Partial / Completed only describe payment: work it out.
            db_bill.status = payment_status(db_bill)
            await check_prescription(db, db_bill, [i.schedule for i in bill_items])

        if norm(bill.status) in SOLD_STATUSES:
            # Lock the medicines before inserting anything that references
            # them: inserting bill lines first takes a share lock on each
            # medicine, and two counters upgrading it at once deadlock.
            await StockService.lock_medicines(db, current_user.id, [i.medicine_id for i in bill.bill_items])
            if bill.customer_id:
                # Same reason: the bill row points at the customer.
                await LedgerService.lock_customer(db, current_user.id, bill.customer_id)
        # Add before allocating, so the bill and its lines are saved before
        # the batch allocation rows that point at them.
        db.add(db_bill)
        if norm(bill.status) in SOLD_STATUSES:
            await take_stock_for_items(db, current_user.id, bill_items, bill.bill_items)
            db_bill.bill_number, db_bill.fy, db_bill.serial = await take_bill_number(db, current_user.id, bill.bill_date)
            require_customer_for_due(db_bill)
            await LedgerService.sync_bill(db, db_bill, check_limit=True)
        else:
            # Draft: no stock moves, but still refuse a price above MRP.
            over = [
                ErrorDetail(field=f"bill_items[{i}]", message=f"{it.medicine_name}: price {it.selling_price} is above MRP {it.mrp}")
                for i, it in enumerate(bill.bill_items) if it.selling_price > it.mrp
            ]
            if over:
                raise ValidationError(message="Validation failed", details=over)

        db.add(db_bill)
        await db.commit()
        await db.refresh(db_bill)

        bill_response = schemas.bill.BillResponse.model_validate(db_bill)

        return success_response(
            data=bill_response,
            message="Bill created successfully",
            request=request
        )
    except (NotFoundError, ValidationError):
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while creating bill: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to create bill due to a database error"
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"Unexpected error while creating Bill: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while creating bill"
        )    

@router.get("/")
async def getBills(
    request: Request,
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try:
        conditions = [Bill.user_id == current_user.id]
        if search:
            like = f"%{search}%"
            conditions.append(or_(Bill.bill_number.ilike(like), Bill.docter_name.ilike(like), Bill.notes.ilike(like)))

        count_result = await db.execute(select(func.count()).select_from(Bill).where(*conditions))
        total_items = count_result.scalar_one()

        result = await db.execute(
            select(Bill)
            .where(*conditions)
            .order_by(Bill.bill_date.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        db_bills = result.scalars().all()
        bills_response = [schemas.bill.BillResponse.model_validate(b) for b in db_bills]

        return paginated_response(
            data=bills_response,
            page=page,
            page_size=page_size,
            total_items=total_items,
            message="Bills retrieved successfully",
            request=request
        )
    except SQLAlchemyError as e:
        logger.error(f"Database error while fetching bills: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to retrieve bills due to a database error"
        )
    except PydanticValidationError as e:
        logger.error(f"Validation error while converting Bills to response: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to process bills data"
        )
    except InternalServerError:
        raise
    except Exception as e:
        logger.error(f"Unexpected error while fetching bills: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while retrieving bills"
        )                

@router.get("/{id}")
async def getBill(id: UUID, request: Request, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    try:
        result = await db.execute(select(Bill).options(selectinload(Bill.bill_items)).where(Bill.id == id, Bill.user_id == current_user.id))
        db_bill = result.scalar_one_or_none()
        if not db_bill:
            raise NotFoundError(
                resource="Bill",
                resource_id=str(id)
            )
        bill_response = schemas.bill.BillDetailResponse.model_validate(db_bill)
        return success_response(
            data=bill_response,
            message="Bill retrieved successfully",
            request=request
        )
    except SQLAlchemyError as e:
        logger.error(f"Database error while fetching bill: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to retrieve bill due to a database error"
        )
    except PydanticValidationError as e:
        logger.error(f"Validation error while converting Bill to response: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to process bill data"
        )
    except (InternalServerError, NotFoundError):
        raise
    except Exception as e:
        logger.error(f"Unexpected error while fetching bill: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while retrieving bill"
        )


@router.put("/{id}")
async def updateBill(
    id: UUID,
    bill_update: schemas.bill.BillUpdate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try:
        update_data = bill_update.model_dump(exclude_unset=True)
        db_bill = await lock_bill(db, current_user.id, id, with_medicines="status" in update_data)

        if "status" in update_data and not BillStatus.is_valid(update_data["status"]):
            raise ValidationError(
                message="Validation failed",
                details=[status_error()]
            )

        reason = update_data.pop("cancel_reason", None)
        new_status = update_data.pop("status", None)
        # The balance is always total - paid; a balance sent by the client is ignored.
        update_data.pop("balance_amount", None)

        if norm(db_bill.status) in CLOSED_STATUSES and (update_data.keys() - {"notes"}):
            raise bad("status", f"This bill is {norm(db_bill.status)}; only its notes can be changed")

        # Fields first, so a draft completed in the same request is checked
        # with the doctor/patient sent along with it.
        for field, value in update_data.items():
            setattr(db_bill, field, value)
        set_balance(db_bill)

        if new_status is not None:
            await change_status(db, current_user.id, db_bill, new_status, reason)
        if norm(db_bill.status) in SOLD_STATUSES:
            db_bill.status = payment_status(db_bill)

        rx_fields = {"docter_name", "patient_name"}
        if norm(db_bill.status) in SOLD_STATUSES and (update_data.keys() & rx_fields):
            # Don't let a sold H/H1 bill lose its doctor or patient.
            schedules = (await db.execute(select(BillItem.schedule).where(BillItem.bill_id == db_bill.id))).scalars().all()
            await check_prescription(db, db_bill, schedules)

        await LedgerService.sync_bill(db, db_bill, check_limit=True)

        await db.commit()
        await db.refresh(db_bill)

        bill_response = schemas.bill.BillResponse.model_validate(db_bill)
        return success_response(
            data=bill_response,
            message="Bill updated successfully",
            request=request
        )
    except (NotFoundError, ValidationError):
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while updating bill: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to update bill due to a database error"
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"Unexpected error while updating bill: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while updating bill"
        )


@router.post("/{id}/cancel")
async def cancelBill(
    id: UUID,
    body: schemas.bill.BillCancel,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Cancel a sold bill. The bill keeps its number (so the series has no
    gaps), its stock goes back, and the reason is stored."""
    try:
        db_bill = await lock_bill(db, current_user.id, id, with_medicines=True)
        await change_status(db, current_user.id, db_bill, BillStatus.CANCELLED.value.capitalize(), body.reason)
        await db.commit()
        await db.refresh(db_bill)
        return success_response(
            data=schemas.bill.BillResponse.model_validate(db_bill),
            message="Bill cancelled",
            request=request
        )
    except (NotFoundError, ValidationError):
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while cancelling bill: {str(e)}", exc_info=True)
        raise InternalServerError(message="Failed to cancel bill due to a database error")


@router.delete("/{id}")
async def deleteBill(
    id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try:
        result = await db.execute(select(Bill).where(Bill.id == id, Bill.user_id == current_user.id))
        db_bill = result.scalar_one_or_none()
        if not db_bill:
            raise NotFoundError(resource="Bill", resource_id=str(id))

        if norm(db_bill.status) != BillStatus.DRAFT.value:
            raise bad("id", "Bills can't be deleted. Cancel it with a reason instead (POST /bills/{id}/cancel)")

        await db.delete(db_bill)
        await db.commit()

        return success_response(
            data=None,
            message="Draft deleted",
            request=request
        )
    except (NotFoundError, ValidationError):
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while deleting bill: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to delete bill due to a database error"
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"Unexpected error while deleting bill: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while deleting bill"
        )