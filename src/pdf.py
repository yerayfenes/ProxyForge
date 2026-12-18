"""Minimal vector PDF writer that embeds card images at their source quality.

Pages are drawn with PDF operators in points (1/72 inch): each card image
is an image XObject embedded once per document and placed with a
transformation matrix, so the printer receives the original pixels instead
of a page raster resampled to a fixed DPI.

Image encoding (lossless with respect to the downloaded file):
    - Baseline JPEG (RGB / grayscale): the original file bytes are embedded
      as-is (``DCTDecode``), with no decode / re-encode round trip.
    - PNG and every other format: the PNG ``IDAT`` stream is embedded with
      ``FlateDecode`` + PNG predictors (8-bit RGB PNGs pass through
      untouched; other modes are converted to RGB and re-encoded as PNG
      in memory first).
    - Cards resampled to an explicit size (draft DPI) are re-encoded as
      high-quality JPEG to keep those files small.
    - Cards with a :class:`ToneAdjustment` (lighter foil prints) are
      re-encoded losslessly as PNG (JPEG when also resampled).
"""
from __future__ import annotations

import io
import os
import tempfile
import struct
import zlib
from pathlib import Path
from typing import NamedTuple

from PIL import Image

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# JPEG quality for cards resampled to an explicit DPI (drafts, smaller files).
RESAMPLED_JPEG_QUALITY = 95
# Largest shadow lift that keeps the tone curve monotonic (see ToneAdjustment).
MAX_SHADOW_LIFT = 0.24


class ToneAdjustment(NamedTuple):
    """Tone curve that lightens a card printed on foil / holographic stock.

    Ink on foil looks darker than on screen and dark areas hide the foil,
    so the image is "burnt" on purpose. The steps are applied in order:

    Attributes:
        exposure: Exposure / brightness gain (``0.15`` = +15 %): every
            value is multiplied by ``1 + exposure`` (clipped to white).
        shadows: Shadow lift as in Levels / Curves (``0.10`` = pure black
            becomes 10 % grey). It fades out towards the highlights
            (``+shadows * (1 - v)^4``), so dark greys and browns stop
            turning into solid black while midtones barely move. Capped at
            :data:`MAX_SHADOW_LIFT`.
        opacity: Layer opacity over white paper (``0.93`` = 93 %): blends
            the result with white, lightening every tone evenly.
    """

    exposure: float = 0.15
    shadows: float = 0.10
    opacity: float = 0.93

    def lut(self) -> list[int]:
        """256-entry lookup table mapping each 8-bit channel value."""
        gain = 1.0 + max(0.0, self.exposure)
        lift = min(max(0.0, self.shadows), MAX_SHADOW_LIFT)
        opacity = min(max(0.0, self.opacity), 1.0)
        table: list[int] = []
        for value in range(256):
            v = min(1.0, value / 255 * gain)
            v += lift * (1.0 - v) ** 4
            v = v * opacity + (1.0 - opacity)
            table.append(round(min(1.0, v) * 255))
        return table

    def apply(self, image: Image.Image) -> Image.Image:
        """``image`` as RGB with the curve applied to every channel."""
        return image.convert("RGB").point(self.lut() * 3)


