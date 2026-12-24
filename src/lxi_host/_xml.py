"""Turns XML documents into dataclasses and back, for the documents of the LXI API.

A field of such a class is an attribute or a child element. Clients can send documents too, so what
the schema of a document does not allow raises a DocumentError.
"""

import dataclasses
import re
from base64 import b64decode, b64encode
from collections.abc import Callable, Mapping, Sequence
from typing import ClassVar, NamedTuple, Self, cast, dataclass_transform, overload, override
from xml.etree import ElementTree

_XSI = "http://www.w3.org/2001/XMLSchema-instance"
_KEY = "xml"
_INTEGER = re.compile("[+-]?[0-9]+")


class DocumentError(ValueError):
    """A document that is not valid. The text is meant for the client."""

    title: str | None = None
    """What kind of problem it is, in a few words."""
    accepted: Sequence[str] = ()
    """The values that would have been accepted, if this helps."""


class Kind[T](NamedTuple):
    """How to read and write a value. parse raises a ValueError."""

    parse: Callable[[str], T]
    format: Callable[[T], str]


def _parse_boolean(text: str) -> bool:
    values = {"true": True, "1": True, "false": False, "0": False}
    if text.strip() not in values:
        raise ValueError("true or false is expected")
    return values[text.strip()]


def _parse_integer(text: str) -> int:
    if not _INTEGER.fullmatch(text.strip()):
        raise ValueError("an integer is expected")
    # int() refuses very long numbers with a ValueError as well
    return int(text)


def _parse_port(text: str) -> int:
    port = _parse_integer(text)
    if not 0 < port < 1 << 16:
        raise ValueError("a port from 1 to 65535 is expected")
    return port


BOOLEAN = Kind(_parse_boolean, lambda value: "true" if value else "false")
INTEGER = Kind(_parse_integer, str)
PORT = Kind(_parse_port, str)
STRING: Kind[str] = Kind(str, str)
BASE64 = Kind(
    lambda content: b64decode("".join(content.split()), validate=True),
    lambda data: b64encode(data).decode("ascii"),
)


def _erase[T](kind: Kind[T]) -> Kind[object]:
    # A field only gets values of its own type, so format never sees another one
    return cast(Kind[object], kind)


class _Attribute(NamedTuple):
    name: str
    kind: Kind[object]


class _Child(NamedTuple):
    name: str
    cls: "type[Element] | None"
    """None for an element that has only a text."""
    is_list: bool
    kind: Kind[object] = _erase(STRING)
    """How to read the text of an element without a class."""


class _Extensions:
    """The field for the elements of others."""


@dataclasses.dataclass(frozen=True)
class Extension:
    """An element that LXI does not define, for a setting that only some devices have.

    It can only have attributes. Everything inside of it is ignored.
    """

    name: str
    """The name with the namespace of the manufacturer, for example {urn:maker}Trigger."""
    attributes: Mapping[str, str] = dataclasses.field(default_factory=dict)
    """The values. LXI wants unsecureEnabled if the setting can make the device unsecure."""

    def __post_init__(self) -> None:
        if not re.fullmatch(r"\{.+\}[^{}]+", self.name, re.DOTALL):
            raise ValueError("The name needs a namespace, for example {urn:maker}Trigger")

    def check(self) -> None:
        """Raise a DocumentError if unsecureEnabled is there, but not true or false."""
        self.is_unsecure()

    def is_unsecure(self) -> bool:
        """Return True if the setting makes the device unsecure."""
        value = self.attributes.get("unsecureEnabled", "false")
        return _parse(BOOLEAN, value, f"{self.name}/@unsecureEnabled")


# Like dataclasses.field, these say that they return a value of the field


def _field[T](
    part: "_Attribute | _Child | _Extensions", default: T, repr: bool = True, kw_only: bool = False
) -> T:
    if default is dataclasses.MISSING:
        return cast(T, dataclasses.field(metadata={_KEY: part}, repr=repr, kw_only=kw_only))
    return dataclasses.field(default=default, metadata={_KEY: part}, repr=repr, kw_only=kw_only)


@overload
def attribute[T](name: str, kind: Kind[T], *, repr: bool = True) -> T: ...
@overload
def attribute[T, D](name: str, kind: Kind[T], *, default: D, repr: bool = True) -> T | D: ...
def attribute[T](
    name: str, kind: Kind[T], *, default: object = dataclasses.MISSING, repr: bool = True
) -> object:
    """A field that is an attribute. It is required unless there is a default.

    None means that the attribute is missing.
    """
    return _field(_Attribute(name, _erase(kind)), default, repr)


def child[E: Element](name: str, cls: type[E], *, default: None) -> E | None:
    """A field that is an optional child element, or None."""
    return _field(_Child(name, cls, False), default)


@overload
def children(name: str, *, default: tuple[()]) -> tuple[str, ...]: ...
@overload
def children[E: Element](name: str, cls: type[E], *, default: tuple[()]) -> tuple[E, ...]: ...
def children(
    name: str, cls: "type[Element] | None" = None, *, default: tuple[()]
) -> tuple[object, ...]:
    """A field that is a sequence of child elements. Without a class, they are strings."""
    return _field(_Child(name, cls, True), default)


@overload
def text[T](name: str, kind: Kind[T], *, kw_only: bool = False) -> T: ...
@overload
def text[T, D](name: str, kind: Kind[T], *, default: D) -> T | D: ...
def text[T](
    name: str,
    kind: Kind[T],
    *,
    default: object = dataclasses.MISSING,
    kw_only: bool = False,
) -> object:
    """A field that is a child element with only a text. It is required unless it has a default."""
    return _field(_Child(name, None, False, _erase(kind)), default, kw_only=kw_only)


