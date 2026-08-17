"""
Print Preflight Agent API.

Endpoints:
  GET  /products                 - list available products
  POST /preflight                - upload file + product_id, get report + AI message
  POST /fix                      - upload file + product_id + fix actions, get fixed file

Run:  uvicorn backend.server:app --reload --port 8000
"""

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import io
import json
import base64
import fitz
from PIL import Image
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import StreamingResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware

from engine.products import PRODUCTS, build_custom_product
from engine.preflight import run_preflight
from engine.fixes import apply_fixes, _download_max_pixels, _is_constrained_host
from engine.agent import generate_customer_message

app = FastAPI(title="Print Preflight Agent", version="1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],          # restrict to your shop domain in production
    allow_methods=["*"],
    allow_headers=["*"],
)

MAX_FILE_SIZE = 500 * 1024 * 1024  # 500 MB


def _resolve_custom_product(product_id: str, custom_width, custom_height, custom_bleed):
    """Build a custom product dict when product_id == 'custom'; else return None."""
    if product_id != "custom":
        return None
    if custom_width is None or custom_height is None or custom_bleed is None:
        raise ValueError("Custom size requires custom_width, custom_height, and custom_bleed.")
    return build_custom_product(custom_width, custom_height, custom_bleed)


@app.get("/")
def frontend():
    import pathlib
    here = pathlib.Path(__file__).parent.parent
    # Prefer web/index.html (Vercel won't treat it as a static root page)
    for candidate in (here / "web" / "index.html", here / "index.html"):
        if candidate.exists():
            return FileResponse(candidate, media_type="text/html")
    raise HTTPException(404, "Frontend not found")


@app.get("/products")
def list_products():
    return {
        pid: {
            "name": p["name"],
            "size": f'{p["width"]}" x {p["height"]}"',
            "bleed": f'{p["bleed"]}"',
            "min_dpi": p["min_dpi"],
            "width": p["width"],
            "height": p["height"],
            "bleed_in": p["bleed"],
            "safe_margin": p["safe_margin"],
        }
        for pid, p in PRODUCTS.items()
    }


MAX_PREVIEW_PAGES = 20


def _render_page_thumbnails(fixed_bytes: bytes, out_name: str, original_lower: str,
                            max_side: int = None, pdf_zoom: float = None) -> list:
    """Render every page (image = 1 page, PDF = up to MAX_PREVIEW_PAGES) as a base64 PNG data URL."""
    if max_side is None:
        max_side = 1600 if _is_constrained_host() else 2800
    if pdf_zoom is None:
        pdf_zoom = 2.0 if _is_constrained_host() else 3.0

    pages = []
    if out_name.endswith(".pdf") or original_lower.endswith(".pdf"):
        doc = fitz.open(stream=fixed_bytes, filetype="pdf")
        count = min(doc.page_count, MAX_PREVIEW_PAGES)
        for i in range(count):
            pix = doc[i].get_pixmap(matrix=fitz.Matrix(pdf_zoom, pdf_zoom), alpha=False)
            pages.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        doc.close()
    else:
        img = Image.open(io.BytesIO(fixed_bytes))
        if img.mode != "RGB":
            img = img.convert("RGB")
        pages.append(img)

    encoded = []
    for img in pages:
        if max(img.width, img.height) > max_side:
            img.thumbnail((max_side, max_side), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=1)
        encoded.append("data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii"))
    return encoded


@app.post("/preview-pages")
async def preview_pages(
    file: UploadFile = File(...),
    product_id: str = Form(...),
    actions: str = Form("[]"),
    bleed_method: str = Form("mirror"),
    custom_width: float = Form(None),
    custom_height: float = Form(None),
    custom_bleed: float = Form(None),
):
    data = await file.read()
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(413, "File too large (max 500MB)")
    action_list = json.loads(actions)
    lower = file.filename.lower()

    try:
        custom_product = _resolve_custom_product(product_id, custom_width, custom_height, custom_bleed)
    except ValueError as e:
        raise HTTPException(400, str(e))

    # Local: use full-quality fix (vector PDF) then sharp thumbs. Vercel: light preview_mode.
    use_preview_mode = _is_constrained_host()

    if action_list:
        try:
            fixed_bytes, out_name, _ = apply_fixes(
                data, file.filename, product_id, action_list,
                custom_product=custom_product, bleed_method=bleed_method,
                preview_mode=use_preview_mode,
            )
        except ValueError as e:
            raise HTTPException(400, str(e))
        except MemoryError:
            raise HTTPException(
                413,
                "Preview too large to render on this server. Try a smaller export or lower custom dimensions.",
            )
        except Exception as e:
            raise HTTPException(500, f"Preview failed: {e}")
    else:
        fixed_bytes, out_name = data, file.filename

    pages = _render_page_thumbnails(fixed_bytes, out_name, lower)
    return {"pages": pages, "page_count": len(pages)}


