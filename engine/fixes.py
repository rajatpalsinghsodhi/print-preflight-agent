"""
Auto-fix engine.
Applies fixes flagged as auto_fixable by the preflight engine.

Fix actions:
  fix_orientation    - rotate 90° to match the product's required orientation
  upscale            - Lanczos upscale image to required DPI
  add_bleed          - extend edges (mirror) to add bleed area
  resize_with_bleed  - rescale + center artwork on correct canvas with bleed
  convert_cmyk       - RGB -> CMYK conversion
  flatten            - rasterize PDF at high DPI to lock fonts/layout
"""

import io
import os
import fitz
from PIL import Image, ImageOps

try:
    import numpy as np
    _HAS_NUMPY = True
except ImportError:
    _HAS_NUMPY = False

Image.MAX_IMAGE_PIXELS = 500_000_000

# Preview stays small for serverless memory.
# Downloads: local/lossless = no pixel cap; cloud (e.g. Vercel) keeps a safety budget.
MAX_FIX_PIXELS_CLOUD = 100_000_000   # ~100 MP when running on constrained hosts
MAX_PREVIEW_PIXELS = 4_000_000       # ~4 MP for on-screen preview only
MIN_RASTER_DPI = 36.0


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _is_constrained_host() -> bool:
    """Vercel and similar serverless hosts cannot hold full print rasters in memory."""
    return bool(os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))


def _download_max_pixels() -> int:
    """
    0 = no cap (true print DPI / source resolution).
    Local defaults to lossless. Constrained hosts cap unless PRINT_LOSSLESS=1.
    """
    if _env_truthy("PRINT_LOSSLESS"):
        return 0
    if _env_truthy("PRINT_LOSSY") or _is_constrained_host():
        return MAX_FIX_PIXELS_CLOUD
    return 0  # local / full Docker: lossless by default


def _cap_dpi(full_w_in: float, full_h_in: float, target_dpi: float, max_pixels: int) -> float:
    """Reduce DPI so the full-bleed canvas stays within max_pixels. max_pixels<=0 = no cap."""
    if full_w_in <= 0 or full_h_in <= 0 or max_pixels <= 0:
        return target_dpi
    pixels = (full_w_in * target_dpi) * (full_h_in * target_dpi)
    if pixels <= max_pixels:
        return target_dpi
    scale = (max_pixels / pixels) ** 0.5
    return max(MIN_RASTER_DPI, target_dpi * scale)


def _ideal_print_dpi(product: dict, preview_mode: bool = False, lossless: bool = False) -> float:
    """Choose a print-quality raster target."""
    min_dpi = float(product.get("min_dpi", 300))
    if preview_mode:
        return min_dpi
    area = float(product["width"]) * float(product["height"])
    if lossless:
        # Full print quality: small jobs 600 DPI, everything else at least 300 (or product min).
        if area <= 50:
            return max(min_dpi, 600.0)
        return max(min_dpi, 300.0)
    if area <= 50:
        return max(min_dpi, 600.0)
    if area <= 200:
        return max(min_dpi, 300.0)
    return min_dpi


def _choose_raster_dpi(page_w_in: float, page_h_in: float, out_w_in: float, out_h_in: float,
                       target_dpi: float, max_pixels: int) -> float:
    """Pick the highest DPI that fits both the source page and target canvas in memory."""
    if max_pixels <= 0:
        return target_dpi
    src_cap = _cap_dpi(page_w_in, page_h_in, target_dpi, max_pixels)
    out_cap = _cap_dpi(out_w_in, out_h_in, target_dpi, max_pixels)
    return max(MIN_RASTER_DPI, min(target_dpi, src_cap, out_cap))

def fix_orientation(img: Image.Image, product: dict) -> Image.Image:
    """Rotate 90° so the artwork matches the product's required orientation."""
    trim_w, trim_h = product["width"], product["height"]
    if trim_w == trim_h:
        return img
    expected_portrait = trim_w < trim_h
    file_portrait = img.width < img.height
    if expected_portrait == file_portrait:
        return img
    return img.transpose(Image.ROTATE_270)  # rotate 90° clockwise


