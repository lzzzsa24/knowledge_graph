"""Report scores and evidence diagnostics for the paired chart benchmark."""

from collections import Counter
from statistics import mean, median

import grade_standard_benchmark as grading
from run_chart_evidence_benchmark import OUT, POINTS, ROUTES, RUN, collect, load_questions, read, v1, visible_body
from evidence_inputs import source_inputs


def scores():
    result = {}
    for completed in sorted((RUN / "grades").glob("*/*/result.json")):
        judge = completed.parent.name
        payload = read(completed.with_name("input.json"))
        for grade in read(completed)["grades"]:
            point = payload["keys"][grade["id"]]
            key = (point["question"], point["lane"], judge)
            assert key not in result
            result[key] = {"sha256": point["answer_sha256"],
                           "points": {name: grade[name] for name in POINTS}}
    return result


def actual_references(row, body):
    view = {**row, "result": {**row["result"], "answer": body}}
    return grading.cited_sources(view)


def key(ref):
    return ref["doc_id"], int(ref["pdf_page"])


def stats_for(items):
    return {"answers": len(items),
            "average_score": round(mean(row["score"] for row in items), 3),
            "full": sum(row["score"] == 4 for row in items),
            "zero": sum(row["score"] == 0 for row in items),
            "page_in_context": sum(row["page_in_context"] for row in items),
            "page_image_in_context": sum(row["page_image_in_context"] for row in items),
            "exact_crop_delivered": sum(row["exact_crop_delivered"] for row in items),
            "page_cited_first": sum(bool(row["first_ids"]) for row in items),
            "page_cited_final": sum(bool(row["final_ids"]) for row in items),
            "full_and_cited": sum(row["score"] == 4 and bool(row["first_ids"]) for row in items),
            "judge_disagreement_answers": sum(bool(row["disagreement"]) for row in items),
            "judge_disagreement_points": sum(len(row["disagreement"]) for row in items),
            "median_visible_seconds": round(median(row["visible_seconds"] for row in items), 2),
            "median_total_seconds": round(median(row["total_seconds"] for row in items), 2)}


