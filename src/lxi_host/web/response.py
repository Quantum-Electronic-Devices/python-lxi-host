"""The answers to web requests."""

from http import HTTPStatus
from typing import NamedTuple

from ..configuration import DocumentError
from .problem import problem_details


class Response(NamedTuple):
    status: int
    content_type: str
    body: bytes
    headers: dict[str, str]


def problem(status: int, detail: str, headers: dict[str, str] | None = None) -> Response:
    document = problem_details(HTTPStatus(status).phrase, detail)
    return Response(status, "application/xml", document, headers or {})


def xml_document(body: bytes) -> Response:
    return Response(200, "application/xml", body, {"Cache-Control": "no-store"})


def refused_document(error: DocumentError) -> Response:
    title = error.title or HTTPStatus.BAD_REQUEST.phrase
    document = problem_details(title, str(error), error.accepted)
    return Response(400, "application/xml", document, {})


def wrong_method(allowed: str) -> Response:
    return problem(405, f"The allowed methods are {allowed}", {"Allow": allowed})