def fix_upscale(img: Image.Image, product: dict) -> Image.Image:
    """Uniformly upscale to meet min DPI without cropping or stretching."""
    trim_w, trim_h = product["width"], product["height"]
    if (img.width < img.height) != (trim_w < trim_h) and trim_w != trim_h:
        trim_w, trim_h = trim_h, trim_w
    effective_dpi = min(img.width / trim_w, img.height / trim_h)
    min_dpi = product["min_dpi"]
    if effective_dpi >= min_dpi:
        return img
    scale = min_dpi / effective_dpi
    return img.resize(
        (max(1, round(img.width * scale)), max(1, round(img.height * scale))),
        Image.LANCZOS,
    )


def fix_add_bleed(img: Image.Image, product: dict) -> Image.Image:
    """Extend edges by mirroring to create bleed. Assumes file is at trim size."""
    trim_w, trim_h = product["width"], product["height"]
    if (img.width < img.height) != (trim_w < trim_h):
        trim_w, trim_h = trim_h, trim_w
    dpi = img.width / trim_w
    bleed_px = round(product["bleed"] * dpi)
    # Mirror-extend the borders — safest generic bleed for photos/flat colors
    return ImageOps.expand(img, border=bleed_px).paste_mirror(bleed_px) if hasattr(ImageOps, "paste_mirror") else _mirror_bleed(img, bleed_px)


def _mirror_bleed(img: Image.Image, b: int) -> Image.Image:
    w, h = img.size
    canvas = Image.new(img.mode, (w + 2 * b, h + 2 * b))
    canvas.paste(img, (b, b))
    # edges
    canvas.paste(img.crop((0, 0, w, b)).transpose(Image.FLIP_TOP_BOTTOM), (b, 0))
    canvas.paste(img.crop((0, h - b, w, h)).transpose(Image.FLIP_TOP_BOTTOM), (b, h + b))
    canvas.paste(img.crop((0, 0, b, h)).transpose(Image.FLIP_LEFT_RIGHT), (0, b))
    canvas.paste(img.crop((w - b, 0, w, h)).transpose(Image.FLIP_LEFT_RIGHT), (w + b, b))
    # corners
    canvas.paste(img.crop((0, 0, b, b)).transpose(Image.ROTATE_180), (0, 0))
    canvas.paste(img.crop((w - b, 0, w, b)).transpose(Image.ROTATE_180), (w + b, 0))
    canvas.paste(img.crop((0, h - b, b, h)).transpose(Image.ROTATE_180), (0, h + b))
    canvas.paste(img.crop((w - b, h - b, w, h)).transpose(Image.ROTATE_180), (w + b, h + b))
    return canvas


def _edge_extend_bleed(img: Image.Image, b: int) -> Image.Image:
    """Extend borders by replicating the outermost pixel row/column (no flip)."""
    w, h = img.size
    canvas = Image.new(img.mode, (w + 2 * b, h + 2 * b))
    canvas.paste(img, (b, b))
    canvas.paste(img.crop((0, 0, w, 1)).resize((w, b)), (b, 0))
    canvas.paste(img.crop((0, h - 1, w, h)).resize((w, b)), (b, h + b))
    canvas.paste(img.crop((0, 0, 1, h)).resize((b, h)), (0, b))
    canvas.paste(img.crop((w - 1, 0, w, h)).resize((b, h)), (w + b, b))
    # corners: replicate the corner pixel as a solid block
    canvas.paste(Image.new(img.mode, (b, b), img.getpixel((0, 0))), (0, 0))
    canvas.paste(Image.new(img.mode, (b, b), img.getpixel((w - 1, 0))), (w + b, 0))
    canvas.paste(Image.new(img.mode, (b, b), img.getpixel((0, h - 1))), (0, h + b))
    canvas.paste(Image.new(img.mode, (b, b), img.getpixel((w - 1, h - 1))), (w + b, h + b))
    return canvas


def _extend_bleed(img: Image.Image, b: int, method: str = "mirror") -> Image.Image:
    """Dispatch to the selected bleed-generation strategy."""
    if method == "pixel":
        return _edge_extend_bleed(img, b)
    return _mirror_bleed(img, b)


