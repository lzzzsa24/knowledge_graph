"""Rebuild a self-contained local demonstration from V1 answers and PDF pages."""
from pathlib import Path
from html import escape as e
from hashlib import sha256
import json, re, base64, subprocess
from urllib.request import urlopen
from urllib.parse import quote

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"outputs/V1.0"
BASE=ROOT/"pilot/evaluation/private/hb_v1_20261206"
WEB="http://127.0.0.1:8600/"
CO="doc_21c2dbaca7d64dc44d1d"
OX="journals_s44172-026-00649-w"
BCB="doc_9dbcb2fe0520de6dcc13"
LOW="doc_05e6c796f24ed09dce60"
def read(path):
    return json.loads(path.read_bytes())
docs={p["doc_id"]:p for p in read(ROOT/"pilot/catalog/papers.json")}
manifest=read(ROOT/"pilot/framework/native_library/manifest.json")
scope=manifest["documents"]
assert len(scope)==216 and sum(p["pages"] for p in scope.values())==2805 and manifest["generation"]==124
assert sum(p["chunks"] for p in scope.values())==8759
def api(name):
    return json.load(urlopen(WEB+"api/"+name, timeout=15))
taxonomy=api("taxonomy")
summary=api("summary")
assert taxonomy["classified"]==sum(taxonomy["category_counts"].values())==216
assert (summary["claims"],summary["samples"])==(1463,1320)
def app(label,path):
    return f'<a target="_blank" rel="noopener" href="{e(WEB+"#/"+path)}">{e(label)} ↗</a>'
def path_for(doc,n):
    path=Path(docs[doc]["local_path"])
    assert 1<=n<=scope[doc]["pages"] and sha256(path.read_bytes()).hexdigest()==scope[doc]["sha256"]
    return path
def pdf(doc,n,label):
    path=path_for(doc,n).relative_to(ROOT).as_posix()
    return f'<a href="../../{quote(path)}#page={n}" target="_blank" rel="noopener">{e(label)} ↗</a>'
def page(doc,n,description):
    raw=subprocess.check_output(["pdftoppm","-f",str(n),"-l",str(n),"-scale-to","1800","-singlefile","-png",str(path_for(doc,n))])
    assert raw.startswith(b"\x89PNG")
    return f'''<details class="orig"><summary>PDF 第 {n} 页　{e(description)}</summary>
    <p>{e(docs[doc]["title"])}　{pdf(doc,n,"打开本地 PDF")}</p>
    <img loading="lazy" alt="{e(description)}" src="data:image/png;base64,{base64.b64encode(raw).decode()}"></details>'''
def row(q,lane="native"):
    p=BASE/("professional" if q.startswith("HB") else "standard")/"answers"/lane/f"{q}.1.json"
    r=read(p)
    assert r["status"]=="answered" and r["id"]==q and r["lane"]==lane
    return r
def answer(q,lane="native",opened=False):
    r=row(q,lane)["result"]
    label="RAG-Anything mix" if lane=="native" else "自建 RAG"
    ids=set(re.findall(r"\[(S\d+)\]",r["answer"]))
    links=[f'<li>{pdf(s["doc_id"],s["pdf_page"],s["id"]+" · PDF 第 "+str(s["pdf_page"])+" 页")}　{e(s["title"])}</li>'
           for s in r["sources"] if s["id"] in ids]
    body=re.sub(r"\*\*(.+?)\*\*",r"<b>\1</b>",e(r["answer"]))
    return f'''<details {"open" if opened else ""}><summary>{label} · 本轮实答</summary><div class="answer">{body}</div>
    <details><summary>查看本条回答关联的原页（{len(links)}）</summary><ul>{"".join(links)}</ul>
    <small>编号仅在本条回答内有效。页码表示来源位置，每条结论仍需核对。</small></details></details>'''
def question(q):
    return f'<blockquote><small>{q}</small><br>{e(row(q)["prompt"])}</blockquote>'
