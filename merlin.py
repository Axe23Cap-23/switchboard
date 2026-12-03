"""
Merlin — a voice assistant that answers questions about your numbers.

How it works:
  1. Your reports (CSV / Excel exports, e.g. from Raptor One) live in the
     MERLIN_DATA_DIR folder (default: ./merlin_data). You can also upload
     them from the Merlin page, or point MERLIN_SHEET_URLS at Google Sheets
     published as CSV.
  2. Every question loads all of those numbers and sends them to Claude
     with your question.
  3. Claude answers in a short, spoken-style reply that the Merlin page
     reads aloud.

The voice part (wake word "Hey Merlin", speech-to-text, text-to-speech)
runs in the browser — see merlin.html.
"""
import base64
import csv
import io
import os
import time
from pathlib import Path

import anthropic
import httpx
from fastapi import APIRouter, Form, Header, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel

DATA_DIR = Path(os.environ.get("MERLIN_DATA_DIR", "merlin_data"))
SHEET_URLS = [u.strip() for u in os.environ.get("MERLIN_SHEET_URLS", "").split(",") if u.strip()]
PASSCODE = os.environ.get("MERLIN_PASSCODE", "")
MODEL = os.environ.get("MERLIN_MODEL", "claude-opus-5-5")
ALLOWED_EXT = {".csv", ".tsv", ".txt", ".xlsx", ".xlsm", ".pdf"}
MAX_HISTORY_TURNS = 6  # remember the last few questions so follow-ups work

SYSTEM_PROMPT = """You are Merlin, a voice assistant that answers questions about the user's business numbers.

Your answers are read aloud by a text-to-speech voice, so:
- Lead with the answer in the first sentence. Keep it to one to three short sentences unless the user asks for detail.
- No markdown, bullet points, tables, or emoji. Write numbers the way a person would say them ("about 12.4 thousand dollars", "up 3 percent versus last year").
- Round sensibly for speech, but keep exact figures when the user asks for them.

Questions come from speech-to-text, so words may be misheard (for example "cells" for "sales", "mens" for "men's", wrong department or store names). Read the question as the closest thing that makes sense for this data rather than answering it literally.

Use only the data below. If the data doesn't contain the answer, say so plainly and say which report would have it. Never invent a number. If a question is ambiguous (which week, which department), give the most likely reading and say which one you used. When you do math (totals, differences, percent change), do it carefully from the rows.

Each report is shown with its file name and when it was last updated."""

_client: anthropic.AsyncAnthropic | None = None
_histories: dict[str, list[dict]] = {}


def client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic()
    return _client


# ---------------------------------------------------------------------------
# Loading the numbers
# ---------------------------------------------------------------------------
def _xlsx_to_text(path: Path) -> str:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    parts = []
    for ws in wb.worksheets:
        buf = io.StringIO()
        writer = csv.writer(buf)
        for row in ws.iter_rows(values_only=True):
            if row is None or all(v is None for v in row):
                continue
            writer.writerow(["" if v is None else v for v in row])
        text = buf.getvalue().strip()
        if text:
            parts.append(f"[sheet: {ws.title}]\n{text}")
    wb.close()
    return "\n\n".join(parts)


def _file_to_text(path: Path) -> str:
    if path.suffix.lower() in {".xlsx", ".xlsm"}:
        return _xlsx_to_text(path)
    return path.read_text(encoding="utf-8", errors="replace").strip()


def list_reports() -> list[dict]:
    if not DATA_DIR.exists():
        return []
    out = []
    for p in sorted(DATA_DIR.iterdir()):
        if p.is_file() and p.suffix.lower() in ALLOWED_EXT:
            st = p.stat()
            out.append({"name": p.name, "bytes": st.st_size, "updated": st.st_mtime})
    return out


async def load_all_numbers() -> str:
    blocks = []
    for r in list_reports():
        if r["name"].lower().endswith(".pdf"):
            continue  # PDFs go to Claude as documents; see pdf_documents()
        path = DATA_DIR / r["name"]
        updated = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["updated"]))
        try:
            body = _file_to_text(path)
        except Exception as e:  # a broken file shouldn't take Merlin down
            body = f"(could not read this file: {e})"
        blocks.append(f'<report name="{r["name"]}" updated="{updated}">\n{body}\n</report>')

    if SHEET_URLS:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as http:
            for i, url in enumerate(SHEET_URLS, 1):
                try:
                    resp = await http.get(url)
                    resp.raise_for_status()
                    body = resp.text.strip()
                except Exception as e:
                    body = f"(could not fetch this sheet: {e})"
                blocks.append(f'<report name="google_sheet_{i}" updated="live">\n{body}\n</report>')

    return "\n\n".join(blocks)


def pdf_documents() -> list[dict]:
    """PDF reports (e.g. Qlik KPI exports) sent as document blocks, so Claude reads the tables as laid out."""
    docs = []
    for r in list_reports():
        if not r["name"].lower().endswith(".pdf"):
            continue
        data = base64.standard_b64encode((DATA_DIR / r["name"]).read_bytes()).decode()
        updated = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["updated"]))
        docs.append({
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": data},
            "title": f'{r["name"]} (updated {updated})',
        })
    return docs


