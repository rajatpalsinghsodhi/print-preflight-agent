"""
Preflight inspection engine.
Inspects PDF and image files against product print specifications.
Returns a structured report of issues found.

Severity levels:
  - "fail"    : Will cause print problems. Must fix.
  - "warning" : May cause issues. Should review.
  - "pass"    : Meets spec.
"""

import io
import math
import fitz  # PyMuPDF
from PIL import Image, ImageStat
from dataclasses import dataclass, field, asdict

Image.MAX_IMAGE_PIXELS = 500_000_000  # allow large print files


@dataclass
class Issue:
    check: str
    severity: str          # fail | warning | pass
    message: str           # plain-language explanation for customer
    detail: str = ""       # technical detail
    auto_fixable: bool = False
    fix_action: str = ""   # machine-readable fix identifier


@dataclass
class PreflightReport:
    filename: str
    filetype: str          # pdf | image
    product_id: str
    issues: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    @property
    def status(self) -> str:
        sevs = [i.severity for i in self.issues]
        if "fail" in sevs:
            return "needs_fixes"
        if "warning" in sevs:
            return "review_recommended"
        return "ready_to_print"

    @property
    def fixable_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "fail" and i.auto_fixable)

    def to_dict(self) -> dict:
        return {
            "filename": self.filename,
            "filetype": self.filetype,
            "product_id": self.product_id,
            "status": self.status,
            "auto_fixable_issues": self.fixable_count,
            "metadata": self.metadata,
            "issues": [asdict(i) for i in self.issues],
        }


# ---------------------------------------------------------------- helpers

def _inches(points: float) -> float:
    return points / 72.0


def _close(a: float, b: float, tol: float = 0.02) -> bool:
    return abs(a - b) <= tol


def _bleed_is_empty(img: Image.Image, bleed_px: int) -> bool:
    """Return True if the bleed zone looks like a blank border added to trim-sized artwork.

    For each of the 4 edges we compare the outer bleed strip to the adjacent
    interior band of equal width.  A strip counts as "blank border" only when
    BOTH conditions hold:
      1. The bleed strip is visually uniform (low std-dev — solid or near-solid).
      2. The bleed strip colour differs noticeably from the adjacent interior.

    Condition 2 is what makes this robust:
      - White background legitimately extending into bleed: bleed ≈ interior → not flagged.
      - Solid navy background extending into bleed: bleed ≈ interior → not flagged.
      - White border added to a colourful design: bleed ≠ interior → flagged.

    Returns True (bleed needs filling) when at least 3 of 4 strips are blank borders.
    """
    w, h = img.size
    if bleed_px < 2 or w < bleed_px * 4 or h < bleed_px * 4:
        return False

    rgb = img.convert("RGB")

    # Each entry: (bleed_strip_crop, adjacent_interior_crop)
    pairs = [
        (rgb.crop((0,              0,              w,              bleed_px)),
         rgb.crop((0,              bleed_px,       w,              bleed_px * 2))),
        (rgb.crop((0,              h - bleed_px,   w,              h)),
         rgb.crop((0,              h - bleed_px*2, w,              h - bleed_px))),
        (rgb.crop((0,              bleed_px,       bleed_px,       h - bleed_px)),
         rgb.crop((bleed_px,       bleed_px,       bleed_px * 2,   h - bleed_px))),
        (rgb.crop((w - bleed_px,   bleed_px,       w,              h - bleed_px)),
         rgb.crop((w - bleed_px*2, bleed_px,       w - bleed_px,   h - bleed_px))),
    ]

    # Bleed strip must have std-dev below this to be considered "uniform"
    UNIFORMITY_STDDEV = 15
    # Mean-colour Euclidean distance (RGB) must exceed this to count as "different from interior"
    CONTRAST_DISTANCE = 30

    empty_count = 0
    for bleed_crop, interior_crop in pairs:
        bleed_stat = ImageStat.Stat(bleed_crop)
        if max(bleed_stat.stddev) > UNIFORMITY_STDDEV:
            continue  # strip has varied content — definitely not a blank border

        interior_stat = ImageStat.Stat(interior_crop)
        dist = math.sqrt(sum((a - b) ** 2 for a, b in zip(bleed_stat.mean, interior_stat.mean)))
        if dist > CONTRAST_DISTANCE:
            empty_count += 1

    return empty_count >= 3


