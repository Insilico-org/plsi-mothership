"""An SVG figure for a research note: drawn shapes and text only. No picture (`image`, `feImage`), script, embedded
page (`foreignObject`), animation, link out (an `href` not `#id`, CSS `url()` not `#id`, `@import`), event handler,
entity, CDATA or processing instruction (a DOCTYPE only names the SVG DTD). The same rules as
PLSI's `plsi.mothership.svg` (WIRE §7, Shared files)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

SVG = "http://www.w3.org/2000/svg"
# the metadata block matplotlib and Inkscape write (RDF, Dublin Core, Creative Commons): text only, read as text
META = frozenset({"http://www.w3.org/1999/02/22-rdf-syntax-ns#", "http://purl.org/dc/elements/1.1/",
                  "http://creativecommons.org/ns#", "http://web.resource.org/cc/"})
ELEMENTS = frozenset({"svg", "g", "defs", "symbol", "use", "path", "rect", "circle", "ellipse", "line", "polyline",
                      "polygon", "text", "tspan", "title", "desc", "style", "clipPath", "mask", "linearGradient",
                      "radialGradient", "stop", "marker", "pattern", "metadata"})
# the XML declaration, then a DOCTYPE that only names the SVG DTD (as matplotlib writes it): no internal subset
PROLOG = re.compile(r"\A\ufeff?\s*(?:<\?xml\s[^?<>]*\?>)?\s*(?:<!DOCTYPE\s+svg\b[^\[\]<>]*>)?")
MARKUP = re.compile(r"<!(?!--)|<\?")  # a DOCTYPE, ENTITY or CDATA, a processing instruction
OUTSIDE = re.compile(r"url\(\s*(?!['\"]?#)|@import|javascript:|expression\s*\(", re.I)


class BadSvg(ValueError):
    """The file is not an SVG of drawn shapes and text only."""


def _name(tag: str) -> tuple[str, str]:
    space, _, local = tag[1:].partition("}") if tag.startswith("{") else ("", "", tag)
    return space, local


def _check(el: ET.Element, in_meta: bool) -> None:
    if el.tag is ET.Comment:
        return
    space, local = _name(el.tag)
    meta = in_meta and space in META
    if not meta and (space != SVG or local not in ELEMENTS):
        raise BadSvg(f"element {local} is not allowed")
    for key, value in el.attrib.items():
        attr = _name(key)[1]
        if attr.lower().startswith("on"):
            raise BadSvg("an event attribute")
        if attr == "href" and not value.strip().startswith("#"):
            raise BadSvg("a link out of the figure")
        if not meta and OUTSIDE.search(value):
            raise BadSvg("a reference out of the figure")
    if local == "style" and OUTSIDE.search(el.text or ""):
        raise BadSvg("a style that loads from outside")
    for child in el:
        _check(child, in_meta or local == "metadata")


def texts(text: str) -> list[str]:
    """The figure's words (text, titles, metadata, comments) for the text rules; BadSvg when it holds anything but
    shapes and text."""
    body = PROLOG.sub("", text, count=1)
    if MARKUP.search(body):
        raise BadSvg("a DOCTYPE, entity, CDATA or processing instruction")
    try:
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        parser.feed(body)
        root = parser.close()
    except ET.ParseError as e:
        raise BadSvg("not well-formed XML") from e
    if not isinstance(root.tag, str) or root.tag != f"{{{SVG}}}svg":
        raise BadSvg("the root is not an svg element")
    _check(root, False)
    words = []
    for el in root.iter():
        if el.tag is ET.Comment or _name(el.tag)[1] != "style":
            words += [el.text or ""]
        words += [el.tail or ""]
    return [w.strip() for w in words if w.strip()]