class PdfWriter:
    """Accumulate pages and images, then write a PDF 1.4 file."""

    def __init__(self, square_corners: bool = False, stream_path: Path | None = None) -> None:
        self.square_corners = square_corners
        self._stream_path = stream_path
        self._out = None
        self._temporary = None
        self._offsets = {}
        if stream_path is not None:
            self._out = tempfile.NamedTemporaryFile(mode="wb", dir=stream_path.parent, prefix=".pdf-", suffix=".tmp", delete=False)
            self._temporary = Path(self._out.name)
            self._out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        # Object 1 is the catalog and object 2 the page tree (written on save).
        self._objects: list[bytes] = [b"", b""]
        self._page_refs: list[int] = []
        # Resource name -> object number, and source key -> resource name.
        self._image_refs: dict[str, int] = {}
        self._image_names: dict[
            tuple[str, tuple[int, int] | None, ToneAdjustment | None], str
        ] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def add_image(
        self,
        path: Path,
        size: tuple[int, int] | None = None,
        tone: ToneAdjustment | None = None,
    ) -> str:
        """Embed an image once and return its resource name (e.g. ``Im1``).

        Args:
            path: Image file on disk.
            size: Optional ``(width, height)`` in pixels to resample to;
                ``None`` keeps the source pixels untouched.
            tone: Optional tone curve applied to the pixels (foil prints).

        Returns:
            The XObject name to draw with :func:`draw_image_ops`.
        """
        key = (str(path), size, tone)
        if key not in self._image_names:
            self.add_prepared_image(path, _image_object(path, size, tone, self.square_corners), size, tone)
        return self._image_names[key]

    def add_prepared_image(self, path, body, size=None, tone=None):
        """Register a pre-encoded XObject on the single writer thread."""
        key = (str(path), size, tone)
        if key not in self._image_names:
            name = f"Im{len(self._image_names) + 1}"
            self._image_refs[name] = self._add_object(body)
            self._image_names[key] = name
        return self._image_names[key]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self._out is not None:
            self._out.close()
            self._out = None
        if self._temporary is not None:
            self._temporary.unlink(missing_ok=True)
            self._temporary = None

    def _write_object(self, number, body):
        self._offsets[number] = self._out.tell()
        self._out.write(f"{number} 0 obj\n".encode("ascii"))
        self._out.write(body)
        self._out.write(b"\nendobj\n")

    def add_page(self, width_pt: float, height_pt: float, content: str) -> None:
        """Append a page whose content stream is ``content`` (PDF operators)."""
        stream = zlib.compress(content.encode("ascii"))
        content_ref = self._add_object(
            _stream(f"/Length {len(stream)} /Filter /FlateDecode".encode(), stream)
        )
        xobjects = " ".join(f"/{name} {ref} 0 R" for name, ref in self._image_refs.items())
        page = (
            f"<< /Type /Page /Parent 2 0 R "
            f"/MediaBox [0 0 {_num(width_pt)} {_num(height_pt)}] "
            f"/Resources << /XObject << {xobjects} >> >> "
            f"/Contents {content_ref} 0 R >>"
        )
        self._page_refs.append(self._add_object(page.encode("ascii")))

    def save(self, path: Path) -> None:
        """Write the document to ``path``.

        Raises:
            RuntimeError: If no page was added.
        """
        if not self._page_refs:
            raise RuntimeError("No pages available to build the PDF.")
        kids = " ".join(f"{ref} 0 R" for ref in self._page_refs)
        self._objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
        self._objects[1] = (
            f"<< /Type /Pages /Kids [{kids}] /Count {len(self._page_refs)} >>".encode("ascii")
        )
        if self._out is not None:
            if path != self._stream_path:
                raise ValueError("Streaming PDF destination cannot change.")
            # PDF object order is independent of its object numbers. Write
            # catalog/page tree last, then a numeric cross-reference table.
            self._write_object(1, self._objects[0])
            self._write_object(2, self._objects[1])
            self._write_xref(self._out, [self._offsets[n] for n in range(1, len(self._objects)+1)])
            self._out.close()
            self._out = None
            os.replace(self._temporary, path)
            self._temporary = None
            return
        with open(path, "wb") as out:
            out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
            offsets: list[int] = []
            for number, body in enumerate(self._objects, start=1):
                offsets.append(out.tell())
                out.write(f"{number} 0 obj\n".encode("ascii"))
                out.write(body)
                out.write(b"\nendobj\n")
            self._write_xref(out, offsets)

    def _write_xref(self, out, offsets):
        xref_offset = out.tell()
        out.write(f"xref\n0 {len(self._objects) + 1}\n".encode("ascii"))
        out.write(b"0000000000 65535 f \n")
        for offset in offsets:
            out.write(f"{offset:010d} 00000 n \n".encode("ascii"))
        out.write(
            f"trailer\n<< /Size {len(self._objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
        )

    def _add_object(self, body: bytes) -> int:
        number = len(self._objects) + 1
        if self._out is not None:
            self._write_object(number, body)
            self._objects.append(b"")
        else:
            self._objects.append(body)
        return number