@app.post("/preview-image")
async def preview_image(
    file: UploadFile = File(...),
    product_id: str = Form(...),
    actions: str = Form("[]"),
    bleed_method: str = Form("mirror"),
    custom_width: float = Form(None),
    custom_height: float = Form(None),
    custom_bleed: float = Form(None),
):
    data = await file.read()
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(413, "File too large (max 500MB)")
    action_list = json.loads(actions)
    lower = file.filename.lower()

    try:
        custom_product = _resolve_custom_product(product_id, custom_width, custom_height, custom_bleed)
    except ValueError as e:
        raise HTTPException(400, str(e))

    if action_list:
        try:
            fixed_bytes, out_name, _ = apply_fixes(
                data, file.filename, product_id, action_list,
                custom_product=custom_product, bleed_method=bleed_method,
                preview_mode=_is_constrained_host(),
            )
        except ValueError as e:
            raise HTTPException(400, str(e))
        except MemoryError:
            raise HTTPException(
                413,
                "Preview too large to render on this server. Try a smaller export or lower custom dimensions.",
            )
    else:
        fixed_bytes, out_name = data, file.filename

    if out_name.endswith(".pdf") or lower.endswith(".pdf"):
        doc = fitz.open(stream=fixed_bytes, filetype="pdf")
        pix = doc[0].get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        doc.close()
    else:
        img = Image.open(io.BytesIO(fixed_bytes))
        if img.mode not in ("RGB",):
            img = img.convert("RGB")

    if max(img.width, img.height) > 1600:
        img.thumbnail((1600, 1600), Image.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return StreamingResponse(buf, media_type="image/png",
                             headers={"Cache-Control": "no-store"})


@app.post("/preflight")
async def preflight(
    file: UploadFile = File(...),
    product_id: str = Form(...),
    custom_width: float = Form(None),
    custom_height: float = Form(None),
    custom_bleed: float = Form(None),
):
    data = await file.read()
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(413, "File too large (max 500MB)")
    try:
        custom_product = _resolve_custom_product(product_id, custom_width, custom_height, custom_bleed)
        report = run_preflight(data, file.filename, product_id, custom_product=custom_product)
    except ValueError as e:
        raise HTTPException(400, str(e))

    report_dict = report.to_dict()
    report_dict["customer_message"] = generate_customer_message(report_dict)
    return report_dict


@app.post("/fix")
async def fix(
    file: UploadFile = File(...),
    product_id: str = Form(...),
    actions: str = Form(...),   # JSON array, e.g. ["add_bleed","convert_cmyk"]
    bleed_method: str = Form("mirror"),
    custom_width: float = Form(None),
    custom_height: float = Form(None),
    custom_bleed: float = Form(None),
):
    data = await file.read()
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(413, "File too large (max 500MB)")
    try:
        action_list = json.loads(actions)
        custom_product = _resolve_custom_product(product_id, custom_width, custom_height, custom_bleed)
        fixed_bytes, out_name, applied = apply_fixes(
            data, file.filename, product_id, action_list,
            custom_product=custom_product, bleed_method=bleed_method,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except MemoryError:
        raise HTTPException(
            413,
            "File too large to process at full resolution on this server. "
            "Try exporting at a lower resolution, use a smaller physical size, "
            "or run locally for lossless downloads.",
        )

    media = "application/pdf" if out_name.endswith(".pdf") else (
        "image/tiff" if out_name.endswith(".tif") else "image/png")

    quality = "lossless" if _download_max_pixels() <= 0 else "capped"
    engine = "raster"
    clean_applied = []
    for a in applied:
        if isinstance(a, str) and a.startswith("engine:"):
            engine = a.split(":", 1)[1]
        else:
            clean_applied.append(a)
    return StreamingResponse(
        io.BytesIO(fixed_bytes),
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="{out_name}"',
            "X-Applied-Fixes": ",".join(clean_applied),
            "X-Print-Quality": quality,
            "X-Print-Engine": engine,
            "X-Output-Bytes": str(len(fixed_bytes)),
        },
    )