def _mirror_into_gap(scaled: Image.Image, gap: int, axis: str, edge: str) -> Image.Image:
    """Extend a thin mirrored edge strip to fill a letterbox gap (background texture only)."""
    w, h = scaled.size
    if gap <= 0:
        return None

    if axis == "x":
        sw = max(4, min(gap, 16, round(w * 0.008)))
        if edge == "start":
            strip = scaled.crop((0, 0, sw, h))
        else:
            strip = scaled.crop((w - sw, 0, w, h))
        strip = strip.transpose(Image.FLIP_LEFT_RIGHT)
        return strip.resize((gap, h), Image.LANCZOS)

    sh = max(4, min(gap, 16, round(h * 0.008)))
    if edge == "start":
        strip = scaled.crop((0, 0, w, sh))
    else:
        strip = scaled.crop((0, h - sh, w, h))
    strip = strip.transpose(Image.FLIP_TOP_BOTTOM)
    return strip.resize((w, gap), Image.LANCZOS)


def _max_fit_scale(iw: int, ih: int, tw: int, th: int) -> float:
    """Largest uniform scale that fits inside trim without cropping any artwork."""
    scale_w = tw / iw
    scale_h = th / ih
    if ih * scale_w <= th:
        return scale_w
    if iw * scale_h <= tw:
        return scale_h
    return min(scale_w, scale_h)


def _letterbox_to_trim(img: Image.Image, trim_px: tuple) -> Image.Image:
    """Scale to max-fit inside trim, then mirror-reflect artwork edges into any gaps."""
    tw, th = trim_px
    iw, ih = img.size
    scale = _max_fit_scale(iw, ih, tw, th)
    new_w = max(1, round(iw * scale))
    new_h = max(1, round(ih * scale))
    scaled = img.resize((new_w, new_h), Image.LANCZOS)
    if new_w == tw and new_h == th:
        return scaled

    canvas = Image.new(img.mode, (tw, th), scaled.getpixel((0, 0)))
    ox = (tw - new_w) // 2
    oy = (th - new_h) // 2
    canvas.paste(scaled, (ox, oy))

    if ox > 0:
        canvas.paste(_mirror_into_gap(scaled, ox, "x", "start"), (0, oy))
        rw = tw - ox - new_w
        canvas.paste(_mirror_into_gap(scaled, rw, "x", "end"), (ox + new_w, oy))
    if oy > 0:
        canvas.paste(_mirror_into_gap(scaled, oy, "y", "start"), (ox, 0))
        bh = th - oy - new_h
        canvas.paste(_mirror_into_gap(scaled, bh, "y", "end"), (ox, oy + new_h))
    return canvas


def fix_resize_with_bleed(img: Image.Image, product: dict, bleed_method: str = "mirror",
                          max_pixels: int = None, allow_upscale: bool = True) -> Image.Image:
    """Letterbox artwork to trim size (no crop), then extend bleed using the chosen method."""
    trim_w, trim_h = product["width"], product["height"]
    if (img.width < img.height) != (trim_w < trim_h) and trim_w != trim_h:
        trim_w, trim_h = trim_h, trim_w

    effective_dpi = min(img.width / trim_w, img.height / trim_h)
    # Never lower resolution below the source pixels (lossless / print path).
    if allow_upscale:
        dpi = max(effective_dpi, float(product["min_dpi"]))
    else:
        dpi = effective_dpi
    full_w = trim_w + 2 * product["bleed"]
    full_h = trim_h + 2 * product["bleed"]
    if max_pixels:
        dpi = min(dpi, _cap_dpi(full_w, full_h, dpi, max_pixels))
    trim_px = (round(trim_w * dpi), round(trim_h * dpi))
    letterboxed = _letterbox_to_trim(img, trim_px)
    bleed_px = round(product["bleed"] * dpi)
    return _extend_bleed(letterboxed, bleed_px, bleed_method)


