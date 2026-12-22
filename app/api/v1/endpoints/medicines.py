from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import func, or_, select
from pydantic import ValidationError as PydanticValidationError
from .... import schemas
from ....api.deps import get_current_user
from ....core.database import get_db
from ....core.response import paginated_response, success_response
from ....core.exceptions import ValidationError, InternalServerError, NotFoundError, ErrorDetail
from ....models.medicine import Medicine
from ....models.batch import MedicineBatch
from ....services.stock_service import StockService, end_of_month
from datetime import timedelta
from ....models.user import User
from datetime import datetime, date
from typing import List, Optional
from uuid import UUID
import logging

logger = logging.getLogger(__name__)
router = APIRouter()

@router.post("/")
async def create_medicine(
    medicine: schemas.medicine.MedicineCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Create a new medicine for the current user.
    Returns a standardized success response with the created medicine.
    """
    # Validation checks
    errors = []
    if medicine.selling_price > medicine.mrp:
        errors.append(ErrorDetail(field="selling_price", message="Selling price cannot be greater than MRP"))
    
    if medicine.stock_quantity < 0:
        errors.append(ErrorDetail(field="stock_quantity", message="Stock quantity cannot be negative"))

    if medicine.expiry_date and medicine.expiry_date < date.today():
        errors.append(ErrorDetail(field="expiry_date", message="Expiry date cannot be in the past"))

    if errors:
        raise ValidationError(message="Validation failed", details=errors)

    try:
        db_medicine = Medicine(
            user_id=current_user.id,
            name=medicine.name,
            type=medicine.type,
            brand_name=medicine.brand_name,
            composition=medicine.composition,
            batch_number=medicine.batch_number,
            expiry_date=medicine.expiry_date,
            mrp=medicine.mrp,
            selling_price=medicine.selling_price,
            stock_quantity=0,
            pack_size=medicine.pack_size,
            schedule=medicine.schedule,
            hsn_code=medicine.hsn_code,
            gst_rate=medicine.gst_rate,
        )

        db.add(db_medicine)
        await db.flush()
        if medicine.stock_quantity > 0:
            # Opening stock becomes the medicine's first batch.
            StockService.add_batch(
                db, db_medicine,
                batch_number=medicine.batch_number or "OPENING",
                expiry_date=end_of_month(medicine.expiry_date) if medicine.expiry_date else None,
                mrp=medicine.mrp,
                quantity=medicine.stock_quantity,
            )
        await db.commit()
        await db.refresh(db_medicine)
        
        medicine_response = schemas.medicine.MedicineResponse.model_validate(db_medicine)
        return success_response(
            data=medicine_response,
            message="Medicine created successfully",
            request=request
        )
    except SQLAlchemyError as e:
        # Database-related errors
        await db.rollback()
        logger.error(f"Database error while creating medicine: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to create medicine due to a database error"
        )
    except Exception as e:
        # Unexpected errors
        await db.rollback()
        logger.error(f"Unexpected error while creating medicine: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while creating medicine"
        )    

@router.get("/")
async def get_medicines(
    request: Request,
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Get medicines for the current user, with optional search and pagination.
    Returns a standardized paginated response with the list of medicines.
    """
    try:
        conditions = [Medicine.user_id == current_user.id]
        if search:
            like = f"%{search}%"
            conditions.append(or_(
                Medicine.name.ilike(like),
                Medicine.brand_name.ilike(like),
                Medicine.composition.ilike(like),
                Medicine.batch_number.ilike(like),
            ))

        count_result = await db.execute(select(func.count()).select_from(Medicine).where(*conditions))
        total_items = count_result.scalar_one()

        result = await db.execute(
            select(Medicine)
            .where(*conditions)
            .order_by(Medicine.name.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        db_medicines = result.scalars().all()

        try:
            medicines_response = [
                schemas.medicine.MedicineResponse.model_validate(m)
                for m in db_medicines
            ]
        except PydanticValidationError as e:
            logger.error(f"Validation error while converting medicines to response: {str(e)}", exc_info=True)
            raise InternalServerError(
                message="Failed to process medicine data"
            )

        return paginated_response(
            data=medicines_response,
            page=page,
            page_size=page_size,
            total_items=total_items,
            message="Medicines retrieved successfully",
            request=request
        )
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while fetching medicines: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to retrieve medicines due to a database error"
        )
    except InternalServerError:
        raise
    except Exception as e:
        logger.error(f"Unexpected error while fetching medicines: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while retrieving medicines"
        )



def batch_dict(b: MedicineBatch, name: Optional[str] = None, today: Optional[date] = None) -> dict:
    today = today or date.today()
    days_left = (b.expiry_date - today).days if b.expiry_date else None
    d = {
        "id": str(b.id),
        "medicine_id": str(b.medicine_id),
        "batch_number": b.batch_number,
        "expiry_date": b.expiry_date.isoformat() if b.expiry_date else None,
        "days_to_expiry": days_left,
        "is_expired": days_left is not None and days_left < 0,
        "mrp": str(b.mrp),
        "purchase_price": str(b.purchase_price) if b.purchase_price is not None else None,
        "quantity_received": b.quantity_received,
        "quantity_available": b.quantity_available,
    }
    if name is not None:
        d["medicine_name"] = name
    return d


@router.get("/expiring")
async def get_expiring_batches(
    request: Request,
    days: int = Query(90, ge=0, le=365),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Batches still in stock that are expired or expire within `days` days,
    grouped as expired / within_30 / within_60 / within_90 (or beyond 90 up to `days`)."""
    try:
        today = date.today()
        result = await db.execute(
            select(MedicineBatch, Medicine.name)
            .join(Medicine, Medicine.id == MedicineBatch.medicine_id)
            .where(
                MedicineBatch.user_id == current_user.id,
                MedicineBatch.quantity_available > 0,
                MedicineBatch.expiry_date.isnot(None),
                MedicineBatch.expiry_date <= today + timedelta(days=days),
            )
            .order_by(MedicineBatch.expiry_date.asc(), Medicine.name.asc())
        )
        groups = {"expired": [], "within_30": [], "within_60": [], "within_90": [], "later": []}
        for b, name in result.all():
            d = batch_dict(b, name, today)
            left = d["days_to_expiry"]
            key = "expired" if left < 0 else "within_30" if left <= 30 else "within_60" if left <= 60 else "within_90" if left <= 90 else "later"
            groups[key].append(d)
        counts = {k: len(v) for k, v in groups.items()}
        return success_response(
            data={"as_of": today.isoformat(), "counts": counts, "groups": groups},
            message="Expiring batches retrieved successfully",
            request=request
        )
    except SQLAlchemyError as e:
        logger.error(f"Database error while fetching expiring batches: {str(e)}", exc_info=True)
        raise InternalServerError(message="Failed to retrieve expiring batches due to a database error")


@router.get("/{id}/batches")
async def get_medicine_batches(
    id: UUID,
    request: Request,
    include_empty: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """A medicine's batches, earliest expiry first (the order billing uses)."""
    try:
        med = (await db.execute(select(Medicine).where(Medicine.id == id, Medicine.user_id == current_user.id))).scalar_one_or_none()
        if not med:
            raise NotFoundError(resource="Medicine", resource_id=str(id))
        batches = (await StockService.batches_for(db, current_user.id, [id])).get(id, [])
        if not include_empty:
            batches = [b for b in batches if b.quantity_available > 0]
        today = date.today()
        return success_response(
            data=[batch_dict(b, today=today) for b in batches],
            message="Batches retrieved successfully",
            request=request
        )
    except NotFoundError:
        raise
    except SQLAlchemyError as e:
        logger.error(f"Database error while fetching batches: {str(e)}", exc_info=True)
        raise InternalServerError(message="Failed to retrieve batches due to a database error")


@router.get("/{id}")
async def get_medicine(
    id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Get a single medicine by id for the current user.
    """
    try:
        result = await db.execute(
            select(Medicine).where(Medicine.id == id, Medicine.user_id == current_user.id)
        )
        db_medicine = result.scalar_one_or_none()
        if not db_medicine:
            raise NotFoundError(resource="Medicine", resource_id=str(id))

        medicine_response = schemas.medicine.MedicineResponse.model_validate(db_medicine)
        return success_response(
            data=medicine_response,
            message="Medicine retrieved successfully",
            request=request
        )
    except NotFoundError:
        raise
    except SQLAlchemyError as e:
        logger.error(f"Database error while fetching medicine: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to retrieve medicine due to a database error"
        )
    except Exception as e:
        logger.error(f"Unexpected error while fetching medicine: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while retrieving medicine"
        )


@router.put("/{id}")
async def update_medicine(
    id: UUID,
    medicine_update: schemas.medicine.MedicineUpdate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Update a medicine for the current user. Applies the same validation rules as create.
    """
    try:
        result = await db.execute(
            select(Medicine).where(Medicine.id == id, Medicine.user_id == current_user.id)
        )
        db_medicine = result.scalar_one_or_none()
        if not db_medicine:
            raise NotFoundError(resource="Medicine", resource_id=str(id))

        update_data = medicine_update.model_dump(exclude_unset=True)

        merged_selling_price = update_data.get("selling_price", db_medicine.selling_price)
        merged_mrp = update_data.get("mrp", db_medicine.mrp)
        merged_stock_quantity = update_data.get("stock_quantity", db_medicine.stock_quantity)
        merged_expiry_date = update_data.get("expiry_date", db_medicine.expiry_date)

        errors = []
        if merged_selling_price > merged_mrp:
            errors.append(ErrorDetail(field="selling_price", message="Selling price cannot be greater than MRP"))

        if merged_stock_quantity < 0:
            errors.append(ErrorDetail(field="stock_quantity", message="Stock quantity cannot be negative"))

        if merged_expiry_date and merged_expiry_date < date.today():
            errors.append(ErrorDetail(field="expiry_date", message="Expiry date cannot be in the past"))

        if errors:
            raise ValidationError(message="Validation failed", details=errors)

        new_total = update_data.pop("stock_quantity", None)
        new_pack = update_data.pop("pack_size", None)
        # The edit form sends the whole record; a stock_quantity equal to the
        # one it loaded means "not changed", even if the pack size changes.
        stock_before = db_medicine.stock_quantity
        for field, value in update_data.items():
            setattr(db_medicine, field, value)

        if new_pack is not None and new_pack != db_medicine.pack_size:
            # Re-count stock in the new unit, keeping the number of packs.
            locked = await StockService.lock_medicines(db, current_user.id, [db_medicine.id])
            await StockService.change_pack_size(db, locked[db_medicine.id], new_pack)

        if new_total is not None and new_total != stock_before:
            # A stock count from the edit form (in units): adjust the batches to match.
            locked = await StockService.lock_medicines(db, current_user.id, [db_medicine.id])
            await StockService.set_total(db, locked[db_medicine.id], new_total)

        await db.commit()
        await db.refresh(db_medicine)

        medicine_response = schemas.medicine.MedicineResponse.model_validate(db_medicine)
        return success_response(
            data=medicine_response,
            message="Medicine updated successfully",
            request=request
        )
    except (NotFoundError, ValidationError):
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while updating medicine: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to update medicine due to a database error"
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"Unexpected error while updating medicine: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while updating medicine"
        )


@router.delete("/{id}")
async def delete_medicine(
    id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Delete a medicine for the current user.
    """
    try:
        result = await db.execute(
            select(Medicine).where(Medicine.id == id, Medicine.user_id == current_user.id)
        )
        db_medicine = result.scalar_one_or_none()
        if not db_medicine:
            raise NotFoundError(resource="Medicine", resource_id=str(id))

        await db.delete(db_medicine)
        await db.commit()

        return success_response(
            data=None,
            message="Medicine deleted successfully",
            request=request
        )
    except NotFoundError:
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while deleting medicine: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="Failed to delete medicine due to a database error"
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"Unexpected error while deleting medicine: {str(e)}", exc_info=True)
        raise InternalServerError(
            message="An unexpected error occurred while deleting medicine"
        )