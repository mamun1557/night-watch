"""Health check API endpoint."""

from fastapi import APIRouter

router = APIRouter(tags=["Health"])


@router.get("/health", summary="Service health check")
def health_check() -> dict[str, str]:
    """Return service health status without requiring database connectivity."""
    return {"status": "ok"}
