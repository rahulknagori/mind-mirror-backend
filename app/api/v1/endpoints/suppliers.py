from .... import schemas
from ....core.database import get_db
from ....core.response import success_response
from ....core.exceptions import ValidationError, NotFoundError, ErrorDetail
from ....models.supplier import Supplier
from ....models.user import User
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from datetime import date
from ....api.deps import get_current_user
from typing import List
from uuid import UUID
router = APIRouter()

@router.post("/", response_model=schemas.response.SuccessResponse[schemas.supplier.SupplierResponse])
async def create_supplier(
    supplier: schemas.supplier.SupplierCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    # Validation checks
    errors = []
    if supplier.credit_days < 0:
        errors.append(ErrorDetail(field="credit_days", message="Credit days cannot be negative"))

    if supplier.opening_balance < 0:
        errors.append(ErrorDetail(field="opening_balance", message="Opening balance cannot be negative"))

    if supplier.drug_license_expiry and supplier.drug_license_expiry < date.today():
        errors.append(ErrorDetail(field="drug_license_expiry", message="Drug license expiry date cannot be in the past"))

    if supplier.gst_number and (await db.execute(select(Supplier.id).where(
        Supplier.user_id == current_user.id, Supplier.gst_number == supplier.gst_number
    ))).first():
        errors.append(ErrorDetail(field="gst_number", message="A supplier with this GSTIN already exists"))

    if errors:
        raise ValidationError(message="Validation failed", details=errors)

    try:
        db_supplier = Supplier(
            user_id=current_user.id,
            supplier_name=supplier.supplier_name,
            contact_person=supplier.contact_person,
            phone=supplier.phone,
            email=supplier.email,
            address=supplier.address,
            city=supplier.city,
            state=supplier.state,
            gst_number=supplier.gst_number,
            drug_license_number=supplier.drug_license_number,
            drug_license_expiry=supplier.drug_license_expiry,
            credit_days=supplier.credit_days,
            opening_balance=supplier.opening_balance,
            is_active=supplier.is_active
        )

        db.add(db_supplier)
        await db.commit()
        await db.refresh(db_supplier)
        
        supplier_response = schemas.supplier.SupplierResponse.model_validate(db_supplier)
        return success_response(
            data=supplier_response,
            message="Supplier created successfully",
            request=request
        )
    except Exception as e:
        await db.rollback()
        raise ValidationError(
            message=f"Failed to create supplier: {str(e)}"
        )        


@router.get("/", response_model=schemas.response.SuccessResponse[List[schemas.supplier.SupplierResponse]])
async def get_supplier(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try: 
        result = await db.execute(
            select(Supplier).where(Supplier.user_id == current_user.id)
        )
        db_suppliers = result.scalars().all()
        suppliers_response = [schemas.supplier.SupplierResponse.model_validate(s) for s in db_suppliers]
        return success_response(
            data=suppliers_response,
            message="Suppliers retrieved successfully",
            request=request
        )
    except Exception as e:
        raise ValidationError(
            message=f"Failed to get suppliers: {str(e)}"
        )      

@router.get("/{id}", response_model=schemas.response.SuccessResponse[schemas.supplier.SupplierResponse])
async def get_supplier_by_id(
    id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try:
        result = await db.execute(
            select(Supplier).where(
                Supplier.id == id,
                Supplier.user_id == current_user.id
            )
        )
        db_supplier = result.scalar_one_or_none()
        
        if not db_supplier:
            raise NotFoundError(
                resource="Supplier",
                resource_id=str(id)
            )

        supplier_response = schemas.supplier.SupplierResponse.model_validate(db_supplier)
        return success_response(
            data=supplier_response,
            message="Supplier retrieved successfully",
            request=request
        )
    except NotFoundError:
        raise
    except Exception as e:
        raise ValidationError(
            message=f"Failed to get supplier by id: {str(e)}"
        )                              


@router.put("/{id}", response_model=schemas.response.SuccessResponse[schemas.supplier.SupplierResponse])
async def update_supplier(
    id: UUID,
    body: schemas.supplier.SupplierUpdate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Edit a supplier, e.g. a renewed drug licence. The opening balance can't be changed here."""
    db_supplier = (await db.execute(select(Supplier).where(Supplier.id == id, Supplier.user_id == current_user.id))).scalar_one_or_none()
    if not db_supplier:
        raise NotFoundError(resource="Supplier", resource_id=str(id))
    data = body.model_dump(exclude_unset=True)
    errors = []
    if data.get("credit_days") is not None and data["credit_days"] < 0:
        errors.append(ErrorDetail(field="credit_days", message="Credit days cannot be negative"))
    if "supplier_name" in data and not (data["supplier_name"] or "").strip():
        errors.append(ErrorDetail(field="supplier_name", message="Supplier name is required"))
    if data.get("gst_number") and (await db.execute(select(Supplier.id).where(
        Supplier.user_id == current_user.id, Supplier.gst_number == data["gst_number"], Supplier.id != id
    ))).first():
        errors.append(ErrorDetail(field="gst_number", message="Another supplier already has this GSTIN"))
    if errors:
        raise ValidationError(message="Validation failed", details=errors)
    for k, v in data.items():
        setattr(db_supplier, k, v)
    await db.commit()
    await db.refresh(db_supplier)
    return success_response(
        data=schemas.supplier.SupplierResponse.model_validate(db_supplier),
        message="Supplier updated successfully",
        request=request
    )
