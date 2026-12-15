import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from os.path import basename
from uuid import UUID

import structlog

logger = structlog.get_logger()


@dataclass
class OrderContext:
    order_id: str | None = None


# The request and its synchronous worker share this object, even though
# ContextVar assignments in the worker do not propagate back to the caller.
order_context: ContextVar[OrderContext | None] = ContextVar(
    "order_context", default=None
)


@contextmanager
def log_context(request_id: str) -> Iterator[None]:
    token = order_context.set(OrderContext())
    try:
        with structlog.contextvars.bound_contextvars(request_id=request_id):
            yield
    finally:
        order_context.reset(token)


def set_order_id(order_id: UUID | str | None) -> None:
    context = order_context.get()
    if context is not None:
        context.order_id = str(order_id) if order_id is not None else None


def add_order_id(_logger, _method, event: dict) -> dict:
    context = order_context.get()
    if context is not None and context.order_id is not None:
        event.setdefault("order_id", context.order_id)
    return event


def log_failure(event: str, exc: Exception) -> None:
    # Walk code metadata only. Formatting the exception or traceback could
    # include provider responses, input values, SQL or Python source.
    trace = []
    tb = exc.__traceback__
    while tb is not None:
        code = tb.tb_frame.f_code
        trace.append(
            {
                "file": basename(code.co_filename),
                "line": tb.tb_lineno,
                "function": code.co_name,
            }
        )
        tb = tb.tb_next
    logger.error(event, error_type=type(exc).__name__, trace=trace)


def configure_logging() -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            add_order_id,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=structlog.PrintLoggerFactory(),
    )
