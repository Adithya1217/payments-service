import structlog
from fastapi import APIRouter, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import JSONResponse

router = APIRouter()
logger = structlog.get_logger()


@router.get("/health")
def health(request: Request) -> JSONResponse:
    try:
        with request.app.state.db_engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.warning("database_health_failed", error_type=type(exc).__name__)
        return JSONResponse({"status": "error", "db": "error"}, status_code=503)

    return JSONResponse({"status": "ok", "db": "ok"})
