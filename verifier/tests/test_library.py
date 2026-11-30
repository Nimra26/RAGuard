"""The document library: add once, check many times (as in Ask the Workspace)."""
import time

import pytest
from fastapi.testclient import TestClient

from verifier import web
from verifier.library import Library
from verifier.store import text_sha
from verifier.tests.test_cli import make_store
from verifier.tests.test_graph import CLAIMS, TEXTS, fake

QUESTION = "How many days of annual leave does a full-time employee get?"


def lib_fake():
    """The scripted model, keyed by the library's document ids."""
    ids = {"old": "lib-old", "new": "lib-new", "faq": "lib-faq"}
    claims = {ids[k]: v for k, v in CLAIMS.items()}

    def judge(claim, passages):
        from verifier.models import Judgment, Stance
        rival = {"lib-old#1": "lib-new", "lib-new#1": "lib-old"}.get(claim.id)
        return Judgment(stances=[Stance(passage_id=p.id, stance="contradicts" if p.doc_id == rival else "unrelated")
                                 for p in passages], states_claim=True, confidence="high", reason="scripted")
    return fake(extract_claims=claims, judge=judge, doc_facts={},
                group_claims={"lib-old#1": "annual leave days", "lib-new#1": "annual leave days"})


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("VERIFIER_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("VERIFIER_LIBRARY_DIR", str(tmp_path / "library"))
    return TestClient(web.create_app(reasoner_factory=lib_fake, store_factory=make_store))


def wait(cond, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def add(client, name, text, **kw):
    r = client.post("/api/library", json={"name": name, "text": text, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def ready(client):
    docs = client.get("/api/library").json()
    return docs if docs and all(d["status"] in ("ready", "error") for d in docs) else None


def test_add_once_then_ask_without_attaching(client):
    old = add(client, "old.md", TEXTS["old"], date="2023-01-15")
    new = add(client, "new.md", TEXTS["new"], date="2025-03-01")
    add(client, "faq.md", TEXTS["faq"])
    assert old["id"] == "lib-old" and old["status"] == "reading"
    docs = wait(lambda: ready(client))
    assert all(d["status"] == "ready" for d in docs)
    assert {d["title"] for d in docs} == {"Leave Policy 2023", "Leave Policy 2025", "HR FAQ"}  # from the "# " line
    assert client.patch(f"/api/library/{new['id']}", json={"replaces": [old["id"]]}).status_code == 200

    for _ in range(2):  # two questions, no documents attached
        r = client.post("/api/runs", json={"question": QUESTION, "doc_ids": None})
        assert r.status_code == 200, r.text
        s = wait(lambda: (x := client.get(f"/api/runs/{r.json()['id']}").json())["status"] in ("done", "failed") and x)
        assert s["status"] == "done", s
        labels = {c["text"]: c["label"] for c in s["report"]["claims"]}
        assert labels["Full-time employees get 20 days of annual leave."] == "outdated"

    past = client.get("/api/runs").json()
    assert len(past) == 2 and past[0]["question"] == QUESTION and past[0]["documents"] == 3


def test_check_only_the_ticked_documents(client):
    add(client, "old.md", TEXTS["old"]); add(client, "faq.md", TEXTS["faq"])
    wait(lambda: ready(client))
    r = client.post("/api/runs", json={"question": QUESTION, "doc_ids": ["lib-faq"]})
    s = wait(lambda: (x := client.get(f"/api/runs/{r.json()['id']}").json())["status"] in ("done", "failed") and x)
    assert [d["title"] for d in s["report"]["documents"]] == ["HR FAQ"]


def test_refuses_documents_not_ready_or_unknown(client):
    assert client.post("/api/runs", json={"question": QUESTION, "doc_ids": None}).status_code == 422  # empty library
    r = client.post("/api/library", json={"name": "broken.docx", "data": "bm90IGEgd29yZCBmaWxl"})
    assert r.status_code == 200
    docs = wait(lambda: ready(client))
    assert docs[0]["status"] == "error" and docs[0]["message"]
    assert client.post("/api/runs", json={"question": QUESTION, "doc_ids": ["lib-broken"]}).status_code == 409
    assert client.post("/api/runs", json={"question": QUESTION, "doc_ids": ["lib-nope"]}).status_code == 422


def test_same_name_replaces_the_copy_and_remove(client):
    a = add(client, "faq.md", TEXTS["faq"], date="2024-01-01")
    wait(lambda: ready(client))
    b = add(client, "faq.md", TEXTS["faq"] + "\n\nNew line.")
    assert b["id"] == a["id"] and b["date"] == "2024-01-01"
    assert len(client.get("/api/library").json()) == 1
    assert client.delete(f"/api/library/{a['id']}").status_code == 200
    assert client.get("/api/library").json() == []
    assert client.delete(f"/api/library/{a['id']}").status_code == 404


def test_example_adds_five_documents_with_their_links(client):
    ex = client.post("/api/library/example").json()
    assert ex["question"] and len(ex["ids"]) == 5
    docs = {d["file"]: d for d in client.get("/api/library").json()}
    assert docs["leave-policy-2025.md"]["replaces"] == [docs["leave-policy-2023.md"]["id"]]
    assert docs["leave-policy-2023.md"]["date"] == "2023-01-15"


def test_bad_edits_are_refused(client):
    a = add(client, "faq.md", TEXTS["faq"])
    assert client.patch(f"/api/library/{a['id']}", json={"date": "March"}).status_code == 422
    assert client.patch(f"/api/library/{a['id']}", json={"replaces": ["lib-ghost"]}).status_code == 422
    assert client.post("/api/library", json={"name": "x.exe", "data": "TVo="}).status_code == 422


def test_run_folder_keeps_titles_dates_and_only_chosen_replaces(tmp_path):
    lib = Library(tmp_path / "lib")
    o = lib.add("old.md", TEXTS["old"].encode(), date="2023-01-15")
    n = lib.add("new.md", TEXTS["new"].encode(), replaces=[o["id"]])
    lib.read(o["id"]); lib.read(n["id"])
    lib.write_run_folder("q", [n["id"]], tmp_path / "run")
    m = (tmp_path / "run" / "manifest.yaml").read_text()
    assert "Leave Policy 2025" in m and "replaces" not in m  # old was not chosen
    lib.write_run_folder("q", [n["id"], o["id"]], tmp_path / "run2")
    assert "replaces:\n  - lib-old.txt" in (tmp_path / "run2" / "manifest.yaml").read_text()


def test_unchanged_text_has_the_same_fingerprint():
    assert text_sha("a", "T") == text_sha("a", "T") != text_sha("a", "T2") != text_sha("b", "T")
