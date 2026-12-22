import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from .... import schemas
from ....api.deps import get_current_user
from ....core.database import get_db
from ....core.enums import PurchaseStatus
from ....core.exceptions import ErrorDetail, InternalServerError, NotFoundError, ValidationError
from ....core.response import paginated_response, success_response
from ....models.medicine import Medicine
from ....models.purchase import Purchase
from ....models.purchase_item import PurchaseItem
from ....models.user import User
from ....services.medicine_service import MedicineService
from ....models.store import StoreSettings
from ....models.supplier import Supplier
from ....services.gst_service import is_interstate as supplier_is_interstate, money, price_purchase_line, sum_lines, valid_rate
from ....services.supplier_service import SupplierService
from ....services.stock_service import StockService, parse_expiry
from datetime import date
import uuid as uuid_lib

logger = logging.getLogger(__name__)
router = APIRouter()


def is_received(status) -> bool:
    """Only a received purchase has put its medicines into stock."""
    return (status or "").strip().lower() == PurchaseStatus.RECEIVED.value


async def receive_items(db: AsyncSession, user_id, purchase_items) -> None:
    """Create one batch per purchase line. Caller has validated expiry dates."""
    medicines = await StockService.lock_medicines(db, user_id, [pi.medicine_id for pi in purchase_items])
    for pi in purchase_items:
        if pi.id is None:
            pi.id = uuid_lib.uuid4()
        med = medicines[pi.medicine_id]
        # Invoices count packs; stock counts units. Free packs are stock too.
        pi.pack_size = med.pack_size or 1
        packs = pi.quantity + (pi.free_quantity or 0)
        # Cost per pack with the free packs spread in (before GST): 10+1 at
        # 50 costs 500 / 11 = 45.45 a pack. Used for margins and expiry returns.
        paid = pi.taxable_amount if pi.taxable_amount is not None else pi.purchase_price * pi.quantity
        StockService.add_batch(
            db, med,
            batch_number=pi.batch_number,
            expiry_date=parse_expiry(pi.expiry_date),
            mrp=pi.mrp if pi.mrp is not None else med.mrp,
            purchase_price=money(paid / packs) if packs else pi.purchase_price,
            quantity=packs * pi.pack_size,
            purchase_item_id=pi.id,
        )


def supplier_licence_error(supplier) -> Optional[ErrorDetail]:
    """Stock may only be bought from a licensed wholesaler."""
    exp = supplier.drug_license_expiry
    if exp and exp < date.today():
        return ErrorDetail(
            field="supplier_id",
            message=f"{supplier.supplier_name}'s drug licence expired on {exp.isoformat()}. "
                    f"Update the supplier's licence before receiving stock from them.",
        )
    return None


def check_purchase_lines(items, check_rate: bool = True) -> list:
    errors = []
    today = date.today()
    for i, item in enumerate(items):
        if item.quantity < 1:
            errors.append(ErrorDetail(field=f"purchase_items[{i}].quantity", message="Quantity must be at least 1"))
        try:
            expiry = parse_expiry(item.expiry_date)
        except ValueError:
            errors.append(ErrorDetail(field=f"purchase_items[{i}].expiry_date", message="Use a date like 2027-03-31, 2027-03 or 03/27"))
            continue
        if expiry and expiry < today:
            errors.append(ErrorDetail(field=f"purchase_items[{i}].expiry_date", message=f"{item.medicine_name}: this batch has already expired"))
        free = getattr(item, "free_quantity", 0) or 0
        if free < 0:
            errors.append(ErrorDetail(field=f"purchase_items[{i}].free_quantity", message="Free quantity can't be negative"))
        ptr = getattr(item, "ptr", None)
        if ptr is not None and (ptr <= 0 or (item.mrp is not None and ptr > item.mrp)):
            errors.append(ErrorDetail(field=f"purchase_items[{i}].ptr", message=f"{item.medicine_name}: PTR must be above 0 and not above MRP"))
        if check_rate and not valid_rate(item.tax_rate):
            errors.append(ErrorDetail(field=f"purchase_items[{i}].tax_rate", message="GST rate must be 0, 5, 12, 18, 28 or 40"))
        if item.mrp is not None and item.purchase_price > item.mrp:
            errors.append(ErrorDetail(field=f"purchase_items[{i}].purchase_price", message=f"{item.medicine_name}: purchase price is above MRP"))
    return errors


