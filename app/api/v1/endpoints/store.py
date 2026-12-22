import logging
from typing import Optional

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ....api.deps import get_current_user
from ....core.database import get_db
from ....core.exceptions import InternalServerError
from ....core.response import success_response
from ....models.store import StoreSettings
from ....models.user import User
from ....schemas.store import StoreSettingsIn, StoreSettingsOut, missing_fields

logger = logging.getLogger(__name__)
router = APIRouter()


async def get_store_settings(db: AsyncSession, user_id) -> Optional[StoreSettings]:
    result = await db.execute(select(StoreSettings).where(StoreSettings.user_id == user_id))
    return result.scalar_one_or_none()


def store_payload(settings) -> dict:
    missing = missing_fields(settings)
    return {
        "settings": StoreSettingsOut.model_validate(settings) if settings else None,
        "missing": missing,
        "is_complete": not missing,
    }


@router.get("/")
async def read_store_settings(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """The shop's details for printing on bills. `missing` lists what a legal
    bill still needs (drug licences, pharmacist, GSTIN...)."""
    try:
        settings = await get_store_settings(db, current_user.id)
        return success_response(data=store_payload(settings), message="Store settings retrieved", request=request)
    except SQLAlchemyError as e:
        logger.error(f"Database error while reading store settings: {e}", exc_info=True)
        raise InternalServerError(message="Failed to read store settings")


@router.put("/")
async def save_store_settings(
    body: StoreSettingsIn,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Create or replace the shop's details."""
    try:
        settings = await get_store_settings(db, current_user.id)
        if settings is None:
            settings = StoreSettings(user_id=current_user.id)
            db.add(settings)
        for field, value in body.model_dump().items():
            setattr(settings, field, value)
        await db.commit()
        await db.refresh(settings)
        return success_response(data=store_payload(settings), message="Store settings saved", request=request)
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"Database error while saving store settings: {e}", exc_info=True)
        raise InternalServerError(message="Failed to save store settings")
