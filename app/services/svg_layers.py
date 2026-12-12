"""#681: SVG is an editable download, not a supported canvas image format."""
from __future__ import annotations

from io import BytesIO
import re
from xml.etree import ElementTree as ET

from app.core import validate_generated_image
from firefly_projects import ProjectStoreError


_SVG = 'http://www.w3.org/2000/svg'
_ELEMENTS = set('''svg g title desc defs clipPath mask linearGradient radialGradient stop
                   path rect circle ellipse line polyline polygon text tspan'''.split())
_ATTRIBUTES = set('''id viewBox width height preserveAspectRatio transform opacity x y x1 x2 y1 y2
    d points cx cy r rx ry fx fy gradientUnits gradientTransform spreadMethod offset stop-color
    stop-opacity fill stroke color fill-rule fill-opacity stroke-width stroke-linecap stroke-linejoin
    stroke-opacity stroke-dasharray stroke-dashoffset stroke-miterlimit vector-effect clip-rule
    clip-path clipPathUnits mask maskUnits maskContentUnits font-family font-size font-weight
    font-style text-anchor dominant-baseline letter-spacing word-spacing text-decoration
    dx dy rotate textLength lengthAdjust'''.split())
_LOCAL_PAINT = re.compile(r'url\(#[\w.-]+\)')
_PLAIN = re.compile(r"""[\w .,'"%+#()\-\s]+""")


def _copy_graphic(source, depth):
    if depth > 64:
        raise ProjectStoreError('SVG 图层嵌套过深')
    tag = source.tag.removeprefix('{' + _SVG + '}')
    if tag not in _ELEMENTS:
        return None
    node = ET.Element(tag)
    # 不传递 CSS、链接或命名空间。只提取简单展示值，渐变和裁剪只允许同文件的片段。
    attributes = dict(source.attrib)
    for declaration in attributes.pop('style', '').split(';'):
        name, _, value = declaration.partition(':')
        attributes[name.strip()] = value.strip()
    for name, value in attributes.items():
        if name not in _ATTRIBUTES:
            continue
        if (_PLAIN.fullmatch(value) and '(' not in value or _LOCAL_PAINT.fullmatch(value)
                or re.fullmatch(r'(?:(?:rgb|hsl)a?|matrix|translate|rotate|scale|skew[XY])\([-+.,%\d\s]+\)', value)):
            node.set(name, value)
    if tag in {'text', 'tspan', 'title', 'desc'}:
        node.text = source.text
    for child in source:
        copied = _copy_graphic(child, depth + 1)
        if copied is not None:
            if tag in {'text', 'tspan'}:
                copied.tail = child.tail
            node.append(copied)
    return node


def sanitized_svg(data: bytes) -> bytes:
    if len(data) > 8 * 1024 * 1024:
        raise ProjectStoreError('SVG 附件超过 8 MB')
    try:
        text = data.decode('utf-8-sig')
        if '<!DOCTYPE' in text or '\x00' in text:
            raise ValueError
        root = ET.fromstring(text)
        if root.tag not in ('svg', f'{{{_SVG}}}svg'):
            raise ValueError
    except (ValueError, ET.ParseError) as exc:
        raise ProjectStoreError('服务商返回的 SVG 附件无效') from exc
    clean = _copy_graphic(root, 0)
    clean.set('xmlns', _SVG)
    return ET.tostring(clean, encoding='utf-8')


def svg_pair(images):
    # GET 取回给的是两个无 MIME 的下载链接；顺序和扩展名均不能决定主图。
    previews = [data for data in images if data.startswith(b'\x89PNG\r\n\x1a\n')]
    if len(images) != 2 or len(previews) != 1:
        raise ProjectStoreError('分层 SVG 需要一张 PNG 预览和一个 SVG 附件')
    preview = previews[0]
    width, height, _ = validate_generated_image(BytesIO(preview))
    attachment = sanitized_svg(next(data for data in images if data is not preview))
    return preview, attachment, width, height
