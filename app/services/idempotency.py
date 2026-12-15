import hashlib
import json

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.payment import IdempotencyKey

ResponseData = tuple[int, dict]


def canonical_json(body: dict) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("ascii")


def request_hash(path: str, body: dict) -> str:
    return hashlib.sha256(
        b"POST" + path.encode("ascii") + canonical_json(body)
    ).hexdigest()


def claim_key(
    session: Session, key: str, request_digest: str
) -> IdempotencyKey | ResponseData:
    claim = (
        insert(IdempotencyKey)
        .values(key=key, request_hash=request_digest, status="IN_PROGRESS")
        .on_conflict_do_nothing(index_elements=[IdempotencyKey.key])
        .returning(IdempotencyKey)
    )
    record = session.scalars(claim).one_or_none()
    if record is not None:
        return record

    existing = session.scalars(
        select(IdempotencyKey).where(IdempotencyKey.key == key).with_for_update()
    ).one()
    if existing.request_hash != request_digest:
        return 422, {"error": "idempotency_key_reused_with_different_body"}
    if existing.response_status is not None and existing.response_body is not None:
        return existing.response_status, existing.response_body
    return 409, {"error": "idempotency_request_in_flight"}


def save_response(
    record: IdempotencyKey, status: str, response: ResponseData
) -> ResponseData:
    record.status = status
    record.response_status, record.response_body = response
    return response


def resolve_operation(
    record: IdempotencyKey, status: str, response: ResponseData
) -> ResponseData:
    record.status = status
    if record.response_status is not None and record.response_body is not None:
        return record.response_status, record.response_body
    return save_response(record, status, response)