def fix_fill_empty_bleed(img: Image.Image, product: dict, bleed_method: str = "mirror") -> Image.Image:
    """File is already at bleed dimensions but bleed zone is blank.
    Crop to trim, then extend using the chosen method to create real bleed content.
    """
    trim_w, trim_h = product["width"], product["height"]
    full_w = trim_w + 2 * product["bleed"]
    full_h = trim_h + 2 * product["bleed"]
    if (img.width < img.height) != (full_w < full_h) and full_w != full_h:
        trim_w, trim_h = trim_h, trim_w
        full_w, full_h = full_h, full_w

    dpi = img.width / full_w
    bleed_px = round(product["bleed"] * dpi)

    # Crop out the empty bleed border to get just the trim area
    trim_img = img.crop((bleed_px, bleed_px, img.width - bleed_px, img.height - bleed_px))
    return _extend_bleed(trim_img, bleed_px, bleed_method)


def fix_convert_cmyk(img: Image.Image) -> Image.Image:
    """RGB → CMYK using max-K GCR formula for accurate print color conversion."""
    if img.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")

    if _HAS_NUMPY:
        rgb = np.array(img, dtype=np.float32)
        r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
        # max-K GCR: pull out as much black as possible
        k = 255.0 - np.maximum(np.maximum(r, g), b)
        denom = 255.0 - k
        safe = np.where(denom == 0, 1.0, denom)
        c = np.where(denom == 0, 0.0, (255.0 - r - k) * 255.0 / safe)
        m = np.where(denom == 0, 0.0, (255.0 - g - k) * 255.0 / safe)
        y = np.where(denom == 0, 0.0, (255.0 - b - k) * 255.0 / safe)
        cmyk = np.stack([c, m, y, k], axis=-1).clip(0, 255).astype(np.uint8)
        return Image.fromarray(cmyk, mode="CMYK")

    return img.convert("CMYK")


# ---------------------------------------------------------------- pdf fixes

def _estimate_pdf_page_dpi(page) -> float:
    """Best-effort source resolution from embedded images (0 if vector-only / unknown)."""
    best = 0.0
    try:
        for info in page.get_image_info(xrefs=True):
            w = float(info.get("width") or 0)
            h = float(info.get("height") or 0)
            bbox = info.get("bbox")
            if not bbox or w <= 0 or h <= 0:
                continue
            # bbox is in PDF points (1/72"); convert to inches
            bw = abs(bbox[2] - bbox[0]) / 72.0
            bh = abs(bbox[3] - bbox[1]) / 72.0
            if bw <= 0 or bh <= 0:
                continue
            best = max(best, w / bw, h / bh)
    except Exception:
        pass
    return best


def _png_compress_level(lossless: bool) -> int:
    """zlib level only; never discards pixels. 0 = fastest/largest, still lossless."""
    if lossless:
        return 0
    return 1


def _fit_letterbox_rect(src_w: float, src_h: float, box: "fitz.Rect") -> "fitz.Rect":
    """Dest rect inside box that fits src aspect ratio (letterbox)."""
    bw, bh = box.width, box.height
    if src_w <= 0 or src_h <= 0 or bw <= 0 or bh <= 0:
        return fitz.Rect(box)
    scale = min(bw / src_w, bh / src_h)
    tw, th = src_w * scale, src_h * scale
    x0 = box.x0 + (bw - tw) / 2.0
    y0 = box.y0 + (bh - th) / 2.0
    return fitz.Rect(x0, y0, x0 + tw, y0 + th)


def _insert_pil_strip(page, img: Image.Image, rect: "fitz.Rect") -> None:
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=1)
    buf.seek(0)
    page.insert_image(rect, stream=buf.read(), keep_proportion=False)


def _paint_bleed_strips(page, trim_img: Image.Image, trim_rect: "fitz.Rect",
                        page_rect: "fitz.Rect", bleed_px: int, method: str) -> None:
    """Paint only the bleed ring as rasters; leave trim_rect vector content alone."""
    if bleed_px <= 0:
        return
    full = _extend_bleed(trim_img, bleed_px, method)
    fw, fh = full.size
    b = bleed_px
    # Map full-image pixel box → page points
    # full covers page_rect exactly
    def px_rect(x0, y0, x1, y1):
        pw, ph = page_rect.width, page_rect.height
        return fitz.Rect(
            page_rect.x0 + x0 / fw * pw,
            page_rect.y0 + y0 / fh * ph,
            page_rect.x0 + x1 / fw * pw,
            page_rect.y0 + y1 / fh * ph,
        )

    _insert_pil_strip(page, full.crop((0, 0, fw, b)), px_rect(0, 0, fw, b))  # top
    _insert_pil_strip(page, full.crop((0, fh - b, fw, fh)), px_rect(0, fh - b, fw, fh))  # bottom
    _insert_pil_strip(page, full.crop((0, b, b, fh - b)), px_rect(0, b, b, fh - b))  # left mid
    _insert_pil_strip(page, full.crop((fw - b, b, fw, fh - b)), px_rect(fw - b, b, fw, fh - b))  # right mid