@router.post("/")
async def create_purchase(
    purchase: schemas.purchase.PurchaseCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try:
        if purchase.status is not None and purchase.status not in [s.value for s in PurchaseStatus]:
            raise ValidationError(
                message="Validation failed",
                details=[ErrorDetail(field="status", message=f"Status must be one of: {', '.join(s.value for s in PurchaseStatus)}")]
            )

        line_errors = check_purchase_lines(purchase.purchase_items)
        if not purchase.purchase_items:
            line_errors.append(ErrorDetail(field="purchase_items", message="A purchase needs at least one item"))
        if line_errors:
            raise ValidationError(message="Validation failed", details=line_errors)

        await SupplierService.validate_supplier_exists(
            db=db,
            supplier_id=purchase.supplier_id,
            user_id=current_user.id
        )

        medicines_by_id = {}
        for item in purchase.purchase_items:
            medicines_by_id[item.medicine_id] = await MedicineService.validate_medicine_exists(
                db=db,
                medicine_id=item.medicine_id,
                user_id=current_user.id
            )

        supplier = (await db.execute(select(Supplier).where(Supplier.id == purchase.supplier_id))).scalar_one()
        problems = []
        if is_received(purchase.status):
            lic = supplier_licence_error(supplier)
            if lic:
                problems.append(lic)
        dup = (await db.execute(select(Purchase.id).where(
            Purchase.user_id == current_user.id, Purchase.supplier_id == supplier.id,
            Purchase.purchase_number == purchase.purchase_number.strip(),
        ))).first()
        if dup:
            problems.append(ErrorDetail(field="purchase_number", message=f"Invoice {purchase.purchase_number} from {supplier.supplier_name} is already entered"))
        if problems:
            raise ValidationError(message="Validation failed", details=problems)
        state_code = (await db.execute(
            select(StoreSettings.state_code).where(StoreSettings.user_id == current_user.id)
        )).scalar_one_or_none()
        interstate = supplier_is_interstate(supplier.gst_number, state_code)

        purchase_items, priced = [], []
        for item in purchase.purchase_items:
            p = price_purchase_line(item.purchase_price, item.quantity, item.discount_amount, item.tax_rate, interstate)
            priced.append(p)
            purchase_items.append(PurchaseItem(
                medicine_id=item.medicine_id,
                medicine_name=item.medicine_name,
                batch_number=item.batch_number,
                expiry_date=item.expiry_date,
                mrp=item.mrp,
                purchase_price=item.purchase_price,
                quantity=item.quantity,
                free_quantity=item.free_quantity,
                ptr=item.ptr if item.ptr is not None else item.purchase_price,
                hsn_code=(item.hsn_code or "").strip() or medicines_by_id[item.medicine_id].hsn_code,
                discount_amount=p["discount"],
                tax_rate=item.tax_rate,
                tax_amount=p["tax_amount"],
                taxable_amount=p["taxable_amount"],
                cgst_amount=p["cgst_amount"],
                sgst_amount=p["sgst_amount"],
                igst_amount=p["igst_amount"],
                line_total=p["line_total"],
            ))
        purchase_totals = sum_lines(priced)

        db_purchase = Purchase(
            user_id=current_user.id,
            supplier_id=purchase.supplier_id,
            purchase_number=purchase.purchase_number.strip(),
            purchase_date=purchase.purchase_date,
            sub_total=purchase_totals["sub_total"],
            discount_amount=purchase_totals["discount_amount"],
            discount_percentage=purchase_totals["discount_percentage"],
            tax_amount=purchase_totals["tax_amount"],
            total_amount=purchase_totals["total_amount"],
            is_interstate=interstate,
            taxable_amount=purchase_totals["taxable_amount"],
            cgst_amount=purchase_totals["cgst_amount"],
            sgst_amount=purchase_totals["sgst_amount"],
            igst_amount=purchase_totals["igst_amount"],
            payment_method=purchase.payment_method,
            paid_amount=purchase.paid_amount,
            balance_amount=purchase.balance_amount,
            status=purchase.status,
            notes=purchase.notes,
            purchase_items=purchase_items
        )

        if is_received(purchase.status):
            await receive_items(db, current_user.id, purchase_items)

        db.add(db_purchase)
        await db.commit()
        await db.refresh(db_purchase)

        purchase_response = schemas.purchase.PurchaseResponse.model_validate(db_purchase)

        return success_response(
            data=purchase_response,
            message="Purchase created successfully",
            request=request
        )
    except (NotFoundError, ValidationError):
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while creating purchase: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to create purchase due to a database error"
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"Unexpected error while creating purchase: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while creating purchase"
        )