def extensions(*, default: tuple[()]) -> tuple[Extension, ...]:
    """A field that is a sequence of Extension. It has to be the last one."""
    return _field(_Extensions(), default)


@dataclass_transform(
    frozen_default=True, field_specifiers=(attribute, child, children, text, extensions)
)
class Element:
    """The base class. The fields have the order that the schema wants.

    Subclasses are dataclasses without a decorator.
    """

    has_extensions: ClassVar[bool] = False
    """True if the schema allows attributes and elements of others.

    They are ignored, except for elements if there is a field for them.
    """

    @override
    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        dataclasses.dataclass(frozen=True)(cls)

    def check(self) -> None:
        """Raise a DocumentError if the values don't fit together."""

    def fill(self, element: ElementTree.Element) -> None:
        """Write the fields into the element."""
        for name, part in _get_parts(type(self)):
            value = getattr(self, name)
            if isinstance(part, _Attribute):
                if value is not None:
                    element.set(part.name, part.kind.format(value))
                continue
            if isinstance(part, _Extensions):
                for extension in value:
                    ElementTree.SubElement(element, extension.name, dict(extension.attributes))
                continue
            values = value if part.is_list else [value]
            for item in values:
                if isinstance(item, Element):
                    item.fill(ElementTree.SubElement(element, part.name))
                elif item is not None:
                    ElementTree.SubElement(element, part.name).text = part.kind.format(item)

    @classmethod
    def read(cls, element: ElementTree.Element, namespace: str) -> Self:
        """Return the object for an element."""
        values: dict[str, object] = {}
        attributes = dict(element.attrib)
        elements = list(element)
        place = element.tag.rpartition("}")[2]
        if "".join([element.text or "", *(item.tail or "" for item in elements)]).strip():
            raise DocumentError(f"{place} must not contain text")
        for name, part in _get_parts(cls):
            if isinstance(part, _Attribute):
                text = attributes.pop(part.name, None)
                if text is not None:
                    values[name] = _parse(part.kind, text, f"{place}/@{part.name}")
                continue
            if isinstance(part, _Extensions):
                cls._check_rest(place, {}, elements, namespace)
                values[name] = tuple(Extension(item.tag, dict(item.attrib)) for item in elements)
                continue
            items = []
            while elements and elements[0].tag == f"{{{namespace}}}{part.name}":
                item = elements.pop(0)
                items.append(part.cls.read(item, namespace) if part.cls else _read_text(item, part))
            if part.is_list:
                values[name] = tuple(items)
            elif len(items) > 1:
                raise DocumentError(f"{place} can have only one {part.name}")
            elif items:
                values[name] = items[0]
        cls._check_rest(place, attributes, elements, namespace)
        try:
            result = cls(**values)
        except TypeError:
            raise DocumentError(f"Something in {place} is missing") from None
        result.check()
        return result

    @classmethod
    def _check_rest(
        cls,
        place: str,
        attributes: dict[str, str],
        elements: list[ElementTree.Element],
        namespace: str,
    ) -> None:
        for name in attributes:
            if not cls.has_extensions and not name.startswith(f"{{{_XSI}}}"):
                raise DocumentError(f"{place} has no attribute {name}")
        for item in elements:
            _, _, name = item.tag.rpartition("}")
            if not cls.has_extensions or item.tag in (name, f"{{{namespace}}}{name}"):
                raise DocumentError(f"{name} is not allowed at its place in {place}")


class Document(Element):
    """An element that is a document of its own. Its schema has the version 1.0."""

    root_name: ClassVar[str]

    @classmethod
    def namespace(cls) -> str:
        return f"http://lxistandard.org/schemas/{cls.root_name}/1.0"

    @classmethod
    def schema_path(cls) -> str:
        """The path on the device where clients find the schema."""
        return f"/lxi/schemas/{cls.root_name}/1.0"

    def to_xml(self) -> bytes:
        root = ElementTree.Element(self.root_name, xmlns=self.namespace())
        root.set("xmlns:xsi", _XSI)
        root.set("xsi:schemaLocation", f"{self.namespace()} {self.schema_path()}")
        self.fill(root)
        ElementTree.indent(root)
        document: bytes = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
        return document

    @classmethod
    def from_xml(cls, data: bytes) -> Self:
        """Raises a DocumentError if the document does not follow the schema."""
        try:
            root = ElementTree.fromstring(data, ElementTree.XMLParser(target=_TreeBuilder()))
        except (ElementTree.ParseError, LookupError, ValueError) as error:
            raise DocumentError(f"This is not a valid XML document: {error}") from None
        if root.tag != f"{{{cls.namespace()}}}{cls.root_name}":
            raise DocumentError(f"The document must be {cls.root_name} of {cls.namespace()}")
        return cls.read(root, cls.namespace())


class _TreeBuilder(ElementTree.TreeBuilder):
    def doctype(self, name: str, pubid: str, system: str) -> None:
        # It could define entities that grow without a limit. LXI does not need it.
        raise DocumentError("a document type is not allowed")


def _get_parts(cls: type[Element]) -> list[tuple[str, _Attribute | _Child | _Extensions]]:
    return [(field.name, field.metadata[_KEY]) for field in dataclasses.fields(cls)]  # type: ignore[arg-type]


def _parse[T](kind: Kind[T], text: str, place: str) -> T:
    try:
        return kind.parse(text)
    except ValueError as error:
        raise DocumentError(f"{place}: {error}") from None


def _read_text(element: ElementTree.Element, part: _Child) -> object:
    if len(element) or element.attrib:
        raise DocumentError(f"{part.name} can only contain text")
    return _parse(part.kind, element.text or "", part.name)
