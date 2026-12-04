"""Write the per-question comparison and figures for the direct mix pilot."""

from collections import Counter
import json
from statistics import mean, median

from grade_native_direct import BASE, OUT, LANES, consensus, inputs, read, save, sha


CITATIONS = {"all": "全支撑", "some": "部分", "none": "无", "unknown": "待定", "na": "不适用"}


def rows_for(question, adjudication):
    qid = question["id"]
    old_review = read(BASE / "grades" / f"{qid}.json")["consensus"]["native"]
    old_scores = adjudication["deliberations"].get(qid, {}).get("after", {}).get("native", old_review["scores"])
    ballot = read(OUT / "grades" / f"{qid}.json")
    rows = {lane: consensus(ballot["opinions"], lane) for lane in LANES}
    verified_counts = ballot["source_counts"]
    output = []
    for i, prompt in enumerate(question["turns"]):
        previous = read(BASE / "answers/native" / f"{qid}.{i+1}.json")
        path = OUT / "answers" / f"{qid}.{i+1}.json"
        if sha(path) != ballot["direct_sha256"][i]:
            raise ValueError(f"Reviewed answer changed {qid}.{i+1}")
        direct = read(path)
        if direct["prompt"] != previous["prompt"] or prompt != direct["prompt"]:
            raise ValueError(f"Different question in a pair {qid}.{i+1}")
        app = dict(**rows["application"][i], published_score=old_scores[i],
                   published_citations=old_review["citations"][i],
                   seconds=previous["seconds"], cited_pages=verified_counts["application"][i])
        plain = dict(**rows["direct"][i], seconds=direct["seconds"], cited_pages=verified_counts["direct"][i],
                     native_status=direct["status"], stages=[v["stage"] for v in direct["calls"]])
        output.append(dict(application=app, direct=plain))
    return dict(id=qid, group=question["section"], questions=question["turns"], turns=output)


def complete(case, lane, score_key="score"):
    values = [t[lane][score_key] for t in case["turns"]]
    return None if None in values else all(v == 2 for v in values)


def summarize(questions, lane):
    turns = [t[lane] for q in questions for t in q["turns"]]
    time_by_question = [sum(t[lane]["seconds"] for t in q["turns"]) for q in questions]
    states = Counter(complete(q, lane) for q in questions)
    return dict(questions=len(questions), fully_answered=states[True], undecided=states[None],
                turns=len(turns), full_turns=sum(v["score"] == 2 for v in turns),
                citations=dict(Counter(v["citations"] for v in turns)),
                with_located_citations=sum(v["cited_pages"] > 0 for v in turns),
                cited_pages=sum(v["cited_pages"] for v in turns),
                median_turn=round(median(v["seconds"] for v in turns), 2),
                median_question=round(median(time_by_question), 2),
                mean_question=round(mean(time_by_question), 2))


def technical_transitions(questions, published=False):
    transitions = Counter()
    for q in questions:
        previous = complete(q, "application", "published_score" if published else "score")
        direct = complete(q, "direct")
        label = ("undecided" if None in (previous, direct) else "both" if previous and direct
                 else "application_only" if previous else "direct_only" if direct else "neither")
        transitions[label] += 1
    return dict(transitions)


def format_cell(case, lane, field):
    if field == "score":
        return " / ".join("待定" if t[lane][field] is None else str(t[lane][field]) for t in case["turns"])
    return " / ".join(CITATIONS[t[lane][field]] for t in case["turns"])


