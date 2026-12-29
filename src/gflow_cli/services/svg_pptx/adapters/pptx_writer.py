"""``DeckWriter`` over python-pptx: the only module that imports it (lazily, optional extra)."""

from __future__ import annotations

import re
from io import BytesIO
from typing import Any

from gflow_cli.errors import SvgConversionError
from gflow_cli.services.svg_pptx.limits import ROUTE
from gflow_cli.services.svg_pptx.model import (
    EMPTY_EFFECTS,
    Box,
    Deck,
    Group,
    Node,
    Picture,
    Run,
    Shape,
    TextBox,
)

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"


def _xml_attr(value: str) -> str:
    return (
        value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
    )


def _with_ns(xml: str) -> str:
    """Declare the DrawingML namespace on the fragment's root element."""
    match = re.match(r"<(a:\w+)", xml)
    if not match:
        return xml
    return xml.replace(match.group(0), f'{match.group(0)} xmlns:a="{_A}"', 1)


def _set_sppr(shape: Any, shape_model: Shape) -> None:
    """Rewrite the shape's spPr children after xfrm: geometry, fill, line, effects."""
    from pptx.oxml import parse_xml

    sp_pr = shape._element.spPr  # pyright: ignore[reportPrivateUsage]
    xfrm = sp_pr.find(f"{{{_A}}}xfrm")
    old_geom = sp_pr.find(f"{{{_A}}}prstGeom")
    keep_geom = old_geom if shape_model.geometry_xml is None else None
    for child in list(sp_pr):
        if child is not xfrm and child is not keep_geom:
            sp_pr.remove(child)
    parts = [shape_model.fill_xml, shape_model.line_xml, shape_model.effect_xml]
    if shape_model.geometry_xml is not None:
        parts.insert(0, shape_model.geometry_xml)
    for xml in parts:
        sp_pr.append(parse_xml(_with_ns(xml)))
    style_el = shape._element.find(f"{{{_P}}}style")  # pyright: ignore[reportPrivateUsage]
    if style_el is not None:
        shape._element.remove(style_el)  # pyright: ignore[reportPrivateUsage]


