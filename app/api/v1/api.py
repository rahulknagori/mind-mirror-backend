from fastapi import APIRouter
from .endpoints import auth, users, medicines, suppliers, bills, customers, purchases, store, reports, returns

api_router = APIRouter()
api_router.include_router(auth.router, prefix="/auth", tags=["Auth"])
api_router.include_router(users.router, prefix="/users", tags=["Users"])
api_router.include_router(medicines.router, prefix="/medicines", tags=['Medicines'])
api_router.include_router(suppliers.router, prefix="/supplier", tags=["Supplier"])
api_router.include_router(bills.router, prefix="/bills", tags=["Bills"])
api_router.include_router(customers.router, prefix="/customers", tags=["Customers"])
api_router.include_router(purchases.router, prefix="/purchases", tags=["Purchases"])
api_router.include_router(store.router, prefix="/store", tags=["Store"])
api_router.include_router(reports.router, prefix="/reports", tags=["Reports"])
api_router.include_router(returns.router, prefix="/returns", tags=["Returns"])




@api_router.get("/health", tags=["Health"])
async def health():
    """Cheap, unauthenticated ping. The frontend calls it to wake and keep the
    free Render instance from spinning down."""
    return {"status": "ok"}
