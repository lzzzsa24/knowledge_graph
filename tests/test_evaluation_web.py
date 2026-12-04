from hashlib import sha256
from pathlib import Path
from urllib.parse import urldefrag

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from scripts.publish_legacy_evaluations import publish
from web.evaluations import Archive, build_router


RUN = "/api/evaluations/runs/sample"


@pytest.fixture
def archived_run(tmp_path: Path):
    sources = tmp_path / "snapshots" / "sample"
    sources.mkdir(parents=True)
    pdf = sources / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    digest = sha256(pdf.read_bytes()).hexdigest()
    reference = {"doc_id": "doc", "pdf_page": 2, "anchor": "Fig. 1"}
    good = {"status": "answered", "text": "42 [S1]", "elapsed_seconds": 2,
            "review": {"content": "complete", "citation_support": "supported"},
            "citations": [{"doc_id": "doc", "pdf_page": 2, "label": "S1"}]}
    questions = [
        {"id": "q1", "prompt": "图里的读数？", "category": "图表", "split": "regression", "language": "zh",
         "reference_answer": "42", "references": [reference],
         "answers": {"left": good, "right": {"status": "answered", "text": "42", "elapsed_seconds": 4,
                                              "review": {"content": "complete", "citation_support": "insufficient"}}}},
        {"id": "q2", "prompt": "两项研究？", "category": "跨文献", "split": "development", "language": "zh",
         "answers": {"left": {"status": "pending"}, "right": {"status": "error"}}},
    ]
    routes = [{"id": key, "label": key, "backend": key, "model": "fixture"} for key in ("left", "right")]
    archive = Archive.model_validate({
        "info": {"id": "sample", "label": "运行样例", "date": "2026-11-22", "suite_id": "suite", "suite_version": "v1",
                 "subset": "all", "corpus_sha256": digest, "corpus_documents": 1, "corpus_pages": 3, "routes": routes},
        "source_collection": "snapshots/sample", "documents": {"doc": {"title": "旧版原文", "sha256": digest, "pages": 3}},
        "questions": questions,
    })
    publish(tmp_path, [archive])
    publish(tmp_path, [archive])
    app = FastAPI()
    app.include_router(build_router(tmp_path))
    return TestClient(app), pdf


def test_summary_keeps_missing_results_out_of_paired_denominator(archived_run):
    client, _ = archived_run
    assert len(client.get("/api/evaluations/runs").json()) == 1
    result = client.get(RUN).json()
    assert result["paired"]["comparable"] == result["paired"]["left_only"] == 1
    assert result["totals"]["left"]["scheduled"] == 2
    assert result["totals"]["left"]["strict_graded"] == 1
    assert result["totals"]["left"]["pending"] == 1
    assert result["totals"]["right"]["complete"] == 1
    assert result["totals"]["right"]["strict_pass"] == 0
    assert result["totals"]["right"]["error"] == 1


def test_list_filters_and_detail_retains_historical_citations(archived_run):
    client, pdf = archived_run
    params = {"route_id": "right", "outcome": "citation_failure", "limit": 1, "q": "读数"}
    listing = client.get(RUN + "/questions", params=params).json()
    assert listing["total"] == 1
    row, = listing["items"]
    assert row["id"] == "q1" and "reference_answer" not in row
    assert "text" not in row["answers"]["left"]
    assert client.get(RUN + "/questions", params={**params, "offset": 1}).json()["items"] == []
    assert client.get(RUN + "/questions?outcome=partial").status_code == 422
    assert client.get(RUN + "/questions/absent").status_code == 404
    detail = client.get(RUN + "/questions/q1").json()
    assert detail["reference_answer"] == "42" and detail["answers"]["left"]["text"] == "42 [S1]"
    citation, = detail["answers"]["left"]["citations"]
    url, page = urldefrag(citation["url"])
    assert page == "page=2" and citation["label"] == "S1"
    response = client.get(url, headers={"Range": "bytes=0-3"})
    assert response.status_code == 206 and response.content == b"%PDF"
    pdf.write_bytes(b"new revision")
    assert client.get(url).status_code == 409


def test_technical_multiturn_retains_primary_and_retry(archived_run):
    client, pdf = archived_run
    pilot = pdf.parents[2]
    directory = pilot / "evaluation/published"
    run = Archive.model_validate_json((directory / "sample.json").read_bytes())
    run.info.id = "new"
    run.info.scoring = "technical"
    q = run.questions[0]
    from web.evaluations import Turn
    q.followups = [Turn(prompt="再问一个读数", answers={"left": q.answers["left"], "right": run.questions[1].answers["right"]},
                        retries={"right": q.answers["right"]})]
    publish(pilot, [run])
    (directory / "current.txt").write_text("new", encoding="utf-8")
    base = "/api/evaluations/runs"
    assert [r["info"]["id"] for r in client.get(base).json()] == ["new"]
    result = client.get(base + "/new").json()
    assert (result["question_count"], result["turn_count"]) == (2, 3)
    assert result["totals"]["left"]["complete"] == 1
    right = result["totals"]["right"]
    assert (right["complete"], right["complete_after_retry"], right["strict_graded"], right["retry_turns"]) == (0, 1, 0, 1)
    assert result["paired"]["comparable"] == 0
    rows = client.get(base + "/new/questions", params={"q": "再问", "route_id": "right", "outcome": "error"}).json()
    assert [q["id"] for q in rows["items"]] == ["q1"]
    detail = client.get(base + "/new/questions/q1").json()
    assert detail["answers"]["right"]["outcome"] == "complete"
    assert detail["followups"][0]["answers"]["right"]["outcome"] == "error"
    assert detail["followups"][0]["retries"]["right"]["outcome"] == "complete"


def test_absent_body_is_reported_apart_from_content_quality(archived_run):
    client, pdf = archived_run
    directory = pdf.parents[2] / "evaluation/published"
    run = Archive.model_validate_json((directory / "sample.json").read_bytes())
    run.info.id = "page-gate"
    run.info.scoring = "technical"
    from web.evaluations import Answer, Diagnostics, Review, Turn
    original = Answer(status="answered", text="已发布索引中未找到可以核对原文短引的 PDF 页。",
                      diagnostics=Diagnostics(), review=Review(content="failed", note="0/2"))
    substantive = run.questions[0].answers["right"]
    run.questions[0].followups = [Turn(prompt="追问", answers={"right": original, "left": substantive},
                                      retries={"right": substantive})]
    publish(pdf.parents[2], [run])
    base = "/api/evaluations/runs/page-gate"
    result = client.get(base).json()
    right = result["totals"]["right"]
    assert (right["scheduled"], right["content_graded"], right["no_answer"], right["failed"]) == (2, 0, 1, 0)
    assert right["complete_after_retry"] == 1 and result["paired"]["comparable"] == 0
    previous = client.get(base + "/questions/q1").json()["followups"][0]["answers"]["right"]
    assert previous["outcome"] == "no_answer" and previous["content"] is None and "0/2" not in previous["note"]
