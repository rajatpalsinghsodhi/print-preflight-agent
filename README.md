# Print Preflight Agent

AI-powered file checking for print websites. Customer uploads a file, the agent
inspects it against print specifications, explains issues in plain language,
and auto-fixes what it can.

## What it checks

| Check | Files | Auto-fix |
|---|---|---|
| Resolution (effective DPI at print size) | Images, PDF embedded images | ✅ Lanczos upscale |
| Color mode (RGB vs CMYK) | Images | ✅ CMYK conversion |
| Bleed (missing bleed area) | Images, PDFs | ✅ Mirror-edge extension |
| Dimensions (wrong size/proportions) | Images, PDFs | ✅ Resize + center with bleed |
| Font embedding | PDFs | ✅ Flatten (rasterize at 300 DPI) |
| Page count | PDFs | ⚠️ Warns only |

## Architecture

```
engine/products.py    Product catalog (sizes, bleed, DPI requirements)
engine/preflight.py   Inspection engine — produces structured reports
engine/fixes.py       Auto-fix engine — upscale, bleed, resize, CMYK, flatten
engine/agent.py       AI layer — Claude converts report to friendly message
                      (falls back to templates if no API key)
backend/server.py     FastAPI server — products, preflight, fix, preview
```

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-...   # optional, enables AI messages
python serve.py
# open http://127.0.0.1:8000
```

The UI calls the API on the **same origin** (no hardcoded localhost), so it works after you publish to Vercel/Render/Fly without extra config. To point the UI at a separate API host, open `/?api=https://your-api.example.com`.

## Upload size

App limit is **500MB** (UI + `MAX_FILE_SIZE` in `backend/server.py`).

| Host | Large uploads | Truly free (no card / $0) |
|---|---|---|
| **Vercel Hobby** | No — ~4.5MB body limit | Yes — live now |
| **Render Free** | Yes in theory | Often still asks for a card |
| **Hugging Face Docker Spaces** | Would work | **Paid** now (Docker/Gradio) |
| **Koyeb** | Yes | **Paid** for new accounts (Pro ~$29/mo + compute) |

There is currently **no reliable free host** that accepts big print uploads without a card. Pick one:

1. **Live + free:** keep [Vercel](https://print-preflight-agent.vercel.app) for files under ~4.5MB  
2. **Live + large files:** pay for a small always-on host (Render Starter ~$7/mo, or Koyeb Pro)  
3. **Large files + $0:** run `python3 serve.py` on your machine

## Deploy (Vercel — free Hobby, small files only)

Live: https://print-preflight-agent.vercel.app

```bash
npx vercel build --yes --prod
npx vercel deploy --prebuilt --prod --yes
```

Optional env: `ANTHROPIC_API_KEY`.

## Deploy (Koyeb — paid for new accounts)

If you already have Koyeb access:

1. New Service → GitHub → `rajatpalsinghsodhi/print-preflight-agent`
2. Builder: **Dockerfile**
3. Exposed port: **8000** (HTTP) — **not 7860** (7860 was Hugging Face only)
4. Env: `PORT=8000` (Koyeb usually sets this from the exposed port)
5. Deploy → use the `*.koyeb.app` URL

## Deploy (Render — Free may still demand a card)

[Deploy to Render](https://render.com/deploy?repo=https://github.com/rajatpalsinghsodhi/print-preflight-agent)

If Free is selected and it still asks for a card, use a paid Starter instance or skip Render.

```bash
docker build -t print-preflight-agent .
docker run -p 8000:8000 -e ANTHROPIC_API_KEY=sk-... print-preflight-agent
```

## API

**GET /products** — list products and specs

**POST /preflight** — multipart form: `file` + `product_id`
Returns JSON report + `customer_message` ready to display in your widget.

**POST /fix** — multipart form: `file` + `product_id` + `actions` (JSON array)
Returns the fixed file as a download. Actions come from the report's
`fix_action` fields, e.g. `["add_bleed","upscale","convert_cmyk"]`.

## Frontend flow

```
Customer picks product → uploads file
        ↓
POST /preflight
        ↓
Show customer_message + issue list
        ↓
All fixable? → "Apply fixes" button → POST /fix
        ↓
Show preview of fixed file → customer approves
        ↓
Stripe checkout → order to vendor
```

## Adding products

Edit `engine/products.py`. Each product needs: width, height (trim size in
inches), bleed per side, minimum DPI, safe margin.

## Honest limitations (v1)

- PDF fixing rasterizes the file at 300 DPI. Vector stays sharp enough for
  small-format products, but for large-format vector jobs route to manual review.
- Upscaling low-res files improves them but cannot invent detail. The AI
  message sets this expectation with the customer honestly.
- CMYK conversion uses a generic profile. For color-critical jobs, add ICC
  profiles from your print vendor (Pillow supports `ImageCms`).
- No spot-color / Pantone detection yet.
- Safe-margin content detection (text too close to trim) is not implemented —
  candidate for v2 using text-block coordinates from PyMuPDF.

## Deployment notes

Railway/Render: deploy as a Docker/Python service, set `ANTHROPIC_API_KEY`.
App file size limit is **500MB**. Vercel Hobby cannot accept that body size —
use Render (or similar Docker host) for large uploads. Restrict CORS
`allow_origins` to your shop domain in production.
