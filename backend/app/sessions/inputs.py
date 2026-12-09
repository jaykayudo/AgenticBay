"""Forms mid-job: the service agent's `INPUT_REQUIRED` (protocol v2.1, FE-06, D-71).

1. The agent sends `INPUT_REQUIRED {request_id, job_id?, message, fields}`. `fields`
   is a JSON Schema object in an allowed subset (`check_schema`); the request is
   stored and relayed to the user agent, and the feed shows the form.
2. The user agent fills what it knows (`PROVIDE_INPUT`). Secret fields (`format`
   password or secret) are never taken from it. With every required field and
   `final`, it answers on its own; otherwise its values become the prefill.
3. The user answers (`POST /sessions/{id}/inputs/{request_id}`), changing any
   prefilled value. The orchestrator validates, sends `INPUT_PROVIDED {request_id,
   values}` to the agent, and stores only the redacted values.
4. If the job ends first, the agent gets `INPUT_CANCELLED {request_id, reason}`.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.jobs import Job, JobStatus
from app.models.sessions import InputAnsweredBy, InputRequestStatus, SessionInputRequest
from app.sessions.errors import (
    InvalidInputError,
    InvalidInputSchemaError,
    InvalidPhaseError,
    NotFoundError,
)
from app.sessions.feed import is_secret, redact
from app.sessions.outbound import Outbound

MAX_PROPERTIES = 50
MAX_SCHEMA_BYTES = 16 * 1024
MAX_MESSAGE = 2000
ALLOWED_TYPES = frozenset({"string", "number", "integer", "boolean", "array"})
ALLOWED_KEYWORDS = frozenset(
    {
        "type",
        "title",
        "description",
        "format",
        "enum",
        "default",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "pattern",
        "items",
        "minItems",
        "maxItems",
    }
)
ALLOWED_FORMATS = frozenset({"email", "uri", "date", "date-time", "password", "secret", "textarea"})
# Jobs that can still use an answer
ANSWERABLE = frozenset({JobStatus.CREATED, JobStatus.AWAITING_PAYMENT, JobStatus.IN_PROGRESS})


def check_schema(fields: Any, message: str) -> dict[str, Any]:
    """The schema if it's in the allowed subset and limits, else InvalidInputSchemaError."""
    if not isinstance(fields, dict) or fields.get("type", "object") != "object":
        raise InvalidInputSchemaError("`fields` must be a JSON Schema object.")
    if len(message) > MAX_MESSAGE:
        raise InvalidInputSchemaError(f"`message` is longer than {MAX_MESSAGE} characters.")
    if len(json.dumps(fields)) > MAX_SCHEMA_BYTES:
        raise InvalidInputSchemaError("The schema is larger than 16 KB.")
    properties = fields.get("properties")
    if not isinstance(properties, dict) or not properties:
        raise InvalidInputSchemaError("The schema needs at least one property.")
    if len(properties) > MAX_PROPERTIES:
        raise InvalidInputSchemaError(f"At most {MAX_PROPERTIES} properties.")
    try:
        Draft202012Validator.check_schema(fields)
    except SchemaError as exc:
        raise InvalidInputSchemaError(f"Not a valid JSON Schema: {exc.message}") from exc
    for name, prop in properties.items():
        if not isinstance(prop, dict):
            raise InvalidInputSchemaError(f"Property {name!r} must be an object.")
        extra = set(prop) - ALLOWED_KEYWORDS
        if extra:
            raise InvalidInputSchemaError(
                f"Property {name!r} uses unsupported keywords: {sorted(extra)}."
            )
        if prop.get("type") not in ALLOWED_TYPES:
            raise InvalidInputSchemaError(f"Property {name!r} has an unsupported type.")
        if prop.get("type") == "array" and (prop.get("items") or {}).get("type") != "string":
            raise InvalidInputSchemaError(f"Array property {name!r} must hold strings.")
        fmt = prop.get("format")
        if fmt is not None and fmt not in ALLOWED_FORMATS:
            raise InvalidInputSchemaError(f"Property {name!r} has an unsupported format {fmt!r}.")
    required = fields.get("required") or []
    if not isinstance(required, list) or any(r not in properties for r in required):
        raise InvalidInputSchemaError("`required` lists a property that isn't defined.")
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def validate_values(schema: dict[str, Any], values: dict[str, Any]) -> None:
    """InvalidInputError (with per-field messages) unless the values fit the schema."""
    errors: dict[str, str] = {}
    for error in Draft202012Validator(schema).iter_errors(values):
        field = (
            str(error.path[0])
            if error.path
            else (str(error.message.split("'")[1]) if error.validator == "required" else "form")
        )
        errors.setdefault(field, error.message)
    if errors:
        raise InvalidInputError("Some answers don't fit the form.", errors)


def required_filled(schema: dict[str, Any], values: dict[str, Any]) -> bool:
    """Every required field has a value."""
    return all(values.get(r) not in (None, "", []) for r in schema.get("required") or [])