def report():
    questions = load_questions()
    results = scores()
    lock = read(RUN / "run_lock.json")
    rows = []
    for q in questions:
        ref = q["source"]
        target = key(ref)
        for lane in ROUTES:
            row, digest = collect(q, lane)
            first = visible_body(row)
            final = row["result"]["answer"]
            by_judge = {}
            for judge in grading.JUDGES:
                marked = results[(q["id"], lane, judge)]
                assert marked["sha256"] == digest
                by_judge[judge] = marked["points"]
            scores_by_judge = [sum(points[p]["score"] for p in POINTS) for points in by_judge.values()]
            disagreement = [p for p in POINTS if len({points[p]["score"] for points in by_judge.values()}) > 1]
            evidence = source_inputs(row).get(target, [])
            image_hashes = {value for kind, value in evidence if kind == "image"}
            visuals = row["trace"].get("visuals", [])
            exact = any(v["doc_id"] == target[0] and v["page"] == target[1] and v.get("image_sent")
                        and v.get("image_kind") == "crop"
                        and v["label"] == ref["label"] and v.get("digest") in image_hashes for v in visuals)
            citations = actual_references(row, first)
            first_ids = [r["id"] for r in citations if key(r) == target]
            final_ids = [r["id"] for r in actual_references(row, final) if key(r) == target]
            rows.append({"id": q["id"], "category": q["category"], "lane": lane, "score": mean(scores_by_judge),
                         "judges": by_judge, "disagreement": disagreement, "page_in_context": bool(evidence),
                         "page_image_in_context": bool(image_hashes),
                         "exact_crop_delivered": exact, "first_ids": first_ids, "final_ids": final_ids,
                         "visible_seconds": row["visible_seconds"], "total_seconds": row["seconds"],
                         "first_answer": first, "final_answer": final,
                         "citations": [dict(id=s["id"], title=s.get("title", s["doc_id"]), page=s["pdf_page"])
                                       for s in citations],
                         "answer_sha256": digest})
    assert len(results) == len(rows) * len(grading.JUDGES) == 128
    summary = {lane: {group: stats_for([r for r in rows if r["lane"] == lane and
                                        (group == "全部" or r["category"] == group)])
                      for group in ("全部", "图像证据", "表格证据")} for lane in ROUTES}
    v1.save(OUT / "32道题测试结果.json", {"version": lock["edition"], "summary": summary, "answers": rows,
                                         "input_sha256": lock["files"], "judges": grading.JUDGES})
    lines = ["# 混合键合图表证据专项测试结果", "",
             "两条路线各答 32 题，共 64 份首答。每题都使用同一题面和独立会话。"
             f"文献索引为第 {lock['generation']} 代，共 {lock['corpus_documents']} 份 PDF。"
             "作答为 GPT‑6.2 Sol High。自动评分为 GPT‑6.2 Sol 与 GPT‑6.1 Sol，均为 Medium。", "",
             "| 路线 | 题目 | 平均技术分 /4 | 技术满分 | 技术零分 | 作答输入含目标原页证据 | 初答引用目标页 | 技术满分且初答引用目标页 | 首答中位耗时 |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for lane, groups in summary.items():
        for group, stat in groups.items():
            n = stat["answers"]
            lines.append(f"| {ROUTES[lane]} | {group} | {stat['average_score']:.2f} | {stat['full']}/{n} | "
                         f"{stat['zero']}/{n} | {stat['page_in_context']}/{n} | {stat['page_cited_first']}/{n} | "
                         f"{stat['full_and_cited']}/{n} | {stat['median_visible_seconds']:.1f} s |")
    lines.extend(["", "## 指标口径", "",
                  "- 技术分为两名裁判的逐题平均分。「技术满分」要求两位都给 4 分。评分使用首次用户可见的回答正文。",
                  "- 作答输入含目标原页证据指本题预先核定的 PDF 页已有可核的输入片段或图像。从同页召回的片段可能遗漏所需的图表。",
                  "- 首答引用指正文引文编号实际映射到目标原页。与答对同时出现，可检验答出关键内容并给出可追溯的来源。"
                  "引文编号与页码连通本身只证明出处定位。",
                  "- 目标页有图片送入时，另核对能否确认送入了指定图表的裁图。正确的文本化表格或其他证据形式同样可能支持作答。",
                  "- 这是当前两条网页问答路线的端到端测试。论文标题随问题给出，任务是定位该论文中所需的证据并正确使用。"
                  "样本按图表证据选取，因此结论适用于本次专项任务。",
                  "- 逐题核对时发现原 CT10 所需 KAM 数值在正文完整复述。正式版用 Gc 中位数和四分位范围题替换它，"
                  "补测同题的两条路线，其余 31 题沿用同一文献快照和同一模型下的原答卷。",
                  "- 耗时使用成功答卷的记录，包含该次索引访问和生成。小样本包含冷启动，失败尝试不计入中位数或技术分。", "",
                  "## 检索与作答", ""])
    for lane, info in summary.items():
        result = info["全部"]
        buckets = Counter((r["page_in_context"], r["score"] == 4) for r in rows if r["lane"] == lane)
        lines.append(f"- **{ROUTES[lane]}**　已进目标页但技术分未满 {buckets[True, False]} 题，目标页未进入可核上下文且技术分未满 "
                     f"{buckets[False, False]} 题。目标页有图片输入 {result['page_image_in_context']} 题，"
                     f"其中确认送入该题所需的图表裁图 {result['exact_crop_delivered']} 题。"
                     f"核验后正文引用目标页 {result['page_cited_final']} 题。"
                     f"两裁判在 {result['judge_disagreement_answers']} 题的 {result['judge_disagreement_points']} 个分项有分歧。"
                     f"整条流程中位耗时 {result['median_total_seconds']:.1f} s。")
    counts = Counter()
    for index in range(0, len(rows), 2):
        demo, native = rows[index:index + 2]
        assert demo["id"] == native["id"]
        compare = (demo["score"] > native["score"]) - (demo["score"] < native["score"])
        counts[compare] += 1
    lines.extend(["", f"逐题比较技术分，自建 RAG 高 {counts[1]} 题，RAG-Anything mix 高 {counts[-1]} 题，同分 {counts[0]} 题。", "",
                  "## 原答卷中的三个例子", "",
                  "- CT10 比较两种介质的 Gc 中位数与四分位范围。自建 RAG 找到了同页正文的均值并说明缺图。"
                  "RAG-Anything mix 读出了中位数 2.84 和 2.41 J/m²，以及两组的中间 50% 区间。",
                  "- CT31 的 RAG-Anything mix 作答输入含目标页的图 7 裁图，内容是对准靶标。该题所需的表 1 只到了可见正文所述的截断片段，"
                  "没有表 1 图片，答卷没有给出题目所问的最高和最低良率组。",
                  "- CT05 的两条路线都没有收到所需图像。给同一作答模型提供原页后，它读出约 237、198、215、229 MPa，双评均为 4/4。"
                  "这次诊断仅影响对该题失败原因的解释。", "",
                  "## 文件", "",
                  "- [题面](32道题题面.md)", "- [参考答案和逐项评分](参考答案与评分规则.md)",
                  "- [逐题得分与实际回答](逐题得分与实际回答.md)", "- [机器可读测试结果](32道题测试结果.json)", ""])
    if (OUT / "CT05提供原页的诊断.md").is_file():
        lines.extend(["- [CT05 提供原页诊断](CT05提供原页的诊断.md)", ""])
    (OUT / "测试结果.md").write_text("\n".join(lines), encoding="utf-8")
    detail = ["# 逐题得分与实际回答", "", "下列引文编号保留答卷原样，号码各题独立。技术分来自首答。", ""]
    for q in questions:
        detail.extend([f"## {q['id']}", "", q["question"], "", f"**参考答案**　{q['gold']}", ""])
        for r in (r for r in rows if r["id"] == q["id"]):
            detail.extend([f"### {ROUTES[r['lane']]} · {r['score']:g}/4", "",
                           f"目标页进入作答输入 {'是' if r['page_in_context'] else '否'}。"
                           f"目标页有图片输入 {'是' if r['page_image_in_context'] else '否'}。目标页初答引文 "
                           f"{'、'.join(r['first_ids']) or '无'}。首答 {r['visible_seconds']:g} s。", "",
                           "**首次回答**", "", r["first_answer"], ""])
            if r["citations"]:
                detail.extend(["**首答引文对应页**", ""] + [
                    f"- {s['id']}　《{s['title']}》 PDF 第 {s['page']} 页" for s in r["citations"]] + [""])
            detail.extend(["**双评逐项理由**", ""])
            for point in POINTS:
                desc = " / ".join(f"{name} {parts[point]['score']:g} 分：{parts[point]['reason']}"
                                  for name, parts in r["judges"].items())
                detail.append(f"- {point}　{desc}")
            detail.append("")
    (OUT / "逐题得分与实际回答.md").write_text("\n".join(detail), encoding="utf-8")
    print("\n".join(lines[:22]))


if __name__ == "__main__":
    report()