def metrics():
    parts=[]
    current=(ROOT/"pilot/evaluation/published/current.txt").read_text(encoding="utf-8").splitlines()
    for suite,label,num in [("standard","通用能力",256),("professional","专业文献",238)]:
        run=f"hb-v1-{suite}-{num}-20261206"
        title=f"{label} · {num} 题"
        if run not in current:
            parts.append(f"<article><h3>{title}</h3><p>整套双评尚未发布。下方案例可独立查看，不据此推算总分。</p></article>")
            continue
        data=read(ROOT/f"web/static/evaluation/{run}-scores.json")
        assert run==data["run_id"] and len(data["by_question"])==num
        lines=[]
        for l,name in [("native","RAG-Anything mix"),("demo","自建 RAG")]:
            t=data["timing"][l]
            if suite=="standard":
                s=data["routes"][l]
                assert s["graded"]==256
                score=f'{s["score"]:g} / 1024 分 · {100*s["score"]/1024:.1f}%'
                sub="四项技术分取双评均值"
            else:
                s=data["professional"][l]
                score=f'{s["complete"]} / 238 题 · {100*s["complete"]/238:.1f}%'
                sub=f'全轮答全 · 待判 {s["unresolved"]} 题<br>两位均认可跨研究证据齐全 {t["covered"]}/{t["targets"]} 题'
            lines.append(f'<p>{name}<br><b>{score}</b><br><small>{sub}<br>并发测试平均 {t["visible"]} 秒看到正文，含核验 {t["elapsed"]} 秒</small></p>')
        if suite=="standard":
            breakdown=[(category,*(f'{v[l]["score"]:g}/{v[l]["max_score"]}' for l in ("native","demo")))
                       for category,v in data["by_category"].items()]
            unit="技术分"
        else:
            groups={}
            for q in read(ROOT/"web/static/evaluation/release-banks.json")[suite]["questions"]:
                groups.setdefault(q["group"],[]).append(data["by_question"][q["id"]])
            breakdown=[(category,*(f'{sum(q[l]["score"]==2 for q in rows)}/{len(rows)}' for l in ("native","demo")))
                       for category,rows in groups.items()]
            unit="答全题数"
        table='<table><thead><tr><th>'+unit+'</th><th>框架</th><th>自建</th></tr></thead><tbody>'
        table+="".join(f'<tr><td>{e(label)}</td><td>{a}</td><td>{b}</td></tr>' for label,a,b in breakdown)
        table+='</tbody></table>'
        parts.append(f'<article><h3>{title}</h3>{"".join(lines)}{table}{app("查看逐题评分","evaluation?run="+run)}</article>')
    return "".join(parts)