def fix_pdf_vector(data: bytes, product: dict, actions: list, bleed_method: str = "mirror") -> bytes:
    """
    Keep page artwork as vectors (sharp at any zoom). Only the bleed margin is
    rasterized from mirrored/extended edge strips.
    """
    doc = fitz.open(stream=data, filetype="pdf")
    bleed_in = float(product["bleed"])
    trim_w_in = float(product["width"])
    trim_h_in = float(product["height"])
    full_w_in = trim_w_in + 2 * bleed_in
    full_h_in = trim_h_in + 2 * bleed_in

    needs_orientation = "fix_orientation" in actions
    needs_resize = "resize_with_bleed" in actions
    needs_bleed = "add_bleed" in actions
    needs_fill = "fill_empty_bleed" in actions

    page0 = doc[0]
    pw_in, ph_in = page0.rect.width / 72.0, page0.rect.height / 72.0
    rotate = 0
    if needs_orientation:
        expected_portrait = trim_w_in < trim_h_in
        file_portrait = pw_in < ph_in
        if expected_portrait != file_portrait and trim_w_in != trim_h_in:
            rotate = 270  # match PIL ROTATE_270 (90° clockwise)
    elif (pw_in < ph_in) != (full_w_in < full_h_in) and full_w_in != full_h_in:
        # Match old raster path: swap target canvas to follow file orientation
        full_w_in, full_h_in = full_h_in, full_w_in
        trim_w_in, trim_h_in = trim_h_in, trim_w_in

    bleed_pt = bleed_in * 72.0
    full_w_pt, full_h_pt = full_w_in * 72.0, full_h_in * 72.0
    trim_w_pt, trim_h_pt = trim_w_in * 72.0, trim_h_in * 72.0

    # High DPI only for thin bleed strips (cheap vs full-page flatten)
    strip_dpi = max(float(product.get("min_dpi", 300)), 300.0)
    src_dpi = _estimate_pdf_page_dpi(page0)
    if src_dpi > 0:
        strip_dpi = max(strip_dpi, min(src_dpi, 600.0))

    out = fitz.open()
    for i in range(min(doc.page_count, 2)):
        src = doc[i]
        new_page = out.new_page(width=full_w_pt, height=full_h_pt)
        page_rect = new_page.rect
        trim_rect = fitz.Rect(bleed_pt, bleed_pt, bleed_pt + trim_w_pt, bleed_pt + trim_h_pt)

        clip = None
        if needs_fill:
            # Source is already full-bleed with empty margins — use inner trim area only
            sw, sh = src.rect.width, src.rect.height
            # Approximate bleed inset from product vs page size
            inset_x = sw * (bleed_in / (trim_w_in + 2 * bleed_in)) if (trim_w_in + 2 * bleed_in) else 0
            inset_y = sh * (bleed_in / (trim_h_in + 2 * bleed_in)) if (trim_h_in + 2 * bleed_in) else 0
            clip = fitz.Rect(
                src.rect.x0 + inset_x, src.rect.y0 + inset_y,
                src.rect.x1 - inset_x, src.rect.y1 - inset_y,
            )

        # Place original page content into trim (vectors preserved)
        src_w = clip.width if clip else src.rect.width
        src_h = clip.height if clip else src.rect.height
        if rotate in (90, 270):
            src_w, src_h = src_h, src_w
        if needs_resize or needs_fill:
            dest = _fit_letterbox_rect(src_w, src_h, trim_rect)
        else:
            # add_bleed / orientation: fill trim box (may stretch if aspect differs)
            dest = _fit_letterbox_rect(src_w, src_h, trim_rect)
        new_page.show_pdf_page(
            dest, doc, i, keep_proportion=False, rotate=rotate, clip=clip,
        )

        # Build bleed ring from a high-res render of the trim artwork only
        if bleed_pt > 0 and (needs_resize or needs_bleed or needs_fill or needs_orientation):
            zoom = strip_dpi / 72.0
            # Render source fitted the same way into a trim-sized pixmap
            # Use the vector page we just built, clipped to trim
            pix = new_page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=trim_rect, alpha=False)
            trim_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            bleed_px = max(1, round(bleed_in * strip_dpi))
            _paint_bleed_strips(new_page, trim_img, trim_rect, page_rect, bleed_px, bleed_method)

    result = out.tobytes(deflate=True, garbage=4)
    out.close()
    doc.close()
    return result


