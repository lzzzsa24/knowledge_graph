/* Real-DOM regression for the QA evaluation page, with mocked HTTP only.
 * Run: node tests/test_evaluation_ui.cjs. No backend, archive, PDF or model is opened.
 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { spawn } = require("node:child_process");
const root = path.resolve(__dirname, "..");
const browserPath = [process.env.CHROME_PATH,
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "/usr/bin/chromium", "/usr/bin/google-chrome"].find((candidate) => candidate && fs.existsSync(candidate));
assert(browserPath, "Install Chrome/Chromium or set CHROME_PATH.");
fs.mkdirSync(path.join(root, ".cache"), { recursive: true });
const profile = fs.mkdtempSync(path.join(root, ".cache", "evaluation-browser-"));
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const browser = spawn(browserPath, ["--headless=new", "--disable-gpu", "--no-first-run",
  "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
  "--disable-breakpad", "--disable-crash-reporter", "--host-resolver-rules=MAP * ~NOTFOUND",
  "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank"],
  { windowsHide: true, stdio: ["ignore", "ignore", "pipe"] });
let socket, spawnError, browserOutput = "";
browser.on("error", (error) => { spawnError = error; });
browser.stderr.on("data", (chunk) => { browserOutput = (browserOutput + chunk).slice(-3000); });

async function run(html, sources, css) {
  const check = (condition, message) => { if (!condition) throw new Error(message); };
  const settle = async (predicate, label = "expected state") => {
    for (let i = 0; i < 300; i += 1) {
      if (predicate()) return;
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    throw new Error(`Evaluation UI did not reach ${label}. Errors: ${errors.join(" | ")}; last requests: ${requests.slice(-4).map((r) => r.url).join(", ")}`);
  };
  document.open(); document.write(html); document.close();
  const style = document.createElement("style"); style.textContent = css; document.head.append(style);
  const errors = [], requests = [];
  window.addEventListener("error", (event) => errors.push(event.message));
  window.addEventListener("unhandledrejection", (event) => errors.push(String(event.reason)));
  window.__pwned = false;

  const sha = "a".repeat(64), corpus = "c".repeat(64);
  const routes = [{ id: "demo", label: "自建检索", backend: "library", model: "m", effort: "high" },
    { id: "native", label: "RAG-Anything", backend: "native/mix", model: "m", effort: "high" }];
  const info = (id, label, rs) => ({ id, label, date: "2026-11-22", suite_id: "suite", suite_version: "v1", subset: "全部",
    corpus_sha256: corpus, corpus_documents: 3, corpus_pages: 40, native_generation: 7, routes: rs });
  const outcomes = ["strict_pass", "partial", "failed", "citation_failure"];
  const row = (outcome) => ({ status: "answered", outcome, content: outcome === "strict_pass" || outcome === "citation_failure" ? "complete" : outcome,
    citation_support: outcome === "strict_pass" ? "supported" : outcome === "citation_failure" ? "insufficient" : null,
    strict_pass: outcome === "strict_pass", elapsed_seconds: 12.5 });
  const questions = Array.from({ length: 25 }, (_, i) => ({
    id: `Q${i + 1}`, prompt: `第 ${i + 1} 题：铜焊盘凹陷 <b>不应加粗</b>`, category: i % 2 ? "跨文献综合" : "图表与读图",
    split: i < 10 ? "regression" : "development", language: i % 5 ? "zh" : "en", tags: [],
    answers: { demo: row(outcomes[i % 4]), native: row(outcomes[(i + 1) % 4]) },
  }));
  const counts = { scheduled: 25, answered: 25, content_graded: 25, strict_graded: 25, complete: 13, partial: 6, failed: 6,
    strict_pass: 7, error: 0, pending: 0, median_seconds: 12.5 };
  const summary = { info: info("paired", "两路线配对", routes), question_count: 25, totals: { demo: counts, native: { ...counts, strict_pass: 6 } } };
  const single = { info: info("single", "单路线复测", [routes[1]]), question_count: 4, totals: { native: { ...counts, scheduled: 4, strict_pass: 3, strict_graded: 4 } } };
  const groups = (key) => Object.fromEntries([...new Set(questions.map((q) => q[key]))].map((v) => [v, { demo: counts, native: counts }]));
  const link = (page, label) => ({ doc_id: "doc1", title: "Cu pad study", pdf_page: page, sha256: sha,
    url: `/api/evaluations/runs/paired/documents/doc1/pdf?revision=${sha}#page=${page}`, anchor: label ? null : "Table 2",
    label, verified_quote: label ? "Dishing was 3 nm." : null });
  const detail = (q) => ({ ...q, reference_answer: "约 3 nm。", references: [link(4, null)],
    answers: {
      demo: { ...q.answers.demo, text: "凹陷约 3 nm [S1]，另见 [S9]。<img src=x onerror=\"window.__pwned=true\">", answerability: "supported",
        note: "读数正确。", citations: [link(4, "S1")], diagnostics: { candidate_pages: [{ doc_id: "doc1", pdf_page: 4 }, { doc_id: "doc2", pdf_page: 1 }],
          model_calls: 2, image_inputs: 1, input_tokens: 1000, cached_input_tokens: 400, output_tokens: 80, calls_without_usage: 1 } },
      native: { ...q.answers.native, status: "error", outcome: "error", text: null, answerability: null, note: null, citations: [], diagnostics: null },
    } });
  // Question catalog (view=catalog): a static bank plus read-only retest/history endpoints.
  const bank = { sealed: { "原理与机理": 2 }, sealed_count: 2, questions: Array.from({ length: 25 }, (_, i) => ({
    id: `C${i + 1}`, turns: i === 2 ? ["首问：退火温度？", "追问：时长呢？"] : [`题库第 ${i + 1} 题 <b>不应加粗</b>`],
    ability: i % 2 ? "原理与机理" : "跨文献综合", topic: "材料与界面", subject: "铜", language: i === 4 ? "en" : "zh",
    status: i % 3 ? "已评测" : "备用", aliases: i === 1 ? ["OLD-2"] : [], results: i < 3 ? ["paired"] : [],
    key: i === 2 ? ["说出温度。", "说出时长。"] : ["给出凹陷量。"], prior: [] })) };
  const retest = { items: { C2: { turns: 1, returned: 1, graded: 1, score: 2, old_complete: false, control: false } } };
  const history = (id) => ({
    demo: { run: "paired", turns: [{ text: `自建答 ${id} [S1]`, outcome: "partial", sources: [link(4, "S1")] }] },
    native: { run: "paired", turns: [{ text: `原生答 ${id} [S1]<img src=x onerror="window.__pwned=true">`, outcome: "complete", sources: [link(5, "S1")] }] } });
  const json = (value, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
  window.fetch = async (url, options) => {
    requests.push({ url, method: options?.method || "GET" });
    const u = new URL(url, "http://mock.test");
    if (u.pathname === "/api/native/status") return json({ published: 1, catalog: 1, documents: [] });
    if (u.pathname === "/api/evaluations/runs") return json([single, summary]);
    if (u.pathname === "/static/evaluation/catalog-v1.json") return json(bank);
    if (u.pathname === "/api/evaluations/catalog/retest") return json(retest);
    if (u.pathname === "/api/evaluations/catalog/retest/C2") return json({ scope: 3, reasons: ["未答全"], turns: [{ prompt: "p", answer: "复测答 [S1]",
      sources: [link(6, "S1")], before: "partial", warnings: ["仅检索到 1 篇"], score: 2, note: "温度正确。" }] });
    const hist = u.pathname.match(/^\/api\/evaluations\/catalog\/questions\/(\w+)\/history$/);
    if (hist) return json(history(hist[1]));
    if (u.pathname === "/api/evaluations/runs/paired") return json({ ...summary, by_category: groups("category"), by_split: groups("split"),
      paired: { left_route: "demo", right_route: "native", comparable: 25, both_pass: 4, left_only: 3, right_only: 2, neither_pass: 16 } });
    if (u.pathname === "/api/evaluations/runs/paired/questions") {
      const p = u.searchParams, q = (p.get("q") || "").toLowerCase();
      const hit = questions.filter((x) => (!p.get("category") || x.category === p.get("category")) && (!p.get("split") || x.split === p.get("split"))
        && (!p.get("language") || x.language === p.get("language")) && (!q || `${x.id} ${x.prompt}`.toLowerCase().includes(q))
        && (!p.get("outcome") || x.answers[p.get("route_id")].outcome === p.get("outcome")));
      const offset = Number(p.get("offset") || 0), limit = Number(p.get("limit") || 20);
      return json({ items: hit.slice(offset, offset + limit), total: hit.length, limit, offset });
    }
    const m = u.pathname.match(/^\/api\/evaluations\/runs\/(\w+)\/questions\/(\w+)$/);
    if (m && m[1] === "paired") return json(detail(questions.find((x) => x.id === m[2])));
    if (m && m[1] === "single") return json({ detail: "该批次未收录此题。" }, 404);
    throw new Error(`Unexpected request: ${url}`);
  };

  location.hash = "#/evaluation?arch=raganything&channel=subscription";
  for (const source of sources) (0, eval)(source);
  await settle(() => document.querySelectorAll(".eval-q").length === 20, "first page");
  const page = document.querySelector(".eval-page");
  check(document.title.startsWith("评测与题库") && page.querySelector("h1").textContent === "评测与题库", "Route title missing.");
  check(document.querySelector("#nav a.active")?.dataset.route === "evaluation", "Nav entry not active.");
  check(document.querySelector("[data-eval-run]").value === "paired", "Should default to the run comparing both routes.");
  check(location.hash.includes("run=paired"), "Run not kept in the URL.");
  const scores = [...page.querySelectorAll(".eval-score-num b")].map((b) => b.textContent);
  check(JSON.stringify(scores) === '["7","6"]', `Route strict counts wrong: ${scores}`);
  check([...page.querySelectorAll(".eval-legend b")].map((b) => b.textContent).join() === "4,3,2,16", "Paired counts wrong.");
  check(page.querySelector('[data-pair="right"]').textContent.startsWith("仅 RAG-Anything"), "Paired legend should name the route.");
  check(page.querySelectorAll('[data-group="category"]').length === 2 && page.querySelector(".eval-diff"), "Category table missing.");
  check(!page.querySelector("[data-eval-language]").hidden, "Language filter should show for mixed languages.");
  const resultSel = page.querySelector("[data-eval-result]");
  check([...resultSel.options].some((o) => o.value === "native:failed" && o.textContent === "RAG-Anything · 失败") && ![...resultSel.options].some((o) => o.value.endsWith(":error")), "Result filter should list per-route outcomes that occur.");
  check(!requests.some((r) => /questions\/Q/.test(r.url)), "Details must load only on expand.");
  check(page.querySelector(".eval-q-prompt").textContent.includes("<b>") && !page.querySelector(".eval-q-prompt b"), "Prompt must render as text.");

  // Category from the overview filters the list.
  page.querySelector('[data-group="category"][data-value="跨文献综合"]').click();
  await settle(() => page.querySelector("[data-eval-count]").textContent.startsWith("12 题"), "category filter");
  check(page.querySelector("[data-eval-category]").value === "跨文献综合" && decodeURIComponent(location.hash).includes("cat=跨文献综合"), "Category not synced.");
  // Route + outcome.
  resultSel.value = "native:failed"; resultSel.dispatchEvent(new Event("change"));
  await settle(() => requests.at(-1).url.includes("outcome=failed") && requests.at(-1).url.includes("route_id=native"), "outcome request");
  await settle(() => [...page.querySelectorAll(".eval-q")].every((el) => el.querySelectorAll(".eval-status")[1].classList.contains("bad")), "outcome rows");
  page.querySelector("[data-eval-reset]").click();
  await settle(() => page.querySelector("[data-eval-count]").textContent.startsWith("25 题"), "reset");
  check(resultSel.value === "" && !location.hash.includes("outcome=") && !location.hash.includes("route="), "Reset left the outcome filter.");
  // Pager.
  page.querySelector('[data-eval-pager] [data-step="1"]').click();
  await settle(() => page.querySelector("[data-eval-count]").textContent.includes("第 21–25"), "page 2");
  check(location.hash.includes("page=2"), "Page not synced.");

  // Expand a question: plain-text answer, citation buttons, diagnostics, error route, other runs.
  const q = page.querySelector('[data-question="Q22"]');
  q.querySelector(".eval-q-head").click();
  await settle(() => q.querySelector(".eval-answers"), "detail");
  check(q.querySelector(".eval-q-head").getAttribute("aria-expanded") === "true" && location.hash.includes("open=Q22"), "Expanded state not kept.");
  const answer = q.querySelector(".eval-answer-text");
  check(!answer.querySelector("img") && answer.textContent.includes("<img") && window.__pwned === false, "Model output must stay inert text.");
  const cites = [...answer.querySelectorAll(".chat-citation")];
  check(cites.length === 1 && cites[0].textContent === "[S1 · 第 4 页]" && answer.textContent.includes("[S9 · 原页未核验]"), "Mark unverified labels and link only archived sources.");
  check(q.textContent.includes("约 3 nm。") && q.querySelector(".eval-ref").textContent.includes("Table 2"), "Reference points missing.");
  check(!q.querySelector(".eval-q-body").textContent.includes("题干"), "Detail should not repeat the prompt.");
  check(q.textContent.includes("命中参考页 1") && q.textContent.includes("覆盖参考页 1/1") && q.querySelector(".eval-cands li.hit"), "Reference-page hits missing.");
  check(q.textContent.includes("1,000（缓存 400）") && q.textContent.includes("缺回执"), "Usage diagnostics missing.");
  check(q.textContent.includes("读数正确。"), "Review note missing.");
  check(q.querySelectorAll(".eval-answer")[1].textContent.includes("技术错误") && q.querySelectorAll(".eval-answer")[1].textContent.includes("运行出错"), "Error route not shown.");
  cites[0].click();
  await settle(() => document.querySelector("#drawer.open iframe"), "evidence drawer");
  const frame = document.querySelector("#drawer iframe");
  check(frame.getAttribute("src").endsWith("#page=4") && frame.getAttribute("src").includes(`revision=${sha}`), "Citation must open the frozen PDF page.");
  check(document.querySelector("#drawer").textContent.includes("Dishing was 3 nm."), "Verified quote missing.");
  document.querySelector("#drawer-close").click();
  const other = q.querySelector(".eval-other");
  check(other, "Other runs of the same suite should be offered.");
  other.open = true; other.dispatchEvent(new Event("toggle"));
  await settle(() => other.textContent.includes("该批次未收录本题"), "other run 404");

  // Deep link to a question off the first page narrows the list to it.
  location.hash = "#/evaluation?run=paired&open=Q24&arch=raganything&channel=subscription";
  await settle(() => document.querySelector('.eval-q.open[data-question="Q24"] .eval-answers'), "deep link");
  check(document.querySelector("[data-eval-q]").value === "Q24", "Deep link should search for the question id.");

  // The single-route run hides pairing and the diff column.
  const runSel = document.querySelector("[data-eval-run]");
  runSel.value = "single"; runSel.dispatchEvent(new Event("change"));
  await settle(() => requests.some((r) => r.url === "/api/evaluations/runs/single"), "single run request");
  // View tabs: the run comparison links to the catalog, keeping the knowledge-base mode.
  const tabs = [...document.querySelectorAll(".eval-tabs a")];
  check(tabs.length === 2 && tabs[0].getAttribute("aria-current") === "page", "View tabs missing.");
  check(tabs[1].getAttribute("href").includes("view=catalog") && tabs[1].getAttribute("href").includes("arch=raganything"), "Catalog tab should keep the mode.");
  location.hash = tabs[1].getAttribute("href");
  await settle(() => document.querySelectorAll(".catalog-q").length === 20, "catalog first page");
  const cat = document.querySelector(".eval-page");
  check(cat.querySelector("h1").textContent === "评测与题库" && cat.querySelector('.eval-tabs a[aria-current="page"]').dataset.evalView === "catalog", "Catalog header wrong.");
  check(cat.querySelector("[data-count]").textContent === "25 题 · 第 1–20", "Catalog count wrong.");
  check(cat.querySelector(".eval-q-prompt").textContent.includes("<b>") && !cat.querySelector(".eval-q-prompt b"), "Catalog prompt must render as text.");
  check(cat.querySelector('[data-question="C2"] .eval-status').textContent === "复测答全", "Retest badge missing.");
  check(cat.querySelector('[data-question="C5"] .eval-q-tags').textContent.includes("英文") && !cat.querySelector('[data-question="C1"] .eval-q-tags').textContent.includes("中文"), "Only non-Chinese questions should be tagged with a language.");
  check(cat.querySelector(".eval-retest-gain b").textContent.replace(/\s/g, "") === "0→1", "Retest gain wrong.");
  check(!requests.some((r) => r.url.includes("/history")), "Catalog details must load only on expand.");
  cat.querySelector("[data-only-retest]").click();
  await settle(() => cat.querySelectorAll(".catalog-q").length === 1, "retest filter");
  check(location.hash.includes("status=") && location.hash.includes("view=catalog"), "Catalog filter not synced.");
  const c2 = cat.querySelector('[data-question="C2"]');
  c2.querySelector(".eval-q-head").click();
  await settle(() => c2.querySelectorAll(".eval-answer").length === 3, "catalog detail");
  check(location.hash.includes("open=C2"), "Catalog open state not synced.");
  const replay = c2.querySelector(".eval-answer-retest");
  check(replay && replay.textContent.includes("技术答全") && replay.textContent.includes("上次部分") && replay.textContent.includes("温度正确。") && replay.textContent.includes("仅检索到 1 篇"), "Retest answer card incomplete.");
  check(c2.querySelector(".eval-reference").textContent.includes("给出凹陷量。"), "Scoring key missing.");
  check(c2.textContent.includes("同题编号 OLD-2") && c2.querySelector('.catalog-runs a[href*="run=paired"][href*="open=C2"]'), "Aliases or run links missing.");
  check(window.__pwned === false && !c2.querySelector(".eval-answer-text img"), "Stored answers must stay inert text.");
  replay.querySelector(".chat-citation").click();
  await settle(() => document.querySelector("#drawer.open iframe")?.getAttribute("src").endsWith("#page=6"), "catalog evidence drawer");
  document.querySelector("#drawer-close").click();
  cat.querySelector("[data-reset]").click();
  await settle(() => cat.querySelectorAll(".catalog-q").length === 20, "catalog reset");
  const c3 = cat.querySelector('[data-question="C3"]');
  c3.querySelector(".eval-q-head").click();
  await settle(() => c3.querySelectorAll(".catalog-turn").length === 2 && c3.querySelectorAll(".catalog-answers .eval-answer").length === 2, "multi-turn detail");
  check(c3.querySelector(".catalog-turn-title").textContent === "首问" && c3.textContent.includes("追问：时长呢？") && c3.textContent.includes("说出时长。"), "Follow-up turn missing.");
  cat.querySelector('[data-pager] [data-step="1"]').click();
  await settle(() => cat.querySelector("[data-count]").textContent.includes("第 21–25"), "catalog page 2");
  check(location.hash.includes("page=2"), "Catalog page not synced.");
  check(cat.querySelector(".catalog-sealed summary").textContent.includes("2 道封存"), "Sealed count missing.");
  // Back to the run comparison: the catalog-only parameters are dropped.
  location.hash = cat.querySelector('.eval-tabs a[data-eval-view="runs"]').getAttribute("href");
  await settle(() => document.querySelectorAll(".eval-q:not(.catalog-q)").length === 20 && location.hash.includes("run="), "back to runs");
  check(!location.hash.includes("view=") && !location.hash.includes("status="), "Run view kept catalog parameters.");

  check(errors.length === 0, `UI errors: ${errors.join(", ")}`);
  check(requests.every((r) => r.method === "GET"), "Evaluation page must only read.");
  check(!document.querySelector(".eval-page").innerHTML.match(/undefined|NaN/), "Unfilled template value.");
  return { passed: true, checks: ["route and nav", "default paired run", "overview counts", "category/route/outcome filters", "pager and URL state",
    "lazy detail", "inert model text", "citation to frozen PDF page", "reference hits and diagnostics", "other runs", "deep link", "view tabs", "catalog list and filters", "catalog retest and history", "catalog follow-ups", "read-only"] };
}

// Release layer (release.js): the three tabs, the suite switch and the way back to 历史评测 keep one position.
async function runRelease(html, sources, css) {
  const check = (condition, message) => { if (!condition) throw new Error(message); };
  const errors = [];
  const settle = async (predicate, label) => {
    for (let i = 0; i < 300; i += 1) { if (predicate()) return; await new Promise((r) => setTimeout(r, 10)); }
    throw new Error(`Release UI did not reach ${label}. Errors: ${errors.join(" | ")}`);
  };
  document.open(); document.write(html); document.close();
  const style = document.createElement("style"); style.textContent = css; document.head.append(style);
  window.addEventListener("error", (e) => errors.push(e.message));
  window.addEventListener("unhandledrejection", (e) => errors.push(String(e.reason)));
  const routes = [{ id: "demo", label: "自建 RAG", model: "m", effort: "high" }, { id: "native", label: "RAG-Anything mix", model: "m", effort: "high" }];
  const info = (id, label, date) => ({ id, label, date, suite_id: "suite", suite_version: "v1", subset: "全部", corpus_sha256: "c".repeat(64),
    corpus_documents: 3, corpus_pages: 40, native_generation: 7, routes, scoring: "technical" });
  const counts = { scheduled: 3, answered: 3, content_graded: 3, strict_graded: 3, complete: 2, partial: 1, failed: 0, strict_pass: 2, error: 0, pending: 0 };
  const run = (id, label, date, n) => ({ info: info(id, label, date), question_count: n, turn_count: n, totals: { demo: counts, native: counts } });
  const runs = [run("hb-v1-standard-256-20261206", "V1.0 · 通用能力基准 256 题", "2026-12-06", 25),
    run("hb-v1-professional-238-20261206", "V1.0 · 专业文献问答 238 题", "2026-12-06", 3), run("old-run", "首轮试跑", "2026-12-02", 30)];
  const qs = Array.from({ length: 25 }, (_, i) => ({ id: `A${i + 1}`, group: i % 2 ? "原理解释" : "数据与图表判读", topic: `主题 ${i + 1}`,
    turns: i === 1 ? ["本题研究\nPaper X\n\n首问 <b>x</b>？", "追问？"] : [`第 ${i + 1} 题 <b>不应加粗</b>？`], reference: i === 1 ? ["要点一", "要点二"] : [`参考 ${i + 1}`] }));
  const banks = { standard: { name: "通用能力基准", edition: "v0.96", run: runs[0].info.id, questions: qs },
    professional: { name: "专业文献问答", edition: "v2", run: runs[1].info.id, questions: qs.slice(0, 3) } };
  const item = (q) => ({ id: q.id, prompt: q.turns[0], category: q.group, split: "dev", language: "zh", tags: [],
    answers: { demo: { status: "answered", outcome: "complete" }, native: { status: "answered", outcome: "partial" } } });
  const json = (value, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
  window.fetch = async (url) => {
    const u = new URL(url, "http://mock.test");
    if (u.pathname === "/api/native/status") return json({ published: 1, catalog: 1, documents: [] });
    if (u.pathname === "/api/evaluations/runs") return json(runs);
    if (u.pathname === "/static/evaluation/release-banks.json") return json(banks);
    const m = u.pathname.match(/^\/api\/evaluations\/runs\/([\w-]+)(\/questions)?$/);
    const r = m && runs.find((x) => x.info.id === m[1]);
    if (r && !m[2]) return json({ ...r, by_category: { 原理解释: { demo: counts, native: counts } }, by_split: { dev: { demo: counts, native: counts } } });
    if (r && m[2]) return json({ items: qs.slice(0, 3).map(item), total: 3, limit: 20, offset: 0 });
    throw new Error(`Unexpected request: ${url}`);
  };
  const rect = (sel) => { const b = document.querySelector(sel)?.getBoundingClientRect(); return b ? [Math.round(b.x), Math.round(b.y), Math.round(b.width)].join() : "none"; };
  const go = async (hash, ready, label) => { location.hash = hash + "&arch=raganything&channel=subscription"; await settle(ready, label); await new Promise((r) => requestAnimationFrame(r)); };
  const Q = "#/evaluation?x=1";
  location.hash = Q + "&arch=raganything&channel=subscription";
  for (const source of sources) (0, eval)(source);
  await settle(() => document.querySelector(".v-suites a[aria-current]") && document.querySelectorAll(".eval-q").length === 3, "overview");
  const tabs = rect(".eval-tabs"), suites = rect(".v-suites"), suiteA = rect(".v-suites a:first-child");
  const label = () => [...document.querySelectorAll(".v-suites a")].map((a) => a.textContent.replace(/\s+/g, " ").trim()).join("|");
  const overviewLabels = label();
  check(document.querySelector('.eval-tabs a[aria-current]').dataset.evalView === "runs", "Overview tab should be current.");
  await go("#/evaluation?run=hb-v1-professional-238-20261206", () => document.querySelector(".v-suites a:last-child[aria-current]"), "professional overview");
  check(!document.querySelector(".eval-page").textContent.includes("专业文献问答") && document.querySelector(".eval-sub").textContent.includes("文献题 238 题"), "The literature suite should show its current name.");
  check(rect(".eval-tabs") === tabs && rect(".v-suites") === suites, "Switching suites moved the tabs or the suite switch.");
  await go("#/evaluation?view=catalog", () => document.querySelectorAll(".catalog-q").length === 20, "catalog");
  check(rect(".eval-tabs") === tabs, `Catalog tab moved the tabs: ${rect(".eval-tabs")} vs ${tabs}.`);
  check(rect(".v-suites") === suites && rect(".v-suites a:first-child") === suiteA && label() === overviewLabels, `Suite switch differs between overview and catalog: ${label()} vs ${overviewLabels}.`);
  check(document.querySelector('.eval-tabs a[aria-current]').dataset.evalView === "catalog", "Catalog tab should be current.");
  // Catalog list behaves like the other lists.
  const cat = document.querySelector(".eval-page");
  check(cat.querySelector("[data-tally]").textContent === "25 题 · 第 1–20", "Catalog count wrong.");
  check(cat.querySelector(".eval-q-prompt").textContent.includes("<b>") && !cat.querySelector(".eval-q-prompt b"), "Catalog prompt must be text.");
  const a2 = cat.querySelector('[data-question="A2"]');
  a2.querySelector(".eval-q-head").click();
  check(a2.querySelectorAll(".catalog-turn").length === 2 && a2.textContent.includes("要点二") && a2.querySelector(".eval-fold").textContent.includes("Paper X"), "Catalog detail incomplete.");
  check(a2.querySelector('.catalog-runs a[href*="run=hb-v1-standard-256-20261206"][href*="open=A2"]'), "Answer link missing.");
  check(location.hash.includes("open=A2"), "Open question not in the URL.");
  const multi = cat.querySelector("[data-multi]");
  multi.value = "1"; multi.dispatchEvent(new Event("change"));
  check(cat.querySelectorAll(".catalog-q").length === 1 && !cat.querySelector("[data-reset]").hidden, "Multi-turn filter or reset missing.");
  cat.querySelector("[data-reset]").click();
  check(cat.querySelectorAll(".catalog-q").length === 20 && multi.value === "", "Reset failed.");
  const pager = () => [...cat.querySelectorAll(".eval-pager button")].map((b) => Math.round(b.getBoundingClientRect().x)).join();
  const before = pager();
  cat.querySelector('.eval-pager [data-step="1"]').click();
  check(cat.querySelector("[data-tally]").textContent.includes("第 21–25") && pager() === before, "Pager buttons moved between pages.");
  // History, a historical run and the early bank all keep 历史评测 highlighted at the same spot.
  await go("#/evaluation?view=history", () => document.querySelector(".v-history a"), "history");
  check(rect(".eval-tabs") === tabs && document.querySelector('.eval-tabs a[aria-current]').dataset.evalView === "history", "History tab wrong.");
  await go("#/evaluation?run=old-run", () => document.querySelector(".eval-context") && document.querySelectorAll(".eval-q").length === 3, "historical run");
  check(rect(".eval-tabs") === tabs && document.querySelector('.eval-tabs a[aria-current]').dataset.evalView === "history", "Historical run should keep 历史评测 current.");
  check(rect(".eval-context").split(",").slice(0, 2).join() === suites.split(",").slice(0, 2).join(), "Way back should sit where the suite switch sits.");
  check(document.querySelector(".eval-context").textContent.includes("首轮试跑") && document.querySelector('.eval-context a[href*="view=history"]'), "Context bar incomplete.");
  check(!document.querySelector(".v-suites"), "Historical run should not show the suite switch.");
  check(errors.length === 0, `UI errors: ${errors.join(", ")}`);
  check(!document.querySelector(".eval-page").innerHTML.match(/undefined|NaN/), "Unfilled template value.");
  return { passed: true, checks: ["tabs fixed across views", "one suite switch", "catalog list, filters, reset", "pager stays put", "historical run context"] };
}

(async () => {
  try {
    const portFile = path.join(profile, "DevToolsActivePort");
    for (let i = 0; !fs.existsSync(portFile); i += 1) {
      if (spawnError) throw spawnError;
      assert(i < 150 && browser.exitCode === null, `Headless browser did not start. ${browserOutput}`);
      await sleep(100);
    }
    const [port, endpoint] = fs.readFileSync(portFile, "utf8").trim().split(/\r?\n/);
    socket = new WebSocket(`ws://127.0.0.1:${port}${endpoint}`);
    await new Promise((resolve, reject) => {
      socket.addEventListener("open", resolve, { once: true });
      socket.addEventListener("error", (event) => reject(new Error(`DevTools connection failed. ${browserOutput}`, { cause: event.error || event })), { once: true });
    });
    const pending = new Map(); let nextId = 0;
    socket.addEventListener("message", (event) => {
      const result = JSON.parse(event.data), handler = pending.get(result.id);
      if (!handler) return;
      pending.delete(result.id); clearTimeout(handler.timeout);
      result.error ? handler.reject(new Error(JSON.stringify(result.error))) : handler.resolve(result.result);
    });
    const call = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
      const id = ++nextId;
      const timeout = setTimeout(() => { pending.delete(id); reject(new Error(`Timed out: ${method}`)); }, 30000);
      pending.set(id, { resolve, reject, timeout });
      socket.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
    });
    const html = fs.readFileSync(path.join(root, "web/static/index.html"), "utf8")
      .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "").replace(/<link\b[^>]*>/gi, "");
    const sources = ["evaluation.js", "app.js"].map((file) => fs.readFileSync(path.join(root, "web/static", file), "utf8"));
    const css = fs.readFileSync(path.join(root, "web/static/styles.css"), "utf8");
    const { targetId } = await call("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await call("Target.attachToTarget", { targetId, flatten: true });
    await call("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false }, sessionId);
    await call("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] }, sessionId);
    const result = await call("Runtime.evaluate", { awaitPromise: true, returnByValue: true,
      expression: `(${run})(${JSON.stringify(html)},${JSON.stringify(sources)},${JSON.stringify(css)})` }, sessionId);
    assert(!result.exceptionDetails, result.exceptionDetails?.exception?.description || result.exceptionDetails?.text);
    assert.equal(result.result.value?.passed, true);
    console.log(JSON.stringify({ mode: "desktop", ...result.result.value }));
    // Phone width: the expanded detail stacks and nothing scrolls sideways.
    await call("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true }, sessionId);
    const phone = await call("Runtime.evaluate", { returnByValue: true, awaitPromise: true, expression: `(async () => {
      location.hash = "#/evaluation?run=paired&open=Q2&arch=raganything&channel=subscription";
      for (let i = 0; i < 300 && !document.querySelector('.eval-q.open[data-question="Q2"] .eval-answers'); i++) await new Promise(r => setTimeout(r, 10));
      await new Promise(r => requestAnimationFrame(r));
      const cols = getComputedStyle(document.querySelector(".eval-answers")).gridTemplateColumns.split(" ").length;
      return [document.documentElement.scrollWidth, document.querySelector(".eval-page").scrollWidth, innerWidth, cols];
    })()` }, sessionId);
    const [docWidth, pageWidth, viewport, cols] = phone.result.value;
    assert(docWidth <= viewport && pageWidth <= viewport, `Horizontal overflow at phone width: ${docWidth}/${pageWidth} > ${viewport}`);
    assert.equal(cols, 1, "Answers should stack at phone width.");
    console.log(JSON.stringify({ mode: "phone", passed: true, checks: ["no horizontal overflow", "stacked answers"] }));
    // Release layer in a fresh page.
    const release = await call("Target.createTarget", { url: "about:blank" });
    const rs = (await call("Target.attachToTarget", { targetId: release.targetId, flatten: true })).sessionId;
    await call("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false }, rs);
    await call("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] }, rs);
    const releaseSources = ["release.js", "evaluation.js", "app.js"].map((file) => fs.readFileSync(path.join(root, "web/static", file), "utf8"));
    const releaseCss = css + fs.readFileSync(path.join(root, "web/static/release.css"), "utf8");
    const rr = await call("Runtime.evaluate", { awaitPromise: true, returnByValue: true,
      expression: `(${runRelease})(${JSON.stringify(html)},${JSON.stringify(releaseSources)},${JSON.stringify(releaseCss)})` }, rs);
    assert(!rr.exceptionDetails, rr.exceptionDetails?.exception?.description || rr.exceptionDetails?.text);
    assert.equal(rr.result.value?.passed, true);
    console.log(JSON.stringify({ mode: "release", ...rr.result.value }));
    await call("Target.closeTarget", { targetId: release.targetId });
    await call("Target.closeTarget", { targetId });
    await call("Browser.close");
  } finally {
    socket?.close(); browser.kill();
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
