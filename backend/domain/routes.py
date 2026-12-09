from fastapi import APIRouter

from domain import listen_routes, plate_routes, spare_routes

router = APIRouter()
router.include_router(plate_routes.router)
router.include_router(listen_routes.router)
router.include_router(spare_routes.router)