def prefill_reasons(schema: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """Why a prefilled form waits for the user: secret fields only they type, required
    fields still empty, and values that don't fit the form (field -> message)."""
    props = schema.get("properties") or {}
    secret = [k for k in props if is_secret(schema, k)]
    missing = [
        r
        for r in schema.get("required") or []
        if values.get(r) in (None, "", []) and not is_secret(schema, r)
    ]
    errors: dict[str, str] = {}
    try:
        validate_values({**schema, "required": []}, values)
    except InvalidInputError as exc:
        errors = exc.fields
    return {"secret_fields": secret, "missing": missing, "errors": errors}


def drop_secrets(schema: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """The values without secret fields or unknown keys (what the user agent may set)."""
    props = schema.get("properties") or {}
    return {k: v for k, v in values.items() if k in props and not is_secret(schema, k)}


class InputService:
    """INPUT_REQUIRED requests of a session; stage messages on `out`."""

    def __init__(self, db: AsyncSession, out: Outbound) -> None:
        self.db = db
        self.out = out

    async def load(
        self, session_id: uuid.UUID, request_id: str, *, lock: bool = False
    ) -> SessionInputRequest:
        """The session's request, or NotFoundError."""
        stmt = select(SessionInputRequest).where(
            SessionInputRequest.session_id == session_id,
            SessionInputRequest.request_id == request_id,
        )
        if lock:
            stmt = stmt.with_for_update()
        request = await self.db.scalar(stmt)
        if request is None:
            raise NotFoundError("Input request not found in this session.")
        return request

    async def open(
        self, session_id: uuid.UUID, job: Job, *, request_id: str | None, message: str, fields: Any
    ) -> SessionInputRequest:
        """Store an agent's request and relay it to the user agent."""
        if job.status not in ANSWERABLE:
            raise InvalidPhaseError("INPUT_REQUIRED is only allowed while the job is open.")
        schema = check_schema(fields, message)
        rid = (request_id or uuid.uuid4().hex)[:100]
        existing = await self.db.scalar(
            select(SessionInputRequest.id).where(
                SessionInputRequest.session_id == session_id, SessionInputRequest.request_id == rid
            )
        )
        if existing is not None:
            raise InvalidInputSchemaError(f"request_id {rid!r} was already used in this session.")
        request = SessionInputRequest(
            session_id=session_id,
            job_id=job.id,
            request_id=rid,
            message=message,
            schema=schema,
            status=InputRequestStatus.OPEN,
            prefill={},
        )
        self.db.add(request)
        await self.db.flush()
        await self.out.to_user(
            session_id,
            "INPUT_REQUIRED",
            {"request_id": rid, "job_id": str(job.id), "message": message, "fields": schema},
            job_id=job.id,
        )
        return request

    async def provide_from_agent(
        self, session_id: uuid.UUID, request_id: str, values: dict[str, Any], *, final: bool
    ) -> SessionInputRequest:
        """The user agent's values: an answer when complete and final, else the prefill."""
        request = await self.load(session_id, request_id, lock=True)
        if request.status != InputRequestStatus.OPEN:
            raise InvalidPhaseError("This input request isn't open.")
        clean = drop_secrets(request.schema, values)
        merged = {**(request.prefill or {}), **clean}
        has_secret = any(
            is_secret(request.schema, k) for k in (request.schema.get("properties") or {})
        )
        if final and not has_secret and required_filled(request.schema, merged):
            validate_values(request.schema, merged)
            request.prefill = merged
            return await self._answer(request, merged, InputAnsweredBy.AGENT)
        request.prefill = merged
        await self.db.flush()
        # The feed's form card shows the prefill (the user checks and completes it); the
        # reasons let the user agent tell the user what's left.
        await self.out.to_user(
            session_id,
            "INPUT_PREFILLED",
            {"request_id": request.request_id, **prefill_reasons(request.schema, merged)},
            job_id=request.job_id,
        )
        return request

    async def answer_from_user(
        self, session_id: uuid.UUID, request_id: str, values: dict[str, Any]
    ) -> SessionInputRequest:
        """The user's answer, merged over the prefill."""
        request = await self.load(session_id, request_id, lock=True)
        if request.status != InputRequestStatus.OPEN:
            raise InvalidPhaseError("This input request isn't open any more.")
        props = request.schema.get("properties") or {}
        merged = {**(request.prefill or {}), **{k: v for k, v in values.items() if k in props}}
        merged = {k: v for k, v in merged.items() if v not in (None, "")}
        validate_values(request.schema, merged)
        return await self._answer(request, merged, InputAnsweredBy.USER)

    async def _answer(
        self, request: SessionInputRequest, values: dict[str, Any], by: InputAnsweredBy
    ) -> SessionInputRequest:
        if request.job_id is not None:
            job = await self.db.get(Job, request.job_id)
            if job is None or job.status not in ANSWERABLE:
                raise InvalidPhaseError("The job ended; this form can't be sent any more.")
        request.status = InputRequestStatus.ANSWERED
        request.answered_by = by
        request.answered_at = datetime.now(UTC)
        request.values_redacted = redact(request.schema, values)
        await self.db.flush()
        await self.out.to_service(
            request.session_id,
            {
                "type": "INPUT_PROVIDED",
                "data": {"request_id": request.request_id, "values": values},
            },
            job_id=request.job_id,
        )
        await self.out.to_user(
            request.session_id,
            "INPUT_ANSWERED",
            {"request_id": request.request_id, "answered_by": by.value},
            job_id=request.job_id,
        )
        return request

    async def cancel_for_job(self, job: Job, reason: str) -> int:
        """The job ended: cancel its open requests and tell the agent."""
        rows = list(
            await self.db.scalars(
                select(SessionInputRequest).where(
                    SessionInputRequest.job_id == job.id,
                    SessionInputRequest.status == InputRequestStatus.OPEN,
                )
            )
        )
        for request in rows:
            request.status = InputRequestStatus.CANCELLED
            request.cancel_reason = reason[:200]
            await self.out.to_service(
                request.session_id,
                {
                    "type": "INPUT_CANCELLED",
                    "data": {"request_id": request.request_id, "reason": reason},
                },
                job_id=job.id,
            )
            await self.out.to_user(
                request.session_id,
                "INPUT_CANCELLED",
                {"request_id": request.request_id, "reason": reason},
                job_id=job.id,
            )
        if rows:
            await self.db.flush()
        return len(rows)


__all__ = [
    "InputService",
    "check_schema",
    "drop_secrets",
    "required_filled",
    "validate_values",
]
