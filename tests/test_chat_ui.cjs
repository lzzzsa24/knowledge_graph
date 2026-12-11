/* Real-DOM, mock-only regression. Run: node tests/test_chat_ui.cjs
 * Uses an isolated headless Chrome profile; never starts the QA backend or
 * reads its configuration. CHROME_PATH can override the browser executable.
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
assert(browserPath, "Install Chrome/Chromium or set CHROME_PATH to run the UI regression.");
fs.mkdirSync(path.join(root, ".cache"), { recursive: true });
const profile = fs.mkdtempSync(path.join(root, ".cache", "chat-sort-browser-"));
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const browser = spawn(browserPath, ["--headless=new", "--disable-gpu", "--no-first-run",
  "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
  "--disable-breakpad", "--disable-crash-reporter", "--host-resolver-rules=MAP * ~NOTFOUND",
  "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank"],
  { windowsHide: true, stdio: "ignore" });
let socket;
let spawnError;
browser.on("error", (error) => { spawnError = error; });

(async () => {
  try {
    const portFile = path.join(profile, "DevToolsActivePort");
    for (let i = 0; !fs.existsSync(portFile); i += 1) {
      if (spawnError) throw spawnError;
      assert(i < 150 && browser.exitCode === null, "Headless browser did not start.");
      await sleep(100);
    }
    const [port, endpoint] = fs.readFileSync(portFile, "utf8").trim().split(/\r?\n/);
    socket = new WebSocket(`ws://127.0.0.1:${port}${endpoint}`);
    await new Promise((resolve, reject) => {
      socket.addEventListener("open", resolve, { once: true });
      socket.addEventListener("error", reject, { once: true });
    });
    const pending = new Map();
    let nextId = 0;
    socket.addEventListener("message", (event) => {
      const result = JSON.parse(event.data);
      const handler = pending.get(result.id);
      if (!handler) return;
      pending.delete(result.id);
      clearTimeout(handler.timeout);
      if (result.error) handler.reject(new Error(JSON.stringify(result.error)));
      else handler.resolve(result.result);
    });
    const call = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
      const id = ++nextId;
      const timeout = setTimeout(() => { pending.delete(id); reject(new Error(`Timed out: ${method}`)); }, 15000);
      pending.set(id, { resolve, reject, timeout });
      socket.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
    });
    const { targetId } = await call("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await call("Target.attachToTarget", { targetId, flatten: true });
    const html = fs.readFileSync(path.join(root, "web/static/index.html"), "utf8")
      .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "").replace(/<link\b[^>]*>/gi, "");
    const source = fs.readFileSync(path.join(root, "web/static/app.js"), "utf8");
    const css = fs.readFileSync(path.join(root, "web/static/styles.css"), "utf8");
    const result = await call("Runtime.evaluate", { awaitPromise: true, returnByValue: true,
      expression: `(${async function run(html, source, css) {
        const check = (condition, message) => { if (!condition) throw new Error(message); };
        const same = (actual, expected, message) => check(JSON.stringify(actual) === JSON.stringify(expected),
          `${message}: ${JSON.stringify(actual)} != ${JSON.stringify(expected)}`);
        const settle = async (predicate) => {
          for (let i = 0; i < 100; i += 1) {
            if (predicate()) return;
            await new Promise((resolve) => setTimeout(resolve, 10));
          }
          throw new Error("UI did not reach the expected state.");
        };
        document.open(); document.write(html); document.close();
        location.hash = "#/ask?source=api";
        const style = document.createElement("style"); style.textContent = css; document.head.append(style);
        const calls = [], configurations = [], stored = [], nativeCalls = [];
        const storageSet = Storage.prototype.setItem;
        Storage.prototype.setItem = function (key, value) { stored.push([key, value]); return storageSet.call(this, key, value); };
        const providerStatus = { configured: true, provider: "mock-ui-only", provider_id: "paratera", base_url: "https://llmapi.paratera.com/v1", model: "mock-sort", models: ["mock-sort", "mock-alternate"] };
        let rejectConfiguration = false;
        let modelStatusReads = 0, nativeStatusGate = null, queuePhase = "waiting_for_review";
        const replies = new Map();
        const resolveChat = (question = calls.at(-1).question) => { replies.get(question)(); replies.delete(question); };
        const imageSrc = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, "src");
        Object.defineProperty(HTMLImageElement.prototype, "src", { ...imageSrc, set(value) {
          imageSrc.set.call(this, String(value).startsWith("/api/papers/sample/pages/") ?
            "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/lL8AAAAASUVORK5CYII=" : value);
        } });
        const json = (value) => new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
        window.fetch = async (url, options) => {
          if (url === "/api/summary") return json({ papers: 0, claims: 0 });
          if (url === "/api/papers" || url === "/api/claims") return json([]);
          if (url === "/api/native/status") {
            await nativeStatusGate;
            return json({ published: 2, catalog: 3, cli_available: true, model: "gpt-6.2-sol",
              documents: [{doc_id: "sample", title: "Sample", pages: 4}] });
          }
          if (url === "/api/native/status?progress=true") return json({
            phase:queuePhase, published:2, pending:1, catalog:3, held:0, available:true,
            provider:"Codex CLI", model:"gpt-6.2-sol", documents:[], active:[],
            waiting:[{doc_id:"review", title:"Review sample", stage:"crop_review_held"}]
          });
          if (url === "/api/native/chat/answer-first") {
            const complete = data => new Response(JSON.stringify({event:"complete",data}) + "\n");
            const body = JSON.parse(options.body); nativeCalls.push(body);
            if (body.channel === "api") {
              const issue = { id: "S2", doc_id: "sample", pdf_page: 3, quote_issue: "unmatched_quote" };
              if (body.history.length) return complete({ answer: "仅有一条。[S2]", sources: [], citation_issues: [issue] });
              return complete({ answer: "已核实。[S1] 部分核实。[S3] 另一项。[S2] 对照。[S2][S99]",
                sources: [{ id: "S1", doc_id: "sample", title: "Sample", pdf_page: 2, verified_quote: "on this page" },
                  { id: "S3", doc_id: "sample", pdf_page: 2, verified_quote: "first line", quote_issue: "partial_quote",
                    quote_checks: [{text: "first line", matched: true, boxes: [[.1,.2,.3,.25]]}, {text: "wrong line", matched: false}] }],
                 citation_issues: [issue, { id: "S99", quote_issue: "unknown_source" }],
                 suggested_questions: ["Sample 的原页还报告了哪些实验条件？"] });
            }
            return complete({ answer: "订阅回答。[S1] 见表。[S2]", sources: [{ id: "S1", doc_id: "sample", pdf_page: 2, verified_quote: "on this page" },
              { id:"S2", doc_id:"sample", pdf_page:2, pdf_sha256:"revision", visual:{label:"表 1", caption:"Table I. Results",
                digest:"crop-digest", cells:[{row:2,col:2,row_label:"400 °C",column:"Height (nm)",value:"40 ± 3",box:[.1,.2,.3,.25]}]}}],
              model: "gpt-6.2-sol", provider: "Codex CLI", retrieval: { mode: "native", pages: 1 } });
          }
          if (url === "/api/chat/status" || url === "/api/chat/status?channel=subscription") {
            modelStatusReads++;
            return json(url.includes("?") ? {configured:true, provider:"Codex CLI", model:"Sol High"} : providerStatus);
          }
          if (url === "/api/chat/models") return json({ models: ["Sol High", "alternate-cli"] });
          if (url === "/api/chat/configure") {
            const body = JSON.parse(options.body); configurations.push(body);
            if (rejectConfiguration) return new Response(JSON.stringify({ detail: `Synthetic rejection ${body.api_key}` }), { status: 503, headers: { "Content-Type": "application/json" } });
            Object.assign(providerStatus, { provider_id: body.provider, base_url: body.base_url, model: body.model, models: ["mock-suggested"], message: "Synthetic connection saved." });
            return json(providerStatus);
          }
          if (url === "/api/chat") {
            const body = JSON.parse(options.body); calls.push(body);
            return new Promise((resolve) => { replies.set(body.question, () => resolve(json({ answer: `回答：${body.question}`,
              sources: [], warnings: ["本回答未附论文引用。"], citation_status: "uncited",
              provider: "mock-ui-only", model: body.model || "mock-sort", answerability: "supported",
               title: body.suggest_title ? `主题：${body.question}` : "不应替换首轮标题",
               suggested_questions: body.question === "问题1" ? ["各实验如何定义良率？"] : undefined }))); });
          }
          throw new Error(`Unexpected network request: ${url}`);
        };
        (0, eval)(source);
        await settle(() => document.querySelector(".chat-composer") &&
          document.querySelector(".chat-status-copy strong")?.textContent === "问答模型已配置");
        const questions = () => [...document.querySelectorAll(".chat-turn .chat-question")].map((el) => el.textContent);
        const numbers = () => [...document.querySelectorAll(".chat-turn")].map((el) => Number(el.dataset.chatTurn));
        const select = (selector, value) => {
          const control = document.querySelector(selector);
          control.value = value; control.dispatchEvent(new Event("change", { bubbles: true }));
        };
        const active = () => new URLSearchParams(location.hash.split("?")[1]).get("chat");
        const openSession = async (id) => {
          const links = [...document.querySelectorAll(".chat-session")];
          links.find(link => new URLSearchParams(link.hash.split("?")[1]).get("chat") === id).click();
          await settle(() => active() === id && document.querySelector(".chat-session[aria-current]")?.hash === location.hash &&
            document.querySelector(".chat-status-copy strong")?.textContent.includes("问答"));
        };
        const newSession = async () => {
          const old = active(); document.querySelector("[data-chat-new]").click();
          await settle(() => active() !== old && document.querySelector(".chat-title")?.textContent === "新对话" &&
            document.querySelector(".chat-status-copy strong")?.textContent.includes("问答"));
          return active();
        };
        const submit = async (question) => {
          const questionInput = document.querySelector(".chat-composer textarea");
          questionInput.value = question;
          questionInput.dispatchEvent(new Event("input", { bubbles: true }));
          document.querySelector(".chat-composer").requestSubmit();
          await settle(() => document.querySelector(".chat-pending .chat-wait"));
          check(document.querySelector(".chat-pending .chat-question").textContent === question, "Waiting question was not visible.");
          check(Boolean(document.querySelector(".chat-history").compareDocumentPosition(document.querySelector(".chat-pending")) &
            Node.DOCUMENT_POSITION_FOLLOWING), "Waiting status must follow completed messages.");
        };
        const finish = async () => { resolveChat(); await settle(() => !document.querySelector(".chat-pending .chat-wait")); };
        const chronological = (from, through) => Array.from({ length: through - from + 1 }, (_, i) => i + from)
          .flatMap((n) => [{ role: "user", content: `问题${n}` }, { role: "assistant", content: `回答：问题${n}` }]);
        check(!document.querySelector(".chat-examples, [data-chat-sort]"), "Retired examples or ordering controls are present.");
        check(document.querySelector(".chat-session-list").nextElementSibling.nextElementSibling.classList.contains("chat-model-panel"),
          "Connection controls are not below the conversation list.");
        check(document.querySelector(".chat-scroll").nextElementSibling.classList.contains("chat-composer"), "Composer is not below chat messages.");
        const choices = () => [...document.querySelectorAll(".chat-suggestions:not([hidden]) .chat-suggestion")];
        same(choices().length, 3, "New chat should show three starter questions");
        choices()[0].click();
        check(document.activeElement.value.includes("混合键合") && calls.length === 0, "Choosing a starter should create an editable draft only.");
        await submit("问题1");
        same(choices().length, 0, "Recommendations should be hidden for a pending response");
        await finish();
        same(choices().map(button => button.textContent), ["各实验如何定义良率？"], "Generated follow-up");
        choices()[0].click();
        check(document.activeElement.value === "各实验如何定义良率？" && calls.length === 1 && calls[0].suggest_questions,
          "Choosing a follow-up should only fill the composer.");
        check(document.querySelector(".chat-answer").textContent === "回答：问题1" &&
          document.querySelector(".chat-warnings").textContent === "本回答未附论文引用。" &&
          document.querySelector(".chat-sources").textContent.trim() === "", "Uncited answer should show the body and a single notice.");
        check(document.querySelector(".chat-title").textContent === "主题：问题1" && calls[0].suggest_title, "First turn did not generate a title.");
        await submit("问题2"); await finish();
        same(choices().length, 3, "Older responses without recommendations should still offer follow-ups");
        same(questions(), ["问题1", "问题2"], "Messages are not in reading order"); same(numbers(), [1, 2], "Stable numbering");
        check(document.querySelector(".chat-title").textContent === "主题：问题1" && !calls[1].suggest_title, "A follow-up replaced the conversation title.");
        await submit("问题3");
        same(calls.at(-1).history, chronological(1, 2), "Model history order");
        await finish();
        for (let n = 4; n <= 7; n += 1) { await submit(`问题${n}`); await finish(); }
        same(questions(), ["问题1", "问题2", "问题3", "问题4", "问题5", "问题6", "问题7"], "Full conversation is visible");
        same(numbers(), [1, 2, 3, 4, 5, 6, 7], "Retained turns keep their original numbers");
        await submit("问题8");
        same(calls.at(-1).history, chronological(2, 7), "Retained model history must stay chronological");
        document.querySelector("[data-chat-clear]").click();
        await finish();
        same(numbers(), [], "Clearing ignores an old in-flight response");
        await submit("重新开始");
        same(calls.at(-1).history, [], "Clearing removes request history");
        await finish();
        same(numbers(), [1], "Clearing resets turn numbers");
        check(!document.querySelector(".chat-answerability.supported"), "Positive answers should keep natural labels.");
        const conversationA = active();
        await submit("线程 A 的追问");
        same(calls.at(-1).history, [{role:"user",content:"重新开始"},{role:"assistant",content:"回答：重新开始"}], "A lost its earlier turn");
        document.querySelector(".chat-composer").requestSubmit();
        check(calls.filter(body => body.question === "线程 A 的追问").length === 1, "A duplicated an in-flight request.");
        const conversationB = await newSession();
        check(document.querySelector(".chat-session:not([aria-current]) small").textContent.includes("回答中"), "A lost its waiting state after switching.");
        select("[data-chat-model]", "mock-alternate");
        await submit("线程 B 独立问题");
        const bodyB = calls.at(-1);
        same([bodyB.conversation_id, bodyB.history, bodyB.model], [conversationB, [], "mock-alternate"], "B did not send isolated history and model");
        check(replies.has("线程 A 的追问") && replies.has("线程 B 独立问题"), "A and B did not overlap.");
        await finish();
        await openSession(conversationA);
        check(document.querySelector(".chat-pending .chat-question").textContent === "线程 A 的追问", "Returning to A lost its pending turn.");
        resolveChat("线程 A 的追问");
        await settle(() => !document.querySelector(".chat-pending .chat-wait"));
        same(questions(), ["重新开始", "线程 A 的追问"], "A received B's answer or lost its own");
        await openSession(conversationB);
        same(questions(), ["线程 B 独立问题"], "B history changed when A finished");
        check(!choices().some(button => button.textContent === "各实验如何定义良率？"), "A recommendation leaked between conversations.");
        check(document.querySelector("[data-chat-model]").value === "mock-alternate", "B lost its model override.");
        await openSession(conversationA);
        check(document.querySelector("[data-chat-model]").value === "", "B's model leaked to A.");
        document.querySelector("[data-chat-settings]").click();
        const provider = document.querySelector("#chat-provider"), base = document.querySelector("#chat-base-url"), model = document.querySelector("#chat-model-select"), key = document.querySelector("#chat-api-key"), keyForm = document.querySelector(".chat-key-form");
        check(base.readOnly && !key.required, "Saved Paratera connection should keep its fixed URL and allow model-only changes.");
        provider.value = "openai_compatible"; provider.dispatchEvent(new Event("change", { bubbles: true }));
        base.value = "https://mock-compatible.invalid/gateway/v1"; base.dispatchEvent(new Event("input", { bubbles: true }));
        model.value = "mock-handwritten-model"; model.dispatchEvent(new Event("input", { bubbles: true }));
        check(model.tagName === "INPUT" && !base.readOnly && key.required, "Custom API needs an editable URL, free-text model and a new key.");
        keyForm.requestSubmit();
        check(!configurations.length, "Changing the API endpoint must not reuse an empty key.");
        key.value = "mock-chat-api-key"; rejectConfiguration = true; keyForm.requestSubmit();
        await settle(() => document.querySelector(".chat-config-error").textContent.includes("Synthetic rejection"));
        check(!document.body.textContent.includes("mock-chat-api-key"), "Provider failure exposed the key in the page.");
        rejectConfiguration = false; keyForm.requestSubmit();
        await settle(() => providerStatus.model === "mock-handwritten-model" && !key.value && !document.querySelector(".chat-key-form button").disabled);
        same(configurations.at(-1), { api_key: "mock-chat-api-key", provider: "openai_compatible", base_url: "https://mock-compatible.invalid/gateway/v1", model: "mock-handwritten-model" }, "Custom API payload");
        check(document.querySelector(".chat-status-copy").textContent.includes("https://mock-compatible.invalid/gateway/v1"), "Saved service address is not visible.");
        document.querySelector("[data-chat-settings]").click();
        model.value = "mock-other-handwritten-model"; model.dispatchEvent(new Event("input", { bubbles: true }));
        keyForm.requestSubmit();
        await settle(() => providerStatus.model === "mock-other-handwritten-model" && !document.querySelector(".chat-key-form button").disabled);
        check(configurations.at(-1).api_key === "" && configurations.at(-1).base_url === "https://mock-compatible.invalid/gateway/v1", "Model-only update lost the saved generic service.");
        check(!stored.some(([name, value]) => /mock-chat-api-key/.test(`${name} ${value}`)), "API key was persisted to browser storage.");
        check(!calls.some((body) => JSON.stringify(body).includes("mock-chat-api-key")), "API key entered chat history.");
        await newSession();
        let releaseNativeStatus;
        nativeStatusGate = new Promise(resolve => { releaseNativeStatus = resolve; });
        const nativeConversation = active();
        const layout = document.querySelector(".chat-layout"), messages = document.querySelector(".chat-scroll");
        const nativeApi = document.querySelector(".chat-composer textarea");
        const initialStatusReads = modelStatusReads;
        nativeApi.value = "API 原生"; nativeApi.dispatchEvent(new Event("input"));
        nativeApi.setSelectionRange(1, 3);
        select("[data-chat-arch]", "raganything");
        check(nativeApi === document.querySelector(".chat-composer textarea") && nativeApi.value === "API 原生" &&
          nativeApi.selectionStart === 1 && nativeApi.selectionEnd === 3, "Switching architecture rebuilt or reset the composer.");
        check(location.hash.includes("arch=raganything") && !document.querySelector(".loading"), "Switching architecture did not update the route in place.");
        document.querySelector(".chat-composer").requestSubmit();
        await settle(() => nativeCalls[0]?.question === "API 原生" && document.querySelector(".chat-citation"));
        same(choices().map(button => button.textContent), ["Sample 的原页还报告了哪些实验条件？"], "Native follow-up");
        check(nativeCalls[0].suggest_questions, "Native chat did not request follow-ups.");
        check(modelStatusReads === initialStatusReads, "Architecture change unnecessarily rechecked the model connection.");
        nativeApi.value = "保留的原生草稿"; nativeApi.dispatchEvent(new Event("input"));
        await openSession(conversationA);
        same(questions(), ["重新开始", "线程 A 的追问"], "Switching conversations lost Demo history.");
        check(layout === document.querySelector(".chat-layout") && nativeApi === document.querySelector(".chat-composer textarea"),
          "Switching to a different architecture replaced the chat page.");
        await openSession(nativeConversation);
        same(questions(), ["API 原生"], "Switching back lost the native history.");
        check(nativeApi.value === "保留的原生草稿" && messages === document.querySelector(".chat-scroll") && !document.querySelector(".loading"),
          "Switching back waited for the native catalog or reset the composer.");
        window.history.back();
        await settle(() => active() === conversationA && questions()[0] === "重新开始");
        window.history.forward();
        await settle(() => active() === nativeConversation && questions()[0] === "API 原生");
        check(layout === document.querySelector(".chat-layout") && nativeApi.value === "保留的原生草稿", "Back and forward remounted the chat page.");
        releaseNativeStatus();
        await settle(() => document.querySelector(".chat-header p")?.textContent.includes("已发布文献"));
        const turn = document.querySelector(".chat-turn");
        check(turn.querySelectorAll("button.chat-citation-issue").length === 3 && turn.querySelector(".chat-sources button").textContent.includes("S1"), "Mixed citations did not preserve verified sources and flag repeated failures.");
        const sourceDetails = turn.querySelector(".chat-sources details");
        const sourceSummary = sourceDetails.querySelector("summary"), sourceButton = sourceDetails.querySelector("button");
        check(!sourceDetails.open && sourceSummary.textContent === "参考来源 · 2 处" && !sourceButton.checkVisibility(), "References should start collapsed with a visible count.");
        sourceSummary.click();
        await settle(() => sourceDetails.open && sourceButton.checkVisibility());
        sourceButton.click();
        check(document.querySelector(".chat-source-quote").textContent.includes("on this page"), "The expanded source did not open its original-page drawer.");
        document.querySelector("#drawer-close").click();
        sourceSummary.click();
        check(!sourceDetails.open, "References could not be collapsed again.");
        check(turn.querySelector("span.chat-citation-issue").textContent.includes("S99"), "Unmapped citation got an invented page.");
        const [partial, failed] = turn.querySelectorAll("button.chat-citation-issue");
        check(partial.textContent.includes("1/2 段已核验"), "Missing per-span count.");
        partial.click();
        check(document.querySelector(".chat-quote-list .unmatched").textContent.includes("wrong line"), "Failed span lost its warning.");
        check(document.querySelector(".chat-quote-list li").textContent.includes("first line"), "Verified span hidden.");
        await settle(() => document.querySelector(".viewer-quote-line")?.style.left === "10%");
        const quoteFrame = document.querySelector(".viewer-quote-page");
        const pageImage = quoteFrame.querySelector("img");
        pageImage.dispatchEvent(new Event("load"));
        check(quoteFrame.isConnected && quoteFrame.contains(pageImage), "A repeated image load replaced the highlighted page.");
        check(pageImage.naturalWidth > 0 && getComputedStyle(pageImage).opacity === "1", "The original page is invisible beneath its highlight.");
        document.querySelector(".viewer [data-a=next]").click();
        await settle(() => document.querySelector(".viewer-img img") && !document.querySelector(".viewer-quote-line"));
        document.querySelector(".viewer [data-a=prev]").click();
        await settle(() => document.querySelector(".viewer-quote-line"));
        document.querySelector("#drawer-close").click();
        failed.click();
        check(document.querySelector(".chat-source-quote").textContent.includes("未能与本页文字匹配"), "Missing warning in original-page drawer.");
        document.querySelector("#drawer-close").click();
        nativeApi.value = "追问"; nativeApi.dispatchEvent(new Event("input")); document.querySelector(".chat-composer").requestSubmit();
        await settle(() => [...document.querySelectorAll(".chat-sources")].some(node => node.textContent.includes("均未通过")));
        check(nativeCalls[1].history[1].content.includes("[S1]（当轮来源《Sample》）"), "A follow-up lost the cited paper's identity.");
        check(nativeCalls[1].history[1].content.includes("[S2]（引文未核验）") && nativeCalls[1].history[1].content.includes("[S3]（1/2 段已核验）"), "Issue status was lost in follow-up context.");
        await newSession();
        select("[data-chat-channel]", "subscription");
        await settle(() => document.querySelector(".chat-status-copy strong")?.textContent.includes("Codex CLI 订阅问答"));
        check(document.querySelector(".chat-config").hidden, "Subscription QA exposed legacy API configuration.");
        await settle(() => [...document.querySelector("[data-chat-model]").options].some(option => option.value === "alternate-cli"));
        select("[data-chat-model]", "alternate-cli");
        const nativeInput = document.querySelector(".chat-composer textarea");
        nativeInput.value = "原生问题"; nativeInput.dispatchEvent(new Event("input", { bubbles: true }));
        document.querySelector(".chat-composer").requestSubmit();
        await settle(() => document.querySelector(".chat-citation")?.textContent.includes("PDF 第 2 页"));
        const tableRef = [...document.querySelectorAll(".chat-citation")].find(b => b.textContent.includes("表 1"));
        check(tableRef, "Missing table citation in answer.");
        tableRef.click();
        check(document.querySelector(".citation-cells tbody tr")?.textContent.includes("400 °CHeight (nm)40 ± 3"), "Citation did not open selected cell.");
        check(document.querySelector(".chat-visual-source img")?.getAttribute("src").includes("/sample/regions/crop-digest.png?revision=revision"), "Crop URL was not revision-bound.");
        await settle(() => document.querySelector(".viewer-quote-line")?.style.left === "10%");
        document.querySelector("#drawer-close").click();
        same([nativeCalls[0].history, nativeCalls[2].history, nativeCalls[2].model], [[], [], "alternate-cli"], "Native conversations must use their own history and model");
        const linkable = active();
        const existingTurn = document.querySelector(".chat-turn");
        nativeInput.value = "Demo 订阅"; nativeInput.dispatchEvent(new Event("input"));
        select("[data-chat-arch]", "demo");
        check(active() === linkable && existingTurn === document.querySelector(".chat-turn") && nativeInput.value === "Demo 订阅" &&
          document.querySelector("[data-chat-model]").value === "alternate-cli", "Switching to Demo lost the conversation, draft or model.");
        check(location.hash.includes("arch=demo") && document.querySelector('[data-route="library"]').hash.includes("arch=demo"),
          "Navigation did not follow the selected architecture.");
        tableRef.click();
        await settle(() => document.querySelector(".viewer-quote-line"));
        document.querySelector("#drawer-close").click();
        document.querySelector(".chat-composer").requestSubmit();
        await settle(() => calls.at(-1)?.question === "Demo 订阅");
        const demoBody = calls.at(-1);
        same([demoBody.channel, demoBody.conversation_id, demoBody.history[0].content], ["subscription", linkable, "原生问题"], "Switching architecture lost follow-up context");
        resolveChat();
        location.hash = "#/ingestion?arch=raganything";
        await settle(() => document.querySelector(".native-queue .chip")?.textContent === "等待复核");
        check(document.querySelector("[data-native-alerts]").textContent.includes("剩余 1 篇需解决复核疑点"),
          "A completed pass must explain the remaining review holds.");
        queuePhase = "needs_attention";
        document.querySelector(".native-panel-head button").click();
        await settle(() => document.querySelector(".native-queue .chip")?.textContent === "运行失败");
        check(document.querySelector("[data-native-alerts]").textContent.includes("运行错误"),
          "An operational failure needs a separate message.");
        location.hash = "#/ask?arch=raganything";
        await settle(() => document.querySelector(".chat-composer"));
        await newSession();
        select("[data-chat-channel]", "subscription");
        await settle(() => document.querySelector(".chat-status-copy strong")?.textContent.includes("Codex CLI"));
        history.replaceState(null, "", location.hash);
        const oldFetch = window.fetch;
        let finishLinks;
        window.fetch = async (url, opts) => {
          if (url !== "/api/native/chat/answer-first") return oldFetch(url, opts);
          return new Response(new ReadableStream({ start(ctrl) {
            const encode = (event, data) => new TextEncoder().encode(JSON.stringify({event,data}) + "\n");
            const preview = {answer:"先看正文。",sources:[],warnings:[],model:"mock",provider:"test",retrieval:{review_status:"checking"}};
            const first = encode("body",preview);
            ctrl.enqueue(first.slice(0,19)); ctrl.enqueue(first.slice(19));
            finishLinks = () => { ctrl.enqueue(encode("complete",{...preview,answer:"甲[S1]，乙[S1]。丙【候选:S1】。", citation_candidates:[{id:"S1",doc_id:"sample",pdf_page:2,title:"Sample"}],
              unlinked_passages:["补充说明。"],sources:[{id:"S1",doc_id:"sample",pdf_page:2,title:"Sample",verified_quote:"A and B"}],
              engineering_advice:[{text:"应做实验。",basis:"有观测结果",condition:"仅限同一材料"}],
              citation_links:[{id:"S1",end:0,supplement:"实测二十兆帕。",region:{kind:"page",label:"图2",readout:"20 MPa",box:[.2,.2,.4,.4]}},{id:"S1",end:3,quote:"evidence B"},{id:"S1",end:1,quote:"evidence A"}],
              warnings:["引用已核对"]})); ctrl.close(); };
          }}));
        };
        const draft = document.querySelector(".chat-composer textarea");
        draft.value = "先回答试验"; draft.dispatchEvent(new Event("input",{bubbles:true}));
        document.querySelector(".chat-composer").requestSubmit();
        await settle(() => document.querySelector(".chat-history")?.textContent.includes("正在核对关键证据"));
        check(document.querySelector(".chat-answer")?.textContent === "先看正文。","Body must be visible before references arrive.");
        finishLinks();
        await settle(() => document.querySelector(".chat-history")?.textContent.includes("引用已核对"));
        check(document.querySelectorAll(".chat-history .chat-answer").length === 1, "References must update the existing answer.");
        check(document.querySelector(".chat-sources").textContent.includes("未关联原页的正文") &&
          document.querySelector(".chat-sources").textContent.includes("补充说明。"), "Unlinked text should be available separately.");
        const claimButtons = document.querySelectorAll(".chat-answer button.chat-citation:not(.chat-citation-issue)");
        check(claimButtons.length === 2 && document.querySelector(".chat-answer .chat-citation-issue").textContent.includes("未核验"), "Claim verification status must be local to the claim.");
        for (const [index, quote] of ["evidence A","evidence B"].entries()) {
          claimButtons[index].click();
          check(document.querySelectorAll(".chat-quote-list li").length === 1 &&
            document.querySelector(".chat-quote-list").textContent.includes(quote), "A reused page must show this claim's matching evidence.");
          document.querySelector("#drawer-close").click();
        }
        const supplement = [...document.querySelectorAll(".chat-history section")].find(s => s.querySelector("h4")?.textContent === "原页补证");
        check(supplement?.textContent.includes("实测二十兆帕") && document.querySelector(".chat-history").textContent.includes("仅限同一材料"), "Supplement and engineering advice should remain separate.");
        supplement.querySelector("button").click();
        check(document.querySelector("#drawer").textContent.includes("20 MPa"), "Supplementary visual must open its own reading.");
        document.querySelector("#drawer-close").click();
        document.querySelector(".chat-answer button.chat-citation-issue").click();
        check(document.querySelector(".chat-source-quote").textContent.includes("未能") &&
          !document.querySelector(".chat-quote-list"), "A candidate page must open without borrowing verified quotes from another claim.");
        document.querySelector("#drawer-close").click();
        let reviewCount=0, finishReview;
        window.fetch = async (url,opts) => {
          if(url !== "/api/native/chat/review") return oldFetch(url,opts);
          const body=JSON.parse(opts.body);
          check(body.question === "先回答试验" && body.channel === "subscription", "Manual review lost the channel or question.");
          reviewCount++;
          return new Promise(resolve => { finishReview = () => resolve(json({answer:"甲[S1]，乙[S1]。丙【候选:S1】。",
            original_answer:"甲，乙。丙。",sources:[{id:"S1",doc_id:"sample",title:"Sample",pdf_page:2}],
            retrieval:{mode:"native",pages:1,review_status:"deep"},model:"mock",provider:"test",warnings:[]})); });
        };
        const deep=document.querySelector(".chat-deep-review");
        deep.click();
        await settle(() => reviewCount === 1 && deep.disabled);
        check(document.querySelectorAll(".chat-turn").length === 1, "Manual review must reuse the original turn.");
        finishReview();
        await settle(() => document.querySelector(".chat-deep-review")?.textContent === "重新深度核验");
        check(document.querySelectorAll(".chat-turn").length === 1 && reviewCount === 1,"Deep review created a new question.");
        window.fetch = oldFetch;
        return { passed: true, mockRequests: calls.length, checks: ["chronological chat", "sidebar model connection", "first-turn title",
          "stable turn numbering", "waiting state", "full displayed transcript", "bounded chronological model history", "clear during request",
          "custom API address and manual model", "new key on endpoint change", "model-only changes", "safe configuration errors", "no browser key persistence",
          "default native subscription route", "overlapping conversations", "conversation-specific models", "in-place architecture and session switches", "isolated history", "collapsed references with working PDF links", "mixed and all-unverified citations", "separate review and failure states", "incremental answer with background references"] };
      }} )(${JSON.stringify(html)}, ${JSON.stringify(source)}, ${JSON.stringify(css)})` }, sessionId);
    assert(!result.exceptionDetails, result.exceptionDetails?.exception?.description || result.exceptionDetails?.text);
    assert.equal(result.result.value?.passed, true);
    console.log(JSON.stringify(result.result.value));
    await call("Browser.close");
  } finally {
    socket?.close();
    browser.kill();
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
