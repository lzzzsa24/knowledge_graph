"""Blind paired grading of the old and new answer-first routes on the frozen pilot."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import argparse

import review_answer_first as review
from anchored_answer_first import OUT, call, inputs, old, paired, read, save
from native_direct import sha
from pathlib import Path

LANES = ("deferred", "anchored")
prepare = partial(review.prepare, lanes=LANES, answer_dirs={"deferred": old.OUT, "anchored": OUT})


def grade_batch(qs, reviewer, aspect, attempt):
    review.safe(partial(review.judge_batch, prepare_cases=prepare, complete=call, output=OUT),
                qs, reviewer, aspect, attempt)


def vote_path(q, aspect, i):
    return OUT / "grades" / aspect / f"{q['id']}.{i}.json"


def differs(a, b):
    return any([x["verdict"] for x in a[k]] != [x["verdict"] for x in b[k]] for k in LANES)


def verdicts(q, aspect):
    votes = [read(vote_path(q,aspect,i))["votes"] for i in (1, 2)]
    if differs(*votes):
        votes.append(read(vote_path(q, aspect, 3))["votes"])
    results = []
    for i in range(len(q["turns"])):
        result = {}
        for k in LANES:
            counts = Counter(v[k][i]["verdict"] for v in votes)
            verdict, n = counts.most_common(1)[0]
            result[k] = verdict if n > len(votes) / 2 else "unknown"
        results.append(result)
    return results


def report(questions):
    totals = {k:dict(core=Counter(), support=Counter(), questions=0) for k in LANES}
    elapsed = {k:dict(answers=0, citations=0) for k in LANES}
    shift = Counter()
    answer_lines = ["# 逐题回答与原页证据", ""]
    rows = []
    for q in questions:
        qid = q["id"]
        core = verdicts(q, "core")
        support = verdicts(q, "support")
        rows.append(dict(id=qid, core=core, support=support))
        for k in LANES:
            totals[k]["questions"] += all(t[k] == "correct" for t in core)
        for i,prompt in enumerate(q["turns"],1):
            answer_lines += [f"## {qid} · 第 {i} 轮", "", prompt, ""]
            shift[(support[i-1]["deferred"],support[i-1]["anchored"])] += 1
            for k, directory in (("deferred",old.OUT),("anchored",OUT)):
                totals[k]["core"][core[i-1][k]] += 1
                totals[k]["support"][support[i-1][k]] += 1
                name = f"{qid}.{i}.json"
                a, c = read(directory/"answers"/name), read(directory/"citations"/name)
                elapsed[k]["answers"] += a["seconds"]
                elapsed[k]["citations"] += c["seconds"]
                label = "随正文记来源编号" if k=="anchored" else "事后补找来源"
                answer_lines += ["### "+label, "", a["answer"], "",
                    f"正文评阅 {core[i-1][k]}。核心事实的原页支持 {support[i-1][k]}。", ""]
                refs = {v["id"]:v for v in c["sources"]}
                for link in c["links"]:
                    p=refs[link["id"]]
                    url = f"http://127.0.0.1:8600/api/papers/{p['doc_id']}/pages/{p['pdf_page']}.png"
                    claim = a["answer"][link["start"]:link["end"]]
                    witness = link.get("quote") or link.get("cell_record") or "对应图像"
                    answer_lines.append(f"- {claim}　[{p['title']}，PDF 第 {p['pdf_page']} 页]({url})　{witness}")
                answer_lines.append("")
    times={k:{stage:s/len(questions) for stage,s in stages.items()} for k,stages in elapsed.items()}
    save(OUT/"comparison.json",dict(totals=totals,seconds_per_question=times,rows=rows,
         support_transitions=[dict(old=a,new=b,n=n) for (a,b),n in shift.items()]))
    (OUT/"逐题答卷.md").write_text("\n".join(answer_lines),encoding="utf-8")
    lines=["# 生成时记录候选来源的 30 题对照","",
        "216 篇已发布文献，第 124 代索引，30 题共 38 轮。两版使用相同的已归档检索材料、图像和单元格，追问分别沿用本路线正文。旧版复用已有答卷。GPT-6.2 Sol High 匿名并排重新评阅两版，技术正确性和引用支持分别投票，每项两次，有分歧时再投一次。","","|指标|事后补找来源|随正文记来源编号|","|---|---:|---:|"]
    for name, vals in [
        ("每轮核心均答对的题数 / 30",[totals[k]["questions"] for k in LANES]),
        ("答对轮数 / 38",[totals[k]["core"]["correct"] for k in LANES]),
        ("原页支持全部核心事实的轮数 / 38",[totals[k]["support"]["all"] for k in LANES]),
        ("已备好检索材料后，每题生成正文平均秒数",[round(times[k]["answers"],1) for k in LANES]),
        ("每题后台核验平均秒数",[round(times[k]["citations"],1) for k in LANES])]:
        lines.append(f"| {name} | {vals[0]} | {vals[1]} |")
    lines.extend(["","每题用时为该步骤各轮成功处理时间之和除以 30，含模型服务等待。两次运行时段不同，未计检索、外部重试和前端渲染。","",
                  "## 原页支持变化","","|旧版评阅|新版评阅|轮数|","|---|---|---:|"])
    for (a,b),n in sorted(shift.items()):
        lines.append(f"| {a} | {b} | {n} |")
    lines.extend(["", "## 两道原页复查", "",
        "HB26-H003 的旧版将断裂位置关联到表格。新版把这句话关联到 PDF 第 3 页（S5）。第 3 页右栏和图 3 共同解释，11.2 J/m² 来自环氧胶或 BCB 聚合物的断裂。这一页直接支持该区分。",
        "", "HB26-H076 的新版为 0.4 mm 裸片的 758/760、99.7% 记下了正确的 PDF 第 6 页（S7）。根据原 PDF 的页面图像，图 16 上方段落确实给出了这两个数。重放时，该页提供给后台的文本是乱码，核验未取得短引；网页可点开候选页，本轮自动统计仍以实际核验结果为准。"])
    if all((OUT/"timing"/f"{qid}.{lane}.json").exists() for qid in old.TIMING_IDS for lane in ("inline","anchored")):
        lines.extend(["","## 交替顺序的六题计时","",
                  "在同一轮次串行重放相同材料，交替安排先后次序。计到完整正文返回，在线版若另需修正短引，耗时另计。","",
                  "|题号|常规版正文及短引（秒）|试验版正文及编号（秒）|","|---|---:|---:|"])
        times_by_lane = {"inline":[], "anchored":[]}
        for qid in old.TIMING_IDS:
            for lane in times_by_lane:
                times_by_lane[lane].append(read(OUT/"timing"/f"{qid}.{lane}.json")["seconds"])
            lines.append(f"| {qid} | {times_by_lane['inline'][-1]:.1f} | {times_by_lane['anchored'][-1]:.1f} |")
        lines.append(f"| 算术平均 | {sum(times_by_lane['inline'])/6:.1f} | {sum(times_by_lane['anchored'])/6:.1f} |")
    lines.extend(["","[逐题查看两版正文、对应原页与逐条评阅](逐题答卷.md)"])
    (OUT/"对照结果.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    print(totals,times,flush=True)


def time_six():
    from web import anchored_citations
    for index, qid in enumerate(old.TIMING_IDS):
        row = read(old.BASE / "answers/native" / f"{qid}.1.json")
        messages = old.restore(next(c["messages"] for c in row["trace"]["calls"] if c["stage"]=="answer"))
        order = ("inline", "anchored") if index % 2 == 0 else ("anchored", "inline")
        for lane in order:
            path = OUT/"timing"/f"{qid}.{lane}.json"
            if not path.exists():
                supplied = messages if lane=="inline" else anchored_citations.body_messages(messages, [])
                body, usage, seconds = review.safe(call, supplied, f"{qid}-timing-{lane}")
                if lane == "anchored":
                    anchored_citations.parse_draft(body, {entry[0] for entry in row["trace"]["pages"]})
                save(path, dict(order=order, seconds=seconds, answer=body, usage=usage))
                print("timing", qid, lane, seconds, flush=True)


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--timing",action="store_true")
    cli.add_argument("--after-answers",action="store_true",
                     help="Wait for all archived answers and citations, then run paired timing and grading.")
    cli.add_argument("--workers",type=int,choices=(1,2),default=2)
    args=cli.parse_args()
    qs,_,_=inputs()
    if args.timing:
        time_six()
        return
    if args.after_answers:
        import time
        paths = [OUT/"citations"/f"{q['id']}.{i}.json" for q in qs for i in range(1,len(q["turns"])+1)]
        while not all(path.exists() for path in paths):
            time.sleep(5)
        time_six()
    reviewer=review.rubric.Review()
    paired.write_once(OUT/"grading_lock.json",dict(lanes=LANES, model="gpt-6.2-sol",effort="high",
        reviewer_sha256=sha(Path(review.__file__)), runner_sha256=sha(Path(__file__))))
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for attempt in (1,2,3):
            futures=[]
            for aspect,size in (("core",4),("support",2)):
                todo=[q for q in qs if not vote_path(q,aspect,attempt).exists() and
                      (attempt<3 or differs(*[read(vote_path(q,aspect,j))["votes"] for j in (1,2)]))]
                for i in range(0,len(todo),size):
                    futures.append(pool.submit(grade_batch,todo[i:i+size],reviewer,aspect,attempt))
            for f in futures:
                f.result()
    report(qs)


if __name__=="__main__":
    main()