def _analyze_cmyk_black(img: Image.Image) -> tuple:
    """Sample a CMYK image and return (rich_black_frac, dark_frac).

    rich_black_frac: fraction of dark pixels (K > 200) that also have CMY > 50.
    dark_frac:       fraction of total pixels that are dark.

    PIL CMYK values are 0–255 where 255 = 100% ink.
    """
    if img.mode != "CMYK":
        return 0.0, 0.0
    w, h = img.size
    if max(w, h) > 600:
        scale = 600 / max(w, h)
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BILINEAR)
    total = img.width * img.height
    dark = rich = 0
    for c, m, y, k in img.getdata():
        if k > 200:
            dark += 1
            if c > 50 or m > 50 or y > 50:
                rich += 1
    if dark < 50:
        return 0.0, 0.0
    return rich / dark, dark / total


def _add_black_ink_issues(img: Image.Image, report: "PreflightReport") -> None:
    """Append black ink balance issues (100K text / rich-black fills) to the report."""
    rich_frac, dark_frac = _analyze_cmyk_black(img)
    if dark_frac == 0.0:
        return

    # Large solid black fills that are flat 100K → recommend rich black
    if dark_frac > 0.15 and rich_frac < 0.15:
        report.issues.append(Issue(
            check="large_black_fills",
            severity="warning",
            message=("Large solid black areas appear to use flat 100K black. For solid fills "
                     "use rich black (C50 M50 Y50 K100) to achieve a denser, more consistent "
                     "result on press."),
            detail=f"~{dark_frac:.0%} of area is dark; rich black used in {rich_frac:.0%} of dark pixels",
        ))

    # Small/medium dark areas with significant CMY → likely text using rich black
    if rich_frac > 0.3 and dark_frac < 0.30:
        report.issues.append(Issue(
            check="black_text_ink",
            severity="warning",
            message=("Some black areas appear to use a rich-black ink mix (CMY+K). "
                     "Black type must be 100K only (C0 M0 Y0 K100) — rich black on small "
                     "text causes blurry edges from ink misregistration."),
            detail=f"{rich_frac:.0%} of dark pixels have significant CMY components",
        ))


# ---------------------------------------------------------------- image checks

