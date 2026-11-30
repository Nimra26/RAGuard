"""Local web page for the Claim Verifier.

Usage: uv run python -m verifier.web            (then open http://127.0.0.1:8765)

Listens on 127.0.0.1 only. One check runs at a time (the document database is shared and the machine is small).
Each check is written to its own folder under VERIFIER_RUNS_DIR (default ~/.claim-verifier/runs) exactly as the
terminal version would read it (manifest.yaml + documents), then run with the same code; the person's questions are
answered in the page instead of the terminal.
"""
from __future__ import annotations

import verifier.appenv  # noqa: F401  - must run before any src import (see verifier/appenv.py)

import argparse
import asyncio
import base64
import binascii
import datetime as dt
import json
import os
import queue
import re
import shutil
import socket
import threading
import time
import uuid
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse
from urllib.request import urlopen

import yaml
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from verifier.__main__ import _Exit, _is_connection_error, _run
from verifier.config import VerifierSettings
from verifier.documents import MAX_BYTES, SUPPORTED, DocumentError
from verifier.library import Library
from verifier.store import build_store, ensure_schema, forget_document, index_documents, passage_count
from verifier.models import Report
from verifier.reasoner import normalize_backend
from verifier.report import report_view

PAGE = Path(__file__).with_name("webui") / "index.html"
STATIC = Path(__file__).with_name("webui") / "static"  # fonts, logo, header theme: copied from Ask the Workspace
EXAMPLE = Path(__file__).with_name("testsets") / "leave-policy"
MAX_DOCS = 30
MAX_DOC_BYTES = MAX_BYTES  # 25 MB per file
MAX_TOTAL_BYTES = 100 * 1024 * 1024
_EXTS = "|".join(sorted(e.lstrip(".") for e in SUPPORTED))
SAFE_NAME = re.compile(rf"^[A-Za-z0-9][A-Za-z0-9 ._()-]{{0,120}}\.({_EXTS})$", re.IGNORECASE)
ACTIVE = {"starting", "reading", "indexing", "checking", "waiting"}


class DocIn(BaseModel):
    name: str
    text: str | None = None  # .md / .txt / .csv as text
    data: str | None = None  # any other file, base64
    date: str | None = None
    replaces: list[str] = []


class RunIn(BaseModel):
    question: str
    documents: list[DocIn] = []  # a one-off check: the files themselves
    doc_ids: list[str] | None = None  # a library check: these library documents ([] or None with no documents: all)
    backend: str | None = None  # "local" (Ollama on this computer) or "claude"; None: VERIFIER_BACKEND


class AnswerIn(BaseModel):
    choice: str


class LibraryIn(BaseModel):
    name: str
    text: str | None = None
    data: str | None = None
    date: str | None = None
    replaces: list[str] | None = None


class LibraryEdit(BaseModel):
    title: str | None = None
    date: str | None = None
    replaces: list[str] | None = None


class _Cancelled(Exception):
    pass


@dataclass
class RunState:
    id: str
    folder: Path
    backend: str | None = None
    status: str = "starting"  # starting, reading, indexing, checking, waiting, done, failed, cancelled
    message: str = ""
    question: dict | None = None
    reasoning: str | None = None  # "qwen3.5:4b, on this computer (Ollama)"
    view: dict | None = None
    started: float = field(default_factory=time.time)
    answers: queue.Queue = field(default_factory=queue.Queue)

    def public(self) -> dict:
        return {"id": self.id, "backend": self.backend, "reasoning": self.reasoning, "status": self.status, "message": self.message, "question": self.question,
                "report": self.view, "elapsed": round(time.time() - self.started)}


def _runs_dir() -> Path:
    return Path(os.environ.get("VERIFIER_RUNS_DIR", Path.home() / ".claim-verifier" / "runs"))


