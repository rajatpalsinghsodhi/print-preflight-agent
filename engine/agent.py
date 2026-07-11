"""
AI agent layer.
Takes the technical preflight report and generates a friendly,
plain-language response for the customer using Claude.

Falls back to template-based messaging if no API key is configured,
so the platform works even without the AI layer.
"""

import os
import json

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")

SYSTEM_PROMPT = """You are the file-check assistant for a print shop's website.
A customer just uploaded a file for printing. You receive a technical preflight
report in JSON. Your job:

1. Greet briefly and tell them the overall verdict in one sentence.
2. Explain each FAIL and WARNING in simple, non-technical language (no jargon
   like "DPI" without explaining it, no acronyms unexplained).
3. If issues are auto-fixable, tell them you can fix it automatically and what
   exactly you'll do.
4. If something is NOT auto-fixable, explain what they need to do.
5. Keep it short, warm, and confidence-inspiring. No bullet point walls.
6. End with a clear next step: "Apply fixes and continue" or "Your file is
   ready — continue to checkout" or "Please upload a revised file".

Never invent issues not in the report. Never promise perfect results on
upscaled low-resolution files — set honest expectations."""


def generate_customer_message(report_dict: dict) -> str:
    if ANTHROPIC_API_KEY:
        try:
            return _claude_message(report_dict)
        except Exception:
            pass
    return _template_message(report_dict)


def _claude_message(report_dict: dict) -> str:
    import urllib.request

    body = json.dumps({
        "model": "claude-haiku-4-5-20251001",
        "max_tokens": 600,
        "system": SYSTEM_PROMPT,
        "messages": [{
            "role": "user",
            "content": f"Preflight report:\n{json.dumps(report_dict, indent=2)}"
        }],
    }).encode()

    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read())
    return "".join(b.get("text", "") for b in data.get("content", []))


def _template_message(report_dict: dict) -> str:
    status = report_dict["status"]
    issues = report_dict["issues"]
    fails = [i for i in issues if i["severity"] == "fail"]
    warns = [i for i in issues if i["severity"] == "warning"]

    if status == "ready_to_print":
        return ("Great news — your file passed all our checks! Resolution, size, "
                "and formatting all look good. You're ready to continue to checkout.")

    lines = []
    if fails:
        lines.append(f"We found {len(fails)} issue(s) that need attention before printing:\n")
        for i in fails:
            lines.append(f"• {i['message']}")
    if warns:
        lines.append(f"\nAlso worth knowing:\n")
        for i in warns:
            lines.append(f"• {i['message']}")

    fixable = [i for i in fails + warns if i["auto_fixable"]]
    if fixable and len(fixable) == len(fails + warns):
        lines.append("\nGood news — we can fix all of this automatically. "
                     "Click \"Apply fixes\" and we'll prepare a print-ready "
                     "version for your review.")
    elif fixable:
        lines.append("\nWe can fix some of these automatically. The rest will "
                     "need an updated file from you.")
    else:
        lines.append("\nPlease upload a revised file addressing the above.")

    return "\n".join(lines)
