"""The document library: documents added once, read once, indexed once, then checked against any question.

Kept on this computer under VERIFIER_LIBRARY_DIR (default ~/.claim-verifier/library):
  library.yaml        one entry per document: id, file name, title, date, replaces, status
  files/<id><ext>     the file as it was added (PDF, Word, ...)
  text/<id>.txt       its text, read once when it was added

Document ids start with "lib-" so they never collide with a one-off check's documents in the shared index.
A check writes the chosen documents' text into its own run folder with a manifest.yaml, so every check can still
be re-run from the terminal exactly as it was.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import threading
from pathlib import Path

import yaml

from verifier.documents import read_text

STATUSES = ("reading", "indexing", "ready", "error")


def library_dir() -> Path:
    return Path(os.environ.get("VERIFIER_LIBRARY_DIR", Path.home() / ".claim-verifier" / "library"))


def _slug(stem: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")[:80].strip("-")
    return s or "doc-" + hashlib.sha256(stem.encode("utf-8")).hexdigest()[:8]


def _title_from(text: str, stem: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return stem


class Library:
    def __init__(self, root: Path | None = None):
        self.root = Path(root or library_dir())
        self._lock = threading.RLock()

    # ---- storage -------------------------------------------------------------------------------------------------
    @property
    def _index(self) -> Path:
        return self.root / "library.yaml"

    def _load(self) -> list[dict]:
        if not self._index.is_file():
            return []
        return (yaml.safe_load(self._index.read_text(encoding="utf-8")) or {}).get("documents", [])

    def _save(self, docs: list[dict]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self._index.with_suffix(".tmp")
        tmp.write_text(yaml.safe_dump({"documents": docs}, sort_keys=False, allow_unicode=True), encoding="utf-8")
        tmp.replace(self._index)

    def list(self) -> list[dict]:
        with self._lock:
            return [dict(d) for d in self._load()]

    def get(self, doc_id: str) -> dict | None:
        return next((d for d in self.list() if d["id"] == doc_id), None)

    def text(self, doc_id: str) -> str:
        return (self.root / "text" / f"{doc_id}.txt").read_text(encoding="utf-8")

    def _update(self, doc_id: str, **fields) -> dict:
        with self._lock:
            docs = self._load()
            for d in docs:
                if d["id"] == doc_id:
                    d.update(fields)
                    self._save(docs)
                    return dict(d)
            raise KeyError(doc_id)

    # ---- adding --------------------------------------------------------------------------------------------------
    def add(self, name: str, data: bytes, *, date: str | None = None, replaces: list[str] | None = None) -> dict:
        """Save the file and list it as "reading". A file with the same name replaces the earlier one (its date and
        replaces are kept unless new ones are given)."""
        with self._lock:
            docs = self._load()
            old = next((d for d in docs if d["file"].lower() == name.lower()), None)
            if old is not None:
                entry = old
                for ext_file in (self.root / "files").glob(f"{old['id']}.*"):
                    ext_file.unlink()
            else:
                base = "lib-" + _slug(Path(name).stem)
                taken = {d["id"] for d in docs}
                doc_id, n = base, 2
                while doc_id in taken:
                    doc_id, n = f"{base}-{n}", n + 1
                entry = {"id": doc_id, "file": name, "title": Path(name).stem, "date": None, "replaces": [],
                         "added": None}
                docs.append(entry)
            entry.update({"file": name, "status": "reading", "message": "", "passages": None,
                          "added": dt.datetime.now().isoformat(timespec="seconds"),
                          "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
            if date is not None:
                entry["date"] = date or None
            if replaces is not None:
                entry["replaces"] = list(replaces)
            (self.root / "files").mkdir(parents=True, exist_ok=True)
            (self.root / "files" / f"{entry['id']}{Path(name).suffix.lower()}").write_bytes(data)
            self._save(docs)
            return dict(entry)

    def read(self, doc_id: str) -> str:
        """Turn the saved file into text (raises DocumentError with a plain sentence)."""
        entry = self.get(doc_id)
        path = next((self.root / "files").glob(f"{doc_id}.*"))
        text = read_text(entry["file"], path.read_bytes())
        (self.root / "text").mkdir(parents=True, exist_ok=True)
        (self.root / "text" / f"{doc_id}.txt").write_text(text, encoding="utf-8")
        title = entry["title"]
        if title == Path(entry["file"]).stem:  # not edited by the person: use the document's own heading
            title = _title_from(text, Path(entry["file"]).stem)
        self._update(doc_id, title=title, chars=len(text))
        return text

    def set_status(self, doc_id: str, status: str, message: str = "", **fields) -> None:
        assert status in STATUSES
        self._update(doc_id, status=status, message=message, **fields)

    def edit(self, doc_id: str, *, title: str | None = None, date: str | None = None,
             replaces: list[str] | None = None) -> dict:
        fields: dict = {}
        if title is not None:
            fields["title"] = title.strip() or self.get(doc_id)["title"]
        if date is not None:
            fields["date"] = date or None
        if replaces is not None:
            fields["replaces"] = [r for r in replaces if r != doc_id]
        return self._update(doc_id, **fields)

    def remove(self, doc_id: str) -> None:
        with self._lock:
            docs = [d for d in self._load() if d["id"] != doc_id]
            for d in docs:
                if doc_id in d.get("replaces", []):
                    d["replaces"] = [r for r in d["replaces"] if r != doc_id]
            self._save(docs)
            for f in [*(self.root / "files").glob(f"{doc_id}.*"), self.root / "text" / f"{doc_id}.txt"]:
                if f.is_file():
                    f.unlink()

    # ---- checking ------------------------------------------------------------------------------------------------
    def write_run_folder(self, question: str, doc_ids: list[str], folder: Path) -> None:
        """The chosen documents as a run folder (text + manifest.yaml), the same shape the terminal reads."""
        chosen = [d for d in self.list() if d["id"] in set(doc_ids)]
        ids = {d["id"] for d in chosen}
        folder.mkdir(parents=True, exist_ok=False)
        entries = []
        for d in chosen:
            (folder / f"{d['id']}.txt").write_text(self.text(d["id"]), encoding="utf-8")
            e: dict = {"file": f"{d['id']}.txt", "title": d["title"], "original": d["file"]}
            if d.get("date"):
                e["date"] = str(d["date"])
            rep = [f"{r}.txt" for r in d.get("replaces", []) if r in ids]
            if rep:
                e["replaces"] = rep
            entries.append(e)
        (folder / "manifest.yaml").write_text(
            yaml.safe_dump({"question": question.strip(), "documents": entries}, sort_keys=False, allow_unicode=True),
            encoding="utf-8")
