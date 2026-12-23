"""The document that explains an error (LXI API Extended Function 1.1, chapter 23.18)."""

from collections.abc import Sequence
from xml.etree import ElementTree

NAMESPACE = "http://lxistandard.org/schemas/LXIProblemDetails/1.0"
PROBLEM_SCHEMA_PATH = "/lxi/schemas/LXIProblemDetails/1.0"


def problem_details(title: str, detail: str, accepted: Sequence[str] = ()) -> bytes:
    """The title is general, and the detail belongs to this error.

    The client also gets the values that would have been accepted.
    """
    root = ElementTree.Element("LXIProblemDetails", xmlns=NAMESPACE)
    root.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
    root.set("xsi:schemaLocation", f"{NAMESPACE} {PROBLEM_SCHEMA_PATH}")
    ElementTree.SubElement(root, "Title").text = title
    ElementTree.SubElement(root, "Detail").text = detail
    if accepted:
        ElementTree.SubElement(root, "Instance").text = ",".join(accepted)
    ElementTree.indent(root)
    document: bytes = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
    return document
