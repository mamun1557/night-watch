"""POST /decide API endpoint wired to Night Watch OOO & concurrency coordinator."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.services.coordinator import process_decide_async

router = APIRouter(tags=["Decision"])


@router.post(
    "/decide",
    summary="Process one Night Watch banking or lifecycle event",
    description=(
        "Validates, resequences out-of-order deliveries, evaluates rules under "
        "PostgreSQL locking, applies bank ledger effects, and stores idempotent decisions."
    ),
)
async def decide(request: Request) -> JSONResponse:
    """Process a single event payload and return its exact synchronous response."""
    raw_body = await request.body()
    status_code, body = await process_decide_async(raw_body)
    return JSONResponse(status_code=status_code, content=body)
