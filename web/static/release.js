(function(){
  "use strict";
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[c]);
  const ids = { standard: "hb-v1-standard-256-20261206", professional: "hb-v1-professional-238-20261206" };
  // One label per suite everywhere (overview, catalog), so the switch never changes width or wording.
  const SUITES = [["standard", "通用能力基准"], ["professional", "文献题"]];
  // Archives keep the names they were published under; only the wording on screen changes.
  const shownName = (text) => String(text ?? "").replace("专业文献问答", "文献题").replace("专业开放", "开放");
  const SIZES = { standard: 256, professional: 238 };
  const PAGE = 20;
  // The label sits in a grid cell sized for its bold form, so selecting a tab never shifts its neighbours.
  const tabLabel = (text) => `<b class="tab-label" data-text="${esc(text)}">${esc(text)}</b>`;
  function tabs(current, href) {
    const labels = [["runs","评测总览"],["catalog","正式题库"],["history","历史评测"]];
    return `<nav class="lib-tabs eval-tabs" aria-label="评测与题库">${labels.map(([key,label]) =>
      `<a data-eval-view="${key}" href="${esc(href(key === "runs" ? {} : {view:key}))}" ${key===current?'aria-current="page"':""}>${tabLabel(label)}</a>`).join("")}</nav>`;
  }
  function suiteSwitch(items) {
    return `<nav class="v-suites" aria-label="题集">${items.map(({ label, count, href, current, note }) =>
      `<a href="${esc(href)}" ${current ? 'aria-current="page"' : ""}><b>${esc(label)}</b><span>${num(count)} 题${note ? " · " + esc(note) : ""}</span></a>`).join("")}</nav>`;
  }
  // The run each suite button opens: the release run, else the newest run of the same size.
  function suiteRuns(runs) {
    return Object.fromEntries(SUITES.map(([key]) => [key, runs.find(r => r.info.id === ids[key]) || runs.find(r => r.question_count === SIZES[key]) || null]));
  }
  // Shown in place of the suite switch when the page is a historical run or the early bank.
  function context(title, meta, href) {
    return `<nav class="eval-context" aria-label="当前位置"><a href="${esc(href({view:"history"}))}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m15 6-6 6 6 6"/></svg>历史评测</a>
      <span aria-hidden="true">/</span><b>${esc(title)}</b>${meta ? `<small>${esc(meta)}</small>` : ""}</nav>`;
  }
  function panel(root,api,params,href,{ icon = () => "" } = {}) {
    const view=params.get("view");
    const controller=new AbortController();
    root.dispose=()=>controller.abort();
    root.className="page eval-page";
    root.innerHTML=`<div class="page-head eval-head"><div><h1>评测与题库</h1><p class="eval-sub" data-summary></p></div>
      <div class="eval-head-tools">${tabs(view,href)}</div></div><div data-release-body><div class="card loading">正在读取…</div></div>`;
    const body=root.querySelector("[data-release-body]");
    const summary=root.querySelector("[data-summary]");
    const get=path=>api(path,{signal:controller.signal});
    async function render() {
      const runs=await get("/api/evaluations/runs");
      if(view==="history"){
        summary.textContent="按评测版本回查答卷、评分和原文。";
        body.innerHTML=`<div class="card v-history">${runs.map(({info,question_count,turn_count})=>
          `<a href="${esc(href({run:info.id}))}"><span><strong>${esc(shownName(info.label))}</strong><small>${esc(info.date)} · ${esc(info.suite_version)} · ${num(info.corpus_documents)} 份资料</small></span>
          <span>${num(question_count)} 题${turn_count>question_count?` · ${num(turn_count)} 轮`:""}${icon("next")}</span></a>`).join("")}</div>
          <p class="v-muted"><a href="${esc(href({view:"legacy"}))}">查看早期开发题与历史记录 →</a></p>`;
        return;
      }
      const banks=await get("/static/evaluation/release-banks.json");
      const selected=params.get("bank")==="professional"?"professional":"standard";
      const bank=banks[selected];
      const total=bank.questions.reduce((n,q)=>n+q.turns.length,0);
      const scored=runs.find(r=>r.info.id===bank.run);
      const alternative=runs.find(r=>r.info.suite_version===bank.edition && r.question_count===bank.questions.length);
      const run=scored||alternative;
      const questions=Object.values(banks).reduce((n,b)=>n+b.questions.length,0);
      const turns=Object.values(banks).reduce((n,b)=>n+b.questions.reduce((m,q)=>m+q.turns.length,0),0);
      summary.innerHTML=[`${num(questions)} 道正式题目`,`${num(turns)} 轮问答`,`当前版本 ${bank.edition}`,
        selected==="standard"?"每题 4 分，按四项判据双评":"各轮按必答要点判断，整题须每轮答全"].map(x=>`<span>${esc(x)}</span>`).join("");
      const multiTurn=total>bank.questions.length;
      body.innerHTML=`${suiteSwitch(SUITES.map(([key,label])=>({label,count:banks[key]?.questions.length||SIZES[key],
          href:href({view:"catalog",bank:key}),current:key===selected})))}
        <div class="toolbar eval-filters">
          <label class="input-icon grow">${icon("search")}<input type="search" class="input" placeholder="搜索题号、问题或技术主题" aria-label="题库检索" data-page-search><kbd>/</kbd></label>
          <select class="select" aria-label="按题型筛选" data-type><option value="">全部题型</option>${[...new Set(bank.questions.map(q=>q.group))].map(g=>`<option value="${esc(g)}">${esc(shownName(g))}</option>`).join("")}</select>
          ${multiTurn?'<select class="select" aria-label="按轮次筛选" data-multi><option value="">全部轮次</option><option value="1">仅多轮题</option></select>':""}
        </div>
        <div class="eval-list-head single"><span class="eval-list-count"><span class="count" data-tally aria-live="polite"></span><button type="button" class="eval-reset" data-reset hidden>清除筛选</button></span></div>
        <div class="card eval-questions catalog-list v-bank"></div><div class="eval-pager"></div>`;
      const search=body.querySelector("[type=search]"),type=body.querySelector("[data-type]"),multi=body.querySelector("[data-multi]");
      const listBox=body.querySelector(".v-bank"),pager=body.querySelector(".eval-pager"),reset=body.querySelector("[data-reset]");
      search.value=params.get("q")||"";
      type.value=params.get("cat")||"";
      if(multi) multi.value=params.get("multi")==="1"?"1":"";
      let page=Math.max(0,Number.parseInt(params.get("page"),10)-1||0), openId=params.get("open")||"";
      const sync=()=>{
        const url=href({view:"catalog",bank:selected,q:search.value.trim(),cat:type.value,multi:multi?.value||"",page:page?page+1:"",open:openId});
        if(root.isConnected && location.hash!==url) history.replaceState(null,"",url);
      };
      function detail(q) {
        const box=document.createElement("div");
        box.className="eval-detail catalog-detail";
        box.innerHTML=q.turns.map((t,i)=>{
          const parts=t.split("\n\n"), question=parts.at(-1), extra=parts.slice(0,-1).join("\n\n");
          return `<section class="catalog-turn">
            ${q.turns.length>1?`<h3 class="catalog-turn-title">${i?`追问${q.turns.length>2?" "+i:""}`:"首问"}</h3>`:""}
            ${i?`<p class="catalog-prompt">${esc(question)}</p>`:""}
            ${extra?`<details class="eval-fold"><summary>题面附带的材料</summary><p class="catalog-extra">${esc(extra)}</p></details>`:""}
            <div class="eval-reference"><h4>${selected==="standard"?"参考答案与评分判据":"答题与评分要点"}</h4><p class="eval-ref-answer">${esc(q.reference[i]||"未公开。")}</p></div>
          </section>`;}).join("")+
          (run?`<div class="catalog-meta"><div class="catalog-runs"><span>两套系统的答卷</span>
            <a class="eval-ref" href="${esc(href({run:run.info.id,open:q.id,q:q.id}))}"><span class="eval-ref-title">${scored?"在评测总览中查看":"查看同版题目历史答卷"}</span>${icon("next")}</a></div></div>`:"");
        return box;
      }
      function list(){
        const term=search.value.trim().toLowerCase();
        const filtered=bank.questions.filter(q=>(!type.value||q.group===type.value)&&(!multi?.value||q.turns.length>1)&&
          [q.id,q.topic,...q.turns].join(" ").toLowerCase().includes(term));
        const pages=Math.max(1,Math.ceil(filtered.length/PAGE));
        page=Math.max(0,Math.min(page,pages-1));
        const from=page*PAGE, slice=filtered.slice(from,from+PAGE);
        if(openId && !slice.some(q=>q.id===openId)) openId="";
        body.querySelector("[data-tally]").textContent=filtered.length?`${num(filtered.length)} 题${filtered.length>PAGE?` · 第 ${from+1}–${from+slice.length}`:""}`:"";
        reset.hidden=!(term||type.value||multi?.value);
        listBox.innerHTML=slice.length?"":`<div class="empty">${icon("inbox")}没有符合筛选的题目</div>`;
        for(const q of slice){
          const row=document.createElement("article");
          row.className="eval-q catalog-q no-status";
          row.dataset.question=q.id;
          const tags=[shownName(q.group),q.topic,q.turns.length>1?`${q.turns.length} 轮`:""].filter(Boolean);
          row.innerHTML=`<button type="button" class="eval-q-head" aria-expanded="false">
              <span class="eval-q-id mono">${esc(q.id)}</span>
              <span class="eval-q-main"><span class="eval-q-prompt">${esc(q.turns[0].split("\n\n").at(-1))}</span><span class="eval-q-tags">${tags.map(t=>`<span>${esc(t)}</span>`).join("")}</span></span>
              <svg class="eval-q-caret" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
            </button><div class="eval-q-body" hidden></div>`;
          const head=row.querySelector(".eval-q-head"), qbody=row.querySelector(".eval-q-body");
          const toggle=(scroll)=>{
            const opening=head.getAttribute("aria-expanded")!=="true";
            head.setAttribute("aria-expanded",String(opening)); row.classList.toggle("open",opening); qbody.hidden=!opening;
            if(opening && !qbody.firstChild) qbody.append(detail(q));
            openId=opening?q.id:(openId===q.id?"":openId); sync();
            if(opening && scroll) row.scrollIntoView({block:"start"});
          };
          head.onclick=()=>toggle(false);
          listBox.append(row);
          if(q.id===openId){openId="";toggle(true);}
        }
        pager.innerHTML=pages>1?`<button type="button" class="btn sm ghost" data-step="-1" ${page?"":"disabled"}>${icon("prev")}上一页</button>
          <span class="count">${page+1} / ${pages}</span>
          <button type="button" class="btn sm ghost" data-step="1" ${page+1===pages?"disabled":""}>下一页${icon("next")}</button>`:"";
        pager.querySelectorAll("[data-step]").forEach(button=>button.onclick=()=>{page+=Number(button.dataset.step);openId="";list();listBox.scrollIntoView({block:"start"});});
        sync();
      }
      let typing;
      search.oninput=()=>{clearTimeout(typing);typing=setTimeout(()=>{page=0;openId="";list();},200);};
      type.onchange=()=>{page=0;openId="";list();};
      if(multi) multi.onchange=type.onchange;
      reset.onclick=()=>{search.value="";type.value="";if(multi)multi.value="";page=0;openId="";list();};
      list();
    }
    render().catch(e=>{if(!controller.signal.aborted)body.innerHTML=`<div class="notice"><span>${esc("题库读取失败，请刷新重试。"+e.message)}</span></div>`;});
    return root;
  }
  const num=n=>Number(n).toLocaleString("zh-CN");
  function report(root,api,modeHref){
    const hero=root.querySelector(".rp-hero");
    if(!hero)return;
    hero.insertAdjacentHTML("afterend",`<section class="rp-section v-overview">
      <h2 class="rp-title">文献收集与分类</h2>
      <div class="card v-classification"><div data-topics>正在读取分类…</div>
      <div class="v-scope"><h3>从研究问题找原文</h3>
      <p>每份资料按主要研究贡献归入一个主类，也可按材料、路线和方法交叉筛选。</p>
      <a href="${esc(modeHref("library",new URLSearchParams({l1:"category",l2:"materials",a:"surface_planarization",b:"",q:""})))}">按材料查看表面平坦化研究 →</a>
      <a href="${esc(modeHref("search",new URLSearchParams({q:"low temperature hybrid bonding"})))}">检索低温混合键合 →</a>
      <div data-cases></div>
      </div></div></section>`);
    const examples=[["standard","A1","铜焊盘为什么要留少量凹陷"],["professional","HB26-H005","从图 3(a) 核对两种试样的峰值"],["standard","D3","对照两套系统的跨文献取证"],["professional","HB26-F005","凹陷与粗糙度的参考面有什么区别"]];
    const cases=root.querySelector("[data-cases]");
    function renderCases(ready) {
      cases.innerHTML=examples.map(([bank,q,label])=>{
        const params=ready.has(ids[bank])?{run:ids[bank],q,open:q}:{view:"catalog",bank,q};
        return `<a href="${esc(modeHref("evaluation",new URLSearchParams(params)))}">${esc(label)} →</a>`;
      }).join("");
    }
    renderCases(new Set());
    api("/api/evaluations/runs").then(runs=>renderCases(new Set(runs.map(r=>r.info.id)))).catch(()=>{});
    const topics=root.querySelector("[data-topics]");
    api("/api/taxonomy").then(t=>{
      const max=Math.max(1,...Object.values(t.category_counts));
      topics.innerHTML=`<p class="v-muted">${num(t.classified)} 份已分类 · 6 个工艺阶段 · 3 个专题 · ${t.facets.length} 个筛选维度</p>`+
        t.categories.map(c=>`<a class="v-bar" href="${esc(modeHref("library",new URLSearchParams({l1:"category",a:c.id,l2:"routes",b:"",q:""})))}">
        <span>${esc(c.label)}</span><i><b style="width:${100*t.category_counts[c.id]/max}%;background:var(--${c.group==="process"?"accent":"accent-2"})"></b></i><strong>${num(t.category_counts[c.id])}</strong></a>`).join("");
    }).catch(()=>{topics.textContent="暂时无法加载分类统计，可从文献库查看。";});
  }
  function menus(runs,current,href){
    const hits=suiteRuns(runs);
    return suiteSwitch(SUITES.filter(([key])=>hits[key]).map(([key,label])=>({label,count:hits[key].question_count,
      href:href({run:hits[key].info.id}),current:current===hits[key].info.id,note:hits[key].info.id!==ids[key]?"历史成绩":""})));
  }
  window.KGRelease={tabs,tabLabel,panel,report,menus,suiteRuns,context,ids,shownName};
})();
