"""What clients get while new settings are not in use yet (LXI API Extended Function 1.1, 23.19)."""

from dataclasses import dataclass

from .._xml import BOOLEAN, INTEGER, STRING, Document, text
from .response import Response

PENDING_PATH = "/lxi/api/pending"


@dataclass(frozen=True)
class Pending:
    """Something that the device still has to do before it uses the new settings."""

    details: str
    """Tells people what the device does, or what they have to do."""
    seconds: int | None = None
    """How long this still takes, or None if the device waits for a person, for example to restart
    it."""


class PendingDetails(Document):
    root_name = "LXIPendingDetails"

    url: str = text("URL", STRING)
    user_action_required: bool = text("UserActionRequired", BOOLEAN)
    estimated_time_to_complete: int | None = text("EstimatedTimeToComplete", INTEGER, default=None)
    details: str | None = text("Details", STRING, default=None)


def pending_document(pending: Pending) -> Response:
    # Without the host, because the address of the device can change
    document = PendingDetails(
        PENDING_PATH, pending.seconds is None, pending.seconds, pending.details
    )
    return Response(202, "application/xml", document.to_xml(), {"Cache-Control": "no-store"})
