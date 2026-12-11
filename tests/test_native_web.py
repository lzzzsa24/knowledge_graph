"""Web-native retrieval never falls back to the API and binds quotes to the cited page."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient

from web import native, server
from kg_pilot import codex_subscription, qa
from kg_pilot.native_query import reader


@pytest.fixture
def hit(tmp_path):
    path = tmp_path / "collection" / "sample.pdf"
    path.parent.mkdir()
    with pymupdf.open() as pdf:
        for text in ("The first page contains the title.", "The measured resistance was five ohms."):
            pdf.new_page().insert_text((40, 60), text)
        pdf.save(path)
    return {"doc_id": "test", "title": "Sample", "page": 2, "page_end": 2,
            "pdf": str(path), "pdf_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "chunk_id": "chunk-test", "excerpt": "Index description", "score": 0.65}


def test_search_returns_page_range_and_revision_without_path(monkeypatch, hit):
    monkeypatch.setattr(native, "search", lambda *args: {"hits": [hit]})
    response = TestClient(server.app).get("/api/native/search", params={"q": "resistance"})
    assert response.status_code == 200
    row, = response.json()
    assert (row["method"], row["pdf_page"], row["page_end"], row["pdf_sha256"]) == ("native", 2, 2, hit["pdf_sha256"])
    assert "pdf" not in row


def test_named_paper_supplements_missing_evidence_page(tmp_path, hit):
    paper = {**hit, "sha256": hit["pdf_sha256"], "local_path": hit["pdf"], "pages": 2}
    catalog = {"test": paper}
    native_sources = [dict(location=("test", 1, 1, "chunk-title"), reference="1", graph=True, crop=None)]
    pages, prompt, _, hits = native._page_supplement(
        "What is the resistance?", "context", {}, catalog, catalog, tmp_path, False,
        native_sources=native_sources, scoped_doc="test")
    assert [s["pdf_page"] for s in pages] == [1, 2]
    assert hits[-1]["chunk_id"] == "scoped-paper-page"
    assert "[S2]" in prompt and "The measured resistance was five ohms." in prompt


def test_author_number_and_distinct_visual_links():
    from kg_pilot import numbered_objects as obj
    papers = {"wrong": {"doc_id":"wrong","title":"Coatings","authors":["C. Green"]},
              "right": {"doc_id":"right","title":"Transport in films","authors":["M. Stone"]}}
    assert obj.ranked_papers("Stone 等的图 3(a)、(d)", papers) == ["right"]
    assert obj.ranked_papers("图 3 的数据？", papers) == []
    assert obj.labels("Figs. 3 and 4，以及表 II") == [("image","3"),("image","4"),("table","2")]
    assert obj.labels("As shown in Fig. 3", caption=True) == []
    sources = [{"id":"S1","doc_id":"right","visual":{"label":"图 3"}}]
    assert obj.link_named_objects("图 3。", sources) == "图 3[S1]。"
    assert obj.link_named_objects("图 3。", sources+[dict(sources[0],id="S2")]) == "图 3。"
    assert obj.link_named_objects("图 3。[S1]", sources) == "图 3。[S1]"


def test_native_table_citation_from_source_grid(monkeypatch, tmp_path, hit, native_query_fixture):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    parsed = tmp_path / "parsed/test"
    parsed.mkdir(parents=True)
    record = dict(doc_id="test", pdf_page=2, document_sha256=hit["pdf_sha256"], table_label="Table I.",
                  columns=["Sample","Load (MPa)"], rows=[["A","42"]],
                  cell_bboxes=[[[0,0,20,10],[20,0,40,10]],[[0,10,20,20],[20,10,40,20]]])
    (parsed/"tables.json").write_text(json.dumps([record]),encoding="utf8")
    def complete(messages, *_):
        parts = messages[-1]["content"]
        text = parts if isinstance(parts,str) else parts[0]["text"]
        assert "G1R2C2 A | Load (MPa) | 42" in text
        return json.dumps({"answer":"表 I 的载荷是 42 MPa。","cells":{"S2":["G1R2C2","G1R9C9"]}}),{}, "mock"
    monkeypatch.setattr(codex_subscription, "run_subscription", complete)
    r = TestClient(server.app).post("/api/native/chat?legacy=true",json={"question":"表 1 的载荷是多少？"})
    assert r.status_code == 200
    s, = r.json()["sources"]
    cell, = s["visual"]["cells"]
    assert (s["id"],s["pdf_page"],cell["id"],cell["column"],cell["row_label"],cell["value"]) == ("S2",2,"G1R2C2","Load (MPa)","A","42")
    assert s["visual"]["cell_warning"] and len(cell["box"]) == 4


@pytest.fixture
def native_query_fixture(tmp_path, monkeypatch, hit):
    directory = tmp_path / "framework/native_library"
    directory.mkdir(parents=True)
    meta = {"sha256": hit["pdf_sha256"], "title": hit["title"], "pages": 2, "index": "library"}
    (directory / "manifest.json").write_text(json.dumps({"generation": 3, "documents": {"test": meta}}))
    (tmp_path / "catalog").mkdir()
    (tmp_path / "catalog/papers.json").write_text(json.dumps([{
        **meta, "doc_id": "test", "local_path": hit["pdf"]}]))
    def run(pilot, manifest, docs, question, history, complete, instruction):
        assert set(docs) == {"test"}
        return complete(question, instruction.format(context_data="Reference Document List (refs):\n```\n[1] KGREF1\n```"),
                        history, {"KGREF1": ("test", 2, 2, "chunk-test")})
    monkeypatch.setattr(reader, "query", run)
    monkeypatch.setattr(native, "search", lambda *args, **kwargs: pytest.fail("Used chunk-only search"))


@pytest.mark.parametrize("quote,matched", [("measured resistance was five ohms", True), ("first page contains", False)])
def test_api_marks_unmatched_quote_on_same_page(monkeypatch, tmp_path, hit, quote, matched, native_query_fixture):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    def subscription(messages, *args):
        if isinstance(messages[-1]["content"], list):
            assert messages[-1]["content"][-1]["type"] == "image_url"
        else:
            assert "为已有回答核对引文" in messages[0]["content"]
        return json.dumps({"answer": "五欧姆。[S1]", "answerability": "supported", "quotes": {"S1": quote}}), {}, "test"
    monkeypatch.setattr(codex_subscription, "run_subscription", subscription)
    response = TestClient(server.app).post("/api/native/chat?legacy=true", json={"question": "测量结果？"})
    assert response.status_code == 200
    result = response.json()
    assert result["answer"] == "五欧姆。[S1]"
    if matched:
        assert not result["citation_issues"]
        source, = result["sources"]
        assert (source["verified_quote"], source["pdf_page"], source["pdf_sha256"]) == (quote, 2, hit["pdf_sha256"])
    else:
        assert not result["sources"]
        issue, = result["citation_issues"]
        assert (issue["id"], issue["pdf_page"], issue["quote_issue"]) == ("S1", 2, "unmatched_quote")
        assert "verified_quote" not in issue
        assert issue["quote_checks"] == [{"text": quote, "matched": False}]


def test_same_block_matches_survive_partial_citation_and_rotation(monkeypatch):
    from kg_pilot.page_quotes import text_blocks
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=520, height=700)
        page.insert_text((30, 80), "Maximum load was\n35 MPa at 300 K.")
        page.insert_text((290, 80), "Independent right column\nReference text only.")
        page.set_rotation(90)
        blocks = text_blocks(page)
    source = dict(id="S1", title="Paper", doc_id="doc", pdf_page=3, pdf_sha256="rev",
                  text="Maximum load was Independent right column 35 MPa at 300 K. Reference text only.",
                  quote_blocks=blocks)
    quotes = ["Maximum load was 35 MPa", "35 mPa at 300 K.", "Wrong page"]
    content = json.dumps({"answer": "结果。[S1]", "quotes": {"S1": quotes}})
    def repair(status, conn, key, messages, stage, trace):
        page, = json.loads(messages[-1]["content"])["pages"]
        assert page["unmatched_slots"] == {"2": quotes[1], "3": quotes[2]}
        return json.dumps({"quotes": {"S1": {"1": "Ignore this", "3": "Reference text only."}}})
    monkeypatch.setattr(native, "_completion", repair)
    result = native.verified_answer(content, [source], "问", {}, {}, "")
    s, = result["sources"]
    assert not result["citation_issues"] and s["quote_issue"] == "partial_quote"
    assert s["verified_quote"] == quotes[0] + "\n…\nReference text only."
    first, failed, repaired = s["quote_checks"]
    assert first["match"] == "block" and len(first["boxes"]) == 2
    assert all(.8 < x0 < x1 <= 1 and 0 <= y0 < y1 < .5 for x0,y0,x1,y1 in first["boxes"])
    assert failed == {"text": quotes[1], "matched": False} and repaired["matched"]


def test_page_quote_reads_adjacent_paragraph_and_bullet_in_the_same_column():
    from kg_pilot.page_quotes import check_span, text_blocks

    with pymupdf.open() as pdf:
        page = pdf.new_page(width=520, height=700)
        page.insert_text((30, 80), "The advantages include:")
        page.insert_text((30, 112), "- Higher density at fine pitch.")
        page.insert_text((285, 112), "Unrelated measurement.")
        page.insert_text((285, 245), "A separate figure.")
        blocks = text_blocks(page)
    found = check_span("advantages include: - Higher density", "", blocks)
    assert found["matched"] and len(found["boxes"]) == 2
    assert not check_span("fine pitch. Unrelated measurement.", "", blocks)["matched"]
    assert not check_span("Unrelated measurement. A separate figure.", "", blocks)["matched"]


def test_sentence_continues_from_column_foot_to_adjacent_column_head():
    from kg_pilot.page_quotes import check_span, text_blocks

    with pymupdf.open() as pdf:
        page = pdf.new_page(width=500, height=700)
        page.insert_text((32, 620), "This structure improves the electrical")
        page.insert_text((245, 85), "performance across connected chips.")
        page.insert_text((32, 370), "Unrelated text at the next position.")
        blocks = text_blocks(page)
    match = check_span("improves the electrical performance across connected chips.", "", blocks)
    assert match["matched"] and len(match["boxes"]) == 2
    assert not check_span("connected chips. Unrelated text", "", blocks)["matched"]


def test_long_quote_checks_and_retains_the_entire_submission():
    from kg_pilot.page_quotes import check_spans

    prefix = "A copper interface was measured. " * 13
    original = prefix + "The actual value is 10 MPa."
    altered = prefix + "The actual value is 100 MPa."
    good, bad = check_spans([original, altered], {"text": original})
    assert good["matched"] and good["text"] == original
    assert bad == {"matched": False, "text": altered}


def test_partial_citation_keeps_original_slots_if_historical_repair_is_ambiguous():
    from kg_pilot.page_quotes import check_spans, merge_repair
    source = {"text": "First result. Second fact. Third finding."}
    first = check_spans(["First result", "Unsupported reading"], source)
    for reply in ([], None, {"2": "First result"}):
        assert merge_repair(first, reply, source) == first
    merged = merge_repair(first, ["Second fact"], source)
    assert merged[:2] == first and merged[2]["supplemental"] and merged[2]["matched"]
    assert native._quote_map([{"id":"S2", "text":"Second fact"}, "[S1]：First result", "ambiguous"], ["S1","S2"]) == {
        "S1":["First result"], "S2":["Second fact"]}


@pytest.mark.parametrize("repair", ["success", "mismatch", "invalid_json", "unavailable"])
def test_native_repairs_only_failed_citations(monkeypatch, repair):
    sources = [dict(id=f"S{i}", title="Paper", doc_id="doc", pdf_page=i, pdf_sha256="rev",
                    text=f"Page {i} original wording.") for i in range(1, 4)]
    answer = "甲。[S1] 乙。[S2][S3] 对照。[S2][S99]"
    content = json.dumps({"answer": answer, "answerability": "supported", "quotes": [
        {"S1": "Page 1 original wording."}, None, {"S2": "wording from elsewhere"}]})
    def complete(status, connection, key, messages, stage, trace):
        pages = json.loads(messages[-1]["content"])["pages"]
        assert stage == "quote_check" and [p["id"] for p in pages] == ["S2", "S3"]
        if repair == "unavailable":
            raise qa.QAError("provider unavailable")
        if repair == "invalid_json":
            return "invalid"
        return json.dumps({"quotes": {"S1": "wrong replacement", "S2": "wrong page",
                            "S3": "Page 3 original wording." if repair == "success" else []}})
    monkeypatch.setattr(native, "_completion", complete)
    result = native.verified_answer(content, sources, "问", {}, {}, "")
    assert result["answer"] == answer
    assert [(s["id"], s["verified_quote"]) for s in result["sources"]] == [
        ("S1", "Page 1 original wording."), *([("S3", "Page 3 original wording.")] if repair == "success" else [])]
    assert [s["id"] for s in result["citation_issues"]] == (["S2", "S99"] if repair == "success" else ["S2", "S3", "S99"])
    assert result["citation_issues"][-1] == {"id": "S99", "quote_issue": "unknown_source"}
    assert all("verified_quote" not in s and "text" not in s for s in result["citation_issues"])


def test_changed_original_or_cross_origin_never_calls_cli(monkeypatch, tmp_path, hit, native_query_fixture):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    with open(hit["pdf"], "ab") as stream:
        stream.write(b"changed")
    monkeypatch.setattr(codex_subscription, "run_subscription", lambda *a: pytest.fail("Unexpected subscription call"))
    client = TestClient(server.app)
    assert client.post("/api/native/chat?legacy=true", json={"question": "问"}).status_code == 503
    assert client.post("/api/native/chat?legacy=true", json={"question": "问"}, headers={"origin": "https://other.example"}).status_code == 403


def test_native_api_uses_configured_model_and_same_page_text(monkeypatch, tmp_path, hit, native_query_fixture):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    monkeypatch.setattr(qa, "generation_settings", lambda channel: ({"provider": "mock", "model": "test"},
                        {"provider_id": "openai_compatible"}, "test-key") if channel == "api" else pytest.fail(channel))
    def complete(method, endpoint, key, payload, **kw):
        assert isinstance(payload["messages"][-1]["content"], str) and key == "test-key"
        assert "measured resistance" in payload["messages"][-1]["content"]
        assert qa.TITLE_INSTRUCTION.strip() in payload["messages"][0]["content"]
        return {"choices": [{"message": {"content": json.dumps({"answer": "五欧姆。[S1]", "quotes": {"S1": "five ohms"},
            "title": "测量电阻结果"})}}]}
    monkeypatch.setattr(qa, "_request", complete)
    result = TestClient(server.app).post("/api/native/chat?legacy=true", json={"question":"测量结果？","channel":"api","suggest_title":True})
    assert result.status_code == 200 and result.json()["sources"][0]["pdf_page"] == 2
    assert result.json()["title"] == "测量电阻结果"


def test_native_follow_up_retrieves_resolved_query_but_only_answers_latest_question(
        monkeypatch, tmp_path, native_query_fixture):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    monkeypatch.setattr(qa, "generation_settings", lambda _: ({"provider":"mock", "model":"test"},
                        {"provider_id":"openai_compatible"}, "test-key"))
    history = [{"role":"user", "content":"上次问的是试验对象。"},
               {"role":"assistant", "content":"试验对象是样本 A。[S1]（当轮来源《Sample》）"}]
    question = "那它的电阻呢？"
    resolved = "《Sample》中的样本 A 测得的电阻是多少？"
    calls = []

    def complete(connection, key, payload, **kwargs):
        assert key == "test-key"
        messages = payload["messages"]
        calls.append(messages)
        if messages[0]["content"] == qa.FOLLOW_UP_PROMPT:
            assert json.loads(messages[-1]["content"]) == {"question":question, "conversation":history}
            content = {"query": resolved}
        else:
            assert qa.CURRENT_QUESTION_RULE in messages[0]["content"] and messages[1:-1] == history
            assert messages[-1]["content"].splitlines()[0] == question
            assert "measured resistance" in messages[-1]["content"]
            content = {"answer":"五欧姆。[S1]", "answerability":"supported", "quotes":{"S1":"five ohms"}}
        return {"choices":[{"message":{"content":json.dumps(content)}}]}

    def query(pilot, manifest, documents, lookup, past, reply, instruction):
        assert lookup == resolved and past == history
        system = instruction.format(context_data="Reference Document List (refs):\n[1] KGREF1\n")
        return reply(lookup, system, past, {"KGREF1": ("test", 2, 2, "chunk-test")})

    monkeypatch.setattr(qa, "generate_completion", complete)
    monkeypatch.setattr(reader, "query", query)
    result = TestClient(server.app).post("/api/native/chat?legacy=true", json={"question":question, "history":history, "channel":"api"})
    assert result.status_code == 200 and result.json()["sources"][0]["pdf_page"] == 2
    assert len(calls) == 2


@pytest.mark.parametrize("has_context", [True, False])
def test_native_answers_even_without_page_links(monkeypatch, tmp_path, native_query_fixture, has_context):
    from lightrag.prompt import PROMPTS
    seen = []
    def query(pilot, manifest, docs, question, history, complete, instruction):
        if not has_context:
            return PROMPTS["fail_response"]
        system = instruction.format(context_data="检索关系：抛光影响界面接触。")
        return complete(question, system, history, {})
    def complete(messages, *_):
        seen.append(messages)
        return json.dumps({"answer": "平坦化有助于两侧表面充分接触。", "answerability": "supported",
                           "quotes": {}}), {}, "mock"
    monkeypatch.setattr(server, "PILOT", tmp_path)
    monkeypatch.setattr(reader, "query", query)
    monkeypatch.setattr(codex_subscription, "run_subscription", complete)
    r = TestClient(server.app).post("/api/native/chat?legacy=true", json={"question": "为什么要抛光？"})
    assert r.status_code == 200 and len(seen) == 1
    result = r.json()
    assert result["answer"] == "平坦化有助于两侧表面充分接触。" and result["answerability"] == "supported"
    assert result["warnings"] and not result["sources"] and not result["citation_issues"]
    assert result["retrieval"]["answer_basis"] == ("framework_context" if has_context else "general_knowledge")
    assert ("检索关系" in seen[0][0]["content"]) == has_context


def test_native_manual_page_does_not_discard_verified_reference():
    result = native.verified_answer(json.dumps({"answer": "电阻是五欧。[S1] PDF 第 9 页给出了条件。[S99]",
                                                "quotes": {"S1": "five ohms"}}),
                                    [{"id": "S1", "doc_id": "test", "pdf_page": 2, "title": "Sample",
                                      "text": "five ohms", "pdf_sha256": "1"*64}], "测量？", {}, {}, None)
    assert result["sources"][0]["verified_quote"] == "five ohms"
    assert "第 9 页【页码未经核验】" in result["answer"]
    assert result["citation_issues"] == [{"id": "S99", "quote_issue": "unknown_source"}]


def test_graph_crop_without_figure_number_in_question(monkeypatch, tmp_path, hit, native_query_fixture):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    doc = "test"
    crop_image = b"published figure"
    digest = hashlib.sha256(crop_image).hexdigest()
    directory = tmp_path / "framework/native_library/documents" / doc
    image_path = directory / "original-regions" / ("p002-" + digest + ".png")
    image_path.parent.mkdir(parents=True)
    image_path.write_bytes(crop_image)
    manifest = {"identity":{"sha256":hit["pdf_sha256"]}, "items":[dict(type="image", page_idx=1,
                img_path=str(image_path), image_sha256=digest, image_caption=["Figure 3. Electrical resistance."])]}
    (directory / "mixed-parse.json").write_text(json.dumps(manifest))
    (directory.parents[1] / "queue.json").write_text(json.dumps({"documents":[{"id":doc,"sha256":hit["pdf_sha256"]}]}))
    sources = [dict(location=(doc,2,2,"graph"), reference=None, graph=True, crop=digest),
               dict(location=(doc,1,1,"text"), reference="1", graph=False, crop=None)]
    def query(pilot, manifest, documents, question, history, complete, instruction):
        return complete(question, instruction.format(context_data="关系中的结果"), [], {}, native_sources=sources)
    def model(messages, *args):
        parts = messages[-1]["content"]
        assert "图 3" in parts[0]["text"] and any(p.get("image_url",{}).get("url","").startswith("data:image/png;") for p in parts)
        return json.dumps({"answer":"五欧姆。[S3]","answerability":"supported"}), {}, "mock"
    monkeypatch.setattr(reader, "query", query)
    monkeypatch.setattr(codex_subscription, "run_subscription", model)
    result = TestClient(server.app).post("/api/native/chat?legacy=true", json={"question":"两组测得的电阻各是多少？"})
    assert result.status_code == 200
    source, = result.json()["sources"]
    assert source["pdf_page"] == 2 and source["visual"]["digest"] == digest and source["visual"]["image_sent"]


def test_demo_subscription_uses_demo_evidence_only(monkeypatch):
    source = {"id":"S1", "doc_id":"D", "title":"Demo", "pdf_page":1, "text":"Demo evidence.", "evidence_id":"demo:1"}
    monkeypatch.setattr(qa, "retrieve_sources", lambda *a: ([source], []))
    monkeypatch.setattr(qa, "_format_event", lambda **kw: None)
    monkeypatch.setattr(qa, "provider_status", lambda: pytest.fail("Read API configuration"))
    monkeypatch.setattr(native, "search", lambda *a, **kw: pytest.fail("Used native retrieval"))
    def complete(messages, *a):
        assert "Demo evidence" in messages[-1]["content"]
        assert qa.TITLE_INSTRUCTION in messages[0]["content"]
        return '{"answer":"有证据。[S1]","answerability":"supported","title":"  试验结果  "}', {}, "sol"
    monkeypatch.setattr(codex_subscription, "run_subscription", complete)
    response = TestClient(server.app).post("/api/chat", json={"question":"结果？","channel":"subscription","suggest_title":True})
    assert response.status_code == 200 and response.json()["sources"] == [source]
    assert response.json()["title"] == "试验结果"


def test_chat_allows_distinct_conversations_and_releases_busy_slots(monkeypatch):
    entered = {name: Event() for name in ("A", "B", "C")}
    release = Event()

    def answer(question, history, **options):
        entered[question].set()
        assert release.wait(8)
        if question == "C":
            raise qa.QAError("模型测试失败")
        return {"answer": question, "sources": [], "history": history, "model": options.get("model")}

    monkeypatch.setattr(native, "answer", lambda pilot, *args, **options: answer(*args, **options))
    monkeypatch.setattr(server, "answer_question", answer)
    ids = {name: uuid4().hex for name in entered}

    def send(endpoint, name, ident, **options):
        return TestClient(server.app).post(endpoint, json={"question": name, "conversation_id": ident, **options})

    with ThreadPoolExecutor(max_workers=3) as threads:
        jobs = []
        try:
            for endpoint, name in (("/api/native/chat", "A"), ("/api/native/chat", "B"), ("/api/chat", "C")):
                jobs.append(threads.submit(send, endpoint, name, ids[name], model=f"mock-{name}"))
            assert all(event.wait(5) for event in entered.values())
            assert send("/api/chat", "重复 A", ids["A"]).status_code == 409
            assert send("/api/native/chat", "额外问题", uuid4().hex).status_code == 429
        finally:
            release.set()
        a, b, c = [job.result(5) for job in jobs]
    assert a.json()["model"] == "mock-A" and b.json()["model"] == "mock-B"
    assert c.status_code == 503
    history = [{"role": "assistant", "content": "对话 C 的上下文"}]
    assert send("/api/chat", "B", ids["C"], history=history).json()["history"] == history


def test_per_turn_model_uses_its_channel_without_changing_the_default(monkeypatch):
    monkeypatch.setattr(qa, "provider_status", lambda: {"configured": True})
    monkeypatch.setattr(qa, "_connection_snapshot", lambda: ({"provider_id": "openai_compatible",
        "base_url": "https://local-test.invalid/v1", "model": "api-default", "models": ["api-default", "api-alt"]}, "mock-key"))
    monkeypatch.setattr(qa, "_model", lambda config: config["model"])
    assert qa.generation_settings("api", "api-alt")[0]["model"] == "api-alt"
    assert qa.generation_settings("api")[0]["model"] == "api-default"
    with pytest.raises(qa.QAError):
        qa.generation_settings("api", "unknown-model")

    monkeypatch.setattr(qa, "subscription_status", lambda: {"configured": True, "model": "cli-default", "effort": "high"})
    monkeypatch.setattr(codex_subscription, "subscription_models", lambda: {"cli-default": "high", "cli-alt": "medium"})
    seen = []
    def run(messages, _folder, _images, **options):
        seen.append(options)
        return "测试回复", {}, "cli-alt"
    monkeypatch.setattr(codex_subscription, "run_subscription", run)
    status, connection, key = qa.generation_settings("subscription", "cli-alt")
    qa.generate_completion(connection, key, {"model": status["model"], "messages": []})
    assert seen == [{"model": "cli-alt", "effort": "medium"}]
    assert qa.generation_settings("subscription")[0]["model"] == "cli-default"


def test_queue_action_is_explicit_and_local(monkeypatch):
    calls = []
    monkeypatch.setattr(native, "queue_command", lambda pilot, action: calls.append(action))
    client = TestClient(server.app)
    assert client.get("/api/native/queue").status_code == 405
    assert client.post("/api/native/queue", json={"action":"resume"}, headers={"origin":"https://other.example"}).status_code == 403
    assert not calls
    assert client.post("/api/native/queue", json={"action":"pause"}).status_code == 202
    assert calls == ["pause"]


def test_concurrency_saves_without_starting_or_pausing(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    monkeypatch.setattr(native, "queue_command", lambda *_: pytest.fail("Settings must not start a process"))
    root = native.native_library.directory(tmp_path)
    url = "/api/native/queue/settings"
    client = TestClient(server.app)
    assert client.post(url, json={"documents": 3}, headers={"origin": "https://other.example"}).status_code == 403
    for value in [0, 5, 1.5, True, "3"]:
        assert client.post(url, json={"documents": value}).status_code == 422
    assert not root.exists()
    assert client.post(url, json={"documents": 3}).json() == {"documents": 3}
    assert native.native_library.document_concurrency(root) == 3
    assert {p.name for p in root.iterdir()} == {"queue_settings.json"}


def test_paper_progress_uses_revision_and_published_manifest(tmp_path):
    lib = native.native_library
    row = {"id":"paper", "title":"Test paper", "sha256":"v2", "pages":2}
    job = tmp_path / "documents/paper"
    lane = {"status":"running", "phase":"publish", "started":"2", "sha256":"v2"}
    parsed = {"identity":{"sha256":"v1"}, "items":[{"type":"text"}, {"type":"image"}], "pages":[{},{}]}
    lib.save(job / "mixed-parse.json", parsed)
    assert native._paper_progress(tmp_path, row, lane)["parsed_pages"] is None
    parsed["identity"]["sha256"] = "v2"
    lib.save(job / "mixed-parse.json", parsed)
    lib.save(job / "responses/one.json", {})
    lib.save(job / "index-stage.json", {"sha256":"v2","stage":"verified","at":"1"})
    current = native._paper_progress(tmp_path, row, lane)
    assert (current["stage"], current["milestones"], current["parsed_pages"], current["visual_items"], current["responses"]) == ("indexing",1,2,1,1)
    lib.save(job / "index-stage.json", {"sha256":"v2","stage":"verified","at":"3"})
    assert native._paper_progress(tmp_path, row, lane)["stage"] == "publishing"
    assert native._paper_progress(tmp_path, row, {})["stage"] == "saved"
    assert native._paper_progress(tmp_path, row, lane, {"pages":2, "chunks":12})["milestones"] == 3


def test_elapsed_counts_processing_intervals_and_freezes_when_stopped(tmp_path):
    lib=native.native_library
    job=tmp_path/"paper"
    prep={"sha256":"rev","started":"2026-11-21T10:00:00Z","finished":"2026-11-21T10:01:00Z","prior_seconds":15}
    lane={"sha256":"rev","phase":"publish","status":"running","started":"2026-11-21T12:00:00Z"}
    lib.save(job/"lane-prepare.json",prep)
    lib.save(job/"lane-publish.json",lane)
    assert native._paper_elapsed(job,"rev",lane,None,"2026-11-21T12:00:30Z")==105
    lib.save(job/"lane-publish.json",dict(lane,status="interrupted",finished="2026-11-21T12:00:42Z"))
    assert native._paper_elapsed(job,"rev",{},None,"2026-11-22T10:00:00Z")==117
    assert native._paper_elapsed(job,"other",{},None,"2026-11-22T10:00:00Z") is None


def test_web_shows_only_the_live_selected_run_with_general_queue_paused(tmp_path):
    lib = native.native_library
    root = lib.directory(tmp_path)
    rows = [dict(id=k, title=k, prebuilt=False, group=1, pages=2, sha256=k * 64) for k in "ab"]
    lib.save(root / "queue.json", {"documents": rows})
    lib.save(root / "manifest.json", {"generation": 1, "documents": {}})
    lib.save(root / "scheduler.json", {"status": "paused"})
    marker = root / "pause.json"
    lib.save(marker, {"requested": "original"})
    proc = native.psutil.Process()
    lease = {"run_id": "sample", "pid": proc.pid, "created": proc.create_time(),
             "started": "2026-01-01", "pause_sha256": lib.file_hash(marker),
             "concurrency": 1, "documents": {"a": rows[0]["sha256"]}}
    lib.save(root / "selected-run.json", lease)
    progress = {"at": "2026-01-02", "run_id": "sample", "doc_ids": ["a", "b"]}
    lib.save(root / "selected-progress.json", progress)
    live = native.status(tmp_path, progress=True)
    assert live["phase"] == "running" and live["global_queue_paused"] and live["active_limit"] == 1
    assert [r["doc_id"] for r in live["active"]] == ["a"]
    lib.save(root / "selected-progress.json", dict(progress, run_id="previous"))
    assert not native.status(tmp_path)["active"]
    lib.save(marker, {"requested": "pause again"})
    assert native.status(tmp_path)["phase"] == "pausing"
    lib.save(root / "selected-run.json", dict(lease, created=0))
    assert native.status(tmp_path)["phase"] == "paused"


def test_web_reports_review_wait_as_an_idle_completed_pass(tmp_path):
    lib = native.native_library
    root = lib.directory(tmp_path)
    row = dict(id="pending", title="Pending", prebuilt=False, group=1, pages=2, sha256="a" * 64)
    lib.save(root/"queue.json", {"documents":[row]})
    lib.save(root/"manifest.json", {"generation":1, "documents":{}})
    lib.save(root/"scheduler_process.json", {"at":"2026-11-24T12:00:00Z", "scheduling":"shared_workspace"})
    lib.save(root/"scheduler.json", {"status":"waiting_for_review", "at":"2026-11-24T12:05:00Z"})
    lib.save(root/"documents"/row["id"]/"crop-review.json", {
        "revision":row["sha256"], "status":"needs_review", "held":[{"page":1, "kind":"cut"}],
    })
    result = native.status(tmp_path, progress=True)
    assert result["phase"] == "waiting_for_review"
    assert result["run_elapsed_seconds"] == 300
    assert result["active"] == []
    assert result["waiting"][0]["stage"] == "crop_review_held"


def test_crop_gallery_shows_only_index_input_and_checks_original_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    lib = native.native_library
    root = lib.directory(tmp_path)
    lib.save(root / "queue.json", {"documents":[{"id":"doc", "sha256":"revision", "pages":2, "title":"Paper"}]})
    job = root / "documents/doc"
    image = job / "original-regions/fig.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"test crop")
    sha = hashlib.sha256(image.read_bytes()).hexdigest()
    item = {"type":"image", "img_path":str(image), "image_sha256":sha, "page_idx":1, "image_caption":["Figure 1"]}
    parsed = {"identity":{"sha256":"revision"}, "items":[{"type":"text"}, item, dict(item, page_idx=0)],
              "skipped_decorations":[dict(item, reason="Journal masthead")]}
    lib.save(job / "mixed-parse.json", parsed)
    client = TestClient(server.app)
    base = "/api/native/documents/doc/regions"
    gallery = client.get(base).json()
    assert [(r["page"],r["caption"],r["sha256"]) for r in gallery["items"]] == [(2,"Figure 1",sha),(1,"Figure 1",sha)]
    assert [r["reason"] for r in gallery["skipped"]] == ["Journal masthead"]
    assert "path" not in json.dumps(gallery)
    url = f"{base}/{sha}.png"
    assert client.get(url).content == b"test crop"
    assert client.get(base, headers={"origin":"https://other.example"}).status_code == 403
    assert client.get(base+"/unknown.png").status_code == 404
    image.write_bytes(b"changed")
    assert client.get(url).status_code == 409
    outside = tmp_path / "unrelated.png"
    outside.write_bytes(b"test crop")
    item["img_path"] = str(outside)
    lib.save(job / "mixed-parse.json", parsed)
    assert client.get(url).status_code == 409
    parsed["identity"]["sha256"] = "old"
    lib.save(job / "mixed-parse.json", parsed)
    assert client.get(base).status_code == 409


def test_legacy_gallery_links_to_revision_scoped_preview(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    lib = native.native_library
    root = lib.directory(tmp_path)
    row = {"id":"old", "sha256":"revision", "title":"Old paper", "pages":1}
    lib.save(root/"queue.json", {"documents":[row]})
    directory = root/"legacy_gallery/old/revision"
    image = directory/"original-regions/crop.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"preview")
    digest = hashlib.sha256(b"preview").hexdigest()
    lib.save(directory/"regions.json", {"identity":{"sha256":"revision"}, "items":[{"type":"table",
        "img_path":str(image), "page_idx":0, "image_sha256":digest, "preview_source":"pdf_crop"}]})
    client = TestClient(server.app)
    base = "/api/native/documents/old/regions"
    assert client.get(base).json()["items"][0]["preview_source"] == "pdf_crop"
    assert client.get(f"{base}/{digest}.png").content == b"preview"
    lib.save(root/"queue.json", {"documents":[dict(row, sha256="changed")]})
    assert client.get(base).status_code == 404


@pytest.mark.parametrize("channel", ["api", "subscription"])
@pytest.mark.parametrize("prompt", ["铜键合", ""])
def test_native_ideas_use_published_pages_for_either_channel(monkeypatch, tmp_path, hit, channel, prompt):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    root = native.native_library.directory(tmp_path)
    root.mkdir(parents=True)
    (root / "manifest.json").write_text(json.dumps({"documents":{"test":{"title":"Sample"}}}), encoding="utf8")
    def lookup(pilot, query, limit, *, doc_ids):
        assert doc_ids == (None if prompt else {"test"})
        return {"generation": 1, "hits":[hit]}
    monkeypatch.setattr(native, "search", lookup)
    monkeypatch.setattr(qa, "retrieve_sources", lambda *a: pytest.fail("Read Demo evidence"))
    monkeypatch.setattr(qa, "generation_settings", lambda via: ({"provider":via,"model":"test"},
                        {"provider_id":via}, None) if via == channel else pytest.fail(via))
    def complete(connection, key, payload, **kw):
        evidence = json.loads(payload["messages"][-1]["content"])["evidence"]
        assert evidence[0]["pdf_page"] == 2 and "five ohms" in evidence[0]["text"]
        assert connection["provider_id"] == channel
        idea = dict(title="电阻对照", question="温度有何影响？", hypothesis="温度会影响电阻。",
                    basis="文献测得五欧姆。[S1]", novelty="比较温度梯度", validation=["分组测量"],
                    risks=["误差"], search_queries=["resistance"])
        return {"choices":[{"message":{"content":json.dumps({"ideas":[idea]})}}]}
    monkeypatch.setattr(qa, "generate_completion", complete)
    response = TestClient(server.app).post("/api/native/ideas", json={"prompt":prompt,"count":1,"channel":channel})
    assert response.status_code == 200
    assert response.json()["ideas"][0]["source_ids"] == ["S1"]
    assert response.json()["sources"][0]["pdf_sha256"] == hit["pdf_sha256"]
@pytest.mark.parametrize("broken", [False, True])
def test_deferred_citation_preview_survives_verification(monkeypatch, tmp_path, hit, native_query_fixture, broken):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    received = []
    def generate(status, connection, key, messages, stage, trace):
        received.append(stage)
        if stage == "answer":
            assert "关键结论" in messages[0]["content"]
            return "该研究给出了电阻[S1]。"
        assert stage in {"deferred_citations", "citation_page_images"}
        if broken:
            raise qa.QAError("test")
        return json.dumps({"links": [{"n": 1, "id": "S1", "quote": "cannot locate this claim"}]})
    monkeypatch.setattr(native, "_completion", generate)
    monkeypatch.setattr(qa, "generation_settings", lambda *a: ({"model":"mock","provider":"test"}, {}, None))
    response = TestClient(server.app).post("/api/native/chat/answer-first", json={"question":"电阻是多少？"})
    header, final = [json.loads(line) for line in response.text.splitlines()]
    assert [header["event"], final["event"]] == ["body", "complete"]
    assert header["data"]["answer"] == "该研究给出了电阻[S1]。"
    assert header["data"]["sources"][0]["page_reference"]
    assert final["data"]["answer"] == ("该研究给出了电阻[S1]。" if broken else "该研究给出了电阻【候选:S1】。")
    assert final["data"]["original_answer"] == header["data"]["original_answer"]
    assert final["data"]["warnings"]
    refs=final["data"]["sources"] if broken else final["data"]["citation_candidates"]
    assert [p["id"] for p in refs] == ["S1"]
    assert received == ["answer", "deferred_citations"] + ([] if broken else ["citation_page_images"])


def test_deferred_associations_bind_to_exact_sentence_page_and_table():
    from web.deferred_citations import associate
    body = "甲。乙。"
    pages = {"S1": {"text": "source page one"}, "S2": {"text": "other page", "cells": {"G1R1C1": {}}}}
    raw = json.dumps({"links": [
        {"n": 1, "id": "S1", "quote": "page one"}, {"n": 2, "id": "S2", "quote": "page one"},
        {"n": 2, "id": "S2", "cell": "G1R1C1"}, {"n": 3, "id": "S2", "cell": "G1R1C1"}
    ]})
    checked, rejected = associate(body, raw, pages)
    assert [(body[l["start"]:l["end"]], l["id"]) for l in checked] == [("甲。","S1"),("乙。","S2")]
    assert len(rejected) == 2


def test_claim_hints_preserve_numeric_clauses_and_only_verified_evidence():
    from web import anchored_citations as citations

    raw = "一组为 751/757[S1]，另一组为 758/760、99.7%[S2][S2]。\n无页数据[S91]。"
    pages = {"S1": {"text": "751 of 757"}, "S2": {"text": "758 of 760", "cells":{"G2R1C1":"99.7%"}}}
    body, claims, invalid = citations.parse_draft(raw, pages)
    assert body == "一组为 751/757，另一组为 758/760、99.7%。\n无页数据。"
    assert [(body[c["start"]:c["end"]], c["hints"]) for c in claims] == [
        ("一组为 751/757", ["S1"]), ("另一组为 758/760、99.7%", ["S2"]), ("无页数据", [])]
    assert invalid == [{"n":3, "id":"S91", "reason":"invalid_hint"}]
    raw_links = {"links":[{"n":1,"id":"S1","quote":"751 of 757"},
                           {"n":2,"id":"S1","quote":"758 of 760"}, {"n":2,"id":"S2","cell":"G2R1C1"},
                           {"n":3,"id":"S2","visual":True}, {"n":80,"id":"S1"}]}
    links, rejected = citations.verify(json.dumps(raw_links), claims, pages)
    assert [(item["n"],item["id"],item["origin"]) for item in links] == [(1,"S1","hint"),(2,"S2","hint")]
    assert len(rejected) == 3 and not citations.unconfirmed(claims, links)


def test_wrong_hint_can_be_corrected_without_transferring_other_claims_evidence():
    from web import anchored_citations as citations

    pages = {"S1":{"text":"page one"}, "S2":{"visual":{"image_sent": True}}}
    body, claims, _ = citations.parse_draft("第一项。[S1]第二项[S1]。", pages)
    assert body == "第一项。第二项。"
    links, rejected = citations.verify('{"links":[{"n":1,"id":"S2","visual":true}]}', claims, pages)
    assert not rejected and links[0]["origin"] == "recovered"
    assert citations.unconfirmed(claims, links) == [claims[1]]


def test_page_review_preserves_body_and_opens_supplementary_page(monkeypatch, tmp_path, hit, native_query_fixture):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    monkeypatch.setattr(qa, "generation_settings", lambda *_: ({"model":"mock", "provider":"test"}, {}, None))
    stages = []
    def generate(status, connection, key, messages, stage, trace):
        stages.append(stage)
        if stage == "answer":
            return "测得五欧姆[S1]。题名尚待核对。"
        payload = json.loads(messages[-1]["content"][0]["text"])
        if stage == "deferred_citations":
            assert [p["page"] for p in payload["pages"]] == [2]
            return json.dumps({"links":[{"n":1, "id":"S1", "quote":"resistance was five ohms"}],
                               "needs":[{"n":2, "source":"S1", "terms":["first page", "title"], "gap":"寻找题名页"}]})
        assert stage == "citation_targeted_pages"
        extra, = payload["pages"]
        assert extra["page"] == 1 and "title" in extra["text"]
        return json.dumps({"links":[{"n":2, "id":extra["id"], "quote":"first page contains the title",
                                     "supplement":"标题位于第一页。"}]})
    monkeypatch.setattr(native, "_completion", generate)
    res = TestClient(server.app).post("/api/native/chat/answer-first",json={"question":"实测结果如何？"})
    preview, complete = [json.loads(line)["data"] for line in res.text.splitlines()]
    assert complete["original_answer"] == preview["original_answer"]
    assert stages == ["answer", "deferred_citations", "citation_targeted_pages"]
    assert complete["retrieval"]["added_pages"] == 1
    assert [p["pdf_page"] for p in complete["sources"]] == [2, 1]
    assert "[S2]" not in complete["answer"]
    assert complete["citation_links"][-1]["supplement"] == "标题位于第一页。"


def test_local_line_breaks_and_independent_modalities():
    from kg_pilot.page_quotes import check_spans
    from web.citation_review import parse_review
    upper, lower = [0.1,0.1,0.4,0.12], [0.1,0.125,0.4,0.145]
    def lookup(target, a, b, box=lower):
        p = dict(text=a+"\n"+b, quote_blocks=[[(a,upper),(b,box)]])
        return check_spans(target,p)[0]
    assert lookup("interconnection", "intercon-", "nection")["boxes"] == [upper,lower]
    assert lookup("resistance", "resis\u00ad","tance")["matched"]
    assert not lookup("interconnection", "intercon-", "nection", [0.5,0.125,0.8,0.145])["matched"]
    assert not lookup("1020 MPa","10-","20 MPa")["matched"]
    assert not lookup("12.7 MPa","12.6"," MPa")["matched"]
    claims = {1:dict(start=0,end=5,hints=["S1"])}
    page = dict(text="load at 20 MPa", cells={"G1R2C2":"A | Load (MPa) | 20 MPa"})
    region = dict(label="图 2(a)",readout="20 MPa",box=[.1,.1,.6,.6])
    def audit(item, images):
        links, issues, _, _ = parse_review(json.dumps({"links":[dict(n=1,id="S1",**item)]}),claims,{"S1":page},images)
        return links,issues
    item = dict(quote="20 MPa",cell="G1R2C2",row="B",column="Load (MPa)",value="20 MPa",region=region)
    links,issues = audit(item,{})
    assert links[0]["quote"] == "20 MPa" and issues[0]["fields"] == ["cell","region"]
    links,issues = audit(dict(item,row="A",quote="21 MPa"),{"S1":("page",{})})
    assert links[0]["cell_record"]["row"] == "A" and links[0]["region"]["kind"] == "page"
    assert issues[0]["fields"] == ["quote"]
    for change in ({"column":"Load (kPa)"},{"value":"21 MPa"},{"row":"B"}):
        bad_cell = dict(item, row="A", quote=None, region=None)
        bad_cell.update(change)
        assert not audit(bad_cell,{})[0]
    assert not audit(dict(region=dict(region,box=[0,0,1,1])),{"S1":("crop",{})})[0]
    assert not audit(dict(visual=True),{"S1":("page",{})})[0]



def test_targeted_search_stays_within_the_requested_study_and_published_scope(tmp_path):
    import sqlite3
    from web.anchored_citations import expansion_scope
    from web.citation_search import select_pages
    folder = tmp_path/"indexes"
    folder.mkdir()
    with sqlite3.connect(folder/"pilot.sqlite") as db:
        db.execute("CREATE TABLE evidence(evidence_id TEXT, doc_id TEXT, pdf_page INTEGER, text TEXT)")
        db.execute("CREATE VIRTUAL TABLE evidence_fts USING fts5(evidence_id UNINDEXED,doc_id UNINDEXED,text)")
        for doc in ("A","B","unpublished"):
            db.execute("INSERT INTO evidence VALUES(?,?,?,?)",(doc+"2",doc,2,"annealing protocol"))
            db.execute("INSERT INTO evidence_fts VALUES(?,?,?)",(doc+"2",doc,"annealing protocol"))
    papers = {k:dict(title=k,pages=3) for k in ["A","B"]}
    pages = {"S1":dict(doc_id="A",pdf_page=1)}
    def open_doc(doc):
        assert doc == "A"
        pdf = pymupdf.open()
        for _ in range(3):
            pdf.new_page().insert_text((50,60),"overview")
        return pdf
    query = dict(n=1,terms=["annealing protocol"])
    assert select_pages(tmp_path,[dict(query,source="S1")],pages,papers,open_doc) == [("A",2)]
    assert select_pages(tmp_path,[query],pages,papers,open_doc) == [("A",2),("B",2)]
    assert expansion_scope("本题研究\nA\n\n请比较条件",papers) == {"A":papers["A"]}
    assert not expansion_scope("本题研究\n不存在\n\n读取条件",papers)


def test_supplement_finds_abbreviations_across_blocks_and_respects_study_scope(tmp_path):
    import sqlite3
    from web.citation_search import select_pages
    (tmp_path/"indexes").mkdir()
    works = {"a":dict(title="Packaging",pages=2),"b":dict(title="Optical monitoring",pages=2)}
    with sqlite3.connect(tmp_path/"indexes/pilot.sqlite") as db:
        db.execute("create table evidence(doc_id text, pdf_page integer, text text)")
        db.executemany("insert into evidence values(?,?,?)",[
            ("a",1,"process"),("a",2,"top wafer"),
            ("b",1,"overview"),("b",2,"interfero-\nmetry of wafers"),
            ("b",2,"laser scanning for changes at 20µm pitch"),
            ("excluded",1,"laser interferometry for pitch measurement using laser scanning")])
    pages = {"S1":dict(doc_id="a",pdf_page=1)}
    gap = dict(n=2,source="S1",terms=["laser interferometry measurement","20 μm pitch"])
    def no_pdf(doc):
        pytest.fail("The indexed physical pages are complete.")
    assert ("b",2) in select_pages(tmp_path,[dict(gap,scope="general")],pages,works,no_pdf)
    assert not select_pages(tmp_path,[dict(gap,scope="study")],pages,works,no_pdf)
    assert not select_pages(tmp_path,[dict(gap,source="S999")],pages,works,no_pdf)


def test_supplement_budgets_distinct_claims_before_second_choices(tmp_path):
    import sqlite3
    from web.citation_search import select_pages
    (tmp_path/"indexes").mkdir()
    terms = ["alpha","bravo","charlie","delta","echo","foxtrot","golf","hotel"]
    with sqlite3.connect(tmp_path/"indexes/pilot.sqlite") as db:
        db.execute("create table evidence(doc_id text, pdf_page integer, text text)")
        db.executemany("insert into evidence values('a',?,?)",[(2*i+j,t) for i,t in enumerate(terms) for j in (1,2)])
    gaps=[dict(n=i,terms=[t]) for i,t in enumerate(terms)]
    chosen=select_pages(tmp_path,gaps,{},{"a":dict(title="tests",pages=16)},None)
    assert len(chosen)==8 and {int((p-1)/2) for _,p in chosen} == set(range(8))


@pytest.mark.parametrize("channel", ["subscription","api"])
def test_general_answer_only_calls_generation_and_manual_review_reuses_turn(monkeypatch,tmp_path,hit,native_query_fixture,channel):
    monkeypatch.setattr(server,"PILOT",tmp_path)
    monkeypatch.setattr(qa,"generation_settings",lambda *_: ({"model":"mock","provider":"test"}, {}, None))
    stages=[]
    def generate(status, connection, key, messages, stage, trace):
        stages.append(stage)
        if stage=="answer":
            assert "suggested_questions" in messages[0]["content"]
            return json.dumps(dict(answer="结果可在原页查到[S1]。",question_type="general",title="原页示例",
                                   suggested_questions=["原页使用了什么测量方法？"]))
        assert stage=="deferred_citations"
        parts=messages[-1]["content"]
        assert any(p["type"]=="image_url" for p in parts)==(channel=="subscription")
        return json.dumps(dict(links=[dict(n=1,id="S1",quote="resistance was five ohms")],needs=[]))
    monkeypatch.setattr(native,"_completion",generate)
    client=TestClient(server.app)
    question="这篇文献讨论了什么？"
    req=dict(question=question,channel=channel,suggest_title=True,suggest_questions=True)
    r=client.post("/api/native/chat/answer-first",json=req)
    preview,final=[json.loads(line)["data"] for line in r.text.splitlines()]
    assert stages==["answer"] and preview["answer"]==final["answer"]=="结果可在原页查到[S1]。"
    assert preview["suggested_questions"] == final["suggested_questions"] == ["原页使用了什么测量方法？"]
    assert final["title"]=="原页示例" and final["retrieval"]["review_status"]=="basic"
    source,=final["sources"]
    assert source["page_reference"] and source["pdf_page"]==2 and "verified_quote" not in source
    context=final["review_context"]
    req.update(context)
    reviewed=client.post("/api/native/chat/review",json=req)
    assert reviewed.status_code==200, reviewed.text
    data=reviewed.json()
    assert stages==["answer","deferred_citations"] and data["original_answer"]==final["original_answer"]
    assert data["sources"][0]["verified_quote"]=="resistance was five ohms"
    assert data["retrieval"]["added_pages"]==0 and data["retrieval"]["review_status"]=="deep"
    assert client.post("/api/native/chat/review",json={**req,"scope":[]}).status_code==409
    req["pages"][0]["pdf_sha256"]="0"*64
    assert client.post("/api/native/chat/review",json=req).status_code==409
    assert len(stages)==2


@pytest.mark.parametrize("kind,question",[
    ("value","实际读数是多少？"),("conditions","试验采用什么退火条件？"),
    ("cross_study","两篇论文分别有什么实测结果？")])
def test_only_missing_core_evidence_can_trigger_supplement(monkeypatch,tmp_path,hit,native_query_fixture,kind,question):
    monkeypatch.setattr(server,"PILOT",tmp_path)
    monkeypatch.setattr(qa,"generation_settings",lambda *_: ({"model":"mock","provider":"test"}, {},None))
    stages=[]
    def generate(status,connection,key,messages,stage,trace):
        stages.append(stage)
        if stage=="answer":
            return json.dumps(dict(answer="文献研究了互连[S1]。测得五欧姆[S1]。",
                                   question_type=kind,key_points=["测得五欧姆"]))
        assert stage=="deferred_citations"
        data=json.loads(messages[-1]["content"][0]["text"])
        assert [(c["n"],c["text"]) for c in data["claims"]]==[(2,"测得五欧姆")]
        return json.dumps(dict(links=[dict(n=2,id="S1",quote="resistance was five ohms")],
                               needs=[dict(n=1,terms=["title"],gap="背景文献")]))
    monkeypatch.setattr(native,"_completion",generate)
    res=TestClient(server.app).post("/api/native/chat",json=dict(question=question))
    assert res.status_code==200
    data=res.json()
    assert stages==["answer","deferred_citations"]
    assert data["retrieval"]["added_pages"]==0 and data["retrieval"]["review_status"]=="auto"
    assert data["answer"].count("[S1]")==2
    assert {l["n"] for l in data["citation_links"] if l.get("page_reference")}=={1}


def test_adaptive_focus_keeps_all_requested_facts_when_model_abbreviates():
    from web.answer_depth import core_claims, unpack
    from web.anchored_citations import parse_draft
    body,claims,_=parse_draft("A组五欧姆[S1]。B组尚缺数据。", {"S1":{}})
    assert core_claims(body,claims,["A组五欧姆","第二篇的完整结果"])==claims
    raw=json.dumps(dict(answer="举例可选 250 °C。",question_type="general"))
    assert unpack(raw,"为什么会在 250 °C 氧化？","",False)[1]=="general"
    assert unpack(raw,"混合键合有多少种类型？","",False)[1]=="general"
    assert unpack(raw,"实际剪切强度是多少？","",False)[1]=="value"
