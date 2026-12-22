from .... import schemas
from ....core.database import get_db
from ....core.response import success_response
from ....core.exceptions import ValidationError, NotFoundError, ErrorDetail
from ....models.customer import Customer
from ....models.user import User
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, select
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4
from ....models.bill import Bill
from ....models.ledger import CustomerLedger
from ....services.ledger_service import SOLD, LedgerService
from ....services.gst_service import ZERO, money
from ....services.bill_number_service import IST
from ....api.deps import get_current_user
from typing import List
from uuid import UUID

router = APIRouter()

@router.post("/", response_model=schemas.response.SuccessResponse[schemas.customer.CustomerResponse])
async def create_customer(
    customer: schemas.customer.CustomerCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    # Validation checks
    errors = []
    if customer.credit_limit < 0:
        errors.append(ErrorDetail(field="credit_limit", message="Credit limit cannot be negative"))
    
    if customer.outstanding_balance < 0:
        errors.append(ErrorDetail(field="outstanding_balance", message="Outstanding balance cannot be negative"))
    
    if customer.age is not None and customer.age < 0:
        errors.append(ErrorDetail(field="age", message="Age cannot be negative"))
    
    if customer.gender is not None and customer.gender not in ["male", "female", "other"]:
        errors.append(ErrorDetail(field="gender", message="Gender must be one of: male, female, other"))

    if errors:
        raise ValidationError(message="Validation failed", details=errors)

    try:
        db_customer = Customer(
            id=uuid4(),
            user_id=current_user.id,
            name=customer.name,
            phone=customer.phone,
            email=customer.email,
            address=customer.address,
            age=customer.age,
            gender=customer.gender,
            credit_limit=customer.credit_limit,
            outstanding_balance=0,
            is_active=customer.is_active
        )

        db.add(db_customer)
        # Old udhaar brought in from before: first ledger entry.
        LedgerService.add(db, db_customer, "opening", customer.outstanding_balance, note="Opening balance")
        await db.commit()
        await db.refresh(db_customer)
        
        customer_response = schemas.customer.CustomerResponse.model_validate(db_customer)
        return success_response(
            data=customer_response,
            message="Customer created successfully",
            request=request
        )
    except Exception as e:
        await db.rollback()
        raise ValidationError(
            message=f"Failed to create customer: {str(e)}"
        )        


@router.get("/", response_model=schemas.response.SuccessResponse[List[schemas.customer.CustomerResponse]])
async def get_customers(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try: 
        result = await db.execute(
            select(Customer).where(Customer.user_id == current_user.id)
        )
        db_customers = result.scalars().all()
        customers_response = [schemas.customer.CustomerResponse.model_validate(c) for c in db_customers]
        return success_response(
            data=customers_response,
            message="Customers retrieved successfully",
            request=request
        )
    except Exception as e:
        raise ValidationError(
            message=f"Failed to get customers: {str(e)}"
        )      

def ledger_dict(e: CustomerLedger) -> dict:
    return {
        "id": str(e.id), "date": e.entry_date.isoformat() if e.entry_date else None,
        "kind": e.kind, "amount": str(e.amount), "bill_id": str(e.bill_id) if e.bill_id else None,
        "sales_return_id": str(e.sales_return_id) if e.sales_return_id else None,
        "payment_method": e.payment_method, "note": e.note,
    }


@router.get("/dues")
async def get_dues(
    request: Request,
    min_days: int = Query(0, ge=0, description="Only customers whose oldest unpaid bill is at least this many days old"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Udhaar due list: customers who owe money, biggest first, with their
    oldest unpaid bill and how many days it has been."""
    rows = (await db.execute(
        select(Customer).where(Customer.user_id == current_user.id, Customer.outstanding_balance > 0)
        .order_by(Customer.outstanding_balance.desc())
    )).scalars().all()
    unpaid = (await db.execute(
        select(Bill.customer_id, func.min(Bill.bill_date), func.count())
        .where(Bill.user_id == current_user.id, Bill.balance_amount > 0, func.lower(Bill.status).in_(SOLD))
        .group_by(Bill.customer_id)
    )).all()
    oldest = {cid: (first, n) for cid, first, n in unpaid}
    today = datetime.now(IST).date()
    out, total = [], ZERO
    for c in rows:
        first, count = oldest.get(c.id, (None, 0))
        if isinstance(first, str):  # SQLite returns MIN() of a datetime as text
            first = datetime.fromisoformat(first)
        if first is not None and first.tzinfo is None:
            first = first.replace(tzinfo=timezone.utc)
        days = (today - first.astimezone(IST).date()).days if first else None
        if min_days and (days or 0) < min_days:
            continue
        total += c.outstanding_balance
        out.append({
            "customer_id": str(c.id), "name": c.name, "phone": c.phone,
            "outstanding_balance": str(money(c.outstanding_balance)),
            "credit_limit": str(money(c.credit_limit or 0)),
            "unpaid_bills": count,
            "oldest_unpaid_bill_date": first.astimezone(IST).date().isoformat() if first else None,
            "days_outstanding": days,
        })
    return success_response(
        data={"as_of": today.isoformat(), "customers": len(out), "total_due": str(money(total)), "dues": out},
        message="Due list retrieved successfully",
        request=request
    )


@router.get("/{id}", response_model=schemas.response.SuccessResponse[schemas.customer.CustomerResponse])
async def get_customer_by_id(
    id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try:
        result = await db.execute(
            select(Customer).where(
                Customer.id == id,
                Customer.user_id == current_user.id
            )
        )
        db_customer = result.scalar_one_or_none()
        
        if not db_customer:
            raise NotFoundError(
                resource="Customer",
                resource_id=str(id)
            )

        customer_response = schemas.customer.CustomerResponse.model_validate(db_customer)
        return success_response(
            data=customer_response,
            message="Customer retrieved successfully",
            request=request
        )
    except NotFoundError:
        raise
    except Exception as e:
        raise ValidationError(
            message=f"Failed to get customer by id: {str(e)}"
        )



@router.put("/{id}", response_model=schemas.response.SuccessResponse[schemas.customer.CustomerResponse])
async def update_customer(
    id: UUID,
    body: schemas.customer.CustomerUpdate,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    data = body.model_dump(exclude_unset=True)
    errors = []
    if data.get("credit_limit") is not None and data["credit_limit"] < 0:
        errors.append(ErrorDetail(field="credit_limit", message="Credit limit cannot be negative"))
    if data.get("gender") is not None and data["gender"] not in ["male", "female", "other"]:
        errors.append(ErrorDetail(field="gender", message="Gender must be one of: male, female, other"))
    if data.get("age") is not None and data["age"] < 0:
        errors.append(ErrorDetail(field="age", message="Age cannot be negative"))
    if "name" in data and not (data["name"] or "").strip():
        errors.append(ErrorDetail(field="name", message="Name is required"))
    if errors:
        raise ValidationError(message="Validation failed", details=errors)
    c = (await db.execute(select(Customer).where(Customer.id == id, Customer.user_id == current_user.id))).scalar_one_or_none()
    if not c:
        raise NotFoundError(resource="Customer", resource_id=str(id))
    for k, v in data.items():
        setattr(c, k, v)
    await db.commit()
    await db.refresh(c)
    return success_response(data=schemas.customer.CustomerResponse.model_validate(c), message="Customer updated successfully", request=request)


@router.get("/{id}/ledger")
async def get_customer_ledger(
    id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Every bill, payment and return for this customer, oldest first, with a running balance."""
    c = (await db.execute(select(Customer).where(Customer.id == id, Customer.user_id == current_user.id))).scalar_one_or_none()
    if not c:
        raise NotFoundError(resource="Customer", resource_id=str(id))
    entries = (await db.execute(
        select(CustomerLedger).where(CustomerLedger.customer_id == id)
        .order_by(CustomerLedger.entry_date, CustomerLedger.created_at)
    )).scalars().all()
    running, out = ZERO, []
    for e in entries:
        running += e.amount
        out.append({**ledger_dict(e), "balance": str(money(running))})
    return success_response(
        data={"customer_id": str(c.id), "name": c.name, "outstanding_balance": str(money(c.outstanding_balance or 0)), "entries": out},
        message="Ledger retrieved successfully",
        request=request
    )


@router.post("/{id}/payments")
async def collect_payment(
    id: UUID,
    body: schemas.customer.CustomerPayment,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Record money received against udhaar. It pays the oldest bills first;
    the rest goes on account (opening balance, or an advance if overpaid)."""
    if body.amount <= 0:
        raise ValidationError(message="Validation failed", details=[ErrorDetail(field="amount", message="Amount must be more than 0")])
    try:
        customer, applied, on_account = await LedgerService.collect(
            db, current_user.id, id, body.amount, (body.payment_method or "cash").strip().lower(),
            (body.note or "").strip() or None, body.payment_date,
        )
        await db.commit()
    except (NotFoundError, ValidationError):
        await db.rollback()
        raise
    return success_response(
        data={
            "customer_id": str(customer.id),
            "received": str(money(body.amount)),
            "applied_to_bills": [
                {"bill_id": str(b.id), "bill_number": b.bill_number, "applied": str(a),
                 "balance_left": str(b.balance_amount), "status": b.status}
                for b, a in applied
            ],
            "on_account": str(money(on_account)),
            "outstanding_balance": str(money(customer.outstanding_balance)),
        },
        message="Payment recorded",
        request=request
    )