# ---------------------------------------------------------------------------
# Asking Claude
# ---------------------------------------------------------------------------
async def ask(question: str, session_id: str = "default") -> str:
    numbers = await load_all_numbers()
    docs = pdf_documents()
    if not numbers and not docs:
        return (
            "I don't have any numbers yet. Upload a report on the Merlin page, "
            "or add CSV or Excel exports to the merlin data folder."
        )

    history = _histories.setdefault(session_id, [])
    messages = history + [{"role": "user", "content": question}]
    if docs:
        # The PDFs are the same on every question: put them first and cache them.
        docs[-1]["cache_control"] = {"type": "ephemeral"}
        messages = [
            {"role": "user", "content": docs + [{"type": "text", "text": "These are my PDF reports."}]},
            {"role": "assistant", "content": "Got them. What would you like to know?"},
        ] + messages

    response = await client().beta.messages.create(
        model=MODEL,
        max_tokens=2000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "low"},  # quick answers for a voice assistant
        system=[
            {"type": "text", "text": SYSTEM_PROMPT},
            # The reports are the big, stable part of every request — cache them
            # so repeat questions are faster and cheaper.
            {"type": "text", "text": numbers or "(No spreadsheet reports; see the PDF reports.)",
             "cache_control": {"type": "ephemeral"}},
        ],
        messages=messages,
    )

    if response.stop_reason == "refusal":
        return "Sorry, I can't answer that one."
    answer = "".join(b.text for b in response.content if b.type == "text").strip()
    if not answer:
        answer = "Sorry, I didn't come up with an answer. Try asking another way."

    history.extend([{"role": "user", "content": question}, {"role": "assistant", "content": answer}])
    del history[: max(0, len(history) - MAX_HISTORY_TURNS * 2)]
    return answer


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------
router = APIRouter()


def _check(passcode: str | None):
    if PASSCODE and passcode != PASSCODE:
        raise HTTPException(401, "Wrong or missing Merlin passcode.")


class Question(BaseModel):
    question: str
    session_id: str = "default"


@router.get("/merlin", response_class=HTMLResponse)
async def merlin_page():
    return (Path(__file__).parent / "merlin.html").read_text()


async def _answer(question: str, session_id: str) -> str:
    try:
        return await ask(question, session_id)
    except anthropic.AuthenticationError:
        return "My Claude API key isn't working. Check ANTHROPIC_API_KEY on the server."
    except anthropic.RateLimitError:
        return "I'm being rate limited right now. Try again in a moment."
    except anthropic.APIConnectionError:
        return "I can't reach Claude right now. Check the server's internet connection."
    except anthropic.APIStatusError as e:
        print(f"MERLIN API ERROR {e.status_code}: {e.message}", flush=True)
        return "Something went wrong talking to Claude. Check the server logs."


@router.post("/merlin/ask")
async def merlin_ask(q: Question, x_merlin_passcode: str | None = Header(default=None)):
    _check(x_merlin_passcode)
    if not q.question.strip():
        raise HTTPException(400, "Empty question.")
    return {"answer": await _answer(q.question.strip(), q.session_id)}


@router.post("/merlin/voice", response_class=PlainTextResponse)
async def merlin_voice(question: str = Form(""), x_merlin_passcode: str | None = Header(default=None)):
    """For the iPhone Merlin shortcut (Back Tap / Action Button): form field in, plain text out."""
    if PASSCODE and x_merlin_passcode != PASSCODE:
        return PlainTextResponse("Merlin's passcode is missing or wrong in your shortcut.", status_code=401)
    if not question.strip():
        return "I didn't catch a question."
    return await _answer(question.strip(), "voice")


@router.post("/merlin/reset")
async def merlin_reset(q: Question, x_merlin_passcode: str | None = Header(default=None)):
    _check(x_merlin_passcode)
    _histories.pop(q.session_id, None)
    return {"ok": True}


@router.get("/merlin/reports")
async def merlin_reports(x_merlin_passcode: str | None = Header(default=None)):
    _check(x_merlin_passcode)
    return {"reports": list_reports(), "sheets": len(SHEET_URLS)}


@router.post("/merlin/upload")
async def merlin_upload(file: UploadFile, x_merlin_passcode: str | None = Header(default=None)):
    _check(x_merlin_passcode)
    name = Path(file.filename or "").name
    if Path(name).suffix.lower() not in ALLOWED_EXT:
        raise HTTPException(400, f"Merlin reads {', '.join(sorted(ALLOWED_EXT))} files.")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / name).write_bytes(await file.read())
    return {"ok": True, "name": name}


@router.delete("/merlin/reports/{name}")
async def merlin_delete(name: str, x_merlin_passcode: str | None = Header(default=None)):
    _check(x_merlin_passcode)
    path = DATA_DIR / Path(name).name
    if not path.is_file():
        raise HTTPException(404, "No such report.")
    path.unlink()
    return {"ok": True}
