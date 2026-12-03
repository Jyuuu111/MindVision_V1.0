import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import OperationalError

from app.api.routes import init_db, router
from app.api.provider_routes import router as provider_router
from app.core.config import get_settings


settings = get_settings()

app = FastAPI(title=settings.app_name, version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router, prefix=settings.api_prefix)
app.include_router(provider_router, prefix=settings.api_prefix)


@app.on_event("startup")
def on_startup() -> None:
    last_error: Exception | None = None
    for attempt in range(1, 31):
        try:
            init_db()
            return
        except OperationalError as exc:
            last_error = exc
            time.sleep(min(attempt, 5))
    if last_error:
        raise last_error