def fix_pdf(data: bytes, product: dict, actions: list, bleed_method: str = "mirror",
            max_pixels: int = None, allow_upscale: bool = True,
            preview_mode: bool = False) -> bytes:
    """
    PDF fix entry: prefer vector-preserving output for downloads so zoom stays
    sharp like the original. Preview / CMYK / constrained hosts still rasterize.
    """
    if max_pixels is None:
        max_pixels = MAX_PREVIEW_PIXELS if preview_mode else _download_max_pixels()
    lossless = (not preview_mode) and max_pixels <= 0

    # Vector path: sharp artwork at any zoom (bleed margins only are raster).
    # Never silently fall back to full-page flatten — that is what caused visible pixels.
    if lossless and "convert_cmyk" not in actions:
        return fix_pdf_vector(data, product, actions, bleed_method)

    doc = fitz.open(stream=data, filetype="pdf")
    target_dpi = _ideal_print_dpi(product, preview_mode=preview_mode, lossless=lossless)
    full_w_in = product["width"] + 2 * product["bleed"]
    full_h_in = product["height"] + 2 * product["bleed"]

    needs_orientation_fix = "fix_orientation" in actions

    page = doc[0]
    pw, ph = page.rect.width / 72, page.rect.height / 72
    if not needs_orientation_fix and (pw < ph) != (full_w_in < full_h_in) and full_w_in != full_h_in:
        full_w_in, full_h_in = full_h_in, full_w_in

    out = fitz.open()
    pages = min(doc.page_count, 2)
    compress = _png_compress_level(lossless)
    for i in range(pages):
        p = doc[i]
        page_w_in = p.rect.width / 72
        page_h_in = p.rect.height / 72
        src_dpi = _estimate_pdf_page_dpi(p)
        page_target = max(target_dpi, src_dpi) if (lossless and src_dpi > 0) else target_dpi
        # When falling back to full raster in lossless mode, push DPI hard so zoom holds up.
        if lossless:
            page_target = max(page_target, 600.0)
        dpi = _choose_raster_dpi(page_w_in, page_h_in, full_w_in, full_h_in, page_target, max_pixels)
        zoom = dpi / 72.0
        pix = p.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

        if needs_orientation_fix:
            img = fix_orientation(img, product)

        needs_resize = "resize_with_bleed" in actions
        needs_bleed = "add_bleed" in actions
        needs_fill = "fill_empty_bleed" in actions
        if needs_resize:
            img = fix_resize_with_bleed(
                img, product, bleed_method, max_pixels=max_pixels, allow_upscale=allow_upscale,
            )
        elif needs_fill:
            img = fix_fill_empty_bleed(img, product, bleed_method)
        elif needs_bleed:
            img = _extend_bleed(img, round(product["bleed"] * dpi), bleed_method)

        buf = io.BytesIO()
        actual_dpi = img.width / full_w_in
        img.save(buf, format="PNG", dpi=(actual_dpi, actual_dpi), compress_level=compress)
        buf.seek(0)

        w_pt, h_pt = full_w_in * 72, full_h_in * 72
        new_page = out.new_page(width=w_pt, height=h_pt)
        new_page.insert_image(new_page.rect, stream=buf.read())

    result = out.tobytes(deflate=True, garbage=4)
    out.close()
    doc.close()
    return result


# ---------------------------------------------------------------- entry point

