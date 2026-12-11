/* QA evaluation archives: pick a run, compare routes, read each archived answer beside the
 * reference points, and open the frozen PDF page a citation points to.
 * Read-only views over /api/evaluations. Model output is shown as plain text; only
 * [S1]-style labels that match an archived citation become buttons. */
(function () {
  "use strict";

  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const h = (html) => { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstElementChild; };
  const $ = (sel, root) => root.querySelector(sel);
  const num = (n) => Number(n).toLocaleString("zh-CN");
  const PAGE_SIZE = 20;

  // outcome: [full label, short label for list rows, tone]
  const OUTCOMES = {
    complete: ["技术答全", "答全", "ok"],
    strict_pass: ["严格通过", "通过", "ok"], citation_failure: ["引用不足", "引用不足", "warn"],
    partial: ["部分正确", "部分", "partial"], failed: ["失败", "失败", "bad"],
    no_answer: ["未生成正文", "未作答", "muted"],
    ungraded: ["待评分", "待评分", "muted"], error: ["技术错误", "出错", "bad"], pending: ["待运行", "待运行", "muted"],
  };
  const ANSWERABILITY = { supported: "可答", partial: "部分可答", insufficient: "证据不足" };
  const SPLITS = { development: "开发", regression: "回归", holdout: "留出", heldout: "留出", held_out: "留出",
    dev: "开发", candidate: "留出候选", foundation: "基础", challenge: "综合诊断", natural: "自然提问", expanded: "新增工程" };
  const LANGS = { zh: "中文", en: "英文", mixed: "中英混合", "zh-en": "中英混合", "en-zh": "中英混合" };
  // The first route of a paired run is the comparison baseline; the last is the main architecture.
  const ROUTE_COLORS = ["var(--eval-route-1)", "var(--accent)", "var(--accent-2)", "var(--pending)"];
  const splitName = (s) => SPLITS[s] || s;
  const langName = (s) => LANGS[s] || s;
  const shownName = window.KGRelease?.shownName || ((s) => s);
  const pageKey = (p) => `${p.doc_id}#${p.pdf_page}`;
  const pct = (a, b) => (b ? Math.round((a / b) * 100) : null);
  const seconds = (s) => (s == null ? "" : s >= 100 ? `${Math.round(s)} s` : `${Number(s).toFixed(1)} s`);
  function promptParts(prompt) {
    const split = prompt.indexOf("\n\n");
    if (split > 0 && /^(本题研究|Studies for this question)\n/.test(prompt)) {
      return {question: prompt.slice(split + 2), titles: prompt.slice(0, split).split("\n").slice(1)};
    }
    return {question: prompt, titles: []};
  }

  function status(outcome, short = false) {
    const [full, brief, tone] = OUTCOMES[outcome] || [outcome || "无记录", outcome || "—", "muted"];
    return `<span class="eval-status ${tone}">${esc(short ? brief : full)}</span>`;
  }

  /* ---------- shared pieces ---------- */
  const PAGE_TITLE = "评测与题库";
  // Keep the knowledge-base mode (arch, channel) when switching between the two views.
  function evalHref(extra = {}) {
    const current = new URLSearchParams(location.hash.split("?")[1] || "");
    const p = new URLSearchParams();
    for (const k of ["arch", "channel"]) if (current.get(k)) p.set(k, current.get(k));
    for (const [k, v] of Object.entries(extra)) if (v) p.set(k, v);
    const query = p.toString();
    return "#/evaluation" + (query ? "?" + query : "");
  }
  function viewTabs(current) {
    if (window.KGRelease) return window.KGRelease.tabs(current, evalHref);
    const tab = (id, label, extra) => `<a href="${esc(evalHref(extra))}" data-eval-view="${id}" ${current === id ? 'aria-current="page"' : ""}><b class="tab-label" data-text="${label}">${label}</b></a>`;
    return `<nav class="lib-tabs eval-tabs" aria-label="问答评测视图">${tab("runs", "批次对照", {})}${tab("catalog", "题库", { view: "catalog" })}</nav>`;
  }

  function citedText(container, text, citations, onOpen) {
    const byLabel = new Map(citations.map((c, i) => [c.label, i]));
    const source = String(text || "");
    let cursor = 0;
    for (const m of source.matchAll(/\[(S\d+(?:\s*[,，;；]\s*S\d+)*)\]/g)) {
      container.append(document.createTextNode(source.slice(cursor, m.index)));
      for (const label of m[1].split(/\s*[,，;；]\s*/)) {
        const i = byLabel.get(label);
        if (i == null) {
          const marker = document.createElement("span");
          marker.className = "chip pending";
          marker.textContent = `[${label} · 原页未核验]`;
          container.append(marker);
          continue;
        }
        const c = citations[i];
        const b = document.createElement("button");
        b.type = "button"; b.className = "chat-citation";
        b.textContent = `[${label} · 第 ${c.pdf_page} 页]`;
        b.setAttribute("aria-label", `查看来源 ${label}：${c.title || c.doc_id} PDF 第 ${c.pdf_page} 页`);
        b.onclick = () => onOpen(i);
        container.append(b);
      }
      cursor = m.index + m[0].length;
    }
    container.append(document.createTextNode(source.slice(cursor)));
  }

  // The evidence drawer: one cited or reference page, with the frozen PDF beside it.
  function evidenceTools(icon, openDrawer) {
    function evidenceView(link, kind, refKeys) {
      const el = h(`<div class="detail eval-evidence">
        <div class="chips">${link.label ? `<span class="chip mono">[${esc(link.label)}]</span>` : ""}<span class="chip">PDF 第 ${num(link.pdf_page)} 页</span>
          ${kind === "reference" ? '<span class="chip review">参考原页</span>' : refKeys.has(pageKey(link)) ? '<span class="chip review">命中参考页</span>' : ""}</div>
        <h2></h2>
        ${link.anchor ? '<h4>定位</h4><p class="eval-anchor"></p>' : ""}
        ${kind === "citation" || link.verified_quote ? "<h4>逐字引文</h4><blockquote class=\"quote\"></blockquote>" : ""}
        <div class="links"><a class="btn" target="_blank" rel="noopener">${icon("ext")}新窗口打开原页</a></div>
        <h4>评测所用 PDF · 第 ${num(link.pdf_page)} 页</h4>
        <iframe class="eval-pdf" title="PDF 原页" loading="lazy"></iframe>
        <p class="count">文件按评测时登记的 SHA-256 校验后返回；若原件已变更，接口会拒绝打开。</p>
      </div>`);
      $("h2", el).textContent = link.title || link.doc_id;
      if (link.anchor) $(".eval-anchor", el).textContent = link.anchor;
      const quote = $(".quote", el);
      if (quote) {
        quote.textContent = link.verified_quote || "评测存档未记录这条引用的逐字短引，请在原页核对。";
        quote.classList.toggle("muted", !link.verified_quote);
      }
      $("a.btn", el).href = link.url;
      $("iframe", el).src = link.url;
      return el;
    }
    function openEvidence(list, index, kind, refKeys, kicker) {
      const ids = list.map((_, i) => String(i));
      const open = (i) => openDrawer(kicker, evidenceView(list[Number(i)], kind, refKeys), { ids, current: String(i), open });
      open(index);
    }
    // A fold listing every cited page; each opens the drawer.
    function sourcesFold(list, kind, refKeys, kicker) {
      const hits = list.filter((c) => refKeys.has(pageKey(c))).length;
      const d = h(`<details class="eval-fold"><summary>引用 ${list.length} 处${refKeys.size ? ` · 命中参考页 ${hits}` : ""}</summary><div class="eval-links"></div></details>`);
      list.forEach((c, i) => {
        const b = document.createElement("button");
        b.type = "button"; b.className = "eval-link";
        b.innerHTML = `<span class="mono">${esc(c.label || i + 1)}</span><span class="eval-link-title"></span><span class="eval-link-page">第 ${num(c.pdf_page)} 页</span>${refKeys.has(pageKey(c)) ? '<span class="eval-link-hit">参考页</span>' : ""}`;
        $(".eval-link-title", b).textContent = c.title || c.doc_id;
        b.onclick = () => openEvidence(list, i, kind, refKeys, kicker);
        $(".eval-links", d).append(b);
      });
      return d;
    }
    return { openEvidence, sourcesFold };
  }

  /* ---------- question catalog (view=catalog) ---------- */
  const CATALOG_ROUTES = { demo: ["自建检索", "var(--eval-route-1)"], native: ["RAG-Anything mix", "var(--accent)"] };
  const RUN_TITLES = { "architecture60-20261122": "架构对照 60 题", "architecture60-mix-repeat": "原生 mix 重跑",
    "architecture60-cross-retest": "跨文献取证复测", "hb216-20261201": "全量题库测试",
    "professional-v1-20261201": "开放问答 v1", "professional-v1-20261201-page-retest": "放宽原页要求后的复测",
    "hb216-h005-graph-retest": "图谱来源选页复测" };
  const SCORE_OUTCOME = { 2: "complete", 1: "partial", 0: "failed" };
  const STATE_TONES = { "已评测": "accent", "已有实验记录": "accent", "复测中": "partial", "复测待评分": "warn" };

  function questionCatalog(root, { api, icon, openDrawer }, params) {
    const controller = new AbortController();
    const get = (url) => api(url, { signal: controller.signal });
    const { openEvidence, sourcesFold } = evidenceTools(icon, openDrawer);
    const legacy = !!window.KGRelease && params.get("view") === "legacy";
    root.className = "page eval-page";
    root.innerHTML = `
      <div class="page-head eval-head">
        <div><h1>${PAGE_TITLE}</h1><p class="eval-sub" data-summary>正在打开题库…</p></div>
        <div class="eval-head-tools">${viewTabs(legacy ? "history" : "catalog")}</div>
      </div>
      ${legacy ? window.KGRelease.context("早期开发题与历史记录", "", evalHref) : ""}
      <section class="card eval-retest" data-retest hidden></section>
      <div class="toolbar eval-filters">
        <label class="input-icon grow">${icon("search")}<input class="input" type="search" data-search aria-label="搜索题库" placeholder="搜索题号、问题或技术主题" data-page-search><kbd>/</kbd></label>
        <select class="select" data-ability aria-label="考查能力"></select>
        <select class="select" data-topic aria-label="技术主题"></select>
        <select class="select" data-state aria-label="题目状态"></select>
      </div>
      <div class="eval-list-head single"><span class="eval-list-count"><span class="count" data-count aria-live="polite"></span><button type="button" class="eval-reset" data-reset hidden>清除筛选</button></span></div>
      <div class="card eval-questions catalog-list" data-list><div class="eval-q-loading"><span class="spinner"></span>正在读取题库…</div></div>
      <div class="eval-pager" data-pager></div>
      <details class="eval-fold catalog-sealed" hidden><summary data-sealed-title></summary><p class="eval-fine" data-sealed></p></details>`;
    const list = $("[data-list]", root), search = $("[data-search]", root), pager = $("[data-pager]", root);
    const ability = $("[data-ability]", root), topic = $("[data-topic]", root), state = $("[data-state]", root);
    const resetBtn = $("[data-reset]", root), retestCard = $("[data-retest]", root);
    let progress = {}, page = Math.max(0, (Number(params.get("page")) || 1) - 1), timer, typing, all = [];
    let openId = params.get("open") || "";
    search.value = params.get("q") || openId;

    const stateOf = (q) => progress[q.id] ? (progress[q.id].score != null ? "复测已评分" :
      progress[q.id].returned === progress[q.id].turns ? "复测待评分" : "复测中") : q.status;
    function stateBadge(q) {
      const r = progress[q.id];
      if (r && r.score != null) {
        const o = SCORE_OUTCOME[r.score] || "ungraded";
        return `<span class="eval-status ${OUTCOMES[o][2]}">复测${esc(OUTCOMES[o][1])}</span>`;
      }
      const s = stateOf(q);
      return `<span class="eval-status ${STATE_TONES[s] || "muted"}">${esc(s)}</span>`;
    }
    function fill(select, title, values, current) {
      select.replaceChildren(new Option(title, ""), ...values.map(([value, label]) => new Option(label, value)));
      select.value = values.some(([v]) => v === current) ? current : "";
    }
    function syncUrl() {
      const [path, query] = location.hash.replace(/^#\/?/, "").split("?");
      const p = new URLSearchParams(query || "");
      const set = (k, v) => (v ? p.set(k, v) : p.delete(k));
      p.delete("chat"); p.delete("run");
      set("view", window.KGRelease ? "legacy" : "catalog"); set("q", search.value.trim()); set("ability", ability.value); set("topic", topic.value);
      set("status", state.value); set("page", page ? String(page + 1) : ""); set("open", openId);
      const next = `#/${path || "evaluation"}?${p}`;
      if (location.hash !== next) history.replaceState(null, "", next);
    }

    /* retest progress */
    function renderRetest() {
      const items = Object.values(progress);
      retestCard.hidden = !items.length;
      if (!items.length) return;
      const sum = (k) => items.reduce((a, r) => a + (r[k] || 0), 0);
      const turns = sum("turns"), returned = sum("returned"), graded = sum("graded");
      const done = items.filter((r) => r.score != null);
      const before = done.filter((r) => r.old_complete).length, after = done.filter((r) => r.score === 2).length;
      const width = (n) => (turns ? (100 * n / turns).toFixed(2) : 0) + "%";
      const filtering = state.value === "本次复测";
      retestCard.innerHTML = `
        <div class="eval-retest-head">
          <h2>选页与引用复测</h2><span class="eval-retest-route" style="--c:var(--accent)"><i class="eval-dot"></i>RAG-Anything mix</span>
          <button type="button" class="eval-reset" data-only-retest>${filtering ? "显示全部题目" : "只看复测题"}</button>
        </div>
        <div class="eval-retest-stats">
          <div><b>${num(items.length)}</b><span>复测题</span></div>
          <div><b>${num(returned)}<small>/${num(turns)}</small></b><span>已作答轮次</span></div>
          <div><b>${num(graded)}<small>/${num(turns)}</small></b><span>已评分轮次</span></div>
          ${done.length ? `<div class="eval-retest-gain"><b>${num(before)}<i>→</i>${num(after)}</b><span>评完的 ${num(done.length)} 题中答全题数（上次 → 本次）</span></div>` : ""}
        </div>
        <div class="eval-meter eval-meter-split" role="img" aria-label="已评分 ${graded} 轮，已作答待评分 ${returned - graded} 轮，共 ${turns} 轮">
          <i style="width:${width(graded)}"></i><i class="soft" style="width:${width(Math.max(0, returned - graded))}"></i></div>
        <p class="eval-fine eval-retest-legend"><span><i></i>已评分</span><span><i class="soft"></i>已作答待评分</span><span><i class="rest"></i>待作答</span></p>`;
      $("[data-only-retest]", retestCard).onclick = () => {
        state.value = filtering ? "" : "本次复测"; page = 0; display(); renderRetest();
      };
    }
    function refreshStates(current = state.value) {
      const values = [...new Set(all.map(stateOf))].map((s) => [s, s]);
      fill(state, "全部状态", [...values, ["本次复测", "全部复测题"]], current);
    }

    /* question detail */
    function answerCard({ label, color, outcome, meta = [], text, sources = [], note, warnings = [], kicker, empty }) {
      const col = h(`<section class="eval-answer" style="--c:${color}">
        <header class="eval-answer-head"><span class="eval-answer-route"><i class="eval-dot"></i>${esc(label)}</span>
          <span class="eval-answer-result">${outcome ? status(outcome) : ""}${meta.length ? `<small>${esc(meta.join(" · "))}</small>` : ""}</span></header>
        <div class="eval-answer-text"></div><div class="eval-answer-foot"></div></section>`);
      const textBox = $(".eval-answer-text", col), foot = $(".eval-answer-foot", col);
      const refs = new Set();
      if (text) citedText(textBox, text, sources, (i) => openEvidence(sources, i, "source", refs, kicker));
      else { textBox.classList.add("muted"); textBox.textContent = empty || "没有存档回答。"; }
      if (note) {
        const n = h('<p class="eval-note"><b>评阅</b><span></span></p>');
        $("span", n).textContent = note;
        textBox.after(n);
      }
      for (const w of warnings) { const p = document.createElement("p"); p.className = "count"; p.textContent = w; foot.append(p); }
      if (sources.length) foot.append(sourcesFold(sources, "source", refs, kicker));
      return col;
    }
    const turnName = (i, n) => (i ? `追问${n > 2 ? " " + i : ""}` : "首问");

    async function loadHistory(q, slots) {
      const routes = await get("/api/evaluations/catalog/questions/" + encodeURIComponent(q.id) + "/history");
      const entries = Object.entries(routes);
      slots.forEach((slot, i) => {
        if (!slot.isConnected) return;
        const cards = entries.filter(([, r]) => r.turns[i]).map(([id, r]) => {
          const t = r.turns[i], [label, color] = CATALOG_ROUTES[id] || [id, "var(--muted)"];
          return answerCard({ label, color, outcome: t.outcome, text: t.text, sources: t.sources || [],
            meta: [RUN_TITLES[r.run] || ""].filter(Boolean), kicker: `${q.id} · ${label} 引用`, empty: "暂无正文" });
        });
        const grid = h(`<div class="eval-answers" style="--n:${Math.max(1, cards.length)}"></div>`);
        grid.append(...cards);
        slot.replaceChildren(...(cards.length ? [grid] : []));
      });
    }
    async function loadReplay(q, slots) {
      const data = await get("/api/evaluations/catalog/retest/" + encodeURIComponent(q.id));
      data.turns.forEach((t, i) => {
        const slot = slots[i];
        if (!slot?.isConnected) return;
        const outcome = t.score != null ? SCORE_OUTCOME[t.score] || "ungraded" : t.answer ? "ungraded" : "pending";
        const card = answerCard({ label: "本次复测 · RAG-Anything mix", color: "var(--accent)", outcome,
          meta: [`上次${OUTCOMES[t.before]?.[1] || "无评分"}`, t.score != null ? `技术分 ${t.score}/2` : ""].filter(Boolean),
          text: t.answer, sources: t.sources || [], note: t.note, warnings: t.warnings || [],
          kicker: `${q.id} · 复测引用`, empty: "本轮尚未作答。" });
        card.classList.add("eval-answer-retest");
        if (!i && (data.scope || data.reasons?.length)) {
          card.querySelector(".eval-answer-head").after(h(`<p class="eval-fine">GPT-6.2 Sol High · 检索 ${num(data.scope)} 篇${data.reasons?.length ? " · 复测原因：" + esc(data.reasons.join("、")) : ""}</p>`));
        }
        slot.replaceChildren(card);
      });
    }

    function detailView(q) {
      const box = h('<div class="eval-detail catalog-detail"></div>');
      const answerSlots = [], replaySlots = [];
      q.turns.forEach((t, i) => {
        const { question, titles } = promptParts(t);
        const sec = h('<section class="catalog-turn"></section>');
        if (q.turns.length > 1) sec.append(h(`<h3 class="catalog-turn-title">${turnName(i, q.turns.length)}</h3>`));
        if (i) { const p = h('<p class="catalog-prompt"></p>'); p.textContent = question; sec.append(p); }
        if (titles.length) {
          const studies = h('<details class="eval-fold"><summary>题面给出的文献</summary><ul class="catalog-studies"></ul></details>');
          for (const title of titles) { const li = document.createElement("li"); li.textContent = title; $("ul", studies).append(li); }
          sec.append(studies);
        }
        if (q.key?.[i]) {
          const ref = h('<div class="eval-reference"><h4>评分要点</h4><p class="eval-ref-answer"></p></div>');
          $("p", ref).textContent = q.key[i];
          sec.append(ref);
        }
        const replay = h('<div class="catalog-replay"></div>'), answers = h('<div class="catalog-answers"></div>');
        sec.append(replay, answers);
        replaySlots.push(replay); answerSlots.push(answers);
        box.append(sec);
      });
      if (progress[q.id]) {
        replaySlots[0].innerHTML = '<div class="eval-q-loading"><span class="spinner"></span>正在读取复测答卷…</div>';
        loadReplay(q, replaySlots).catch((e) => { if (e.name !== "AbortError" && replaySlots[0].isConnected) replaySlots[0].innerHTML = '<p class="eval-fine">复测答卷暂时无法读取。</p>'; });
      }
      if (q.results.length) {
        answerSlots[0].innerHTML = '<div class="eval-q-loading"><span class="spinner"></span>正在读取已存答卷…</div>';
        loadHistory(q, answerSlots).catch((e) => { if (e.name !== "AbortError" && answerSlots[0].isConnected) answerSlots[0].innerHTML = '<p class="eval-fine">已存答卷暂时无法读取。</p>'; });
      }
      for (const old of q.prior || []) {
        const fold = h('<details class="eval-fold"><summary></summary><div class="eval-answer-text"></div></details>');
        $("summary", fold).textContent = old.label;
        $(".eval-answer-text", fold).textContent = old.text;
        box.append(fold);
      }
      if (q.results.length || q.aliases.length) {
        const meta = h('<div class="catalog-meta"></div>');
        if (q.results.length) {
          const runs = h('<div class="catalog-runs"><span>在批次对照中查看</span></div>');
          for (const r of q.results) {
            const a = h(`<a class="eval-ref" href="${esc(evalHref({ run: r, open: q.id }))}" title="${esc(r)}"><span class="eval-ref-title"></span>${icon("next")}</a>`);
            $(".eval-ref-title", a).textContent = RUN_TITLES[r] || r;
            runs.append(a);
          }
          meta.append(runs);
        }
        if (q.aliases.length) meta.append(h(`<p class="eval-fine">同题编号 ${esc(q.aliases.join("、"))}</p>`));
        box.append(meta);
      }
      return box;
    }
    function toggle(row, q, scroll = false) {
      const head = $(".eval-q-head", row), body = $(".eval-q-body", row);
      const opening = head.getAttribute("aria-expanded") !== "true";
      head.setAttribute("aria-expanded", String(opening));
      row.classList.toggle("open", opening);
      body.hidden = !opening;
      openId = opening ? q.id : (openId === q.id ? "" : openId);
      syncUrl();
      if (opening && !body.dataset.loaded) { body.dataset.loaded = "1"; body.replaceChildren(detailView(q)); }
      if (opening && scroll) row.scrollIntoView({ block: "start" });
    }

    /* list */
    function display() {
      const needle = search.value.trim().toLocaleLowerCase();
      const shown = all.filter((q) => (!ability.value || q.ability === ability.value) && (!topic.value || q.topic === topic.value) &&
        (!state.value || (state.value === "本次复测" ? progress[q.id] : stateOf(q) === state.value)) &&
        (!needle || [q.id, ...q.aliases, ...q.turns, q.subject, q.topic, q.ability].join(" ").toLocaleLowerCase().includes(needle)));
      const pages = Math.max(1, Math.ceil(shown.length / PAGE_SIZE));
      page = Math.min(page, pages - 1);
      const from = page * PAGE_SIZE, slice = shown.slice(from, from + PAGE_SIZE);
      $("[data-count]", root).textContent = shown.length ? `${num(shown.length)} 题${shown.length > PAGE_SIZE ? ` · 第 ${from + 1}–${from + slice.length}` : ""}` : "";
      resetBtn.hidden = !(needle || ability.value || topic.value || state.value);
      if (openId && !slice.some((q) => q.id === openId)) openId = "";
      list.replaceChildren();
      if (!slice.length) list.innerHTML = `<div class="empty">${icon("inbox")}没有符合筛选的题目</div>`;
      for (const q of slice) {
        const tags = [q.ability, q.topic, q.turns.length > 1 ? `${q.turns.length} 轮` : "", q.language && q.language !== "zh" ? langName(q.language) : ""].filter(Boolean);
        const row = h(`<article class="eval-q catalog-q" data-question="${esc(q.id)}">
          <button type="button" class="eval-q-head" aria-expanded="false">
            <span class="eval-q-id mono">${esc(q.id)}</span>
            <span class="eval-q-main"><span class="eval-q-prompt"></span><span class="eval-q-tags">${tags.map((t) => `<span>${esc(t)}</span>`).join("")}</span></span>
            <span class="eval-q-sts"><span class="eval-q-st">${stateBadge(q)}</span></span>
            <svg class="eval-q-caret" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
          </button>
          <div class="eval-q-body" hidden></div>
        </article>`);
        $(".eval-q-prompt", row).textContent = promptParts(q.turns[0]).question;
        $(".eval-q-head", row).onclick = () => toggle(row, q);
        list.append(row);
        if (q.id === openId) { openId = ""; toggle(row, q, true); }
      }
      pager.innerHTML = pages > 1 ? `<button type="button" class="btn sm ghost" data-step="-1" ${page <= 0 ? "disabled" : ""}>${icon("prev")}上一页</button>
        <span class="count">${page + 1} / ${pages}</span>
        <button type="button" class="btn sm ghost" data-step="1" ${page >= pages - 1 ? "disabled" : ""}>下一页${icon("next")}</button>` : "";
      pager.querySelectorAll("[data-step]").forEach((b) => (b.onclick = () => {
        page += Number(b.dataset.step); openId = ""; display(); list.scrollIntoView({ block: "start" });
      }));
      syncUrl();
    }

    Promise.all([get("/static/evaluation/catalog-v1.json"), get("/api/evaluations/catalog/retest").catch(() => ({ items: {} }))]).then(([bank, p]) => {
      progress = p.items || {};
      all = bank.questions;
      const abilities = [...new Set(all.map((q) => q.ability))], topics = [...new Set(all.map((q) => q.topic))];
      fill(ability, "全部考查能力", abilities.map((v) => [v, v]), params.get("ability") || "");
      fill(topic, "全部技术主题", topics.map((v) => [v, v]), params.get("topic") || "");
      refreshStates(params.get("status") || "");
      const sub = [`${num(all.length)} 道题`, `${abilities.length} 类考查能力`, `${topics.length} 个技术主题`,
        `${num(all.filter((q) => q.turns.length > 1).length)} 道多轮题`];
      $("[data-summary]", root).innerHTML = sub.map((x) => `<span>${esc(x)}</span>`).join("");
      if (bank.sealed_count) {
        const sealed = $(".catalog-sealed", root);
        sealed.hidden = false;
        $("[data-sealed-title]", root).textContent = `另有 ${num(bank.sealed_count)} 道封存留出题未公开 · 能力分布`;
        $("[data-sealed]", root).textContent = Object.entries(bank.sealed).map(([name, n]) => `${name} ${n} 题`).join(" · ");
      }
      renderRetest();
      display();
      for (const el of [ability, topic, state]) el.onchange = () => { page = 0; openId = ""; display(); renderRetest(); };
      search.oninput = () => { clearTimeout(typing); typing = setTimeout(() => { page = 0; display(); }, 200); };
      resetBtn.onclick = () => { search.value = ""; ability.value = topic.value = state.value = ""; page = 0; display(); renderRetest(); };
      timer = setInterval(async () => {
        if (document.hidden || controller.signal.aborted || !Object.keys(progress).length) return;
        try {
          const next = (await get("/api/evaluations/catalog/retest")).items;
          if (JSON.stringify(progress) === JSON.stringify(next)) return;
          const previous = progress;
          progress = next;
          refreshStates(); renderRetest();
          for (const row of list.querySelectorAll(".catalog-q")) {
            const q = all.find((x) => x.id === row.dataset.question);
            if (!q) continue;
            $(".eval-q-st", row).innerHTML = stateBadge(q);
            if (row.classList.contains("open") && JSON.stringify(previous[q.id]) !== JSON.stringify(next[q.id])) {
              const slots = [...row.querySelectorAll(".catalog-replay")];
              loadReplay(q, slots).catch(() => { /* keep the last answer while the service reloads */ });
            }
          }
        } catch { /* Keep the last recorded counts while the service reloads. */ }
      }, 30000);
    }).catch((e) => {
      if (controller.signal.aborted) return;
      $("[data-summary]", root).textContent = "";
      list.innerHTML = `<div class="notice">${icon("warn")}<span>${esc("题库读取失败：" + e.message)}</span></div>`;
    });
    root.dispose = () => { clearInterval(timer); clearTimeout(typing); controller.abort(); };
    return root;
  }

  function mount(root, { api, icon, openDrawer, params }) {
    if (window.KGRelease && ["catalog","history"].includes(params.get("view")) && !params.has("run")) {
      return window.KGRelease.panel(root, api, params, evalHref, { icon });
    }
    if (params.get("view") === "legacy") return questionCatalog(root, { api, icon, openDrawer }, params);
    if (params.get("view") === "catalog" && !params.get("run")) return questionCatalog(root, { api, icon, openDrawer }, params);
    const { openEvidence, sourcesFold } = evidenceTools(icon, openDrawer);
    const st = {
      runs: [], run: null, summary: null, benchmarkScores: null, languages: [],
      f: { compare: params.get("compare") || "", q: params.get("q") || "", category: params.get("cat") || "", split: params.get("split") || "",
           language: params.get("lang") || "", route: params.get("route") || "", outcome: params.get("outcome") || "" },
      offset: Math.max(0, (Number(params.get("page")) || 1) - 1) * PAGE_SIZE,
      open: params.get("open") || "", openTried: false, breakdown: params.get("split") ? "split" : "category",
      details: new Map(), version: 0, listVersion: 0, disposed: false,
    };
    if (!st.f.outcome) st.f.route = "";
    const wanted = params.get("run");
    const routeLabel = (id) => st.summary?.info.routes.find((r) => r.id === id)?.label || id;
    const routeColor = (id) => {
      const routes = st.summary?.info.routes || [];
      const i = routes.findIndex((r) => r.id === id);
      return routes.length > 1 && i >= 0 ? ROUTE_COLORS[i] || "var(--muted)" : "var(--accent)";
    };

    root.className = "page eval-page";
    root.innerHTML = `
      <div class="page-head eval-head">
        <div><h1>${PAGE_TITLE}</h1><p class="eval-sub" data-eval-sub>正在读取对照成绩…</p></div>
        <div class="eval-head-tools">
          <label class="eval-run-pick" hidden><span>批次</span><select class="select" data-eval-run aria-label="评测批次"></select></label>${viewTabs("runs")}</div>
      </div>
      <div data-suites></div><div data-eval-overview></div>
      <section class="eval-list-section" data-eval-list hidden>
        <div class="toolbar eval-filters">
          <label class="input-icon grow">${icon("search")}<input class="input" type="search" data-eval-q placeholder="搜索题号或题干" data-page-search><kbd>/</kbd></label>
          <select class="select" data-eval-category aria-label="题型"></select>
          <select class="select" data-eval-result aria-label="路线结果"></select>
          <select class="select" data-compare hidden aria-label="按对比结果筛选"><option value="">全部对比</option>
            <option value="demo">自建得分更高</option><option value="native">框架得分更高</option>
            <option value="low">两路得分均 ≤ 50%</option><option value="unsupported">引用待复核</option>
            <option value="disagree">评委分歧</option></select>
          <select class="select" data-eval-split aria-label="分集"></select>
          <select class="select" data-eval-language aria-label="语言" hidden></select>
        </div>
        <div class="eval-list-head" data-eval-cols>
          <span class="eval-list-count"><span class="count" data-eval-count aria-live="polite"></span><button type="button" class="eval-reset" data-eval-reset hidden>清除筛选</button></span>
        </div>
        <div class="card eval-questions" data-eval-questions></div>
        <div class="eval-pager" data-eval-pager></div>
      </section>`;

    const sub = $("[data-eval-sub]", root), runPick = $(".eval-run-pick", root), runSel = $("[data-eval-run]", root);
    const overview = $("[data-eval-overview]", root), listSection = $("[data-eval-list]", root);
    const qInput = $("[data-eval-q]", root), catSel = $("[data-eval-category]", root), splitSel = $("[data-eval-split]", root);
    const langSel = $("[data-eval-language]", root), resultSel = $("[data-eval-result]", root);
    const colsBox = $("[data-eval-cols]", root), questionsBox = $("[data-eval-questions]", root);
    const pager = $("[data-eval-pager]", root), countBox = $("[data-eval-count]", root), resetBtn = $("[data-eval-reset]", root);
    const controller = new AbortController();
    const get = (path) => api(path, { signal: controller.signal });
    const base = (runId = st.run) => `/api/evaluations/runs/${encodeURIComponent(runId)}`;
    const notice = (text) => `<div class="notice">${icon("warn")}<span>${esc(text)}</span></div>`;

    function syncUrl() {
      const [path, query] = location.hash.replace(/^#\/?/, "").split("?");
      const p = new URLSearchParams(query || "");
      const set = (k, v) => (v ? p.set(k, v) : p.delete(k));
      p.delete("chat"); p.delete("view"); // left over from other pages / the catalog view
      set("run", st.run); set("compare", st.f.compare); set("q", st.f.q); set("cat", st.f.category); set("split", st.f.split);
      set("lang", st.f.language); set("route", st.f.outcome ? st.f.route : ""); set("outcome", st.f.route ? st.f.outcome : "");
      set("page", st.offset ? String(st.offset / PAGE_SIZE + 1) : ""); set("open", st.open);
      const next = `#/${path || "evaluation"}?${p}`;
      if (location.hash !== next) history.replaceState(null, "", next);
    }

    /* ---------- runs ---------- */
    function renderRuns() {
      runSel.innerHTML = st.runs.map((run) =>
        `<option value="${esc(run.info.id)}">${esc(shownName(run.info.label))} · ${esc(String(run.info.date).slice(5))}</option>`).join("");
      runSel.value = st.run;
      runPick.hidden = !!window.KGRelease || st.runs.length < 2;
      runSel.onchange = () => selectRun(runSel.value, true);
    }

    async function selectRun(runId, reset) {
      st.run = runId;
      runSel.value = runId;
      if (reset) {
        Object.assign(st.f, { compare:"", q: "", category: "", split: "", language: "", route: "", outcome: "" });
        st.offset = 0; st.open = ""; st.breakdown = "category";
      }
      st.details.clear();
      st.benchmarkScores = null;
      const version = ++st.version;
      overview.innerHTML = '<div class="card loading">正在读取批次概览…</div>';
      listSection.hidden = true;
      try {
        const [summary, sample] = await Promise.all([get(base()), get(`${base()}/questions?limit=100`)]);
        const points = ["hybrid-bonding-standard","hb-professional-v1"].includes(summary.info.suite_id)
          ? await get(`/static/evaluation/${encodeURIComponent(runId)}-scores.json`).catch(() => null)
          : null;
        if (version !== st.version) return;
        st.summary = summary;
        st.benchmarkScores = points?.run_id === runId ? points : null;
        if (!st.benchmarkScores?.by_question) st.f.compare="";
        if (window.KGRelease) {
          const release = window.KGRelease, current = Object.values(release.suiteRuns(st.runs)).some((r) => r?.info.id === runId);
          const info = summary.info;
          $("[data-suites]", root).innerHTML = current ? release.menus(st.runs, runId, evalHref)
            : release.context(shownName(info.label), [info.date, `${num(summary.question_count)} 题`].filter(Boolean).join(" · "), evalHref);
          $(".eval-tabs", root).outerHTML = viewTabs(current ? "runs" : "history");
        }
        st.languages = [...new Set(sample.items.map((q) => q.language))];
        if (st.f.route && !summary.info.routes.some((r) => r.id === st.f.route)) { st.f.route = ""; st.f.outcome = ""; }
        renderOverview();
        renderFilters();
        listSection.hidden = false;
        await loadQuestions();
      } catch (err) {
        if (version !== st.version || err.name === "AbortError") return;
        overview.innerHTML = notice(err.status === 404 ? "未找到该评测批次。" : err.message);
      }
    }

    /* ---------- overview ---------- */
    const technical = () => st.summary.info.scoring === "technical";
    const successes = (t) => technical() ? t.complete : t.strict_pass;
    const denominator = (t) => st.benchmarkScores?.professional ? t.scheduled : technical() ? t.content_graded : t.strict_graded;
    function resultLabel(outcome) {
      if (!st.benchmarkScores?.by_question) return "";
      if (outcome === "ungraded") return "双评待判";
      if (outcome === "failed") return st.benchmarkScores.professional ? "未答对" : "零分";
      return "";
    }
    function resultStatus(outcome, short=false) {
      const label=resultLabel(outcome);
      return label ? `<span class="eval-status ${OUTCOMES[outcome][2]}">${label}</span>` : status(outcome,short);
    }

    function scoreBlock(route, t) {
      const scores = st.benchmarkScores?.routes[route.id];
      const passed = scores ? scores.score : successes(t), total = scores ? scores.max_score : denominator(t);
      const p = total ? Number((100 * passed / total).toFixed(1)) : null;
      // Outcome counts first, then run-health facts on a quieter second line.
      const pro = st.benchmarkScores?.professional?.[route.id];
      const counts = [["ok", scores ? "满分" : "答全", t.complete], ["partial", "部分", t.partial], ["bad", scores ? "零分" : "未答对", t.failed]];
      if (pro?.unresolved) counts.push(["partial","待判",pro.unresolved]);
      const timing=st.benchmarkScores?.timing?.[route.id];
      const notes = [timing ? `平均 ${seconds(timing.visible)} 看到正文 · 含核验 ${seconds(timing.elapsed)} / 轮` :
        t.median_seconds != null ? `耗时中位数 ${seconds(t.median_seconds)}` : "",
        timing?.tokens ? `平均 ${num(timing.tokens)} Token / 轮（含缓存）` : timing?.incomplete ? `${timing.incomplete} 轮用量回执不全` : "",
        timing?.targets ? `跨研究证据齐全 ${timing.covered}/${timing.targets} 题 · 双评均指出事实错误 ${timing.wrong} 题` : "",
        t.answered < t.scheduled ? `有正文 ${num(t.answered)}/${num(t.scheduled)} 题` : "",
        t.no_answer ? `${num(t.no_answer)} 题有轮次未生成正文` : "",
        pro ? `双评意见有分歧或待判 ${num(pro.disagreement)} 题` : t.content_graded < t.answered ? `待评分 ${num(t.answered - t.content_graded)}` : "",
        t.error ? `首次出错 ${num(t.error)} 题` : "", t.pending ? `待运行 ${num(t.pending)}` : "",
        t.retry_turns ? `${num(t.retry_turns)} 轮复跑后，答全 ${num(t.complete_after_retry)}/${num(t.scheduled)} 题` : "",
        scores ? `双评覆盖 ${num(scores.graded)}/${num(scores.planned)} 题 · 分项分歧 ${num(scores.disagreements)} 处` : "",
        scores && Object.keys(scores.citations).length ? `跨来源引用 ${Object.entries(scores.citations).map(([label, n]) => `${label} ${num(n)}`).join("，")}` : ""
      ].filter(Boolean);
      return `<div class="eval-score" style="--c:${routeColor(route.id)}">
        <div class="eval-score-label"><i class="eval-dot"></i>${esc(route.label)}</div>
        <div class="eval-score-num"><b>${total ? num(passed) : "—"}</b><span>/ ${total ? num(total) : "—"} ${scores ? "分 · 双评均值" : technical() ? "题技术答全" : "题严格通过"}</span>${p != null ? `<em>${p}%</em>` : ""}</div>
        <div class="eval-meter"><i style="width:${p ?? 0}%"></i></div>
        <p class="eval-score-counts">${counts.map(([tone, label, n]) => `<span class="eval-count ${tone}">${label}<b>${num(n || 0)}</b></span>`).join("")}</p>
        ${notes.length ? `<p class="eval-score-notes">${notes.map(esc).join(" · ")}</p>` : ""}
      </div>`;
    }

    function pairedBlock(p) {
      const scores = st.benchmarkScores?.paired;
      if (scores?.total) {
        const routes = st.summary.info.routes;
        const segs = [...routes.map((r) => [r.id, scores[r.id] || 0, `${r.label} 分数较高`, routeColor(r.id)]),
          ["equal", scores.equal || 0, "同分", "var(--surface-3)"]];
        return `<div class="eval-paired">
          <div class="eval-paired-head">同题得分对比<small>${num(scores.total)} 题两路均有双评</small></div>
          <div class="eval-stack" role="img" aria-label="${esc(segs.map(([, n, l]) => `${l} ${n}`).join("，"))}">${segs.map(([, n, , c]) => n ? `<i style="flex:${n};background:${c}"></i>` : "").join("")}</div>
          <ul class="eval-legend">${segs.map(([k, n, l, c]) => `<li data-pair="${k}"><i style="background:${c}"></i>${esc(l)}<b>${num(n)}</b></li>`).join("")}</ul>
        </div>`;
      }
      if (st.benchmarkScores || !p || !p.comparable) return "";
      const only = (id) => { const l = routeLabel(id); return /^[ -~]/.test(l) ? `仅 ${l}` : `仅${l}`; };
      const segs = [["both", p.both_pass, technical() ? "都答全" : "都通过", "var(--ok)"],
        ["left", p.left_only, only(p.left_route), routeColor(p.left_route)],
        ["right", p.right_only, only(p.right_route), routeColor(p.right_route)],
        ["none", p.neither_pass, technical() ? "都未答全" : "都未通过", "var(--surface-3)"]];
      return `<div class="eval-paired">
        <div class="eval-paired-head">同题配对<small>${num(p.comparable)} 题${technical() ? "两条路线首次均有完整答卷，多轮题须每轮均答全" : "两条路线均已严格判分"}</small></div>
        <div class="eval-stack" role="img" aria-label="${esc(segs.map(([, n, l]) => `${l} ${n}`).join("，"))}">${segs.map(([, n, , c]) => (n ? `<i style="flex:${n};background:${c}"></i>` : "")).join("")}</div>
        <ul class="eval-legend">${segs.map(([k, n, l, c]) => `<li data-pair="${k}"><i style="background:${c}"></i>${esc(l)}<b>${num(n)}</b></li>`).join("")}</ul>
      </div>`;
    }

    function renderOverview() {
      const s = st.summary, info = s.info, routes = info.routes;
      const multipleSplits = Object.keys(s.by_split).length > 1;
      if (!multipleSplits) st.breakdown = "category";
      const model = [...new Set(routes.map((r) => [r.model, r.effort].filter(Boolean).join(" · ")))].join("；");
      const judges = st.benchmarkScores;
      const comparison = judges?.retest_comparison;
      const cross = judges?.study_evidence_comparison;
      const leadText = (gap) => gap === 0 ? "两套系统同分" :
        `${gap > 0 ? "RAG-Anything" : "自建检索"} 领先 ${num(Math.abs(gap))} 分`;
      const parts = [window.KGRelease ? shownName(info.label) : "", window.KGRelease && info.label.includes(`${s.question_count} 题`) ? "" : `${num(s.question_count)} 题`, s.turn_count > s.question_count ? `每条路线 ${num(s.turn_count)} 轮` : "", `语料 ${num(info.corpus_documents)} 篇 / ${num(info.corpus_pages)} 页`,
        info.native_generation != null ? `索引第 ${info.native_generation} 版` : "", model,
        judges ? `自动评分 ${Object.values(judges.models).join("、")} · ${judges.grade_effort}` : "", judges?.by_question ? "本库检索 · 框架先答后核验" : judges?.retrieval_scope].filter(Boolean);
      sub.innerHTML = parts.map((x) => `<span>${esc(x)}</span>`).join("");
      sub.title = `题集 ${info.suite_id} · ${info.suite_version}（${shownName(info.subset)}）· 语料指纹 ${info.corpus_sha256.slice(0, 12)}`;
      overview.innerHTML = `
        <div class="card eval-summary">
          ${judges?.by_question ? `<p class="eval-score-notes">${judges.professional ?
              "按全套题数计算答全率。两位评委都认可每轮必答要点，才计为答全。待判单列，引用支撑另计。" :
              "每题四项技术判据，共 4 分，取两位评委均值。跨来源题的引用支撑单列，不扣技术分。"} 时间来自批量并发测试，含资源等待。</p>` : ""}
          <div class="eval-scores" style="--n:${routes.length}">${routes.map((r) => scoreBlock(r, s.totals[r.id])).join("")}</div>
          ${comparison ? `<p class="eval-score-notes">按全卷 ${num(comparison.full_points)} 分计，复测前${leadText(comparison.previous_native_lead)}，复测后${leadText(comparison.native_lead)}。自建系统此前被拦的 ${num(comparison.questions)} 题在旧总分中计 0 分。</p>` : ""}
          ${cross ? `<div class="eval-score-notes"><b>跨来源 64 题 · 满分 256</b>
            ${routes.map(r => { const v = cross[r.id]; return `<p>${esc(r.label)}　原答原评 ${num(v.original.score)} 分，原答复评 ${num(v.regraded.score)} 分，新答复测 ${num(v.retested.score)} 分。</p>`; }).join("")}</div>` : ""}
          ${pairedBlock(s.paired)}
        </div>
        <div class="card eval-breakdown">
          <div class="eval-breakdown-head"><h2>${st.benchmarkScores?.by_category ? "各类技术得分" : technical() ? "分项技术答全" : "分项严格通过"}<small>点击一行筛选题目</small></h2>
            ${multipleSplits ? '<div class="segmented" role="group" aria-label="分项维度"><button type="button" data-breakdown="category">题型</button><button type="button" data-breakdown="split">分集</button></div>' : ""}
          </div>
          <div class="eval-rows" data-eval-rows></div>
        </div>`;
      overview.querySelectorAll("[data-breakdown]").forEach((b) => (b.onclick = () => { st.breakdown = b.dataset.breakdown; renderBreakdown(); }));
      renderBreakdown();
      colsBox.style.setProperty("--n", routes.length);
      colsBox.querySelectorAll(".eval-col").forEach((el) => el.remove());
      colsBox.insertAdjacentHTML("beforeend", routes.map((r) =>
        `<span class="eval-col" style="--c:${routeColor(r.id)}"><i class="eval-dot"></i>${esc(r.label)}</span>`).join("") + "<span></span>");
      colsBox.classList.toggle("single", routes.length < 2);
    }

    function renderBreakdown() {
      const s = st.summary, routes = s.info.routes, key = st.breakdown, two = routes.length === 2;
      const groups = key === "split" ? s.by_split : s.by_category, nameOf = key === "split" ? splitName : shownName;
      const scoreGroups = key === "category" ? st.benchmarkScores?.by_category : null;
      overview.querySelectorAll("[data-breakdown]").forEach((b) => {
        b.classList.toggle("on", b.dataset.breakdown === key);
        b.setAttribute("aria-pressed", String(b.dataset.breakdown === key));
      });
      const box = $("[data-eval-rows]", overview);
      box.style.setProperty("--n", routes.length);
      box.classList.toggle("two", two);
      const head = `<div class="eval-row eval-row-head"><span></span>${routes.map((r) => `<span style="--c:${routeColor(r.id)}"><i class="eval-dot"></i>${esc(r.label)}</span>`).join("")}${two ? `<span class="eval-diff" title="${esc(routes[1].label)} 减去 ${esc(routes[0].label)}">差值</span>` : ""}</div>`;
      box.innerHTML = head + Object.entries(groups).map(([value, byRoute]) => {
        const cells = routes.map((r) => {
          const t = byRoute[r.id];
          if (!t) return '<span class="eval-cell">—</span>';
          const points = scoreGroups?.[value]?.[r.id];
          const n = points ? points.max_score : denominator(t), score = points ? points.score : successes(t);
          return `<span class="eval-cell" style="--c:${routeColor(r.id)}"><span class="eval-bar"><i style="width:${pct(score, n) ?? 0}%"></i></span><b>${n ? num(score) : "—"}<small>/${num(n)}</small></b></span>`;
        }).join("");
        let diff = "";
        if (two) {
          const [a, b] = routes.map((r) => byRoute[r.id]);
          const paired = st.benchmarkScores?.paired_by_category?.[value];
          const d = scoreGroups
            ? paired?.delta ?? null
            : a && b && denominator(a) && denominator(b) ? successes(b) - successes(a) : null;
          const tip = paired ? ` title="基于 ${num(paired.count)} 道两路均已双评的题"` : "";
          diff = `<span class="eval-diff ${d > 0 ? "up" : d < 0 ? "down" : ""}"${tip}>${d == null ? "—" : d > 0 ? `+${num(d)}` : num(d)}</span>`;
        }
        const total = Math.max(...routes.map((r) => byRoute[r.id]?.scheduled || 0));
        return `<button type="button" class="eval-row" data-group="${key}" data-value="${esc(value)}" aria-pressed="${st.f[key] === value}">
          <span class="eval-row-name">${esc(nameOf(value))}<small>${num(total)} 题</small></span>${cells}${diff}</button>`;
      }).join("");
      box.querySelectorAll("[data-group]").forEach((b) => (b.onclick = () => {
        st.f[key] = st.f[key] === b.dataset.value ? "" : b.dataset.value;
        st.offset = 0;
        renderFilters(); renderBreakdown(); loadQuestions();
        if (st.f[key]) listSection.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
      }));
    }

    /* ---------- filters ---------- */
    function options(select, all, values, nameOf, current) {
      select.innerHTML = `<option value="">${esc(all)}</option>` + values.map((v) => `<option value="${esc(v)}">${esc(nameOf(v))}</option>`).join("");
      select.value = values.includes(current) ? current : "";
    }
    function possible(outcome, t) {
      if (!t) return false;
      const uncertain = !technical() && t.complete > t.strict_pass;
      return { complete: technical() && t.complete > 0, strict_pass: t.strict_pass > 0, partial: t.partial > 0, failed: t.failed > 0, citation_failure: uncertain,
        no_answer: t.no_answer > 0, ungraded: uncertain || t.content_graded < t.answered, error: t.error > 0, pending: t.pending > 0 }[outcome];
    }
    function renderFilters() {
      const compare=$("[data-compare]",root);
      compare.hidden=!st.benchmarkScores?.by_question;
      compare.value=st.f.compare;
      const s = st.summary, routes = s.info.routes;
      qInput.value = st.f.q;
      options(catSel, "全部题型", Object.keys(s.by_category), shownName, st.f.category);
      options(splitSel, "全部分集", Object.keys(s.by_split), splitName, st.f.split);
      splitSel.hidden = splitSel.options.length < 3 && !st.f.split;
      const langs = [...new Set([...st.languages, st.f.language].filter(Boolean))];
      options(langSel, "全部语言", langs, langName, st.f.language);
      langSel.hidden = langs.length < 2 && !st.f.language;
      const current = st.f.route && st.f.outcome ? `${st.f.route}:${st.f.outcome}` : "";
      const values = routes.flatMap((r) => Object.keys(OUTCOMES)
        .filter((o) => possible(o, s.totals[r.id]) || `${r.id}:${o}` === current).map((o) => `${r.id}:${o}`));
      options(resultSel, "全部结果", values, (v) => {
        const [r, o] = v.split(":");
        const label=resultLabel(o)||OUTCOMES[o][0];
        return routes.length > 1 ? `${routeLabel(r)} · ${label}` : label;
      }, current);
      resetBtn.hidden = !Object.values(st.f).some(Boolean);
    }
    let typing = null;
    qInput.oninput = () => {
      clearTimeout(typing);
      typing = setTimeout(() => { st.f.q = qInput.value.trim(); st.offset = 0; resetBtn.hidden = !Object.values(st.f).some(Boolean); loadQuestions(); }, 250);
    };
    const refilter = () => { st.offset = 0; renderFilters(); renderBreakdown(); loadQuestions(); };
    $("[data-compare]",root).onchange=e=>{st.f.compare=e.target.value;refilter();};
    for (const [select, key] of [[catSel, "category"], [splitSel, "split"], [langSel, "language"]]) {
      select.onchange = () => { st.f[key] = select.value; if (key === "split" && select.value) st.breakdown = "split"; refilter(); };
    }
    resultSel.onchange = () => {
      const [route = "", outcome = ""] = resultSel.value ? resultSel.value.split(":") : [];
      Object.assign(st.f, { route, outcome });
      refilter();
    };
    resetBtn.onclick = () => { Object.keys(st.f).forEach((k) => (st.f[k] = "")); refilter(); };

    /* ---------- question list ---------- */
    async function loadQuestions() {
      const version = ++st.listVersion;
      const p = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(st.offset) });
      const map = { q: "q", category: "category", split: "split", language: "language" };
      for (const [k, key] of Object.entries(map)) if (st.f[k]) p.set(key, st.f[k]);
      if (st.f.route && st.f.outcome) { p.set("route_id", st.f.route); p.set("outcome", st.f.outcome); }
      questionsBox.setAttribute("aria-busy", "true");
      syncUrl();
      try {
        const filter=st.f.compare;
        if (filter) {p.set("offset","0");p.set("limit","100");}
        let page = await get(`${base()}/questions?${p}`);
        if (filter && version===st.listVersion) {
          const rows=page.items.slice();
          while (rows.length<page.total) {
            p.set("offset",String(rows.length));
            const more=await get(`${base()}/questions?${p}`);
            if (!more.items.length || version!==st.listVersion) return;
            rows.push(...more.items);
          }
          const subset=rows.filter(q=>{
            const pair=st.benchmarkScores.by_question[q.id];
            if (!pair) return false;
            const {demo,native}=pair;
            if (["unsupported","disagree"].includes(filter)) return demo[filter]||native[filter];
            if (demo.score==null||native.score==null) return false;
            if (filter==="low") return Math.max(demo.score,native.score)<=demo.maximum/2;
            return filter==="demo" ? demo.score>native.score : native.score>demo.score;
          });
          page={items:subset.slice(st.offset,st.offset+PAGE_SIZE),offset:st.offset,total:subset.length};
        }
        if (version !== st.listVersion) return;
        if (!page.items.length && page.total && st.offset) { st.offset = 0; return loadQuestions(); }
        if (st.open && !st.openTried && !page.items.some((q) => q.id === st.open)) {
          // A deep link to one question: narrow the list to its id once.
          st.openTried = true; st.f.q = st.open; st.offset = 0; renderFilters();
          return loadQuestions();
        }
        st.openTried = true;
        renderQuestions(page);
      } catch (err) {
        if (version !== st.listVersion || err.name === "AbortError") return;
        questionsBox.innerHTML = notice(err.message);
        pager.innerHTML = ""; countBox.textContent = "";
      } finally {
        if (version === st.listVersion) questionsBox.removeAttribute("aria-busy");
      }
    }

    function renderQuestions(page) {
      const routes = st.summary.info.routes;
      if (st.open && !page.items.some((q) => q.id === st.open)) { st.open = ""; syncUrl(); }
      const from = page.total ? page.offset + 1 : 0, to = page.offset + page.items.length;
      countBox.textContent = page.total ? `${num(page.total)} 题${page.total > PAGE_SIZE ? ` · 第 ${from}–${to}` : ""}` : "";
      questionsBox.innerHTML = page.items.length ? "" : `<div class="empty">${icon("inbox")}没有符合筛选的题目</div>`;
      questionsBox.style.setProperty("--n", routes.length);
      for (const q of page.items) {
        const tags = [shownName(q.category), ["release","standard"].includes(q.split) ? "" : splitName(q.split), st.languages.length > 1 ? langName(q.language) : "", ...q.tags].filter(Boolean);
        const el = h(`<article class="eval-q" data-question="${esc(q.id)}">
          <button type="button" class="eval-q-head" aria-expanded="false">
            <span class="eval-q-id mono">${esc(q.id)}</span>
            <span class="eval-q-main"><span class="eval-q-prompt"></span><span class="eval-q-tags">${tags.map((t) => `<span>${esc(t)}</span>`).join("")}</span></span>
            <span class="eval-q-sts">${routes.map((r) => `<span class="eval-q-st"><span class="eval-q-route">${esc(r.label)}</span>${q.answers[r.id] ? resultStatus(q.answers[r.id].outcome, true) : "—"}</span>`).join("")}</span>
            <svg class="eval-q-caret" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
          </button>
          <div class="eval-q-body" hidden></div>
        </article>`);
        $(".eval-q-prompt", el).textContent = promptParts(q.prompt).question;
        $(".eval-q-head", el).onclick = () => toggle(el, q.id);
        questionsBox.append(el);
        if (q.id === st.open) toggle(el, q.id, true);
      }
      const pages = Math.ceil(page.total / PAGE_SIZE), current = Math.floor(page.offset / PAGE_SIZE) + 1;
      pager.innerHTML = pages > 1 ? `<button type="button" class="btn sm ghost" data-step="-1" ${current <= 1 ? "disabled" : ""}>${icon("prev")}上一页</button>
        <span class="count">${current} / ${pages}</span>
        <button type="button" class="btn sm ghost" data-step="1" ${current >= pages ? "disabled" : ""}>下一页${icon("next")}</button>` : "";
      pager.querySelectorAll("[data-step]").forEach((b) => (b.onclick = () => {
        st.offset = Math.max(0, st.offset + Number(b.dataset.step) * PAGE_SIZE);
        loadQuestions().then(() => listSection.scrollIntoView({ block: "start" }));
      }));
    }

    async function toggle(el, id, scroll = false) {
      const head = $(".eval-q-head", el), body = $(".eval-q-body", el);
      const opening = head.getAttribute("aria-expanded") !== "true";
      head.setAttribute("aria-expanded", String(opening));
      el.classList.toggle("open", opening);
      body.hidden = !opening;
      st.open = opening ? id : (st.open === id ? "" : st.open);
      syncUrl();
      if (!opening || body.dataset.loaded) return;
      body.innerHTML = '<div class="eval-q-loading"><span class="spinner"></span>正在读取原答…</div>';
      try {
        const runId = st.run;
        let detail = st.details.get(id);
        if (!detail) { detail = await get(`${base(runId)}/questions/${encodeURIComponent(id)}`); st.details.set(id, detail); }
        if (runId !== st.run || !el.isConnected) return;
        body.replaceChildren(detailView(detail));
        body.dataset.loaded = "1";
        if (scroll) el.scrollIntoView({ block: "start" });
      } catch (err) {
        if (err.name === "AbortError") return;
        body.innerHTML = notice(err.message);
      }
    }

    /* ---------- question detail ---------- */
    function answerColumn(route, a, refKeys, runLabel = "") {
      const meta = [runLabel, a.outcome !== "no_answer" && a.answerability ? `自评${ANSWERABILITY[a.answerability] || a.answerability}` : "",
        a.elapsed_seconds != null ? seconds(a.elapsed_seconds) : ""].filter(Boolean);
      const col = h(`<section class="eval-answer" style="--c:${routeColor(route.id)}">
        <header class="eval-answer-head"><span class="eval-answer-route"><i class="eval-dot"></i>${esc(route.label)}</span>
          <span class="eval-answer-result">${resultStatus(a.outcome)}${meta.length ? `<small>${esc(meta.join(" · "))}</small>` : ""}</span></header>
        <div class="eval-answer-text"></div>
        <div class="eval-answer-foot"></div>
      </section>`);
      const textBox = $(".eval-answer-text", col);
      const kicker = `${runLabel ? runLabel + " · " : ""}${route.label} 引用`;
      if (a.status === "answered" && a.text) {
        citedText(textBox, a.text, a.citations, (i) => openEvidence(a.citations, i, "citation", refKeys, kicker));
      } else {
        textBox.classList.add("muted");
        textBox.textContent = a.status === "error" ? (a.text || "该路线本题运行出错，没有可展示的回答。") : a.status === "pending" ? "该路线本题尚未运行。" : "没有存档回答。";
      }
      if (a.note) {
        const note = h('<p class="eval-note"><b>评阅</b><span></span></p>');
        $("span", note).textContent = a.note;
        textBox.after(note);
      }
      const foot = $(".eval-answer-foot", col);
      for (const warning of a.warnings || []) {
        const note = document.createElement("p");
        note.className = "count";
        note.textContent = warning;
        foot.append(note);
      }
      if (a.citations.length) foot.append(sourcesFold(a.citations, "citation", refKeys, kicker));
      const dg = a.diagnostics;
      if (dg) {
        const cand = dg.candidate_pages || [];
        const candKeys = new Set(cand.map(pageKey));
        const covered = [...refKeys].filter((k) => candKeys.has(k)).length;
        const stats = [
          ["模型调用", dg.model_calls], ["图像输入", dg.image_inputs],
          ["输入 tokens", dg.input_tokens != null ? `${num(dg.input_tokens)}${dg.cached_input_tokens ? `（缓存 ${num(dg.cached_input_tokens)}）` : ""}` : null],
          ["输出 tokens", dg.output_tokens != null ? num(dg.output_tokens) : null],
          ["无用量回执", dg.calls_without_usage ? `${dg.calls_without_usage} 次调用` : null],
        ].filter(([, v]) => v != null && v !== "");
        foot.append(h(`<details class="eval-fold"><summary>诊断 · 候选页 ${cand.length}${refKeys.size ? ` · 覆盖参考页 ${covered}/${refKeys.size}` : ""}</summary>
          ${stats.length ? `<dl class="eval-diag">${stats.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>` : ""}
          ${dg.calls_without_usage ? '<p class="eval-fine">用量为可得回执之和，缺回执的调用未计入。</p>' : ""}
          ${cand.length ? `<ol class="eval-cands">${cand.map((p) => `<li class="${refKeys.has(pageKey(p)) ? "hit" : ""}"><span class="mono">${esc(p.doc_id)}</span> · 第 ${num(p.pdf_page)} 页${refKeys.has(pageKey(p)) ? " · 参考页" : ""}</li>`).join("")}</ol>` : ""}
        </details>`));
      }
      return col;
    }

    function answersGrid(detail, refKeys, runInfo, runLabel) {
      const grid = h(`<div class="eval-answers" style="--n:${Math.max(1, runInfo.routes.length)}"></div>`);
      for (const route of runInfo.routes) {
        const a = detail.answers[route.id];
        const replay = a?.outcome === "no_answer" && detail.retries?.[route.id]?.status === "answered";
        if (a) grid.append(answerColumn(route, replay ? detail.retries[route.id] : a, refKeys, replay ? "修正后复测" : runLabel));
      }
      return grid;
    }

    function turnView(d, id) {
      const refKeys = new Set(d.references.map(pageKey));
      const el = h(`<div class="eval-detail">
        <section class="eval-reference"><h4>参考要点</h4><p class="eval-ref-answer"></p>
          ${d.references.length ? '<div class="eval-ref-links" data-refs></div>' : ""}</section>
      </div>`);
      const ref = $(".eval-ref-answer", el);
      ref.textContent = d.reference_answer || "该批次未公开本题的参考答案。";
      ref.classList.toggle("muted", !d.reference_answer);
      d.references.forEach((r, i) => {
        const b = h(`<button type="button" class="eval-ref" title="打开参考原页">${icon("pdf")}<span class="eval-ref-title"></span><em>第 ${num(r.pdf_page)} 页${r.anchor ? " · " : ""}<i></i></em></button>`);
        $(".eval-ref-title", b).textContent = r.title || r.doc_id;
        if (r.anchor) $("em i", b).textContent = r.anchor;
        b.onclick = () => openEvidence(d.references, i, "reference", refKeys, `${id} 参考原页`);
        $("[data-refs]", el).append(b);
      });
      el.append(answersGrid(d, refKeys, st.summary.info, ""));
      const ungenerated = Object.values(d.answers).some(a => a.outcome === "no_answer");
      const newer = st.runs.find(r => r.info.retest_of === st.run &&
        (r.info.retested_questions?.length ? r.info.retested_questions.includes(id) : ungenerated));
      if (newer) {
        const link = document.createElement("a");
        link.className = "btn ghost";
        link.href = "#/evaluation?" + new URLSearchParams({run: newer.info.id, open: id});
        link.textContent = "查看修正后的复测答案";
        el.append(link);
      }
      for (const route of st.summary.info.routes) {
        const retry = d.retries?.[route.id];
        if (!retry) continue;
        const first = d.answers[route.id];
        const showFirst = first?.outcome === "no_answer" && retry.status === "answered";
        const fold = h(`<details class="eval-fold"><summary>${esc(route.label)} · ${showFirst ? "查看首次未作答记录" : "查看复跑答卷"}</summary></details>`);
        fold.append(answerColumn(route, showFirst ? first : retry, refKeys, showFirst ? "首次" : "复跑"));
        el.append(fold);
      }
      return el;
    }

    function detailView(d) {
      const el = turnView(d, d.id);
      const {titles} = promptParts(d.prompt);
      if (titles.length) {
        const studies = h('<details class="eval-fold"><summary>题面给出的文献</summary><ul></ul></details>');
        for (const title of titles) $("ul", studies).append(h(`<li>${esc(title)}</li>`));
        el.prepend(studies);
      }
      if (d.followups?.length) {
        el.prepend(h("<h3>首问</h3>"));
        d.followups.forEach((turn, i) => {
          const section = turnView(turn, d.id);
          section.prepend(h(`<h3>追问${d.followups.length > 1 ? " " + (i + 1) : ""}</h3>`), h(`<p>${esc(turn.prompt)}</p>`));
          el.append(section);
        });
      }
      const refKeys = new Set(d.references.map(pageKey));
      const info = st.summary.info;
      const others = st.runs.filter((r) => r.info.id !== info.id && r.info.suite_id === info.suite_id &&
        r.info.suite_version === info.suite_version && r.info.corpus_sha256 === info.corpus_sha256);
      if (others.length) {
        const fold = h(`<details class="eval-fold eval-other"><summary>对照同题集其他 ${others.length} 个批次</summary><div class="eval-other-body"></div></details>`);
        const box = $(".eval-other-body", fold);
        fold.ontoggle = async () => {
          if (!fold.open || box.dataset.loaded) return;
          box.dataset.loaded = "1";
          box.innerHTML = '<div class="eval-q-loading"><span class="spinner"></span>正在读取其他批次…</div>';
          const results = await Promise.all(others.map((r) => get(`${base(r.info.id)}/questions/${encodeURIComponent(d.id)}`)
            .then((x) => [r, x], (err) => [r, null, err])));
          if (!fold.isConnected) return;
          box.replaceChildren();
          for (const [r, x, err] of results) {
            if (err?.name === "AbortError") return;
            const sec = h('<section class="eval-other-run"><h4></h4></section>');
            $("h4", sec).textContent = `${shownName(r.info.label)} · ${r.info.date}`;
            if (x) {
              if (x.prompt !== d.prompt) sec.append(h('<p class="notice">该批次的题干与当前批次不同，可能是另一题目版本。</p>'));
              sec.append(answersGrid(x, refKeys, r.info, shownName(r.info.label)));
            } else {
              sec.append(h(`<p class="eval-fine">${err?.status === 404 ? "该批次未收录本题。" : esc(err?.message || "读取失败")}</p>`));
            }
            box.append(sec);
          }
        };
        el.append(fold);
      }
      return el;
    }

    /* ---------- start ---------- */
    (async () => {
      try {
        st.runs = await get("/api/evaluations/runs");
        if (wanted && !st.runs.some(r => r.info.id === wanted)) {
          const archived = await get("/api/evaluations/runs/"+encodeURIComponent(wanted));
          st.runs.push(archived);
        }
        if (st.disposed) return;
        if (!st.runs.length) {
          sub.textContent = "";
          overview.innerHTML = `<div class="card empty">${icon("inbox")}还没有发布的评测批次</div>`;
          return;
        }
        // Default to the newest run that compares the most routes side by side.
        const widest = st.runs.reduce((best, r) => (r.info.routes.length > best.info.routes.length ? r : best), st.runs[0]);
        st.run = st.runs.some((r) => r.info.id === wanted) ? wanted : widest.info.id;
        renderRuns();
        await selectRun(st.run, Boolean(wanted) && wanted !== st.run);
      } catch (err) {
        if (err.name === "AbortError") return;
        sub.textContent = "";
        overview.innerHTML = notice(err.status === 404
          ? "当前网页服务还没有加载评测接口：它是在评测后端加入之前启动的。请关闭“启动知识库”窗口后重新运行 启动知识库.cmd，再刷新本页。"
          : `评测接口暂不可用：${err.message}。请稍后刷新重试。`);
      }
    })();

    root.dispose = () => { st.disposed = true; clearTimeout(typing); controller.abort(); };
    return root;
  }

  window.KGEvaluation = { mount, OUTCOMES };
})();