def _validate(body: RunIn) -> None:
    def bad(msg: str):
        raise HTTPException(status_code=422, detail=msg)

    if body.backend is not None and body.backend not in ("local", "claude", "api"):
        bad("Choose where the reasoning runs: local or claude.")
    if not body.question.strip():
        bad("Type a question first.")
    if not body.documents:
        return  # a library check: checked against the library in start()
    if len(body.documents) > MAX_DOCS:
        bad(f"At most {MAX_DOCS} documents per check.")
    names = [d.name for d in body.documents]
    if len(set(n.lower() for n in names)) != len(names):
        bad("Two documents have the same file name.")
    stems = [Path(n).stem.lower() for n in names]
    if len(set(stems)) != len(stems):
        bad("Two documents have the same name with a different ending (.md / .txt). Rename one.")
    total = 0
    for d in body.documents:
        if not SAFE_NAME.match(d.name):
            bad(f"“{d.name}”: this file can't be checked. Use PDF, Word, Excel, PowerPoint, OpenDocument, RTF, "
                "Markdown, CSV or plain text, with a plain file name.")
        raw = _content(d)
        if raw is None:
            bad(f"“{d.name}” could not be uploaded. Add it again.")
        if not raw.strip():
            bad(f"“{d.name}” is empty.")
        if len(raw) > MAX_DOC_BYTES:
            bad(f"“{d.name}” is too large (limit {MAX_DOC_BYTES // 1048576} MB).")
        total += len(raw)
        if total > MAX_TOTAL_BYTES:
            bad(f"The documents add up to more than {MAX_TOTAL_BYTES // 1048576} MB. Check fewer at a time.")
        if d.date:
            try:
                dt.date.fromisoformat(d.date)
            except ValueError:
                bad(f"“{d.name}”: the date must look like 2025-03-01.")
        for r in d.replaces:
            if r not in names or r == d.name:
                bad(f"“{d.name}” replaces “{r}”, which is not another document in this check.")


def _content(d: DocIn) -> bytes | None:
    """The file's bytes: `text` as UTF-8, or `data` decoded from base64 (None when that is not valid base64)."""
    if d.data is not None:
        try:
            return base64.b64decode(d.data, validate=True)
        except (binascii.Error, ValueError):
            return None
    return (d.text or "").encode("utf-8")


def _write_folder(body: RunIn, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=False)
    docs = []
    for d in body.documents:
        (folder / d.name).write_bytes(_content(d))
        entry: dict = {"file": d.name}
        if d.date:
            entry["date"] = d.date
        if d.replaces:
            entry["replaces"] = list(d.replaces)
        docs.append(entry)
    manifest = {"question": body.question.strip(), "documents": docs}
    (folder / "manifest.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True),
                                          encoding="utf-8")


def _check_tcp(url: str, default_port: int) -> bool:
    u = urlparse(url.replace("+asyncpg", ""))
    try:
        with socket.create_connection((u.hostname or "localhost", u.port or default_port), timeout=1.5):
            return True
    except OSError:
        return False


def _health(settings: VerifierSettings) -> dict:
    db = _check_tcp(settings.database_url, 5432)
    model = False
    ollama = False
    try:
        with urlopen(settings.ollama_url.rstrip("/") + "/api/tags", timeout=2) as r:  # noqa: S310 - local URL
            ollama = True
            names = [m.get("name", "") for m in json.load(r).get("models", [])]
            model = any(n.split(":")[0] == settings.embed_model.split(":")[0] for n in names)
    except Exception:  # noqa: BLE001 - any failure means "not reachable"
        pass
    if settings.backend == "api":
        claude = bool(os.environ.get("ANTHROPIC_API_KEY"))
    else:
        claude = shutil.which("claude") is not None
    from verifier.reasoner import download_hint, local_model_ready, where_local

    local_ready = local_model_ready(settings.reasoning_url, settings.local_model)
    local = bool(local_ready)
    return {
        "default_backend": "local" if normalize_backend(settings.backend) == "local" else "claude",
        "local": {"ok": local, "model": settings.local_model, "where": where_local(settings.reasoning_url),
                  "help": (f"Could not reach Ollama at {settings.reasoning_url} (see README)." if local_ready is None
                           else download_hint(settings.reasoning_url, settings.local_model))},
        "database": {"ok": db, "help": "Start the document database (see README, Setup step 1)."},
        "search": {"ok": ollama and model,
                   "help": ("Start Ollama (see README, Setup step 2)." if not ollama
                            else f"Download the search model: docker exec claim-verifier-ollama ollama pull {settings.embed_model}")},
        "claude": {"ok": claude, "model": settings.model, "help": ("Set ANTHROPIC_API_KEY." if settings.backend == "api"
                                          else "Install Claude Code and sign in (run: claude).")},
    }