def apply_fixes(data: bytes, filename: str, product_id: str, fix_actions: list,
                 custom_product: dict = None, bleed_method: str = "mirror",
                 preview_mode: bool = False) -> tuple:
    """
    Returns (fixed_bytes, output_filename, applied_actions)
    or (fixed_bytes, output_filename, applied_actions, meta) when useful —
    always 3-tuple for compatibility; engine tag via applied list prefix.
    """
    from .products import get_product
    if bleed_method not in ("mirror", "pixel"):
        raise ValueError(f"Unknown bleed_method: {bleed_method}. Must be 'mirror' or 'pixel'.")
    product = custom_product if custom_product is not None else get_product(product_id)
    lower = filename.lower()
    applied = []
    max_pixels = MAX_PREVIEW_PIXELS if preview_mode else _download_max_pixels()
    lossless = (not preview_mode) and max_pixels <= 0
    # Never upscale on export — stretching low-res art (e.g. Figma 1x) causes visible pixels.
    allow_upscale = False
    if not preview_mode:
        fix_actions = [a for a in fix_actions if a != "upscale"]
    engine = "raster"

    if lower.endswith(".pdf"):
        lossless = (not preview_mode) and max_pixels <= 0
        if lossless and "convert_cmyk" not in fix_actions:
            engine = "vector"
        fixed = fix_pdf(
            data, product, fix_actions, bleed_method,
            max_pixels=max_pixels, allow_upscale=allow_upscale,
            preview_mode=preview_mode,
        )
        applied = [a for a in fix_actions if a in ("add_bleed", "fill_empty_bleed", "resize_with_bleed", "flatten", "fix_orientation")]
        if not applied:
            applied = ["flatten"]
        applied = [f"engine:{engine}"] + applied
        out_name = filename.rsplit(".", 1)[0] + "_print_ready.pdf"
        return fixed, out_name, applied

    img = Image.open(io.BytesIO(data))
    img.load()

    if "fix_orientation" in fix_actions:
        img = fix_orientation(img, product)
        applied.append("fix_orientation")

    if "upscale" in fix_actions:
        img = fix_upscale(img, product)
        applied.append("upscale")

    if "resize_with_bleed" in fix_actions:
        img = fix_resize_with_bleed(
            img, product, bleed_method, max_pixels=max_pixels, allow_upscale=allow_upscale,
        )
        applied.append("resize_with_bleed")
    elif "fill_empty_bleed" in fix_actions:
        img = fix_fill_empty_bleed(img, product, bleed_method)
        applied.append("fill_empty_bleed")
    elif "add_bleed" in fix_actions:
        img = _extend_bleed(img, round(product["bleed"] * (img.width / product["width"])), bleed_method)
        applied.append("add_bleed")

    if "convert_cmyk" in fix_actions:
        img = fix_convert_cmyk(img)
        applied.append("convert_cmyk")

    full_w_in = product["width"] + 2 * product["bleed"]
    full_h_in = product["height"] + 2 * product["bleed"]
    if (img.width < img.height) != (full_w_in < full_h_in) and full_w_in != full_h_in:
        full_w_in, full_h_in = full_h_in, full_w_in
    actual_dpi = img.width / full_w_in if full_w_in else float(product["min_dpi"])

    if img.mode == "CMYK":
        # Embed CMYK image in a PDF at the correct print dimensions (lossless TIFF).
        tiff_buf = io.BytesIO()
        img.save(tiff_buf, format="TIFF", compression="tiff_adobe_deflate", dpi=(actual_dpi, actual_dpi))
        tiff_buf.seek(0)
        out_doc = fitz.open()
        w_pt, h_pt = full_w_in * 72, full_h_in * 72
        new_page = out_doc.new_page(width=w_pt, height=h_pt)
        new_page.insert_image(new_page.rect, stream=tiff_buf.read())
        pdf_bytes = out_doc.tobytes(deflate=True)
        out_doc.close()
        out_name = filename.rsplit(".", 1)[0] + "_print_ready.pdf"
        return pdf_bytes, out_name, applied
    else:
        buf = io.BytesIO()
        out_name = filename.rsplit(".", 1)[0] + "_print_ready.png"
        img.save(buf, format="PNG", dpi=(actual_dpi, actual_dpi), compress_level=_png_compress_level(max_pixels <= 0))
        return buf.getvalue(), out_name, applied