@router.get("/")
async def get_purchases(
    request: Request,
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try:
        conditions = [Purchase.user_id == current_user.id]
        if search:
            like = f"%{search}%"
            conditions.append(or_(Purchase.purchase_number.ilike(like), Purchase.notes.ilike(like)))

        count_result = await db.execute(select(func.count()).select_from(Purchase).where(*conditions))
        total_items = count_result.scalar_one()

        result = await db.execute(
            select(Purchase)
            .where(*conditions)
            .order_by(Purchase.purchase_date.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        db_purchases = result.scalars().all()
        purchases_response = [schemas.purchase.PurchaseResponse.model_validate(p) for p in db_purchases]

        return paginated_response(
            data=purchases_response,
            page=page,
            page_size=page_size,
            total_items=total_items,
            message="Purchases retrieved successfully",
            request=request
        )
    except SQLAlchemyError as e:
        logger.error(f"Database error while fetching purchases: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to retrieve purchases due to a database error"
        )
    except PydanticValidationError as e:
        logger.error(f"Validation error while converting purchases to response: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to process purchases data"
        )
    except Exception as e:
        logger.error(f"Unexpected error while fetching purchases: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while retrieving purchases"
        )


@router.get("/{id}")
async def get_purchase(
    id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try:
        result = await db.execute(select(Purchase).options(selectinload(Purchase.purchase_items)).where(Purchase.id == id, Purchase.user_id == current_user.id))
        db_purchase = result.scalar_one_or_none()
        if not db_purchase:
            raise NotFoundError(resource="Purchase", resource_id=str(id))

        purchase_response = schemas.purchase.PurchaseDetailResponse.model_validate(db_purchase)
        return success_response(
            data=purchase_response,
            message="Purchase retrieved successfully",
            request=request
        )
    except NotFoundError:
        raise
    except SQLAlchemyError as e:
        logger.error(f"Database error while fetching purchase: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to retrieve purchase due to a database error"
        )
    except Exception as e:
        logger.error(f"Unexpected error while fetching purchase: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while retrieving purchase"
        )


@router.put("/{id}")
async def update_purchase(
    id: UUID,
    purchase_update: schemas.purchase.PurchaseUpdate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try:
        result = await db.execute(select(Purchase).where(Purchase.id == id, Purchase.user_id == current_user.id))
        db_purchase = result.scalar_one_or_none()
        if not db_purchase:
            raise NotFoundError(resource="Purchase", resource_id=str(id))

        update_data = purchase_update.model_dump(exclude_unset=True)

        if "status" in update_data and update_data["status"] not in [s.value for s in PurchaseStatus]:
            raise ValidationError(
                message="Validation failed",
                details=[ErrorDetail(field="status", message=f"Status must be one of: {', '.join(s.value for s in PurchaseStatus)}")]
            )

        if "status" in update_data and is_received(db_purchase.status) != is_received(update_data["status"]):
            items = (await db.execute(select(PurchaseItem).where(PurchaseItem.purchase_id == db_purchase.id))).scalars().all()
            if is_received(update_data["status"]):
                supplier = (await db.execute(select(Supplier).where(Supplier.id == db_purchase.supplier_id))).scalar_one()
                lic = supplier_licence_error(supplier)
                if lic:
                    raise ValidationError(message="Validation failed", details=[lic])
                line_errors = check_purchase_lines(items, check_rate=False)
                if line_errors:
                    raise ValidationError(message="Validation failed", details=line_errors)
                await receive_items(db, current_user.id, items)
            else:
                await StockService.remove_purchase_batches(db, current_user.id, [i.id for i in items])

        for field, value in update_data.items():
            setattr(db_purchase, field, value)

        await db.commit()
        await db.refresh(db_purchase)

        purchase_response = schemas.purchase.PurchaseResponse.model_validate(db_purchase)
        return success_response(
            data=purchase_response,
            message="Purchase updated successfully",
            request=request
        )
    except (NotFoundError, ValidationError):
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while updating purchase: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to update purchase due to a database error"
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"Unexpected error while updating purchase: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while updating purchase"
        )


@router.delete("/{id}")
async def delete_purchase(
    id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try:
        result = await db.execute(
            select(Purchase).where(Purchase.id == id, Purchase.user_id == current_user.id)
        )
        db_purchase = result.scalar_one_or_none()
        if not db_purchase:
            raise NotFoundError(resource="Purchase", resource_id=str(id))

        if is_received(db_purchase.status):
            items_result = await db.execute(select(PurchaseItem).where(PurchaseItem.purchase_id == db_purchase.id))
            await StockService.remove_purchase_batches(db, current_user.id, [i.id for i in items_result.scalars().all()])

        await db.delete(db_purchase)
        await db.commit()

        return success_response(
            data=None,
            message="Purchase deleted successfully",
            request=request
        )
    except (NotFoundError, ValidationError):
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while deleting purchase: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to delete purchase due to a database error"
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"Unexpected error while deleting purchase: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while deleting purchase"
        )
