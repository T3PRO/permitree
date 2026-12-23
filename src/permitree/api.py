"""The HTTP API."""

from __future__ import annotations

import hmac
from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .engine import Engine, TooDeep
from .schema import SchemaError
from .store import Conflict


class Moment(BaseModel):
    """Leave both out to ask about now."""

    revision: int | None = Field(default=None, ge=1)
    at: datetime | None = None


class Check(Moment):
    subject: str
    permission: str
    object: str


class Listing(Moment):
    subject: str
    permission: str
    type: str


class Write(BaseModel):
    actor: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)
    add: list[str] = Field(default=[], max_length=1000)
    remove: list[str] = Field(default=[], max_length=1000)
    expected_revision: int | None = None


def create_app(engine: Engine, token: str) -> FastAPI:
    if len(token) < 16:
        raise ValueError("the API token needs at least 16 characters")

    def signed_in(authorization: Annotated[str, Header()] = "") -> None:
        if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
            raise HTTPException(401, "wrong or missing token")

    app = FastAPI(title="permitree", dependencies=[Depends(signed_in)])

    def problem(status: int) -> Any:
        def handler(_: Request, error: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(error)}, status)

        return handler

    app.add_exception_handler(SchemaError, problem(422))
    app.add_exception_handler(ValueError, problem(422))
    app.add_exception_handler(Conflict, problem(409))
    app.add_exception_handler(TooDeep, problem(508))

    def revision(moment: Moment) -> int | None:
        return engine.store.revision_at(moment.at) if moment.at else moment.revision

    @app.post("/check")
    def check(question: Check) -> dict[str, Any]:
        answer = engine.check(
            question.subject, question.permission, question.object, revision(question)
        )
        return asdict(answer)

    @app.post("/objects")
    def objects(question: Listing) -> dict[str, Any]:
        found = engine.objects(
            question.subject, question.permission, question.type, revision(question)
        )
        return {"objects": found}

    @app.post("/relationships")
    def write(change: Write) -> dict[str, int]:
        number = engine.store.write(
            change.actor, change.add, change.remove, change.note, change.expected_revision
        )
        return {"revision": number}

    @app.get("/history")
    def history(
        about: str | None = None, limit: Annotated[int, Query(ge=1, le=500)] = 50
    ) -> list[dict[str, Any]]:
        return [asdict(change) for change in engine.store.history(about, limit)]

    return app
