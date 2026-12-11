import hashlib
import json

import numpy as np
import pymupdf
import pytest
from nano_vectordb import NanoVectorDB
from fastapi.testclient import TestClient

from kg_pilot import codex_subscription, cross_paper, qa
from kg_pilot.native_query import reader
from web import server
from web import study_evidence


def test_comparison_planner_does_not_expand_a_single_document():
    assert not cross_paper.comparison_candidate("比较这两篇论文", [], 1)
    assert not cross_paper.comparison_candidate("试验使用了哪种光源？", [], 4)
    assert cross_paper.comparison_candidate("分别说明两篇论文如何测量。", [], 4)
    assert cross_paper.subjects('{"subjects":[]}') == []
    assert cross_paper.subjects('{"subjects":[{},{}]}') == []
    assert cross_paper.subjects("not JSON") == []


def test_generic_publisher_word_and_independent_evidence():
    catalog = {"a": {"title":"Surface finish", "publisher":"Full Works"},
               "b": {"title":"Complete measurements", "authors":["B. Writer"]}}
    assert set(cross_paper.subject_scope("full surface inspection",catalog)) == {"a","b"}
    assert set(cross_paper.subject_scope("Writer",catalog)) == {"b"}
    facets = [{"documents":["a","b"]}, {"documents":["b"]}]
    assert cross_paper.covers_subjects(facets,[{"doc_id":"a"},{"doc_id":"b"}])
    assert not cross_paper.covers_subjects(facets,[{"doc_id":"b"},{"doc_id":"unrelated"}])


def test_only_missing_study_searches_and_completed_paper_is_excluded(tmp_path, monkeypatch):
    from web import native
    page = dict(id="S4", doc_id="a", pdf_page=2, title="Study A",text="Copper resistance was 9 ohms.")
    plan = [dict(need="resistance",source="S4",complete=True,quotes=["9 ohms"],terms=["Kelvin"]),
            dict(need="chain",source="S4",complete=True,quotes=["9 ohms"],terms=["daisy chain"])]
    def rank(pilot,gaps,existing,corpus,opener):
        assert gaps[0]["terms"] == ["daisy chain"] and set(corpus) == {"b"}
        return [("b",3)]
    monkeypatch.setattr(study_evidence,"select_pages",rank)
    monkeypatch.setattr(native,"source_pages",lambda *a,**kw:([dict(doc_id="b",title="Study B",pdf_page=3,
                                                                  text="The chain measured 15 ohms.")],{}))
    docs = {d:dict(sha256=d,title=d,local_path=d,pages=4) for d in "ab"}
    new,text,check = study_evidence.supplement(tmp_path,"cross study",[page],docs,docs,
                                               lambda m:json.dumps({"studies":plan}))
    assert [s["complete"] for s in check["studies"]]==[True,False]
    assert [p["id"] for p in new]==["S5"] and "[S4]" in text and "15 ohms" in text
    assert not study_evidence.parse_studies(json.dumps({"studies":[dict(plan[0],quotes=["10 ohms"]),plan[1]]}),
                                            {"S4":page})[0]["complete"]


@pytest.mark.parametrize("legacy", [False, True])
def test_web_comparison_finds_second_paper_outside_graph_refs(tmp_path, monkeypatch, legacy):
    monkeypatch.setattr(server, "PILOT", tmp_path)
    root = tmp_path / "framework/native_library"
    store = tmp_path / "store"
    for path in (root, store, tmp_path/"collection", tmp_path/"catalog"):
        path.mkdir(parents=True)
    records = [("alpha","Blue coating measurements","Alpha","The blue coating measured five microns."),
               ("beta","Green coating measurements","Beta","The green coating measured ten microns.")]
    vectors = np.eye(2,1024,dtype=np.float32)
    db = NanoVectorDB(1024,storage_file=str(store/"vdb_chunks.json"))
    docs, catalog, chunks = {}, [], {}
    for i,(doc,title,author,body) in enumerate(records):
        path=tmp_path/"collection"/(doc+".pdf")
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((40,60),body)
            pdf.save(path)
        meta=dict(title=title,sha256=hashlib.sha256(path.read_bytes()).hexdigest(),pages=1,chunks=1,index="library")
        docs[doc]=meta
        catalog.append(dict(**meta,doc_id=doc,authors=[author],local_path=str(path)))
        chunks[doc]=dict(full_doc_id=doc,page_idx=0,content=body)
        db.upsert([dict(__id__=doc,__vector__=vectors[i],full_doc_id=doc)])
    db.save()
    (store/"kv_store_text_chunks.json").write_text(json.dumps(chunks))
    (root/"manifest.json").write_text(json.dumps(dict(documents=docs,storage="store",generation=1)))
    (tmp_path/"catalog/papers.json").write_text(json.dumps(catalog))

    class Encoder:
        def encode(self, queries, **kwargs):
            return vectors[[0,0,1,1]]

    monkeypatch.setattr(qa,"retrieval_model",Encoder)
    def graph(pilot,manifest,documents,question,history,complete,instruction):
        assert set(documents)==set(docs)
        return complete(question,instruction.format(context_data="Reference Document List (refs):\n[1] KGREF1"),
                        history,{"KGREF1":("alpha",1,1,"alpha")})
    monkeypatch.setattr(reader,"query",graph)
    both=True
    def completion(messages,*args,**kwargs):
        if messages[0]["content"] == cross_paper.PLAN_INSTRUCTION:
            return json.dumps({"subjects":[{"identity":r[2],"lookup":r[1]} for r in records]}),{},"mock"
        if messages[0]["content"] == study_evidence.INSTRUCTION:
            return json.dumps({"studies":[dict(need=r[1],source=f"S{i}",complete=True,quotes=[r[-1]])
                                           for i,r in enumerate(records,1)]}),{},"mock"
        prompt=messages[-1]["content"][0]["text"]
        if prompt.startswith('{"question"'):
            payload = json.loads(prompt)
            links = [dict(n=c["n"], id=sid, quote=records[int(sid[1:])-1][-1])
                     for c in payload["claims"] for sid in c["hints"]]
            return json.dumps(dict(links=links, needs=[], advice=[])), {}, "mock"
        assert "Blue coating measurements" in prompt and "Green coating measurements" in prompt
        assert records[0][-1] in prompt and records[1][-1] in prompt
        return json.dumps(dict(answer="五微米[S1]。"+("十微米[S2]。" if both else ""),
                               answerability="supported",quotes={"S1":records[0][-1],"S2":records[1][-1]})),{},"mock"
    monkeypatch.setattr(codex_subscription,"run_subscription",completion)
    client=TestClient(server.app)
    def ask():
        result=client.post("/api/native/chat",params={"legacy":legacy},json={"question":"比较 Alpha 的研究与另一篇测绿色涂层的论文，各给出厚度。"})
        assert result.status_code==200, result.text
        return result.json()
    result=ask()
    assert {s["doc_id"] for s in result["sources"]}=={"alpha","beta"}
    if legacy:
        assert result["answerability"]=="supported"
    else:
        assert result["retrieval"]["review_status"]=="auto"
        assert {l["quote"] for l in result["citation_links"]} == {r[-1] for r in records}
    both=False
    incomplete_citations = ask()
    if legacy:
        assert incomplete_citations["answerability"] == "supported"  # Retain the model's content self-assessment.
    assert any("比较对象" in w for w in incomplete_citations["warnings"])
