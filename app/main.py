"""FastAPI application entrypoint for Night Watch."""

from fastapi import FastAPI
import uvicorn

from app.api.decide import router as decide_router
from app.api.health import router as health_router
from app.config import get_settings

settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="RUET BYTE CITY AI Hackathon Mission 01 — Night Watch",
)

app.include_router(health_router)
app.include_router(decide_router)


if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=settings.port)
