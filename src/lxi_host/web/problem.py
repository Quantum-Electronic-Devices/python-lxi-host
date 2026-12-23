"""The document that explains an error (LXI API Extended Function 1.1, chapter 23.18)."""

from xml.etree import ElementTree

NAMESPACE = "http://lxistandard.org/schemas/LXIProblemDetails/1.0"
PROBLEM_SCHEMA_PATH = "/lxi/schemas/LXIProblemDetails/1.0"


def problem_details(title: str, detail: str) -> bytes:
    """The title belongs to the HTTP status, and the detail to this error."""
    root = ElementTree.Element("LXIProblemDetails", xmlns=NAMESPACE)
    root.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
    root.set("xsi:schemaLocation", f"{NAMESPACE} {PROBLEM_SCHEMA_PATH}")
    ElementTree.SubElement(root, "Title").text = title
    ElementTree.SubElement(root, "Detail").text = detail
    ElementTree.indent(root)
    document: bytes = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
    return document