# ----------------------------------------------------------------------
# Drawing operators
# ----------------------------------------------------------------------
def draw_image_ops(
    name: str,
    matrix: tuple[float, float, float, float, float, float],
    clip: tuple[float, float, float, float] | None = None,
) -> str:
    """Operators drawing image ``name`` through ``matrix`` (unit square -> page).

    ``clip`` is an optional ``(x, y, width, height)`` rectangle in points.
    """
    clip_ops = f"{_nums(clip)} re W n " if clip is not None else ""
    return f"q {clip_ops}{_nums(matrix)} cm /{name} Do Q"


def line_ops(x1: float, y1: float, x2: float, y2: float) -> str:
    """Operators stroking one straight line (current stroke settings)."""
    return f"{_nums((x1, y1))} m {_nums((x2, y2))} l S"


def _num(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _nums(values: tuple[float, ...]) -> str:
    return " ".join(_num(v) for v in values)


# ----------------------------------------------------------------------
# Image encoding
# ----------------------------------------------------------------------
def _stream(header: bytes, data: bytes) -> bytes:
    return b"<< " + header + b" >>\nstream\n" + data + b"\nendstream"


def _image_object(
    path: Path,
    size: tuple[int, int] | None,
    tone: ToneAdjustment | None = None,
    square_corners: bool = False,
) -> bytes:
    """Image XObject for ``path``, reusing the file's own compressed data.

    A ``tone`` curve changes the pixels, so the image is re-encoded:
    lossless PNG at source size, JPEG when resampled.
    """
    with Image.open(path) as src:
        return _image_object_from_source(path, src, size, tone, square_corners)


def _image_object_from_source(path, src, size, tone=None, square_corners=False):
    """Reuse the already decoded source during parallel print preparation."""
    src.load()
    if square_corners:
        if "A" in src.getbands() or "transparency" in src.info:
            src = _square_alpha_corners(src)
        else:
            corrected = _square_white_corners(src)
            if corrected is not None:
                src = corrected
    resample = size is not None and src.size != size
    if tone is not None and not resample:
        return _png_image_object(tone.apply(src))
    if resample:
        # Resampled drafts favor size: high-quality JPEG, no chroma subsampling.
        image = src.convert("RGB").resize(size, Image.LANCZOS)
        if tone is not None:
            image = tone.apply(image)
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=RESAMPLED_JPEG_QUALITY, subsampling=0)
        return _jpeg_image_object(buffer.getvalue(), size, "RGB")
    if src.format == "JPEG" and src.mode in ("RGB", "L"):
        return _jpeg_image_object(Path(path).read_bytes(), src.size, src.mode)
    if src.format == "PNG":
        png = Path(path).read_bytes()
        if _is_plain_rgb8_png(png):
            return _png_image_object(src, png)
    return _png_image_object(src.convert("RGB"))


def _square_alpha_corners(source: Image.Image) -> Image.Image:
    """Replace transparent rounded corners with the nearby printed border.

    Keep all opaque pixels untouched; extend the edge color into transparent
    pixels at the original pixel dimensions. No rounding mask is applied.
    """
    rgba = source.convert("RGBA")
    alpha = rgba.getchannel("A")
    if alpha.getextrema() == (255, 255):
        return rgba.convert("RGB")
    rgb = rgba.convert("RGB")
    width, height = rgba.size
    pixels = rgba.load()
    result = rgb.copy()
    out = result.load()
    # Scan only rows containing transparency; copy the nearest opaque
    # edge pixel on each side so different border colors are retained.
    for y in range(height):
        row = alpha.crop((0, y, width, y + 1))
        if row.getextrema() == (255, 255):
            continue
        left = next((x for x in range(width) if pixels[x, y][3] == 255), None)
        right = next((x for x in range(width - 1, -1, -1) if pixels[x, y][3] == 255), None)
        if left is None or right is None:
            # Entire transparent row: use the nearest nonempty row.
            nearby = next((r for d in range(1, height) for r in (y-d, y+d)
                           if 0 <= r < height and alpha.crop((0, r, width, r+1)).getextrema()[1] == 255), None)
            if nearby is None:
                continue
            for x in range(width):
                out[x, y] = rgb.getpixel((x, nearby))
            continue
        for x in range(width):
            if pixels[x, y][3] < 255:
                out[x, y] = rgb.getpixel((left if x < width / 2 else right, y))
    return result