def inspect_image(data: bytes, filename: str, product: dict, product_id: str) -> PreflightReport:
    img = Image.open(io.BytesIO(data))
    report = PreflightReport(filename=filename, filetype="image", product_id=product_id)

    px_w, px_h = img.size
    target_w = product["width"] + 2 * product["bleed"]
    target_h = product["height"] + 2 * product["bleed"]
    trim_w, trim_h = product["width"], product["height"]

    # Orientation: allow rotated artwork
    rotated = False
    if (px_w < px_h) != (target_w < target_h) and target_w != target_h:
        target_w, target_h = target_h, target_w
        trim_w, trim_h = trim_h, trim_w
        rotated = True

    dpi_w = px_w / target_w
    dpi_h = px_h / target_h
    effective_dpi = min(dpi_w, dpi_h)
    min_dpi = product["min_dpi"]
    strict = product.get("strict_dpi", False)

    report.metadata = {
        "pixels": f"{px_w}x{px_h}",
        "color_mode": img.mode,
        "format": img.format,
        "effective_dpi_at_full_bleed_size": round(effective_dpi),
        "orientation_rotated": rotated,
    }

    # --- Orientation check (portrait vs landscape)
    if product.get("check_orientation") and product["width"] != product["height"]:
        expected_portrait = product["width"] < product["height"]
        file_portrait = px_w < px_h
        if expected_portrait != file_portrait:
            expected = "portrait" if expected_portrait else "landscape"
            actual = "landscape" if not file_portrait else "portrait"
            report.issues.append(Issue(
                check="orientation", severity="fail",
                message=(f"Your file is {actual} orientation, but {product['name']} must be "
                         f"submitted {expected}. Printing a {actual} file on a {expected} "
                         f"product will rotate the artwork sideways. You can re-export in "
                         f"{expected} orientation, or click below to auto-rotate it for you."),
                detail=f"File: {px_w}x{px_h}px ({actual}), required: {expected}",
                auto_fixable=True, fix_action="fix_orientation",
            ))
        else:
            report.issues.append(Issue(
                check="orientation", severity="pass",
                message=f"Page orientation is correct ({'portrait' if file_portrait else 'landscape'}).",
            ))

    # --- Resolution check
    # strict products: fail at anything below min_dpi (no warning tier)
    fail_floor = min_dpi if strict else min_dpi * 0.6

    if effective_dpi < fail_floor:
        report.issues.append(Issue(
            check="resolution", severity="fail",
            message=(f"Your image resolution is too low for this product. At print size it "
                     f"works out to ~{round(effective_dpi)} DPI — {product['name']} requires "
                     f"at least {min_dpi} DPI for sharp results."),
            detail=f"{px_w}x{px_h}px at {target_w:.3f}x{target_h:.3f}in = {effective_dpi:.0f} DPI",
            auto_fixable=True, fix_action="upscale",
        ))
    elif not strict and effective_dpi < min_dpi:
        report.issues.append(Issue(
            check="resolution", severity="warning",
            message=(f"Your image is slightly below the recommended resolution "
                     f"({round(effective_dpi)} DPI vs {min_dpi} DPI recommended). It will "
                     f"print, but fine detail may look slightly soft."),
            detail=f"Effective DPI: {effective_dpi:.0f}",
            auto_fixable=True, fix_action="upscale",
        ))
    else:
        report.issues.append(Issue(
            check="resolution", severity="pass",
            message=f"Resolution looks great ({round(effective_dpi)} DPI at print size).",
        ))

    # --- Color mode check
    cmyk_required = product.get("cmyk_required", False)
    if img.mode in ("RGBA", "RGB", "P", "LA"):
        if cmyk_required:
            report.issues.append(Issue(
                check="color_mode", severity="fail",
                message=("Your file is in RGB color mode, but this product requires CMYK. "
                         "We can convert it automatically, though for best color accuracy "
                         "convert in your design software and re-export."),
                detail=f"Mode: {img.mode}. Required: CMYK",
                auto_fixable=True, fix_action="convert_cmyk",
            ))
        else:
            report.issues.append(Issue(
                check="color_mode", severity="warning",
                message=("Your file is in RGB (screen colors). Printing uses CMYK, so some "
                         "vivid colors — especially blues, greens, and oranges — may look "
                         "more muted on paper. We can convert it for you."),
                detail=f"Mode: {img.mode}",
                auto_fixable=True, fix_action="convert_cmyk",
            ))
    elif img.mode == "CMYK":
        report.issues.append(Issue(
            check="color_mode", severity="pass",
            message="Color mode is CMYK — print ready.",
        ))

    # --- Size / aspect ratio check
    ar_file = px_w / px_h
    ar_target = target_w / target_h
    ar_trim = trim_w / trim_h

    if _close(ar_file, ar_target, 0.01):
        bleed_px = round(product["bleed"] * (px_w / target_w))
        if _bleed_is_empty(img, bleed_px):
            report.issues.append(Issue(
                check="bleed", severity="fail",
                message=(f"Your file is the right size ({target_w:.3f}\"x{target_h:.3f}\") "
                         f"but the bleed zone appears to be blank. Artwork must extend to all "
                         f"edges — a flat border will leave white edges after trimming. "
                         f"We can mirror the artwork edges into the bleed area for you."),
                detail=f"Canvas matches bleed size but outer {product['bleed']}\" strip is solid/empty",
                auto_fixable=True, fix_action="fill_empty_bleed",
            ))
        else:
            report.issues.append(Issue(
                check="dimensions", severity="pass",
                message="File size and bleed look correct.",
            ))
    elif _close(ar_file, ar_trim, 0.01):
        report.issues.append(Issue(
            check="bleed", severity="fail",
            message=(f"Your file matches the trim size but has no bleed. Bleed is the extra "
                     f"{product['bleed']}\" of artwork beyond the cut line that prevents white "
                     f"edges when the product is trimmed. We can extend the edges for you."),
            detail=f"File ratio matches {trim_w}x{trim_h}in trim, needs {target_w:.3f}x{target_h:.3f}in with bleed",
            auto_fixable=True, fix_action="add_bleed",
        ))
    else:
        report.issues.append(Issue(
            check="dimensions", severity="fail",
            message=(f"Your file proportions don't match {product['name']} "
                     f"({trim_w}\"x{trim_h}\"). We can scale it to fit without cropping "
                     f"and mirror-extend the artwork edges to fill the page. Please review "
                     f"the preview before ordering."),
            detail=f"File AR {ar_file:.3f} vs target {ar_target:.3f}",
            auto_fixable=True, fix_action="resize_with_bleed",
        ))

    # --- Black ink balance (CMYK files only)
    if product.get("check_black_ink") and img.mode == "CMYK":
        _add_black_ink_issues(img, report)

    return report