def main():
    questions, _, protocol = inputs()
    if read(OUT / "run_lock.json") != protocol:
        raise ValueError("Answer protocol and locked input differ")
    adjudication = read(BASE / "audit-pilot-adjudication.json")
    cases = [rows_for(q, adjudication) for q in questions]
    totals = {lane: summarize(cases, lane) for lane in LANES}
    after_first_pair = {lane: summarize(cases[2:], lane)["median_question"] for lane in LANES}
    original = sum(complete(q, "application", "published_score") is True for q in cases)
    original_cites = Counter(t["application"]["published_citations"] for case in cases for t in case["turns"])
    paired = technical_transitions(cases)
    original_paired = technical_transitions(cases, published=True)
    native_turns = [t["direct"] for q in cases for t in q["turns"]]
    visual = sum("native_vision_answer" in t["stages"] for t in native_turns)
    no_context = sum(t["native_status"] == "no_context" for t in native_turns)
    groups = {}
    for group in dict.fromkeys(q["group"] for q in cases):
        selected = [q for q in cases if q["group"] == group]
        groups[group] = {lane: summarize(selected, lane) for lane in LANES}
    seconds_delta = [sum(t["direct"]["seconds"] - t["application"]["seconds"] for t in q["turns"])
                     for q in cases]
    faster = sum(delta < 0 for delta in seconds_delta)
    save(OUT / "comparison.json", dict(protocol=protocol, totals=totals,
                                      historical_application_complete=original, same_review=paired,
                                      versus_published=original_paired, groups=groups, rows=cases,
                                      historical_application_citations=dict(original_cites),
                                      median_question_excluding_first_pair=after_first_pair,
                                      native_vision_turns=visual, native_no_context_turns=no_context,
                                      native_faster_questions=faster,
                                      median_paired_question_delta=round(median(seconds_delta), 2)))
    lines = [
        "# 原生 mix 与项目接入版首轮 30 题对照",
        "",
        f"题面 {protocol['edition']}，30 题 38 轮。语料 {protocol['available_documents']} 篇，"
        f"冻结索引第 {protocol['generation']} 版。生成统一使用 GPT-6.2 Sol High 和现有 mix 检索参数。",
        "",
        f"原生直答调用 RAG-Anything {protocol['packages']['raganything']} 的 aquery，配套 "
        f"LightRAG {protocol['packages']['lightrag-hku']}。原生视觉路径可用，正文由框架提示词生成。"
        "初轮项目接入版答卷按原存档读取。两条路线用同一评分册匿名评阅两次，"
        "分数或引用分类有分歧时交第三次评阅。",
        "",
        f"原生触发视觉生成 {visual} 轮，框架返回无检索上下文 {no_context} 轮。",
        "",
        "| 路线 | 答全题 | 答全轮 | 引用全支撑 | 部分支撑 | 无支撑 | 待定 | 不适用 | 每题耗时中位数 | 每轮耗时中位数 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    labels = dict(application="项目接入版", direct="原生 mix 直答")
    for lane, s in totals.items():
        citation = s["citations"]
        lines.append(f"| {labels[lane]} | {s['fully_answered']}/30 | {s['full_turns']}/38 | "
                     f"{citation.get('all', 0)} | {citation.get('some', 0)} | {citation.get('none', 0)} | "
                     f"{citation.get('unknown', 0)} | {citation.get('na', 0)} | "
                     f"{s['median_question']:.2f} s | {s['median_turn']:.2f} s |")
    lines.extend((
        "", f"首轮网页已发布的接入版成绩为 {original}/30，引文全支撑 {original_cites['all']}/38 轮。"
        "对照使用同批 30 题原答。后续发布的 HB26-X005 单题修复保有独立记录。",
        "下表技术分采用本次共同盲评，括号中另列首轮网页技术分。",
        f"同题共同盲评中，两者答全 {paired.get('both', 0)} 题，仅接入版 {paired.get('application_only', 0)} 题，"
        f"仅原生 {paired.get('direct_only', 0)} 题，两者均未答全 {paired.get('neither', 0)} 题，"
        f"待定 {paired.get('undecided', 0)} 题。",
        "多轮题每轮均得 2 分才计为答全。引用按轮计，仅核对答卷实际标记的来源。"
        "无支撑包括缺少可用引文及所引原页无法支撑核心事实。耗时为各题答复轮次累加，"
        "统计范围涵盖检索和生成，评阅时间另计。",
        f"首批两题含各路线启动阶段的影响。剔除这两题后，接入版和原生版每题耗时中位数分别为 "
        f"{after_first_pair['application']:.2f} 秒和 {after_first_pair['direct']:.2f} 秒。"
        f"原生在 {faster}/30 题用时更短。两批在不同时间运行，接入版按路线串行答题，"
        "原生最多同时答两题。耗时反映各自运行条件，逐题用时也可能受服务负载影响。",
        "",
        "## 逐题结果",
        "",
        "| 题号 | 接入版技术分 (首轮) | 原生技术分 | 接入版引用支撑 | 原生引用支撑 | 接入版秒 | 原生秒 | 原生减接入版 |",
        "| --- | --- | --- | --- | --- | ---: | ---: | ---: |",
    ))
    for q in cases:
        t = q["turns"]
        old = " / ".join(str(x["application"]["published_score"]) for x in t)
        app_time = sum(x["application"]["seconds"] for x in t)
        direct_time = sum(x["direct"]["seconds"] for x in t)
        lines.append(f"| {q['id']} | {format_cell(q, 'application', 'score')} ({old}) | "
                     f"{format_cell(q, 'direct', 'score')} | {format_cell(q, 'application', 'citations')} | "
                     f"{format_cell(q, 'direct', 'citations')} | {app_time:.2f} | {direct_time:.2f} | "
                     f"{direct_time-app_time:+.2f} |")
    output = OUT / "原生mix与接入版逐题对照.md"
    output.write_text("\n".join(lines)+"\n", encoding="utf-8")
    print(json.dumps(dict(totals=totals, paired=paired, historical_application_complete=original,
                          native_vision_turns=visual, no_context=no_context, groups=groups),
                     ensure_ascii=False), flush=True)
    print(output)


if __name__ == "__main__":
    main()