def create_app(*, reasoner_factory=None, store_factory=None) -> FastAPI:
    """`reasoner_factory` / `store_factory` are for tests; by default the real Claude and database are used."""
    app = FastAPI(title="Claim Verifier", docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    runs: dict[str, RunState] = {}
    library = Library()
    lock = threading.Lock()

    def worker(state: RunState) -> None:
        def say(line: str) -> None:
            if line.startswith("Reading"):
                state.status = "reading"
            elif line.startswith("Indexing"):
                state.status = "indexing"
            elif line.startswith("Checking"):
                state.status = "checking"
            elif line.startswith("Reasoning with"):
                state.reasoning = line.removeprefix("Reasoning with ")
            elif not line.startswith("Report written"):
                state.message = line

        def ask(question: dict) -> str:
            state.question = dict(question)
            state.status = "waiting"
            choice = state.answers.get()
            if choice is None:
                raise _Cancelled()
            state.question = None
            state.status = "checking"
            return choice

        args = SimpleNamespace(folder=str(state.folder), answers=None, unattended=False, backend=state.backend)
        reasoner = reasoner_factory() if reasoner_factory else None
        store = store_factory() if store_factory else None
        try:
            code = asyncio.run(_run(args, reasoner, store, None, ask=ask, say=say))
            report = Report.model_validate_json((state.folder / "report.json").read_text(encoding="utf-8"))
            state.view = report_view(report)
            state.status = "done" if code == 0 else "failed"
            if code != 0:
                state.message = "The check could not be completed. The report lists what failed."
        except _Cancelled:
            state.status, state.message = "cancelled", "Check stopped."
        except _Exit as e:
            state.status, state.message = "failed", e.message
        except Exception as e:  # noqa: BLE001 - shown to the person in plain words
            state.status = "failed"
            state.message = ("Could not reach a required service. Check that the database and search model are running."
                             if _is_connection_error(e) else f"Something went wrong: {type(e).__name__}: {e}")
        finally:
            state.question = None

    @app.get("/", response_class=HTMLResponse)
    def page():
        return PAGE.read_text(encoding="utf-8")

    @app.get("/api/health")
    def health():
        return _health(VerifierSettings())

    @app.get("/api/example")
    def example():
        manifest = yaml.safe_load((EXAMPLE / "manifest.yaml").read_text(encoding="utf-8"))
        return {"question": manifest["question"], "documents": [
            {"name": d["file"], "text": (EXAMPLE / d["file"]).read_text(encoding="utf-8"),
             "date": str(d["date"]) if d.get("date") else None, "replaces": d.get("replaces", [])}
            for d in manifest["documents"]]}

    @app.post("/api/runs")
    def start(body: RunIn):
        _validate(body)
        with lock:
            if any(r.status in ACTIVE for r in runs.values()):
                raise HTTPException(status_code=409, detail="Another check is still running. Wait for it or stop it.")
            run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
            state = RunState(id=run_id, folder=_runs_dir() / run_id, backend=body.backend)
            if body.documents:
                _write_folder(body, state.folder)
            else:
                docs = library.list()
                wanted = set(body.doc_ids or [d["id"] for d in docs])
                unknown = wanted - {d["id"] for d in docs}
                if unknown:
                    raise HTTPException(status_code=422, detail="Some chosen documents are no longer in the library.")
                chosen = [d for d in docs if d["id"] in wanted]
                if not chosen:
                    raise HTTPException(status_code=422, detail="Add at least one document to the library first (Documents page).")
                waiting = [d["title"] for d in chosen if d.get("status") != "ready"]
                if waiting:
                    raise HTTPException(status_code=409, detail="Still being read or indexed, or could not be read: "
                                        + ", ".join(waiting) + ". Wait for them, or untick them.")
                if len(chosen) > MAX_DOCS:
                    raise HTTPException(status_code=422, detail=f"At most {MAX_DOCS} documents per check.")
                library.write_run_folder(body.question, [d["id"] for d in chosen], state.folder)
            runs[run_id] = state
        threading.Thread(target=worker, args=(state,), daemon=True, name=f"check-{run_id}").start()
        return state.public()

    def _get(run_id: str) -> RunState:
        state = runs.get(run_id)
        if state is None:
            state = _past(run_id)  # a check from before the page was restarted
        if state is None:
            raise HTTPException(status_code=404, detail="No such check.")
        return state

    def _past(run_id: str) -> RunState | None:
        if not re.fullmatch(r"[0-9A-Za-z-]{1,64}", run_id):
            return None
        folder = _runs_dir() / run_id
        try:
            report = Report.model_validate_json((folder / "report.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        state = RunState(id=run_id, folder=folder, status="done" if report.completed else "failed")
        state.view = report_view(report)
        state.reasoning = report.checked_with
        return state

    @app.get("/api/runs")
    def past_runs():
        """Finished checks, newest first: what was asked, when, and how it came out."""
        out = []
        root = _runs_dir()
        for folder in sorted(root.glob("*/report.json"), reverse=True)[:100] if root.is_dir() else []:
            try:
                report = Report.model_validate_json(folder.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            run_id = folder.parent.name
            out.append({"id": run_id, "question": report.question, "status": report.answer.status,
                        "caveat": bool(report.answer.caveat), "documents": len(report.documents),
                        "when": dt.datetime.fromtimestamp(folder.stat().st_mtime).isoformat(timespec="minutes")})
        return out

    # ---- the library -----------------------------------------------------------------------------------------
    jobs: queue.Queue = queue.Queue()

    def indexer() -> None:
        """One document at a time: read it, then make it searchable. Runs for the life of the page."""
        while True:
            doc_id = jobs.get()
            try:
                library.set_status(doc_id, "reading")
                try:
                    text = library.read(doc_id)
                except DocumentError as e:
                    library.set_status(doc_id, "error", str(e).split(": ", 1)[-1])
                    continue
                library.set_status(doc_id, "indexing")
                entry = library.get(doc_id)
                passages = asyncio.run(_index_one(doc_id, text, entry["title"]))
                library.set_status(doc_id, "ready", passages=passages)
            except KeyError:
                pass  # removed while waiting
            except Exception as e:  # noqa: BLE001 - shown on the document's row
                msg = ("Could not reach the database or the search model. Start them, then add the file again."
                       if _is_connection_error(e) else f"Could not index it: {type(e).__name__}")
                try:
                    library.set_status(doc_id, "error", msg)
                except KeyError:
                    pass

    async def _with_store(fn):
        settings = VerifierSettings()
        if store_factory:
            return await fn(store_factory(), None)
        from sqlalchemy.ext.asyncio import create_async_engine
        from src.infrastructure.vector_db.pgvector_store import PgVectorStore

        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        store = build_store(settings, vector_store=PgVectorStore(database_url=settings.database_url, engine=engine))
        try:
            await ensure_schema(engine)
            return await fn(store, engine)
        finally:
            from verifier.__main__ import _close_embeddings

            await _close_embeddings(store)
            await engine.dispose()

    async def _index_one(doc_id: str, text: str, title: str) -> int | None:
        async def go(store, engine):
            await index_documents(store, {doc_id: text}, {doc_id: title}, engine=engine)
            return await passage_count(engine, doc_id) if engine is not None else None
        return await _with_store(go)

    threading.Thread(target=indexer, daemon=True, name="library-indexer").start()
    for d in library.list():  # finish anything the last page left half done
        if d.get("status") in ("reading", "indexing"):
            jobs.put(d["id"])

    @app.get("/api/library")
    def library_list():
        return library.list()

    @app.post("/api/library")
    def library_add(body: LibraryIn):
        def bad(msg: str):
            raise HTTPException(status_code=422, detail=msg)

        if not SAFE_NAME.match(body.name):
            bad(f"“{body.name}”: this file can't be added. Use PDF, Word, Excel, PowerPoint, OpenDocument, RTF, "
                "Markdown, CSV or plain text, with a plain file name.")
        raw = _content(DocIn(name=body.name, text=body.text, data=body.data))
        if raw is None:
            bad(f"“{body.name}” could not be uploaded. Add it again.")
        if not raw.strip():
            bad(f"“{body.name}” is empty.")
        if len(raw) > MAX_DOC_BYTES:
            bad(f"“{body.name}” is too large (limit {MAX_DOC_BYTES // 1048576} MB).")
        if body.date:
            try:
                dt.date.fromisoformat(body.date)
            except ValueError:
                bad("The date must look like 2025-03-01.")
        entry = library.add(body.name, raw, date=body.date, replaces=body.replaces)
        jobs.put(entry["id"])
        return entry

    @app.patch("/api/library/{doc_id}")
    def library_edit(doc_id: str, body: LibraryEdit):
        if library.get(doc_id) is None:
            raise HTTPException(status_code=404, detail="No such document.")
        if body.date:
            try:
                dt.date.fromisoformat(body.date)
            except ValueError:
                raise HTTPException(status_code=422, detail="The date must look like 2025-03-01.")
        ids = {d["id"] for d in library.list()}
        if body.replaces and any(r not in ids for r in body.replaces):
            raise HTTPException(status_code=422, detail="It can only replace documents in the library.")
        return library.edit(doc_id, title=body.title, date=body.date, replaces=body.replaces)

    @app.delete("/api/library/{doc_id}")
    def library_remove(doc_id: str):
        if library.get(doc_id) is None:
            raise HTTPException(status_code=404, detail="No such document.")
        library.remove(doc_id)

        async def go(store, engine):
            await forget_document(store, doc_id, engine=engine)
        try:
            asyncio.run(_with_store(go))
        except Exception:  # noqa: BLE001 - the file is gone from the library either way; its passages are unused
            pass
        return {"ok": True}

    @app.post("/api/library/example")
    def library_example():
        """The five leave-policy example documents, with their dates and what they replace."""
        manifest = yaml.safe_load((EXAMPLE / "manifest.yaml").read_text(encoding="utf-8"))
        added = {}
        for d in manifest["documents"]:
            entry = library.add(d["file"], (EXAMPLE / d["file"]).read_bytes(),
                                date=str(d["date"]) if d.get("date") else None)
            added[d["file"]] = entry["id"]
        for d in manifest["documents"]:
            if d.get("replaces"):
                library.edit(added[d["file"]], replaces=[added[r] for r in d["replaces"]])
        for doc_id in added.values():
            jobs.put(doc_id)
        return {"question": manifest["question"], "ids": list(added.values())}

    @app.get("/api/runs/{run_id}")
    def status(run_id: str):
        return _get(run_id).public()

    @app.post("/api/runs/{run_id}/answer")
    def answer(run_id: str, body: AnswerIn):
        state = _get(run_id)
        q = state.question
        if state.status != "waiting" or q is None:
            raise HTTPException(status_code=409, detail="The check is not waiting for an answer.")
        if body.choice not in q["choices"]:
            raise HTTPException(status_code=422, detail="Pick one of the offered choices.")
        state.answers.put(body.choice)
        return {"ok": True}

    @app.post("/api/runs/{run_id}/cancel")
    def cancel(run_id: str):
        state = _get(run_id)
        if state.status == "waiting":
            state.answers.put(None)
            return {"ok": True}
        raise HTTPException(status_code=409, detail="A check can be stopped only while it waits for your answer.")

    @app.get("/api/runs/{run_id}/report.{ext}")
    def download(run_id: str, ext: str):
        state = _get(run_id)
        if ext not in ("md", "json") or not (state.folder / f"report.{ext}").is_file():
            raise HTTPException(status_code=404, detail="No report yet.")
        return FileResponse(state.folder / f"report.{ext}", filename=f"claim-report-{run_id}.{ext}")

    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(prog="verifier.web", description="Open the Claim Verifier in your browser.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.port}"
    print(f"Claim Verifier is open at {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