def _square_white_corners(source: Image.Image) -> Image.Image | None:
    """Conservatively repair opaque white cutouts against a dark card frame.

    Only small, corner-connected near-white regions fully contained within
    a 4% patch and surrounded by a dark border qualify. Leave ambiguous
    white/borderless artwork and already-square scans alone.
    """
    # Most source cards already have square dark RGB corners. Avoid a full
    # RGB copy until a corner actually needs repair.
    rgb = source if source.mode == "RGB" else source.convert("RGB")
    w, h = rgb.size
    radius = max(2, round(min(w, h) * 0.04))
    if min(w, h) < 20:
        return None
    changed = False
    for flip_x, flip_y in ((False, False), (True, False), (False, True), (True, True)):
        def point(x, y):
            return (w - 1 - x if flip_x else x, h - 1 - y if flip_y else y)
        def pixel(x, y):
            return rgb.getpixel(point(x, y))
        def white(value):
            return min(value) >= 220 and max(value) - min(value) <= 35
        if not white(pixel(0, 0)):
            continue
        border = [pixel(radius, 0), pixel(0, radius), pixel(radius, radius)]
        if not all(max(c) < 100 for c in border):
            continue
        todo, region = [(0, 0)], set()
        escaped = False
        while todo:
            x, y = todo.pop()
            if (x, y) in region or not white(pixel(x, y)):
                continue
            region.add((x, y))
            if x == radius or y == radius:
                escaped = True
                break
            todo.extend((nx, ny) for nx, ny in ((x+1,y),(x-1,y),(x,y+1),(x,y-1))
                        if 0 <= nx <= radius and 0 <= ny <= radius)
        if escaped or len(region) < 3:
            continue
        if not changed and rgb is source:
            rgb = source.copy()
        for x, y in region:
            rgb.putpixel(point(x, y), border[0] if x >= y else border[1])
        changed = True
    return rgb if changed else None


def _jpeg_image_object(data: bytes, size: tuple[int, int], mode: str) -> bytes:
    """``DCTDecode`` XObject wrapping a JPEG file as-is."""
    colorspace = "DeviceRGB" if mode == "RGB" else "DeviceGray"
    width, height = size
    header = (
        f"/Type /XObject /Subtype /Image /Width {width} /Height {height} "
        f"/ColorSpace /{colorspace} /BitsPerComponent 8 "
        f"/Filter /DCTDecode /Length {len(data)}"
    )
    return _stream(header.encode("ascii"), data)


def _is_plain_rgb8_png(png: bytes) -> bool:
    """True for 8-bit truecolor (no alpha), non-interlaced PNGs."""
    if not png.startswith(_PNG_SIGNATURE) or png[12:16] != b"IHDR":
        return False
    bit_depth, color_type, _, _, interlace = png[24:29]
    return bit_depth == 8 and color_type == 2 and interlace == 0


def _png_image_object(image: Image.Image, png: bytes | None = None) -> bytes:
    """``FlateDecode`` XObject from the ``IDAT`` data of an 8-bit RGB PNG.

    ``png`` is the file to reuse; when omitted ``image`` is encoded as PNG
    in memory (lossless, with Pillow's adaptive row filters).
    """
    if png is None:
        buffer = io.BytesIO()
        image.save(buffer, "PNG", compress_level=6)
        png = buffer.getvalue()
    width, height = image.size
    data = _png_idat(png)
    header = (
        f"/Type /XObject /Subtype /Image /Width {width} /Height {height} "
        f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode "
        f"/DecodeParms << /Predictor 15 /Colors 3 /BitsPerComponent 8 /Columns {width} >> "
        f"/Length {len(data)}"
    )
    return _stream(header.encode("ascii"), data)


def _png_idat(png: bytes) -> bytes:
    """Concatenated ``IDAT`` chunk data (the zlib stream) of a PNG file."""
    if not png.startswith(_PNG_SIGNATURE):
        raise ValueError("Not a PNG file.")
    chunks: list[bytes] = []
    pos = len(_PNG_SIGNATURE)
    while pos + 8 <= len(png):
        length, kind = struct.unpack(">I4s", png[pos : pos + 8])
        if kind == b"IDAT":
            chunks.append(png[pos + 8 : pos + 8 + length])
        elif kind == b"IEND":
            break
        pos += 12 + length
    return b"".join(chunks)