def build():
    bars="".join(f'<div class="bar"><span>{e(c["label"])}</span><i><em style="width:{100*taxonomy["category_counts"][c["id"]]/max(taxonomy["category_counts"].values())}%"></em></i><b>{taxonomy["category_counts"][c["id"]]}</b></div>' for c in taxonomy["categories"])
    facets="、".join(e(f["label"]) for f in taxonomy["facets"])
    head="""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <title>混合键合文献知识库 · 展示与交流 V1.0</title><style>
    *{box-sizing:border-box}html{scroll-padding-top:72px}body{margin:0;color:#162a40;background:#f3f6f8;font:17px/1.76 "Segoe UI","Microsoft YaHei",sans-serif}
    nav{position:sticky;top:0;background:#102b40;color:white;z-index:2}nav div,main{width:min(1120px,93%);margin:auto}
    nav div{display:flex;gap:26px;align-items:center;padding:13px 0;white-space:nowrap;overflow:auto}nav a,nav b{color:white;font-size:15px}
    nav b{margin-right:auto;color:#96e4d7}a{color:#006b77;text-decoration:none}a:hover{text-decoration:underline}
    header{padding:54px 0 18px}h1,h2,h3{line-height:1.4;margin:0 0 16px}h1{font-size:clamp(31px,4vw,52px);letter-spacing:-1px}
    h2{font-size:clamp(22px,3vw,31px)}h3{font-size:20px}small,.note,footer{font-size:14px;color:#526879}p{margin:10px 0 16px}
    .tag{font-size:14px;color:#006b69;letter-spacing:1px;font-weight:650;margin-bottom:11px}
    section{padding:29px 32px;background:white;border:1px solid #dae4e9;border-radius:15px;margin-bottom:21px}
    .cols{display:grid;grid-template-columns:1fr 1fr;gap:24px}article{padding:18px 21px;border:1px solid #d6e4e7;border-radius:10px;background:#f8fafc}
    .bar{display:grid;grid-template-columns:164px 1fr 32px;gap:12px;align-items:center;font-size:15px;padding:5px 0}
    i,em{display:block;height:9px;background:#e9eff2;border-radius:2px}em{background:#157f83}.bar:nth-child(n+7) em{background:#5770ad}
    .bar b{text-align:right}blockquote{background:#edf4f7;margin:17px 0;padding:14px 20px;border-left:4px solid #4c7396;white-space:pre-line}
    details{border-top:1px solid #dce6eb;padding:12px 0;overflow-wrap:anywhere}summary{font-weight:600;cursor:pointer;color:#00666a}
    .answer{white-space:pre-wrap;padding:18px 0}.orig img{width:100%;display:block;border:1px solid #cddce3}
    .key{display:flex;flex-wrap:wrap;column-gap:43px;margin:20px 0 0}.key b{font-size:32px;color:#096c71}.key span{display:block;font-size:14px;color:#536776}
    ul{padding-left:22px}li{margin-bottom:7px}footer{padding:5px 0 50px}article b{color:#186c75;font-size:22px}
    table{border-collapse:collapse;width:100%;margin:10px 0 16px;font-size:14px;font-variant-numeric:tabular-nums}
    th,td{text-align:right;padding:7px 3px;border-bottom:1px solid #d6e4e7;white-space:nowrap}th:first-child,td:first-child{text-align:left;white-space:normal}
    @media(max-width:780px){section{padding:20px}.cols{grid-template-columns:1fr;gap:16px}.bar{grid-template-columns:145px 1fr 26px;font-size:14px}nav div{gap:16px}header{padding-top:30px}.key{column-gap:22px}.key b{font-size:24px}}
    </style><nav><div><b>混合键合　/　V1.0</b><a href="#papers">文献分类</a><a href="#search">检索</a><a href="#principle">工艺问答</a><a href="#figure">读图</a><a href="#cross">跨文献</a><a href="#boundary">辨析</a><a href="#evaluation">评测</a></div></nav>"""
    body=f'''<main><header><div class="tag">2026.12.06　 /　阶段展示</div><h1>混合键合文献知识库</h1>
    <p>从一项工艺问题出发，找到相关研究，核对实验条件，再回到论文判断结论能否迁移。</p>
    <div class="key"><div><b>216</b><span>份已分类资料</span></div><div><b>2,805</b><span>页 PDF</span></div><div><b>8,759</b><span>个框架索引片段</span></div><div><b>494</b><span>道评测题</span></div></div>
    <p class="note">本页保存了真实答卷与关键原页，可离线展开查看。带 ↗ 的链接需要本机项目文件或运行中的网页。　{app("打开项目概况","report?arch=raganything")}</p></header>
    <section id="papers"><div class="tag">01　文献收集与分类</div><h2>哪些阶段的研究较多，哪里还要补？</h2>
    <div class="cols"><div>{bars}</div><div><h3>一份资料归入一个主类</h3>
    <p>按主要研究贡献归类。前六类沿工艺流程排列，后三类覆盖路线专属、检测评价和综合研究。研究同时涉及其他阶段时，可通过标签检索。</p>
    <p>另外可从九个维度筛选，包括{facets}。</p>
    <p>检测表征与性能评价有 70 份以此为主的资料，键合后加工与集成有 4 份。主类数量反映当前收藏结构，不能据此推断整个领域的研究热度。</p>
    {app("查看表面平坦化的 10 份资料并按材料筛选","library?arch=raganything&l1=category&l2=materials&a=surface_planarization")}</div></div></section>
    <section id="search"><div class="tag">02　全文检索</div><h2>如何找到低温混合键合研究？</h2>
    <p>检索 <b>low temperature hybrid bonding</b>，从命中结果打开论文第 1 页，先确定材料体系和键合环境。</p>
    <blockquote>{e(docs[LOW]["title"])}</blockquote>
    <p>{app("复现这次检索","search?arch=raganything&q=low%20temperature%20hybrid%20bonding")}</p>
    {page(LOW,1,"核对标题、材料体系与摘要")}</section>
    <section id="principle"><div class="tag">03　工艺问答</div><h2>铜焊盘为什么要留一点凹陷？</h2>{question("A1")}
    <p>预键合要让介电层先贴合，退火又要让铜面闭合。这两个条件共同约束允许的高度差。</p>
    {answer("A1",opened=True)}{app("打开现场问答","ask?arch=raganything")}</section>
    <section id="figure"><div class="tag">04　数值与图表核查</div><h2>两类试样的强度峰值是否同时出现？</h2>
    {question("HB26-H005")}{answer("HB26-H005",opened=True)}
    <p>回答中的 S7 指向 PDF 第 7 页，正文给出了两组数值。S10 指向第 10 页。为方便现场读图，额外附上第 8 页的图 3(a)，它没有出现在这条回答的引用编号中。</p>
    {page(CO,7,"右栏 3.2 节 · 强度与活化时间")}{page(CO,8,"图 3(a) · 对照两组峰值")}</section>
    <section id="cross"><div class="tag">05　跨文献取证</div><h2>两篇研究都找到了，数值也找齐了吗？</h2>{question("D3")}
    <div class="cols"><article><h3>RAG-Anything mix</h3>找到介电表面 RMS 小于 0.2 nm。第二项找到了 AFM 测量方法，但选取的证据缺少可核对的绝对台阶值。</article>
    <article><h3>自建 RAG</h3>另找到 Cu/BCB 研究报告的约 230 nm 台阶。BCB 面较低，故铜相对 BCB 凸出。该答卷也说明，定量取高方法还需核实。</article></div>
    <p>粗糙度描述一个表面的起伏，台阶描述两种材料的相对高度。两项数值不能直接比较大小，也不能合成通用验收阈值。</p>
    {answer("D3")}{answer("D3","demo")}{page(OX,1,"氧化物体系 · 介电面 RMS")}{page(BCB,6,"Cu/BCB 体系 · 约 230 nm 台阶")}{page(BCB,7,"图 4D · 台阶随抛光时间变化")}</section>
    <section id="boundary"><div class="tag">06　概念辨析</div><h2>同样是 7 nm，实际量的是什么？</h2>{question("HB26-F005")}
    <p>先找参考面。凹陷相对邻近介电层，粗糙度相对铜表面自身的平均面，还需区分 Ra、Rq 与测量窗口。</p>
    {answer("HB26-F005")}{answer("HB26-F005","demo")}</section>
    <section id="evaluation"><div class="tag">评测与选型</div><h2>同一批文献、同一回答模型，分题库报告</h2>
    <p>两条路线均使用 216 份资料和 GPT-6.2 Sol High。通用题每题 4 分。专业题含 27 轮追问，按全部轮次是否答全统计。评委为 GPT-6.2 Sol 和 GPT-6.1 Sol，均使用 Medium。引用支撑单列，自动评阅仍可能误判。</p>
    <div class="cols">{metrics()}</div>
    <p>两套题库共 494 题，每条路线 521 轮。通用得分率与专业答全率衡量不同能力，不合并成一个百分比。批量并发耗时包含资源等待。</p>
    <h3>为什么保留两条路线</h3><p>RAG-Anything mix 作为主入口，结合向量、实体关系和原页图表，先给出回答，再按问题核对证据。自建 RAG 保留 1,463 条知识记录和 1,320 个样品，结合全文与语义检索，适合做可追溯的对照。跨研究问题仍可能缺少一项关键量测，图谱不能保证覆盖所有实验。</p>
    {app("打开两套评测","evaluation")}</section>
    <section><div class="tag">与学长讨论</div><h2>下一步补什么文献，怎样共用资料？</h2>
    <ul><li>先按双方的研究方向检查覆盖情况，确认后加工、退火和芯片搬运是否需要优先补充。</li>
    <li>交换题录样例，按 DOI、文件指纹和版本核对重复项，保留各自的页码与来源。先用少量共同文献核对分类。</li>
    <li>请学长给出一个真实的工艺比较问题，现场检查两项研究的样品、量测方法和数值是否都能回到原文。</li></ul></section>
    <footer>混合键合文献知识库　·　V1.0　·　索引版本 124　·　页码按 PDF 物理页计，包含封面。</footer></main></html>'''
    OUT.mkdir(exist_ok=True,parents=True)
    dest=OUT/"展示交流.html"
    tmp=dest.with_suffix(".tmp")
    tmp.write_text(head+body,encoding="utf-8")
    tmp.replace(dest)
    print(dest,dest.stat().st_size)
if __name__=="__main__":
    build()