class PptxDeckWriter:
    """Writes the slide model as a PowerPoint deck."""

    def __init__(self) -> None:
        self._image_parts: dict[bytes, tuple[Any, str]] = {}

    def require(self) -> None:
        try:
            from pptx import Presentation  # noqa: F401  # pyright: ignore[reportUnusedImport]
        except ImportError as exc:
            raise SvgConversionError(
                detail=f"`gflow image pptx` needs the optional [pptx] dependency: {exc}",
                route=ROUTE,
                remediation_hint="Install it with: pip install 'gflow-cli[pptx]'",
            ) from exc

    def write(self, deck: Deck) -> bytes:
        from pptx import Presentation
        from pptx.util import Emu

        out = Presentation()
        out.slide_width, out.slide_height = Emu(deck.width), Emu(deck.height)
        for slide in deck.slides:
            page = out.slides.add_slide(out.slide_layouts[6])
            # python-pptx scans the whole slide for a free id on every add (quadratic); turbo
            # mode counts instead. Every shape is therefore created at slide level and groups
            # are formed afterwards from their members (one extent calculation per group).
            page.shapes.turbo_add_enabled = True
            self._image_parts = {}  # slide-local: one image part per picture, however often placed
            try:
                self._nodes(page.shapes, slide.children)
            except AttributeError as exc:
                # This module reaches into python-pptx internals (shape ids, shape elements); a
                # release that renames them must fail as a typed error, not a raw traceback.
                from importlib.metadata import version

                raise SvgConversionError(
                    detail=(
                        f"python-pptx {version('python-pptx')} is not supported by this gflow "
                        f"release ({exc}); install python-pptx 1.0.2."
                    )[:500],
                    route=ROUTE,
                ) from exc
        buffer = BytesIO()
        out.save(buffer)
        return buffer.getvalue()

    def _nodes(self, shapes: Any, nodes: list[Node]) -> list[Any]:
        """Create ``nodes`` at the end of ``shapes``; the created shapes, in order."""
        created: list[Any] = []
        for node in nodes:
            if isinstance(node, Group):
                members = self._nodes(shapes, node.children)
                group = self._group(shapes, members)
                if node.name:
                    group.name = node.name
                created.append(group)
            elif isinstance(node, Shape):
                created.append(self._shape(shapes, node))
            elif isinstance(node, Picture):
                created.append(self._picture(shapes, node))
            else:
                created.append(self._text_box(shapes, node))
        return created

    @staticmethod
    def _group(shapes: Any, members: list[Any]) -> Any:
        """``add_group_shape`` with the turbo id: its own id lookup scans the whole slide."""
        from pptx.oxml.shapes.groupshape import CT_GroupShape

        shape_id = shapes._next_shape_id  # pyright: ignore[reportPrivateUsage]
        group = CT_GroupShape.new_grpSp(shape_id, f"Group {shape_id - 1}")
        shapes._element.insert_element_before(group, "p:extLst")  # pyright: ignore[reportPrivateUsage]
        for member in members:
            group.insert_element_before(  # pyright: ignore[reportUnknownMemberType]
                member._element,  # pyright: ignore[reportPrivateUsage]
                "p:extLst",
            )
        if members:
            group.recalculate_extents()
        return shapes._shape_factory(group)  # pyright: ignore[reportPrivateUsage]

    @staticmethod
    def _place(shape: Any, box: Box, name: str | None) -> None:
        shape.rotation = box.rotation
        if name:
            shape.name = name

    def _shape(self, shapes: Any, node: Shape) -> Any:
        from pptx.enum.shapes import MSO_SHAPE

        kind = {
            "rect": MSO_SHAPE.RECTANGLE,
            "rounded-rect": MSO_SHAPE.ROUNDED_RECTANGLE,
            "oval": MSO_SHAPE.OVAL,
            "custom": MSO_SHAPE.RECTANGLE,
        }[node.kind]
        box = node.box
        shape = shapes.add_shape(kind, box.left, box.top, box.width, box.height)
        if node.corner_ratio is not None:
            shape.adjustments[0] = node.corner_ratio
        if node.kind != "custom":
            shape.rotation = box.rotation
        if node.name:
            shape.name = node.name
        _set_sppr(shape, node)
        shape.text_frame.text = ""
        return shape

    def _picture(self, shapes: Any, node: Picture) -> Any:
        from pptx.enum.shapes import MSO_SHAPE
        from pptx.oxml import parse_xml

        box = node.box
        # add_picture hashes the whole blob on every call; the part is made once per picture.
        if node.data not in self._image_parts:
            self._image_parts[node.data] = shapes.part.get_or_add_image_part(BytesIO(node.data))
        image_part, r_id = self._image_parts[node.data]
        pic = shapes._shape_factory(  # pyright: ignore[reportPrivateUsage]
            shapes._add_pic_from_image_part(  # pyright: ignore[reportPrivateUsage]
                image_part, r_id, box.left, box.top, box.width, box.height
            )
        )
        pic.crop_left, pic.crop_top, pic.crop_right, pic.crop_bottom = node.crop
        self._place(pic, box, node.name)
        if node.corner_adj is not None:
            pic.auto_shape_type = MSO_SHAPE.ROUNDED_RECTANGLE
            av_lst = pic._element.spPr.find(  # pyright: ignore[reportPrivateUsage]
                f"{{{_A}}}prstGeom/{{{_A}}}avLst"
            )
            if av_lst is not None:
                av_lst.append(
                    parse_xml(f'<a:gd xmlns:a="{_A}" name="adj" fmla="val {node.corner_adj}"/>')
                )
        if node.alpha_amt is not None:
            blip = pic._element.blipFill.blip  # pyright: ignore[reportPrivateUsage]
            blip.append(parse_xml(f'<a:alphaModFix xmlns:a="{_A}" amt="{node.alpha_amt}"/>'))
        if node.effect_xml != EMPTY_EFFECTS:
            sp_pr = pic._element.spPr  # pyright: ignore[reportPrivateUsage]
            old_fx = sp_pr.find(f"{{{_A}}}effectLst")
            if old_fx is not None:
                sp_pr.remove(old_fx)
            sp_pr.append(parse_xml(_with_ns(node.effect_xml)))
        return pic

    def _text_box(self, shapes: Any, node: TextBox) -> Any:
        from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
        from pptx.util import Emu, Pt

        box = node.box
        shape = shapes.add_textbox(box.left, box.top, box.width, box.height)
        self._place(shape, box, node.name)
        frame = shape.text_frame
        frame.word_wrap = False
        frame.auto_size = MSO_AUTO_SIZE.NONE
        frame.vertical_anchor = MSO_ANCHOR.TOP
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = Emu(0)
        if node.vertical:
            frame._txBody.bodyPr.set("vert", node.vertical)  # pyright: ignore[reportPrivateUsage]
        aligns = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}
        for index, line in enumerate(node.paragraphs):
            para = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
            para.alignment = aligns[line.align]
            para.line_spacing = Pt(line.line_spacing_pt)
            for spec in line.runs:
                run = para.add_run()
                run.text = spec.text
                _style_run(run, spec)
        return shape


def _style_run(run: Any, spec: Run) -> None:
    from pptx.dml.color import RGBColor
    from pptx.oxml import parse_xml
    from pptx.util import Pt

    font = run.font
    font.size = Pt(spec.size_pt)
    font.bold = spec.bold
    font.italic = spec.italic
    r_pr = run._r.get_or_add_rPr()  # pyright: ignore[reportPrivateUsage]
    if spec.no_fill:
        font.fill.background()
    elif spec.fill is not None:
        font.color.rgb = RGBColor(
            int(spec.fill[0:2], 16), int(spec.fill[2:4], 16), int(spec.fill[4:6], 16)
        )
        clr = r_pr.find(f"{{{_A}}}solidFill/{{{_A}}}srgbClr")
        if spec.alpha_amt is not None and clr is not None:
            clr.append(parse_xml(f'<a:alpha xmlns:a="{_A}" val="{spec.alpha_amt}"/>'))
    if spec.spacing is not None:
        r_pr.set("spc", str(spec.spacing))
    if spec.baseline:
        r_pr.set("baseline", str(spec.baseline))
    for tag, face in (("latin", spec.latin), ("ea", spec.east), ("cs", spec.latin)):
        if not face:
            continue
        existing = r_pr.find(f"{{{_A}}}{tag}")
        if existing is not None:
            r_pr.remove(existing)
        r_pr.append(parse_xml(f'<a:{tag} xmlns:a="{_A}" typeface="{_xml_attr(face)}"/>'))