# ---------------------------------------------------------------- pdf checks

def inspect_pdf(data: bytes, filename: str, product: dict, product_id: str) -> PreflightReport:
    doc = fitz.open(stream=data, filetype="pdf")
    report = PreflightReport(filename=filename, filetype="pdf", product_id=product_id)
    page = doc[0]

    page_w = _inches(page.rect.width)
    page_h = _inches(page.rect.height)
    trim_w, trim_h = product["width"], product["height"]
    bleed = product["bleed"]
    full_w, full_h = trim_w + 2 * bleed, trim_h + 2 * bleed

    rotated = False
    if (page_w < page_h) != (full_w < full_h) and full_w != full_h:
        full_w, full_h = full_h, full_w
        trim_w, trim_h = trim_h, trim_w
        rotated = True

    report.metadata = {
        "pages": doc.page_count,
        "page_size_in": f"{page_w:.3f}x{page_h:.3f}",
        "orientation_rotated": rotated,
    }

    # --- Orientation check (portrait vs landscape)
    if product.get("check_orientation") and product["width"] != product["height"]:
        expected_portrait = product["width"] < product["height"]
        file_portrait = page_w < page_h
        if expected_portrait != file_portrait:
            expected = "portrait" if expected_portrait else "landscape"
            actual = "landscape" if not file_portrait else "portrait"
            report.issues.append(Issue(
                check="orientation", severity="fail",
                message=(f"Your PDF is in {actual} orientation, but {product['name']} must be "
                         f"submitted {expected}. A {actual} page on a {expected} product "
                         f"will print rotated sideways. You can re-export in {expected} "
                         f"orientation, or click below to auto-rotate it for you."),
                detail=f"Page: {page_w:.3f}x{page_h:.3f}in ({actual}), required: {expected}",
                auto_fixable=True, fix_action="fix_orientation",
            ))
        else:
            report.issues.append(Issue(
                check="orientation", severity="pass",
                message=f"Page orientation is correct ({'portrait' if file_portrait else 'landscape'}).",
            ))

    # --- Page count
    max_pages = product.get("max_pages", 2)
    if doc.page_count > max_pages:
        report.issues.append(Issue(
            check="page_count", severity="warning",
            message=(f"Your PDF has {doc.page_count} pages. This product uses up to "
                     f"{max_pages} page{'s' if max_pages > 1 else ''}. "
                     f"Only the first {max_pages} will be used."),
            detail=f"Page count: {doc.page_count}, max for this product: {max_pages}",
        ))
    elif doc.page_count == 2:
        report.issues.append(Issue(
            check="page_count", severity="pass",
            message=("2-page PDF detected (front and back). Verify that the file is set up "
                     "head-to-head: when the card is flipped horizontally, the back side "
                     "should read correctly."),
            detail="2 pages — head-to-head layout required",
        ))

    # --- Page size vs product
    if _close(page_w, full_w) and _close(page_h, full_h):
        zoom = 72 / 72.0
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        thumb = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        bleed_px = round(bleed * (pix.width / full_w))
        if _bleed_is_empty(thumb, bleed_px):
            report.issues.append(Issue(
                check="bleed", severity="fail",
                message=(f"Your PDF is the right size ({full_w:.3f}\"x{full_h:.3f}\") but the "
                         f"bleed zone appears blank. Artwork must extend all the way to the "
                         f"edges — a flat border will leave white edges after trimming. "
                         f"We can mirror the artwork edges into the bleed area for you."),
                detail=f"Page matches bleed size but outer {bleed}\" strip is solid/empty",
                auto_fixable=True, fix_action="fill_empty_bleed",
            ))
        else:
            report.issues.append(Issue(
                check="dimensions", severity="pass",
                message="Page size and bleed look correct.",
            ))
    elif _close(page_w, trim_w) and _close(page_h, trim_h):
        report.issues.append(Issue(
            check="bleed", severity="fail",
            message=(f"Your PDF is exactly the trim size ({trim_w}\"x{trim_h}\") with no bleed. "
                     f"Without the extra {bleed}\" of artwork past the cut line, trimming can "
                     f"leave thin white edges. We can extend the edges automatically."),
            detail=f"Page {page_w:.3f}x{page_h:.3f}in, needs {full_w:.3f}x{full_h:.3f}in",
            auto_fixable=True, fix_action="add_bleed",
        ))
    else:
        report.issues.append(Issue(
            check="dimensions", severity="fail",
            message=(f"Your PDF page size ({page_w:.3f}\"x{page_h:.3f}\") doesn't match "
                     f"{product['name']} ({trim_w}\"x{trim_h}\" plus bleed). We can scale "
                     f"it to fit without cropping and mirror-extend the edges — please "
                     f"review the preview before ordering."),
            detail=f"Needs {full_w:.3f}x{full_h:.3f}in with bleed",
            auto_fixable=True, fix_action="resize_with_bleed",
        ))

    # --- Embedded image color mode (CMYK required products)
    if product.get("cmyk_required"):
        rgb_images = 0
        for img_info in page.get_images(full=True):
            try:
                cs = str(img_info[5]) if len(img_info) > 5 else ""
                if "RGB" in cs.upper():
                    rgb_images += 1
            except Exception:
                continue
        if rgb_images > 0:
            report.issues.append(Issue(
                check="embedded_color_mode", severity="fail",
                message=(f"{rgb_images} image{'s' if rgb_images > 1 else ''} inside your PDF "
                         f"{'are' if rgb_images > 1 else 'is'} in RGB color mode. All images "
                         f"must be CMYK. Convert them to CMYK in your design software "
                         f"(Photoshop: Image › Mode › CMYK Color) and re-export."),
                detail=f"{rgb_images} RGB image(s) detected in page 1",
                auto_fixable=False,
            ))

    # --- Embedded image resolution scan
    min_dpi = product["min_dpi"]
    low_res_images = 0
    for img_info in page.get_images(full=True):
        xref = img_info[0]
        try:
            pix_w = img_info[2]
            rects = page.get_image_rects(xref)
            if not rects:
                continue
            r = rects[0]
            placed_w_in = _inches(r.width)
            if placed_w_in > 0.1:
                dpi = pix_w / placed_w_in
                if dpi < min_dpi * 0.75:
                    low_res_images += 1
        except Exception:
            continue

    if low_res_images:
        report.issues.append(Issue(
            check="image_resolution", severity="warning",
            message=(f"{low_res_images} image(s) inside your PDF are placed at a low effective "
                     f"resolution and may look pixelated in print. Replace them with "
                     f"higher-resolution versions in your source file."),
            detail=f"{low_res_images} images below {min_dpi * 0.75:.0f} DPI effective",
        ))
    else:
        report.issues.append(Issue(
            check="image_resolution", severity="pass",
            message="All embedded images meet resolution requirements.",
        ))

    # --- Font embedding
    unembedded = set()
    for f in page.get_fonts(full=True):
        ext = f[1]
        basefont = f[3]
        if ext == "n/a" and "Type3" not in f[2]:
            unembedded.add(basefont)

    if unembedded:
        report.issues.append(Issue(
            check="fonts", severity="fail",
            message=("Some fonts in your PDF aren't embedded. If our system doesn't have the "
                     "same fonts, your text could print in a completely different typeface. "
                     "Embed or outline all fonts and re-export."),
            detail=f"Unembedded: {', '.join(sorted(unembedded))}",
            auto_fixable=True, fix_action="flatten",
        ))
    else:
        report.issues.append(Issue(
            check="fonts", severity="pass",
            message="All fonts are embedded.",
        ))

    # --- Black ink balance
    if product.get("check_black_ink"):
        try:
            zoom = 150 / 72.0
            pix = page.get_pixmap(
                matrix=fitz.Matrix(zoom, zoom),
                colorspace=fitz.csCMYK,
                alpha=False,
            )
            cmyk_img = Image.frombytes("CMYK", (pix.width, pix.height), pix.samples)
            _add_black_ink_issues(cmyk_img, report)
        except Exception:
            pass  # best-effort; CMYK pixmap not available in all builds

    doc.close()
    return report


# ---------------------------------------------------------------- entry point

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}


def run_preflight(data: bytes, filename: str, product_id: str, custom_product: dict = None) -> PreflightReport:
    from .products import get_product
    product = custom_product if custom_product is not None else get_product(product_id)
    lower = filename.lower()

    if lower.endswith(".pdf"):
        return inspect_pdf(data, filename, product, product_id)
    if any(lower.endswith(e) for e in IMAGE_EXTS):
        return inspect_image(data, filename, product, product_id)
    raise ValueError(f"Unsupported file type: {filename}. Accepted: PDF, PNG, JPG, TIFF, WEBP")
