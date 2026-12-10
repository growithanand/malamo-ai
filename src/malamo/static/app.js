const byId = (id) => document.getElementById(id);
const ui = Object.fromEntries([
  "nav-assistant", "nav-research", "nav-library", "research-view", "library-view", "saved-list",
  "assistant-view", "assistant-prompts", "assistant-messages",
  "assistant-form", "assistant-question", "assistant-submit", "assistant-status",
  "assistant-company-form", "assistant-company", "assistant-company-submit", "assistant-browse-companies",
  "sidebar-chats", "new-chat", "chat-list", "chat-history-toggle", "chat-title", "chat-context",
  "chat-empty", "chat-starters", "chat-starter-list", "company-panel", "company-tool",
  "research-form", "workflow", "company", "question", "question-field", "source",
  "cutoff", "gemini", "gemini-field", "gemini-note", "run-button", "activity", "form-error",
  "result", "result-content", "config-note", "announcement", "composer-heading",
  "composer", "research-heading", "view-label", "research-view",
  "company-options", "company-status", "run-hint", "research-progress", "starters",
  "starter-list", "examples-line", "new-research", "recent-reports", "theme-switch", "follow-up-context", "follow-up-question", "follow-up-clear",
  "research-options", "guest-text", "guest-alert", "guest-actions", "end-session",
  "library-guest-actions", "library-end-session",
].map((id) => [id, byId(id)]));

const workflows = {
  investigate: "Investigation",
  research: "Financial brief",
  ask: "Filing question",
  compare: "Filing comparison",
};
const runLabels = {
  investigate: "Run investigation",
  research: "Run financial brief",
  ask: "Search filings",
  compare: "Compare filings",
};
const toolNames = {
  research: "Review annual financials",
  ask: "Find relevant filing excerpts",
  compare: "Compare annual filings",
};
const toolMarks = { research: "↗", ask: "≡", compare: "⇄" };
const statuses = {
  planning: "Planning",
  summarizing: "Drafting summary",
  queued: "Queued",
  running: "Running",
  complete: "Complete",
  partial: "Partial",
  failed: "Failed",
};
const metricNames = {
  revenue: "Total revenue",
  net_sales: "Net sales",
  operating_income: "Operating income",
  net_income: "Net income",
  operating_cash_flow: "Operating cash flow",
  capital_expenditure: "Cash capital expenditure",
  revenue_growth: "Revenue growth",
  operating_margin: "Operating margin",
  net_margin: "Net margin",
  free_cash_flow: "Free cash flow",
};
const trendMetrics = ["revenue", "operating_cash_flow", "free_cash_flow"];
const sectionNames = {
  business: "Business",
  risk_factors: "Risk factors",
  management_discussion: "Management discussion",
};
const examples = {
  microsoft: {
    label: "Microsoft cash flow",
    workflow: "investigate",
    company: "MSFT",
    question: "How did Microsoft's operating cash flow change, and what did management report about it?",
  },
  apple: {
    label: "Apple supply risks",
    workflow: "investigate",
    company: "AAPL",
    question: "What does Apple disclose about component supply risks?",
  },
  homeDepot: {
    label: "Home Depot cash flow",
    workflow: "investigate",
    company: "HD",
    question: "How did Home Depot's operating cash flow change, and what did management say drove the change?",
  },
  unionPacific: {
    label: "Union Pacific free cash flow",
    workflow: "ask",
    company: "UNP",
    question: "How does Union Pacific define free cash flow in its latest 10-K?",
  },
};
const state = { config: null, busy: false, view: "research", run: null, current: null, timer: 0, followUp: null, exploreDraft: null, libraryLoad: 0, useGemini: true, sourceChanged: false };
const compactNumber = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 });
const dateLabel = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeZone: "UTC" });

function element(tag, style, content) {
  const node = document.createElement(tag);
  if (style) node.className = style;
  if (content !== undefined) node.textContent = content;
  return node;
}

function action(label, handler, style = "button-secondary") {
  const button = element("button", `button ${style}`, label);
  button.type = "button";
  button.addEventListener("click", handler);
  return button;
}

function pill(status) {
  const key = Object.hasOwn(statuses, status) ? status : "queued";
  return element("span", `status-pill status-${key}`, statuses[key]);
}

function dateText(value) {
  if (!value) return "";
  const parsed = new Date(value);
  return Number.isNaN(parsed.valueOf()) ? String(value) : dateLabel.format(parsed);
}

function amount(value, unit, { exact = false, delta = false } = {}) {
  if (value === null || value === undefined) return "Unavailable";
  const sign = delta && Number(value) > 0 ? "+" : "";
  const raw = String(value);
  const whole = raw.replace(/^(-?)(\d+)(.*)$/, (_, minus, digits, tail) =>
    minus + digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + tail);
  const number = exact ? whole : compactNumber.format(Number(value));
  if (unit === "percent") return sign + number + (delta ? " pp" : "%");
  return sign + (number.startsWith("-") ? "-$" + number.slice(1) : "$" + number);
}

function secLink(url, label, education = false) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return null;
  }
  const allowed = education ? ["www.sec.gov", "www.investor.gov"].includes(parsed.hostname)
    : parsed.hostname === "sec.gov" || parsed.hostname.endsWith(".sec.gov");
  if (parsed.protocol !== "https:" || parsed.username || parsed.password || !allowed) return null;
  const link = element("a", "source-link", `${label} ↗`);
  link.href = parsed.href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function appendLinks(container, items, education = false) {
  const links = element("div", "citation-row");
  for (const [url, label] of items) {
    const link = secLink(url, label, education);
    if (link) links.append(link);
  }
  if (links.childElementCount) container.append(links);
}

function filingQuote(text) {
  return text.replace(/\s*•\s*/g, "\n• ");
}

function failure(error) {
  return error instanceof Error ? error.message : "MALAMO could not complete the request.";
}

// Guest session: each tab holds its own token, so a new tab starts an empty
// workspace while a refresh keeps the current one. The server checks the
// token on every request and scopes every chat, report and run to it.
const SESSION_HEADER = "X-MALAMO-Session";
const SESSION_TOKEN_KEY = "malamo-session";
const SESSION_NOTICE_KEY = "malamo-session-notice";

function tabStorage(key, value) {
  try {
    if (value === undefined) return sessionStorage.getItem(key);
    if (value === null) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, value);
  } catch {
    // Without tab storage the session lasts until the page reloads.
  }
  return null;
}

let sessionToken = tabStorage(SESSION_TOKEN_KEY);
let sessionOpening = null;

function openSession() {
  if (sessionToken) return Promise.resolve(sessionToken);
  sessionOpening ??= (async () => {
    const response = await checkResponse(await fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    }));
    const { token } = await response.json();
    sessionToken = token;
    tabStorage(SESSION_TOKEN_KEY, token);
    return token;
  })().finally(() => { sessionOpening = null; });
  return sessionOpening;
}

// Start over with a new, empty workspace; the reason is shown after reload.
function restartSession(reason) {
  sessionToken = null;
  tabStorage(SESSION_TOKEN_KEY, null);
  tabStorage(CHAT_KEY, null);
  tabStorage(SESSION_NOTICE_KEY, reason);
  location.reload();
}

async function apiFetch(url, options = {}) {
  const open = url === "/api/config";
  const headers = new Headers(options.headers || {});
  if (!open) headers.set(SESSION_HEADER, await openSession());
  const response = await fetch(url, { ...options, headers });
  if (response.status === 401 && !open) {
    const payload = await response.clone().json().catch(() => null);
    if (payload?.code === "session_ended") restartSession("expired");
  }
  return response;
}

async function checkResponse(response) {
  if (response.ok) return response;
  const payload = await response.json().catch(() => null);
  const error = new Error(payload?.message || `Request failed (${response.status}).`);
  error.status = response.status;
  throw error;
}

async function fetchJSON(url, options) {
  const response = await checkResponse(await apiFetch(url, options));
  return response.json();
}

function announce(message) {
  ui.announcement.textContent = message;
}

function showError(message = "") {
  ui["form-error"].textContent = message;
  ui["form-error"].hidden = !message;
}

function switchView(view) {
  state.view = view;
  for (const [name, button] of [["assistant", ui["nav-assistant"]], ["research", ui["nav-research"]], ["library", ui["nav-library"]]]) {
    button.classList.toggle("active", name === view);
    if (name === view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  ui["assistant-view"].hidden = view !== "assistant";
  ui["research-view"].hidden = view !== "research";
  ui["library-view"].hidden = view !== "library";
  ui["view-label"].textContent = { assistant: "Explore", research: "Research", library: "Saved reports" }[view];
  ui["sidebar-chats"].hidden = view !== "assistant";
  document.querySelector(".sidebar-recent").dataset.view = view;
  closeChatDrawer();
  remember(VIEW_KEY, view === "library" ? "research" : view);
  if (view !== "library") state.libraryLoad++;
  markRecent();
  syncConnection();
}

function setStage(stage) {
  ui["research-view"].dataset.stage = stage;
  ui["new-research"].hidden = stage !== "report";
  ui["research-progress"].hidden = stage !== "running";
  ui.result.hidden = stage !== "report";
  if (stage !== "report") state.current = null;
  markRecent();
}

function clearFollowUp() {
  if (!state.followUp) return;
  state.followUp = null;
  syncForm();
}

function startNewResearch() {
  if (state.busy) {
    switchView("research");
    return;
  }
  clearFollowUp();
  switchView("research");
  setStage("compose");
  window.scrollTo({ top: 0 });
  (issuerReady() ? ui.question : ui.company).focus();
}

// Explore: saved conversations. The server keeps each chat's history,
// context and usage; the browser only remembers which chat was open.
const chat = { list: [], id: null, detail: null, pending: null, load: 0, performanceMeasure: null };
const CHAT_KEY = "malamo-chat";
const VIEW_KEY = "malamo-view";
const chatStarters = [
  ["Financial concepts", "Is profit the same as cash?"],
  ["Reading statements", "How do the income statement, balance sheet and cash flow statement fit together?"],
  ["Companies", "How does Costco make money, and who does it compete with?"],
  ["Economy", "How do higher interest rates affect company valuations?"],
];
const relativeTime = new Intl.RelativeTimeFormat("en-US", { numeric: "auto" });
const shortDate = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" });

function remember(key, value) {
  if (key === CHAT_KEY) {
    tabStorage(key, value || null);
    return;
  }
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch {
    // Storage is optional; the server still holds every chat.
  }
}

function recall(key) {
  if (key === CHAT_KEY) return tabStorage(key);
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

// Model text is rendered as plain DOM nodes from a small Markdown subset:
// headings, lists, tables, quotes, bold, italic and code. No HTML is parsed.
function inlineMarkdown(node, text) {
  const pattern = /(\*\*[^*\n]+\*\*|`[^`\n]+`|(?<![\w*])\*[^*\n]+\*(?![\w*])|(?<![\w_])_[^_\n]+_(?![\w_]))/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > last) node.append(text.slice(last, match.index));
    const token = match[0];
    if (token.startsWith("**")) node.append(element("strong", "", token.slice(2, -2)));
    else if (token.startsWith("`")) node.append(element("code", "", token.slice(1, -1)));
    else node.append(element("em", "", token.slice(1, -1)));
    last = match.index + token.length;
  }
  if (last < text.length) node.append(text.slice(last));
  return node;
}

function tableCells(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim());
}

function renderMarkdown(text) {
  const root = element("div", "md");
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  let paragraph = [];
  let list = null;
  const flush = () => {
    if (paragraph.length) root.append(inlineMarkdown(element("p"), paragraph.join(" ")));
    paragraph = [];
  };
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index];
    const trimmed = line.trim();
    const heading = trimmed.match(/^(#{1,4})\s+(.+)$/);
    const bullet = trimmed.match(/^[-*•]\s+(.+)$/);
    const numbered = trimmed.match(/^(\d{1,3})[.)]\s+(.+)$/);
    const separator = lines[index + 1]?.trim() ?? "";
    if (!trimmed) {
      flush();
      list = null;
    } else if (heading) {
      flush();
      list = null;
      root.append(inlineMarkdown(element(heading[1].length <= 2 ? "h3" : "h4", "md-heading"), heading[2].replace(/[#\s]+$/, "")));
    } else if (trimmed.startsWith("|") && /^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$/.test(separator)) {
      flush();
      list = null;
      const wrap = element("div", "md-table");
      const table = element("table");
      const head = element("tr");
      for (const cell of tableCells(line)) head.append(inlineMarkdown(element("th"), cell));
      table.append(element("thead"), element("tbody"));
      table.tHead.append(head);
      index += 1;
      while (lines[index + 1]?.trim().startsWith("|")) {
        index += 1;
        const row = element("tr");
        for (const cell of tableCells(lines[index])) row.append(inlineMarkdown(element("td"), cell));
        table.tBodies[0].append(row);
      }
      wrap.append(table);
      root.append(wrap);
    } else if (bullet || numbered) {
      flush();
      const tag = bullet ? "ul" : "ol";
      if (!list || list.tagName.toLowerCase() !== tag) {
        list = element(tag);
        if (numbered && numbered[1] !== "1") list.start = Number(numbered[1]);
        root.append(list);
      }
      list.append(inlineMarkdown(element("li"), bullet ? bullet[1] : numbered[2]));
    } else if (trimmed.startsWith(">")) {
      flush();
      list = null;
      root.append(inlineMarkdown(element("blockquote"), trimmed.replace(/^>\s?/, "")));
    } else if (list && /^\s{2,}\S/.test(line)) {
      list.lastElementChild.append(" ", ...inlineMarkdown(element("span"), trimmed).childNodes);
    } else {
      list = null;
      paragraph.push(trimmed);
    }
  }
  flush();
  return root;
}

function chatState() {
  return chat.detail?.state ?? { context: { kind: "unscoped" }, context_label: null };
}

function syncChatControls() {
  const busy = Boolean(chat.pending);
  ui["assistant-submit"].disabled = busy;
  ui["assistant-company-submit"].disabled = busy;
  ui["assistant-form"].setAttribute("aria-busy", String(busy));
  for (const button of ui["assistant-view"].querySelectorAll("[data-assistant-action], [data-chat-action]")) {
    button.disabled = busy;
  }
}

function syncChatHeader() {
  const detail = chat.detail;
  ui["chat-title"].textContent = detail?.conversation.title ?? "New chat";
  const { context, context_label: label } = chatState();
  const focus = ui["chat-context"];
  focus.replaceChildren();
  focus.hidden = context.kind === "unscoped";
  if (context.kind === "company") {
    focus.append(element("span", "context-chip", label || context.ticker));
    focus.append(element("span", "context-note", `Filings through ${dateText(context.as_of)}`));
  } else if (context.kind === "report") {
    focus.append(element("span", "context-chip context-chip-report", `Saved report · ${label || "SEC research"}`));
    focus.append(action("Open report", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        await openReport(context.report_id);
      } finally {
        button.disabled = false;
      }
    }, "text-button"));
  }
  ui["assistant-prompts"].hidden = context.kind !== "report";
}

function setChatEmpty() {
  const empty = !ui["assistant-messages"].childElementCount;
  ui["assistant-view"].dataset.empty = String(empty);
  ui["chat-empty"].hidden = !empty;
  ui["chat-starters"].hidden = !empty;
}

function renderChat() {
  ui["assistant-messages"].replaceChildren();
  for (const message of chat.detail?.messages ?? []) ui["assistant-messages"].append(renderChatMessage(message));
  if (chat.pending && chat.pending.id === chat.id) {
    ui["assistant-messages"].append(chat.pending.user, chat.pending.node);
  }
  syncChatHeader();
  setChatEmpty();
  syncChatControls();
  renderChatList();
}

function userLabel(text, intent) {
  if (intent === "company") return `Tell me about ${text}`;
  if (intent === "company_search") return `Find “${text}”`;
  return text;
}

function renderUserMessage(text, intent) {
  const item = element("article", "turn turn-user");
  item.append(element("h3", "visually-hidden", "You"), element("p", "", userLabel(text, intent)));
  return item;
}

function renderChatMessage(message) {
  if (message.role === "user") return renderUserMessage(message.text, message.action);
  return renderAssistantAnswer(message.answer);
}

function replyShell() {
  const item = element("article", "turn turn-reply");
  const mark = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  mark.setAttribute("class", "reply-mark");
  mark.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", "#malamo-mark");
  mark.append(use);
  const body = element("div", "reply-body");
  item.append(mark, element("h3", "visually-hidden", "MALAMO"), body);
  return [item, body];
}

function renderAssistantEvidence(item, quote = item.text) {
  const card = element("details", "assistant-source");
  card.append(element("summary", "", item.label));
  if (quote) card.append(element(item.kind === "filing" ? "blockquote" : "p", "", quote));
  appendLinks(card, item.sources.map(({ url, label }) => [url, label]), item.kind === "education");
  return card;
}

function provenance(label, note, sec = false) {
  const line = element("p", "provenance");
  line.append(element("span", `provenance-tag ${sec ? "provenance-sec" : ""}`.trim(), label), " ", note);
  return line;
}

function renderAssistantAnswer(answer) {
  const [item, body] = replyShell();
  const { context } = answer;
  if (answer.response_mode === "error") {
    item.classList.add("turn-error");
    body.append(element("p", "reply-error-title", answer.failure_kind === "provider" ? "Gemini couldn’t answer this time" : "The answer didn’t pass MALAMO’s checks"));
  }
  if (answer.message) body.append(element("p", "reply-message", answer.message));
  if (answer.general_explanation) {
    body.append(renderMarkdown(answer.general_explanation));
    body.append(provenance("General knowledge", "Not checked against SEC filings; details may be out of date."));
  }
  const evidence = new Map(answer.evidence.map((entry) => [entry.id, entry]));
  const cited = new Set();
  const secBacked = answer.claims.some((claim) => ["filing", "figure"].includes(evidence.get(claim.evidence_id)?.kind));
  if (answer.claims.length) {
    const claims = element("div", "reply-claims");
    claims.append(provenance(secBacked ? "From SEC filings" : "From MALAMO’s learning notes", secBacked ? "Quoted from the attached report’s evidence." : "Quoted from a reviewed learning note.", true));
    for (const claim of answer.claims) {
      const source = evidence.get(claim.evidence_id);
      if (!source) continue;
      cited.add(source.id);
      claims.append(element("p", "assistant-claim", claim.text), renderAssistantEvidence(source, claim.quote === claim.text ? "" : claim.quote));
    }
    body.append(claims);
  }
  for (const source of evidence.values()) {
    if (cited.has(source.id)) continue;
    const detail = renderAssistantEvidence(source);
    if (source.kind === "figure") detail.open = true;
    body.append(detail);
  }
  if (answer.hypothetical_example) {
    const example = element("div", "assistant-hypothetical");
    example.append(element("h4", "", "Hypothetical example"), element("p", "", answer.hypothetical_example));
    body.append(example);
  }
  if (answer.companies.length) {
    const mode = answer.browse?.mode;
    const list = element("ul", "company-results");
    for (const company of answer.companies) {
      const row = element("li", "company-result");
      const name = element("span", "company-result-name", company.name);
      name.append(" ", element("span", "issuer-ticker", company.ticker));
      const explore = action("Ask about it", () => void sendChatMessage(company.ticker, "company", { lookup_mode: mode }), "button-quiet button-compact");
      const investigate = action("Investigate", () => {
        prepareExploreResearch(company, "", mode || "live", "", "investigate");
      }, "button-secondary button-compact");
      explore.dataset.chatAction = "company";
      row.append(name, explore, investigate);
      list.append(row);
    }
    body.append(element("h4", "reply-subhead", "Eligible for research"), list);
  }
  if (answer.ineligible_companies?.length) {
    const details = element("details", "company-ineligible");
    details.append(element("summary", "", `SEC-registered but outside research scope (${answer.ineligible_companies.length})`));
    const list = element("ul", "company-results");
    for (const { issuer, reason } of answer.ineligible_companies) {
      const row = element("li", "company-result");
      const name = element("span", "company-result-name", issuer.name);
      name.append(" ", element("span", "issuer-ticker", issuer.ticker));
      row.append(name, element("span", "result-meta", reason));
      list.append(row);
    }
    details.append(list);
    body.append(details);
  }
  if (answer.has_more_companies) {
    const more = action("Show more companies", () => {
      void sendChatMessage("Show more companies", "company_more", { lookup_mode: answer.browse.mode });
    }, "button-secondary button-compact");
    more.dataset.chatAction = "more";
    body.append(more);
  }
  if (answer.outcome === "company_discovery") {
    const list = element("div", "assistant-actions");
    for (const [label, measure] of [["Check sales growth", "sales_growth"], ["Check profit growth", "profit_growth"], ["Find a company", null]]) {
      const button = action(label, () => {
        chat.performanceMeasure = measure;
        toggleCompanyPanel(true);
      }, "button-secondary button-compact");
      button.dataset.chatAction = "discover";
      list.append(button);
    }
    body.append(list);
  }
  if (answer.suggested_report_id) {
    body.append(action("Discuss saved report", async () => {
      try {
        openAssistant(await fetchJSON(`/api/reports/${encodeURIComponent(answer.suggested_report_id)}`));
      } catch (error) {
        showChatStatus(failure(error));
      }
    }, "button-secondary button-compact"));
  }
  if (answer.proposal || (context.issuer && answer.research_question)) {
    const proposal = answer.proposal || {
      issuer: context.issuer, question: answer.research_question,
      mode: context.mode, as_of: context.as_of, optional: true,
    };
    const suggestion = element("aside", `research-card ${proposal.optional ? "" : "research-card-handoff"}`.trim());
    const name = displayName(proposal.issuer.name);
    suggestion.append(
      element("p", "research-card-label", proposal.optional ? "Optional: verify with SEC-based research" : "Ready for SEC-based research"),
      element("p", "research-card-question", proposal.question || `Annual financial figures for ${name}`),
      element("p", "research-card-meta", `${name} (${proposal.issuer.ticker}) · Filings through ${dateText(proposal.as_of)}`),
      // Explore hands off only to the adaptive investigation; the user confirms in Research.
      action("Review in Research", () => {
        prepareExploreResearch(proposal.issuer, proposal.question, proposal.mode, proposal.as_of, "investigate");
      }, proposal.optional ? "button-secondary button-compact" : "button-primary button-compact"),
    );
    body.append(suggestion);
  }
  return item;
}

function pendingReply() {
  const [item, body] = replyShell();
  item.classList.add("turn-pending");
  body.append(element("p", "reply-working", "Thinking"));
  item.setAttribute("aria-busy", "true");
  return item;
}

function showChatStatus(message = "") {
  ui["assistant-status"].textContent = message;
  ui["assistant-status"].hidden = !message;
}

function scrollToLatest(node) {
  if (state.view === "assistant") node.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function retryButton(text, intent, extra) {
  const retry = action("Try again", () => {
    retry.closest(".turn")?.previousElementSibling?.remove();
    retry.closest(".turn")?.remove();
    setChatEmpty();
    void sendChatMessage(text, intent, extra);
  }, "button-secondary button-compact");
  retry.dataset.chatAction = "retry";
  return retry;
}

async function ensureChat() {
  if (chat.id) return chat.id;
  const detail = await fetchJSON("/api/conversations", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  chat.id = detail.conversation.id;
  chat.detail = detail;
  remember(CHAT_KEY, chat.id);
  chat.list = [detail.conversation, ...chat.list.filter((entry) => entry.id !== chat.id)];
  return chat.id;
}

async function sendChatMessage(question, intent = "question", extra = {}) {
  const text = question.trim();
  if (!text || chat.pending) return;
  showChatStatus();
  toggleCompanyPanel(false);
  const user = renderUserMessage(text, intent);
  const node = pendingReply();
  chat.pending = { id: chat.id, user, node };
  ui["assistant-messages"].append(user, node);
  if (intent === "question") {
    ui["assistant-question"].value = "";
    resizeComposer();
  }
  setChatEmpty();
  syncChatControls();
  scrollToLatest(node);
  announce("Working on an answer.");
  let id = null;
  try {
    id = await ensureChat();
    chat.pending.id = id;
    const body = { question: text, action: intent, ...extra };
    if (intent === "company_search" && chat.performanceMeasure) body.performance_measure = chat.performanceMeasure;
    const result = await fetchJSON(`/api/conversations/${id}/messages`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (result.stored) {
      chat.performanceMeasure = result.state.performance_measure ?? null;
      if (chat.id === id) {
        chat.detail = { ...chat.detail, conversation: result.conversation, state: result.state, messages: [...(chat.detail?.messages ?? []), ...result.messages] };
      }
      chat.list = [result.conversation, ...chat.list.filter((entry) => entry.id !== id)];
      chat.pending = null;
      if (chat.id === id) {
        const reply = renderAssistantAnswer(result.messages[1].answer);
        node.replaceWith(reply);
        syncChatHeader();
        scrollToLatest(reply);
      }
      announce("Answer ready.");
    } else {
      chat.pending = null;
      if (chat.id === id) {
        const reply = renderAssistantAnswer(result.reply);
        reply.querySelector(".reply-body").append(retryButton(text, intent, extra));
        node.replaceWith(reply);
        syncChatHeader();
        scrollToLatest(reply);
      }
      announce("The answer could not be completed.");
    }
  } catch (error) {
    chat.pending = null;
    user.remove();
    node.remove();
    if (chat.id === id || id === null) showChatStatus(failure(error));
    if (intent === "question" && !ui["assistant-question"].value) ui["assistant-question"].value = text;
    announce(failure(error));
  } finally {
    if (chat.pending?.node === node) chat.pending = null;
    setChatEmpty();
    syncChatControls();
    syncChatHeader();
    renderChatList();
    if (state.view === "assistant" && intent === "question") ui["assistant-question"].focus();
  }
}

async function openChat(id, { focus = true } = {}) {
  const load = ++chat.load;
  showChatStatus();
  closeChatDrawer();
  try {
    const detail = await fetchJSON(`/api/conversations/${encodeURIComponent(id)}`);
    if (load !== chat.load) return;
    chat.id = id;
    chat.detail = detail;
    chat.performanceMeasure = detail.state.performance_measure ?? null;
    remember(CHAT_KEY, id);
    renderChat();
    const last = ui["assistant-messages"].lastElementChild;
    if (last && state.view === "assistant") last.scrollIntoView({ block: "end" });
    if (focus && state.view === "assistant") ui["assistant-question"].focus();
  } catch (error) {
    if (load !== chat.load) return;
    if (error.status === 404) {
      remember(CHAT_KEY, null);
      chat.list = chat.list.filter((entry) => entry.id !== id);
      newChat({ focus });
      return;
    }
    showChatStatus(failure(error));
  }
}

function newChat({ focus = true } = {}) {
  chat.load++;
  chat.id = null;
  chat.detail = null;
  chat.performanceMeasure = null;
  remember(CHAT_KEY, null);
  showChatStatus();
  closeChatDrawer();
  renderChat();
  window.scrollTo({ top: 0 });
  if (focus && state.view === "assistant") ui["assistant-question"].focus();
}

async function loadChats() {
  try {
    chat.list = await fetchJSON("/api/conversations");
    renderChatList();
  } catch (error) {
    ui["chat-list"].replaceChildren(element("p", "chat-list-note", failure(error)));
  }
}

function chatGroup(updated) {
  const day = 86_400_000;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  if (updated >= today) return "Today";
  if (updated >= today - day) return "Yesterday";
  if (updated >= today - 6 * day) return "Previous 7 days";
  return "Earlier";
}

function chatTime(updated) {
  const minutes = Math.round((Date.now() - updated) / 60_000);
  if (minutes < 1) return "Just now";
  if (minutes < 60) return relativeTime.format(-minutes, "minute");
  if (minutes < 24 * 60) return relativeTime.format(-Math.round(minutes / 60), "hour");
  return shortDate.format(updated);
}

function renderChatList() {
  const root = ui["chat-list"];
  const editing = root.querySelector(".chat-rename");
  if (editing) return;
  root.replaceChildren();
  if (!chat.list.length) {
    root.append(element("p", "chat-list-note", "Your chats will appear here."));
    return;
  }
  let group = null;
  let list = null;
  for (const entry of chat.list) {
    const updated = new Date(entry.updated_at);
    const name = chatGroup(updated);
    if (name !== group) {
      group = name;
      root.append(element("h3", "chat-group", name));
      list = element("ul", "chat-items");
      root.append(list);
    }
    list.append(renderChatItem(entry, updated));
  }
}

function renderChatItem(entry, updated) {
  const row = element("li", "chat-item");
  const open = element("button", "chat-link");
  open.type = "button";
  open.append(element("span", "chat-link-title", entry.title), element("span", "chat-link-time", chatTime(updated)));
  open.title = entry.title;
  if (entry.id === chat.id) open.setAttribute("aria-current", "true");
  open.addEventListener("click", () => {
    if (entry.id === chat.id && state.view === "assistant") return closeChatDrawer();
    switchView("assistant");
    void openChat(entry.id);
  });
  const menu = element("details", "menu chat-menu");
  const summary = element("summary", "chat-menu-button");
  summary.setAttribute("aria-label", `Options for ${entry.title}`);
  summary.append(svgIcon("icon-more"));
  const items = element("div", "menu-items");
  const rename = action("Rename", () => {
    menu.open = false;
    startRename(row, entry);
  }, "button-quiet button-compact");
  const remove = action("Delete", () => confirmDelete(items, entry), "button-quiet button-compact chat-delete");
  items.append(rename, remove);
  menu.append(summary, items);
  // The list scrolls, so the open menu is placed against the viewport.
  menu.addEventListener("toggle", () => {
    if (!menu.open) return;
    const box = summary.getBoundingClientRect();
    const below = box.bottom + 160 < window.innerHeight;
    items.style.left = `${Math.max(8, box.right - 196)}px`;
    items.style.top = below ? `${box.bottom + 4}px` : "";
    items.style.bottom = below ? "" : `${window.innerHeight - box.top + 4}px`;
  });
  row.append(open, menu);
  return row;
}

function svgIcon(id) {
  const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  icon.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#${id}`);
  icon.append(use);
  return icon;
}

function startRename(row, entry) {
  const input = element("input", "chat-rename");
  input.value = entry.title;
  input.maxLength = 120;
  input.setAttribute("aria-label", "Chat title");
  row.replaceChildren(input);
  input.focus();
  input.select();
  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    const title = input.value.trim();
    input.remove();
    if (save && title && title !== entry.title) {
      try {
        const detail = await fetchJSON(`/api/conversations/${entry.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title }),
        });
        chat.list = chat.list.map((item) => (item.id === entry.id ? detail.conversation : item));
        if (chat.id === entry.id) {
          chat.detail = { ...chat.detail, conversation: detail.conversation };
          syncChatHeader();
        }
        announce("Chat renamed.");
      } catch (error) {
        showChatStatus(failure(error));
      }
    }
    renderChatList();
    ui["chat-list"].querySelector(`[aria-current="true"]`)?.focus();
  };
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      void finish(true);
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      void finish(false);
    }
  });
  input.addEventListener("blur", () => void finish(true));
}

function confirmDelete(items, entry) {
  const prompt = element("p", "chat-confirm", "Delete this chat and its history?");
  const yes = action("Delete", async () => {
    yes.disabled = true;
    try {
      await checkResponse(await apiFetch(`/api/conversations/${entry.id}`, { method: "DELETE" }));
      chat.list = chat.list.filter((item) => item.id !== entry.id);
      if (chat.id === entry.id) newChat({ focus: false });
      else renderChatList();
      announce("Chat deleted.");
    } catch (error) {
      showChatStatus(failure(error));
      renderChatList();
    }
  }, "button-primary button-compact chat-delete-confirm");
  const no = action("Cancel", () => {
    items.closest("details").open = false;
    renderChatList();
  }, "button-quiet button-compact");
  items.replaceChildren(prompt, yes, no);
  no.focus();
}

function toggleCompanyPanel(open = ui["company-panel"].hidden) {
  ui["company-panel"].hidden = !open;
  ui["company-tool"].setAttribute("aria-expanded", String(open));
  if (open) ui["assistant-company"].focus();
}

function resizeComposer() {
  const box = ui["assistant-question"];
  box.style.height = "auto";
  box.style.height = `${Math.min(box.scrollHeight, 220)}px`;
}

function closeChatDrawer() {
  ui["sidebar-chats"].dataset.open = "false";
  ui["chat-history-toggle"].setAttribute("aria-expanded", "false");
}

function renderChatStarters() {
  ui["chat-starter-list"].replaceChildren(...chatStarters.map(([title, question]) => {
    const button = element("button", "starter");
    button.type = "button";
    button.dataset.chatAction = "starter";
    button.append(element("span", "starter-title", title), element("span", "starter-text", question));
    button.addEventListener("click", () => void sendChatMessage(question));
    return button;
  }));
}

// Discuss a saved report: a new chat with the report attached.
async function openAssistant(payload = null, navigate = true) {
  if (navigate) switchView("assistant");
  if (!payload?.report_id) {
    newChat({ focus: navigate });
    return;
  }
  try {
    const detail = await fetchJSON("/api/conversations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ context: { kind: "report", report_id: payload.report_id } }),
    });
    chat.list = [detail.conversation, ...chat.list.filter((entry) => entry.id !== detail.conversation.id)];
    await openChat(detail.conversation.id, { focus: navigate });
  } catch (error) {
    showChatStatus(failure(error));
  }
}

// A report from research started in a chat is attached to that chat.
async function attachReport(conversationId, reportId) {
  try {
    const detail = await fetchJSON(`/api/conversations/${conversationId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ context: { kind: "report", report_id: reportId } }),
    });
    chat.list = [detail.conversation, ...chat.list.filter((entry) => entry.id !== conversationId)];
    if (chat.id === conversationId) {
      chat.detail = detail;
      syncChatHeader();
    }
    renderChatList();
  } catch {
    // The report is saved either way; attaching it to the chat is optional.
  }
}

const starters = [
  ["Business model", "What the company sells and how it makes money",
    (company) => `What does ${company} do, and how does it make money?`],
  ["Revenue and profitability", "How sales and operating income changed",
    (company) => `How did ${company}'s revenue and operating income change over the last two fiscal years?`],
  ["Cash flow", "Cash generation, capital spending and free cash flow",
    (company) => `How did ${company}'s operating cash flow and free cash flow change, and what did management say drove it?`],
  ["Management strategy", "The priorities and plans management describes",
    (company) => `What strategic priorities and plans does ${company}'s management describe?`],
  ["Business risks", "The risks the company itself highlights",
    (company) => `What are the most significant risks ${company} discloses?`],
  ["Competition", "Who it competes with and on what terms",
    (company) => `How does ${company} describe its competition and competitive position?`],
];

function starterCompany() {
  return issuerPicker.selected ? displayName(issuerPicker.selected.name) : "the company";
}

function renderStarters() {
  ui["starter-list"].replaceChildren(...starters.map(([title, text, template], index) => {
    const button = element("button", "starter");
    button.type = "button";
    button.append(element("span", "starter-title", title), element("span", "starter-text", text));
    button.addEventListener("click", () => {
      if (state.busy) return;
      ui.workflow.value = "investigate";
      state.followUp = null;
      syncForm();
      const question = template(starterCompany());
      state.starter = { index, question };
      ui.question.value = question;
      syncRunState();
      if (issuerReady()) {
        ui.question.focus();
        ui.question.setSelectionRange(question.length, question.length);
      } else {
        ui.company.focus();
        setIssuerStatus("Choose the company to research. The question will use its name.");
      }
    });
    return button;
  }));
}

function refreshStarterQuestion() {
  const starter = state.starter;
  if (!starter || ui.question.value !== starter.question) return;
  const question = starters[starter.index][2](starterCompany());
  state.starter = { index: starter.index, question };
  ui.question.value = question;
  syncRunState();
}

// Appearance: an explicit light or dark choice, or the system preference.
// theme.js applies the saved choice before the first paint.
const THEME_KEY = "malamo-theme";
const THEME_BARS = { light: "#f3f2ec", dark: "#181b1a" };

function themeChoice() {
  const theme = document.documentElement.dataset.theme;
  return theme === "light" || theme === "dark" ? theme : "system";
}

function applyTheme(choice) {
  const root = document.documentElement;
  if (choice === "light" || choice === "dark") root.dataset.theme = choice;
  else delete root.dataset.theme;
  // The browser's own chrome follows the page, not just the system.
  for (const meta of document.querySelectorAll('meta[name="theme-color"]')) {
    const system = meta.media.includes("dark") ? "dark" : "light";
    meta.content = THEME_BARS[choice === "system" ? system : choice];
  }
  syncThemeSwitch();
}

function syncThemeSwitch() {
  const choice = themeChoice();
  for (const button of ui["theme-switch"].querySelectorAll("[data-theme-choice]")) {
    const selected = button.dataset.themeChoice === choice;
    button.setAttribute("aria-checked", String(selected));
    button.tabIndex = selected ? 0 : -1;
  }
}

function chooseTheme(choice) {
  applyTheme(choice);
  try {
    if (choice === "system") localStorage.removeItem(THEME_KEY);
    else localStorage.setItem(THEME_KEY, choice);
  } catch {
    // The choice still applies for this visit.
  }
}

function localDate() {
  const clock = new Date();
  return [clock.getFullYear(), clock.getMonth() + 1, clock.getDate()]
    .map((part) => String(part).padStart(2, "0")).join("-");
}

function updateRunLabel() {
  ui["run-button"].textContent = state.busy ? "Researching…" : runLabels[ui.workflow.value] || "Run research";
}

function syncForm(resetDate = false) {
  const isBrief = ui.workflow.value === "research";
  ui["composer-heading"].textContent = state.followUp
    ? "Follow-up question" : `New ${(workflows[ui.workflow.value] || "research").toLowerCase()}`;
  const earlier = state.followUp?.question;
  ui["follow-up-context"].hidden = !earlier;
  ui["follow-up-question"].textContent = earlier || "";
  updateRunLabel();
  ui["question-field"].hidden = isBrief;
  ui.question.required = !isBrief;
  const offline = ui.source.value === "offline";
  const upperBound = offline ? state.config?.snapshot_date : localDate();
  ui.cutoff.max = upperBound || "";
  if (resetDate || !ui.cutoff.value || (upperBound && ui.cutoff.value > upperBound)) {
    ui.cutoff.value = upperBound || "";
  }

  const supportsGemini = ui.workflow.value === "ask";
  // Gemini is used whenever it is configured; there is no per-request switch.
  ui["gemini-field"].hidden = true;
  ui.gemini.disabled = !supportsGemini || offline || !state.config?.gemini_configured;
  ui.gemini.checked = !ui.gemini.disabled && state.useGemini;
  ui["gemini-note"].textContent = offline || !state.config?.gemini_configured
    ? "Requires Live SEC and a Gemini API key."
    : "One API request when supporting excerpts are available.";
  syncConnection();
  syncRunState();
}

function syncConnection() {
  const config = state.config;
  let label = config ? "Ready to research" : "Connecting";
  let mode = config ? "live" : "";
  let detail = config ? "Research reads live SEC filings. Gemini plans the research and writes findings that MALAMO checks against the evidence." : "";
  if (config && !config.gemini_configured) {
    label = "Gemini not configured";
    mode = "setup";
    detail = "Set GEMINI_API_KEY and install the Gemini extra.";
  } else if (config && !config.live_configured) {
    label = "Live SEC setup needed";
    mode = "setup";
    detail = "Set MALAMO_SEC_USER_AGENT before using live SEC data.";
  }
  ui["config-note"].textContent = label;
  ui["config-note"].dataset.mode = mode;
  ui["config-note"].title = detail;
  return detail;
}

const stepTitles = {
  research: "Retrieve annual financial figures",
  ask: "Search the annual filings",
};
const phaseLines = {
  deciding: "Gemini is choosing the next step",
  finalizing: "Writing findings from the evidence",
  validating: "Checking each finding against its cited evidence",
};
const workflowLines = {
  research: "Retrieving annual figures from SEC Company Facts",
  ask: "Searching the selected 10-K for relevant passages",
  compare: "Comparing passages across two annual filings",
};

function elapsedText(ms) {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

function progressHeader(run, live) {
  const header = element("header", "progress-header");
  const company = element("p", "progress-company", run.issuer ? displayName(run.issuer.name) : "");
  if (run.issuer) company.append(element("span", "issuer-ticker", run.issuer.ticker));
  const heading = element("h2", "progress-question", run.question || workflows[run.workflow]);
  heading.id = "progress-heading";
  heading.tabIndex = -1;
  const meta = element("p", "progress-meta");
  if (live) meta.append(element("span", "pulse"));
  meta.append(element("span", "", live ? "Researching" : "Stopped"));
  const clock = element("span", "progress-clock", elapsedText((run.ended || Date.now()) - run.started));
  clock.setAttribute("aria-label", "Elapsed time");
  meta.append(clock);
  header.append(company, heading, meta);
  return header;
}

function progressStep(status, title, detail, outcome) {
  const row = element("li", `progress-step step-${status}`);
  const dot = element("span", "step-dot");
  dot.setAttribute("aria-hidden", "true");
  const body = element("div");
  const label = { complete: "done", running: "in progress", partial: "partly done", failed: "failed" }[status];
  const heading = element("p", "step-title", title);
  if (label) heading.append(element("span", "visually-hidden", ` (${label})`));
  body.append(heading);
  if (detail) body.append(element("p", "step-detail", detail));
  if (outcome) body.append(element("p", "step-outcome", outcome));
  row.append(dot, body);
  return row;
}

function stepOutcome(step) {
  if (step.status === "running") return "";
  if (step.status === "failed") return "This step failed.";
  const count = step.evidence ?? 0;
  if (step.tool === "research") {
    return count ? `${count} reported ${count === 1 ? "figure or calculation" : "figures and calculations"} added.` : "No new figures were added.";
  }
  const method = step.retrieval === "hybrid" ? " using keyword and semantic search"
    : step.retrieval === "keyword_fallback" ? " using keyword search only" : "";
  return count ? `${count} relevant ${count === 1 ? "passage" : "passages"} found${method}.` : `No new passages found${method}.`;
}

function renderActivity(event) {
  const run = state.run;
  if (!run) return;
  const steps = element("ol", "progress-steps");
  if (event.planner === "agent" || run.workflow === "investigate") {
    const scope = event.scope;
    if (scope) {
      const years = scope.fiscal_years?.length ? ` covering fiscal ${scope.fiscal_years[0]} to ${scope.fiscal_years[1]}` : "";
      steps.append(progressStep(
        "complete",
        "Confirmed the company and its filings",
        `${scope.issuer.name} (${scope.issuer.ticker})`,
        `${scope.filings} annual 10-K ${scope.filings === 1 ? "filing" : "filings"}${years}, filed by ${dateText(scope.as_of)}.`,
      ));
    } else {
      steps.append(progressStep("running", "Confirming the company and its eligible filings"));
    }
    for (const step of event.steps || []) {
      steps.append(progressStep(step.status, stepTitles[step.tool] || "Research step", step.focus, stepOutcome(step)));
    }
    const toolRunning = (event.steps || []).some((step) => step.status === "running");
    const phase = phaseLines[event.phase] || (event.status === "summarizing" ? phaseLines.finalizing : "");
    if (scope && !toolRunning && phase) steps.append(progressStep("running", phase));
  } else {
    const line = event.status === "summarizing" ? "Gemini is summarizing the passages it found"
      : workflowLines[run.workflow] || "Reading SEC filings";
    steps.append(progressStep("running", line));
  }
  ui.activity.replaceChildren(progressHeader(run, true), steps);
}

function startProgress(issuer, question, workflow) {
  clearInterval(state.timer);
  state.run = { issuer, question, workflow, started: Date.now(), ended: 0 };
  setStage("running");
  window.scrollTo({ top: 0 });
  renderActivity({ status: "planning", planner: workflow === "investigate" ? "agent" : null });
  ui["research-progress"].querySelector(".progress-question")?.focus({ preventScroll: true });
  state.timer = setInterval(() => {
    const clock = ui.activity.querySelector(".progress-clock");
    if (clock && state.run) clock.textContent = elapsedText(Date.now() - state.run.started);
  }, 1000);
}

function stopProgress() {
  clearInterval(state.timer);
  if (state.run) state.run.ended = Date.now();
}

function renderProgressFailure(message, runId) {
  stopProgress();
  const run = state.run;
  if (!run) return;
  const steps = ui.activity.querySelector(".progress-steps");
  for (const step of steps?.querySelectorAll(".step-running") || []) {
    step.classList.replace("step-running", "step-partial");
  }
  const box = element("div", "form-error", message);
  box.setAttribute("role", "alert");
  const actions = element("div", "assistant-actions");
  if (runId) actions.append(action("Resume investigation", () => resumeRun(runId), "button-primary"));
  actions.append(action("Edit the question", () => {
    setStage("compose");
    ui.question.focus();
  }, "button-secondary"));
  const failureBlock = element("div", "progress-failure");
  failureBlock.append(box, actions);
  ui.activity.replaceChildren(progressHeader(run, false), ...(steps ? [steps] : []), failureBlock);
}

async function readResearch(payload, onEvent) {
  const response = await checkResponse(await apiFetch("/api/research", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }));
  if (!response.body) throw new Error("The research response could not be opened.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finished = false;
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const lines = buffer.split("\n");
      buffer = done ? "" : lines.pop();
      for (const line of lines) {
        if (line.trim()) onEvent(JSON.parse(line));
      }
      if (done) {
        finished = true;
        break;
      }
    }
  } finally {
    if (!finished) await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

function setBusy(busy) {
  state.busy = busy;
  syncRunState();
  updateRunLabel();
  ui["research-form"].setAttribute("aria-busy", String(busy));
  document.querySelectorAll("[data-example]").forEach((button) => { button.disabled = busy; });
}

const DEFAULT_QUESTION_PLACEHOLDER = "e.g. How did operating cash flow change, and what did management say drove it?";
const issuerPicker = { selected: null, label: "", status: "idle", options: [], active: -1, timer: 0, search: 0, check: 0, cache: new Map() };

function issuerReady() {
  return Boolean(issuerPicker.selected) && issuerPicker.status === "eligible";
}

function displayName(name) {
  const trimmed = name.replace(/\s*\/[A-Z]{2,}\/?$/, "")
    .replace(/[,.]?\s+(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|llc|n\.?v|s\.?a)\.?$/i, "");
  return trimmed === trimmed.toUpperCase()
    ? trimmed.toLowerCase().replace(/\b[a-z]/g, (letter) => letter.toUpperCase())
    : trimmed;
}

function setIssuerStatus(message, tone = "") {
  ui["company-status"].textContent = message;
  ui["company-status"].dataset.tone = tone;
}

function syncRunState() {
  const needsQuestion = ui.workflow.value !== "research";
  const missing = !issuerReady() ? "Choose a company from the SEC directory"
    : needsQuestion && !ui.question.value.trim() ? "Enter a research question" : "";
  ui["run-button"].disabled = state.busy || Boolean(missing);
  ui["run-hint"].textContent = missing && !state.busy ? `${missing}.` : "";
  ui["run-hint"].hidden = !ui["run-hint"].textContent;
  ui.question.placeholder = issuerPicker.selected
    ? `e.g. How did ${displayName(issuerPicker.selected.name)}'s operating cash flow change, and what did management say drove it?`
    : DEFAULT_QUESTION_PLACEHOLDER;
}

function closeIssuerOptions() {
  ui["company-options"].hidden = true;
  ui.company.setAttribute("aria-expanded", "false");
  ui.company.removeAttribute("aria-activedescendant");
}

function setActiveIssuer(index) {
  const options = [...ui["company-options"].children];
  if (!options.length) return;
  issuerPicker.active = (index + options.length) % options.length;
  options.forEach((option, position) => option.setAttribute("aria-selected", String(position === issuerPicker.active)));
  const active = options[issuerPicker.active];
  ui.company.setAttribute("aria-activedescendant", active.id);
  active.scrollIntoView({ block: "nearest" });
}

function renderIssuerOptions(issuers, query) {
  issuerPicker.options = issuers;
  ui["company-options"].replaceChildren(...issuers.map((issuer, index) => {
    const option = element("li", "issuer-option");
    option.id = `company-option-${index}`;
    option.setAttribute("role", "option");
    option.append(
      element("span", "issuer-name", issuer.name),
      element("span", "issuer-ticker", issuer.ticker),
      element("span", "issuer-cik", `CIK ${String(issuer.cik).padStart(10, "0")}`),
    );
    option.addEventListener("mousedown", (event) => event.preventDefault());
    option.addEventListener("click", () => void selectIssuer(issuer));
    option.addEventListener("mousemove", () => { if (issuerPicker.active !== index) setActiveIssuer(index); });
    return option;
  }));
  if (!issuers.length) {
    closeIssuerOptions();
    setIssuerStatus(`No SEC-registered company matches “${query}”. Check the spelling or try the ticker.`, "warning");
    return;
  }
  ui["company-options"].hidden = false;
  ui.company.setAttribute("aria-expanded", "true");
  setActiveIssuer(0);
  setIssuerStatus(`${issuers.length === 1 ? "1 company matches" : `${issuers.length} companies match`}. Choose one to continue.`);
}

function searchIssuers() {
  const query = ui.company.value.trim();
  clearTimeout(issuerPicker.timer);
  const search = ++issuerPicker.search;
  if (!query) {
    closeIssuerOptions();
    setIssuerStatus("");
    return;
  }
  issuerPicker.timer = setTimeout(async () => {
    const key = `${ui.source.value}:${query.toLowerCase()}`;
    let issuers = issuerPicker.cache.get(key);
    if (!issuers) {
      try {
        ({ issuers } = await fetchJSON(`/api/issuers?${new URLSearchParams({ q: query, mode: ui.source.value })}`));
        issuerPicker.cache.set(key, issuers);
      } catch (error) {
        if (search !== issuerPicker.search) return;
        closeIssuerOptions();
        setIssuerStatus(failure(error), "error");
        return;
      }
    }
    if (search === issuerPicker.search) renderIssuerOptions(issuers, query);
  }, 150);
}

function clearIssuer() {
  issuerPicker.selected = null;
  issuerPicker.status = "idle";
  issuerPicker.check += 1;
  delete ui.company.dataset.state;
  syncRunState();
}

async function checkIssuer() {
  const issuer = issuerPicker.selected;
  if (!issuer) return false;
  const check = ++issuerPicker.check;
  issuerPicker.status = "checking";
  ui.company.dataset.state = "checking";
  setIssuerStatus(`Checking ${issuer.name}'s SEC filings…`);
  syncRunState();
  const params = new URLSearchParams({ ticker: issuer.ticker, mode: ui.source.value });
  if (ui.cutoff.value) params.set("as_of", ui.cutoff.value);
  try {
    const result = await fetchJSON(`/api/issuers/${issuer.cik}?${params}`);
    if (check !== issuerPicker.check) return false;
    const filing = result.latest_filing;
    issuerPicker.status = "eligible";
    ui.company.dataset.state = "eligible";
    refreshStarterQuestion();
    setIssuerStatus(`${result.issuer.name}, CIK ${String(issuer.cik).padStart(10, "0")}. Latest eligible ${filing.form} filed ${dateText(filing.filed_on)}.`, "ok");
  } catch (error) {
    if (check !== issuerPicker.check) return false;
    issuerPicker.status = "ineligible";
    ui.company.dataset.state = "ineligible";
    setIssuerStatus(
      error.status === 422 ? `MALAMO can't research ${issuer.name}: ${failure(error)}` : failure(error),
      error.status === 422 ? "warning" : "error",
    );
  }
  syncRunState();
  return issuerPicker.status === "eligible";
}

function selectIssuer(issuer) {
  clearTimeout(issuerPicker.timer);
  issuerPicker.search += 1;
  issuerPicker.selected = issuer;
  issuerPicker.label = `${displayName(issuer.name)} (${issuer.ticker})`;
  ui.company.value = issuerPicker.label;
  closeIssuerOptions();
  return checkIssuer();
}

async function selectIssuerByTicker(ticker) {
  clearIssuer();
  ui.company.value = ticker;
  try {
    const { issuers } = await fetchJSON(`/api/issuers?${new URLSearchParams({ q: ticker, mode: ui.source.value })}`);
    const issuer = issuers.find((item) => item.ticker === ticker.toUpperCase());
    if (issuer) return selectIssuer(issuer);
    setIssuerStatus(`No SEC-registered company has the ticker ${ticker}.`, "warning");
  } catch (error) {
    setIssuerStatus(failure(error), "error");
  }
  return false;
}

ui.company.addEventListener("input", () => {
  if (issuerPicker.selected && ui.company.value !== issuerPicker.label) {
    clearIssuer();
    if (state.followUp) {
      state.followUp = null;
      syncForm();
    }
  }
  if (!issuerPicker.selected) searchIssuers();
});
ui.company.addEventListener("keydown", (event) => {
  const open = !ui["company-options"].hidden;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    if (!open) {
      if (issuerPicker.options.length && !issuerPicker.selected) {
        ui["company-options"].hidden = false;
        ui.company.setAttribute("aria-expanded", "true");
        setActiveIssuer(event.key === "ArrowDown" ? 0 : -1);
      }
      return;
    }
    setActiveIssuer(issuerPicker.active + (event.key === "ArrowDown" ? 1 : -1));
  } else if (event.key === "Enter" && open && issuerPicker.active >= 0) {
    event.preventDefault();
    void selectIssuer(issuerPicker.options[issuerPicker.active]);
  } else if (event.key === "Escape" && open) {
    event.preventDefault();
    closeIssuerOptions();
  }
});
ui.company.addEventListener("blur", closeIssuerOptions);
ui.company.addEventListener("focus", () => {
  if (!issuerPicker.selected && issuerPicker.options.length && ui.company.value.trim()) {
    ui["company-options"].hidden = false;
    ui.company.setAttribute("aria-expanded", "true");
  }
});
ui.question.addEventListener("input", syncRunState);
ui.cutoff.addEventListener("change", () => { if (issuerPicker.selected) void checkIssuer(); });

function prepareExploreResearch(issuer, question, mode, cutoff, workflow = "investigate") {
  if (state.busy) {
    showChatStatus("Wait for the current investigation to finish.");
    return;
  }
  // The chat that proposed this research gets its report attached.
  state.exploreDraft = chat.id;
  state.followUp = null;
  state.sourceChanged = true;
  ui.workflow.value = workflow;
  ui.question.value = question;
  ui.source.value = mode;
  ui.cutoff.value = cutoff || "";
  state.useGemini = Boolean(state.config?.gemini_configured);
  syncForm();
  void (typeof issuer === "string" ? selectIssuerByTicker(issuer) : selectIssuer(issuer));
  switchView("research");
  setStage("compose");
  window.scrollTo({ top: 0 });
  showError();
  (workflow === "research" ? ui.company : ui.question).focus();
  announce("Review the company, question, and filing cutoff. Confirm to start research.");
}

async function runResearch() {
  if (state.busy) return;
  if (!issuerReady()) {
    showError("Choose a company from the SEC directory before running research.");
    ui.company.focus();
    return;
  }
  if (!ui["research-form"].reportValidity()) return;
  const payload = {
    workflow: ui.workflow.value,
    company: issuerPicker.selected.ticker,
    cik: issuerPicker.selected.cik,
    question: ui.question.value.trim(),
    mode: ui.source.value,
    as_of: ui.cutoff.value || undefined,
    use_gemini: ui.workflow.value === "investigate" && ui.source.value === "live"
      ? undefined
      : ui.gemini.checked && !ui.gemini.disabled,
  };
  const followUp = state.followUp;
  if (followUp?.question && payload.workflow === "investigate" && followUp.issuer.cik === payload.cik) {
    payload.follow_up = { question: followUp.question, findings: followUp.findings };
  }
  if (payload.workflow !== "research" && !payload.question) {
    showError("Enter a research question.");
    return;
  }
  if (payload.workflow === "research") delete payload.question;
  const exploreDraft = state.exploreDraft;
  showError();
  setBusy(true);
  startProgress(issuerPicker.selected, payload.question, payload.workflow);
  announce("Research started.");
  let result;
  let runId;
  try {
    await readResearch(payload, (event) => {
      if (event.type === "activity") {
        if (event.run_id) runId = event.run_id;
        renderActivity(event);
      } else if (event.type === "result") {
        result = event;
      } else if (event.type === "error") {
        throw new Error(event.message);
      }
    });
    if (!result) throw new Error("The research stream ended before a report was ready.");
    if (exploreDraft && !result.report_id && result.kind !== "investigate" && result.report.issuer) {
      try {
        const { report_id } = await saveReportPayload(result);
        result = { ...result, report_id, saved: true };
      } catch (error) {
        result.save_error = failure(error);
      }
    }
    stopProgress();
    renderResult(result, { saved: result.saved, focus: state.view === "research" });
    if (result.report_id) void loadRecent();
    if (exploreDraft && state.exploreDraft === exploreDraft) {
      state.exploreDraft = null;
      if (result.report_id && result.report.issuer) void attachReport(exploreDraft, result.report_id);
    }
    announce(`Research ${statuses[result.report.status]?.toLowerCase() || "finished"}.`);
  } catch (error) {
    const message = failure(error);
    renderProgressFailure(message, runId);
    announce(`Research stopped. ${message}`);
  } finally {
    setBusy(false);
  }
}

async function resumeRun(runId) {
  if (state.busy) return;
  const previous = state.current?.report;
  showError();
  setBusy(true);
  switchView("research");
  startProgress(previous?.issuer || state.run?.issuer || issuerPicker.selected, previous?.question || state.run?.question || "", "investigate");
  renderActivity({ status: "running", planner: "agent", phase: "deciding" });
  announce("Resuming the investigation.");
  try {
    const result = await fetchJSON(`/api/runs/${runId}/resume`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    stopProgress();
    renderResult(result, { saved: result.saved, focus: true });
    if (result.report_id) void loadRecent();
    announce(result.report.interruption ? "Investigation interrupted." : "Investigation finished.");
  } catch (error) {
    renderProgressFailure(failure(error), runId);
    announce("Resuming the investigation failed.");
  } finally {
    setBusy(false);
  }
}

function liveReady() {
  return Boolean(state.config?.live_configured && state.config?.gemini_configured);
}

async function runExample(name) {
  const example = Object.hasOwn(examples, name) ? examples[name] : null;
  if (!example || state.busy) return;
  state.exploreDraft = null;
  state.followUp = null;
  state.starter = null;
  ui.workflow.value = example.workflow;
  ui.question.value = example.question;
  ui.source.value = "live";
  syncForm(true);
  setStage("compose");
  if (await selectIssuerByTicker(example.company)) ui["run-button"].focus();
  announce("Example loaded. Review the company and question, then run the investigation.");
}

function showSnapshotExamples(tickers) {
  const choices = Object.entries(examples).filter(([, example]) => tickers.includes(example.company));
  document.querySelectorAll("[data-example]").forEach((button, index) => {
    const choice = choices[index];
    button.hidden = !choice;
    if (choice) {
      const [name, example] = choice;
      button.dataset.example = name;
      const label = button.querySelector(".example-label") ?? button;
      label.textContent = example.label;
    }
  });
  const [first] = choices;
  ui["examples-line"].hidden = !first;
}

// Validated findings of a report, as plain sentences for follow-up context.
function reportFindings(report) {
  const texts = report.agent
    ? report.agent.findings.map((finding) => finding.text)
    : (report.synthesis?.claims || []).map((claim) => claim.text);
  return texts.filter(Boolean).slice(0, 12).map((text) => text.slice(0, 800));
}

function beginFollowUp(report, question = "") {
  if (!report.issuer) return;
  state.exploreDraft = null;
  state.starter = null;
  state.followUp = {
    issuer: report.issuer,
    question: (report.question || "").slice(0, 600),
    findings: reportFindings(report),
  };
  ui.workflow.value = "investigate";
  ui.question.value = question.slice(0, 600);
  ui.source.value = report.mode;
  ui.cutoff.value = report.as_of;
  syncForm();
  void selectIssuer(report.issuer);
  switchView("research");
  setStage("compose");
  window.scrollTo({ top: 0 });
  showError();
  ui.question.focus();
  announce(`Ask a follow-up about ${report.issuer.ticker} using filings through ${dateText(report.as_of)}.`);
}

function download(filename, body, type) {
  const url = URL.createObjectURL(new Blob([body], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function saveReportPayload({ kind, report }) {
  return fetchJSON("/api/reports", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind, report }),
  });
}

function resultActions(payload, saved) {
  const { kind, report, markdown } = payload;
  const actions = element("div", "result-actions");
  const ticker = (report.issuer?.ticker || report.ticker || "malamo").replace(/[^a-zA-Z0-9.-]/g, "-");
  const filename = `${ticker.toLowerCase()}-${kind}-${report.as_of}`;
  const feedback = element("p", "result-meta");
  const canFollowUp = Boolean(report.issuer);
  let reportId = payload.report_id;
  feedback.setAttribute("role", "status");
  async function persist() {
    if (reportId) return reportId;
    save.disabled = true;
    discuss.disabled = true;
    feedback.textContent = "";
    try {
      const { report_id } = await saveReportPayload(payload);
      reportId = report_id;
      payload.report_id = report_id;
      save.textContent = "Saved";
      discuss.textContent = "Discuss with Explore";
      save.classList.replace("button-secondary", "button-quiet");
      feedback.textContent = "Added to this session's saved reports. Download it to keep a copy.";
      void loadRecent();
      return reportId;
    } catch (error) {
      feedback.textContent = failure(error);
      save.disabled = false;
    } finally {
      discuss.disabled = false;
    }
  }
  const save = action(saved ? "Saved" : "Save report", persist, saved ? "button-quiet" : "button-secondary");
  const discuss = action(reportId ? "Discuss with Explore" : "Save and discuss", async () => {
    const id = await persist();
    if (id) openAssistant({ ...payload, report_id: id });
  }, "button-primary");
  save.disabled = saved;
  if (canFollowUp) actions.append(discuss, action("Ask a follow-up", () => beginFollowUp(report), "button-secondary"));
  actions.append(save);
  const menu = element("details", "menu");
  const summary = element("summary", "button button-quiet", "Download");
  const items = element("div", "menu-items");
  items.append(
    action("Markdown report", () => {
      menu.open = false;
      download(`${filename}.md`, markdown, "text/markdown;charset=utf-8");
    }, "button-quiet"),
    action("JSON data", () => {
      menu.open = false;
      download(`${filename}.json`, JSON.stringify(report, null, 2) + "\n", "application/json");
    }, "button-quiet"),
  );
  menu.append(summary, items);
  actions.append(menu, feedback);
  return actions;
}

// Citations: every cited record gets one number, in order of first use.
function normalizeText(text) {
  return String(text || "").replace(/[‘’]/g, "'").replace(/[“”]/g, '"').replace(/\s+/g, " ").trim();
}

function sentenceCase(text) {
  const value = String(text || "").trim();
  return value ? value[0].toUpperCase() + value.slice(1) : value;
}

function createCitations() {
  const records = [];
  const byKey = new Map();
  const buttons = [];
  let open = () => {};
  return {
    records,
    buttons,
    bind(handler) { open = handler; },
    cite(record, quote = "") {
      if (!record) return null;
      let entry = byKey.get(record.key);
      if (!entry) {
        entry = { number: records.length + 1, record, quotes: new Set() };
        records.push(entry);
        byKey.set(record.key, entry);
      }
      if (quote) entry.quotes.add(normalizeText(quote));
      const button = element("button", "cite", String(entry.number));
      button.type = "button";
      button.dataset.source = String(entry.number);
      button.setAttribute("aria-label", `Source ${entry.number}: ${record.label}`);
      button.setAttribute("aria-controls", "evidence-panel");
      button.setAttribute("aria-expanded", "false");
      button.addEventListener("click", () => open(entry.number, button));
      buttons.push(button);
      return button;
    },
  };
}

function appendCitations(node, buttons) {
  const cited = buttons.filter(Boolean);
  if (cited.length) node.append(" ", ...cited);
}

function agentRecord(record, evidence) {
  const period = record.period_end ? `fiscal year ended ${dateText(record.period_end)}` : "";
  if (record.kind === "filing_passage") {
    return {
      key: record.id,
      label: sectionNames[record.section] || "Filing passage",
      sub: period ? `10-K, ${period}` : "10-K passage",
      text: record.text,
      links: [[record.source_url, "Open in SEC filing"]],
    };
  }
  const metric = metricNames[record.metric] || String(record.metric || "Figure").replaceAll("_", " ");
  if (record.kind === "reported_fact") {
    return {
      key: record.id,
      label: metric,
      sub: period ? `Reported in the 10-K, ${period}` : "Reported in a 10-K",
      value: amount(record.value, record.unit, { exact: true }),
      facts: [
        ["Period", record.period_start ? `${dateText(record.period_start)} to ${dateText(record.period_end)}` : dateText(record.period_end)],
        ["SEC data", record.location],
      ],
      links: [[record.source_url, "SEC Company Facts data"]],
    };
  }
  const change = record.id.startsWith("calc:change");
  const relative = record.id.startsWith("calc:pct_change");
  const base = String(record.metric || "").replace(/^(?:pct_)?change_in_/, "");
  const name = metricNames[base] || base.replaceAll("_", " ") || "Figure";
  const inputs = (record.inputs || []).map((id) => evidence.get(id)).filter(Boolean).map((input) => [
    `${metricNames[input.metric] || input.metric}, ${dateText(input.period_end)}`,
    amount(input.value, input.unit, { exact: true }),
  ]);
  return {
    key: record.id,
    label: relative ? `Percentage change in ${name.toLowerCase()}` : change ? `Change in ${name.toLowerCase()}` : `${name}, calculated`,
    sub: "Calculated by MALAMO from reported figures",
    value: relative ? `${Number(record.value) > 0 ? "+" : ""}${record.value}%` : amount(record.value, record.unit, { exact: true, delta: change }),
    facts: [["Formula", record.formula], ...inputs],
  };
}

function factRecord(id, fact, metric) {
  if (!fact) return null;
  return {
    key: `fact:${id}`,
    label: metricNames[metric] || fact.concept,
    sub: `${fact.filing.form}, fiscal year ended ${dateText(fact.period_end)}`,
    value: amount(fact.normalized_value ?? fact.original_value, fact.unit, { exact: true }),
    facts: [
      ["XBRL concept", fact.concept],
      ["Period", fact.period_start ? `${dateText(fact.period_start)} to ${dateText(fact.period_end)}` : dateText(fact.period_end)],
      ["Filed", dateText(fact.filing.filed_on)],
    ],
    links: [[fact.statement_url || fact.filing.url, `${fact.filing.form} filed ${dateText(fact.filing.filed_on)}`], [fact.source?.url, "Raw SEC data"]],
  };
}

function passageRecord(passage, filing) {
  if (!passage) return null;
  return {
    key: `passage:${passage.url}:${passage.id}`,
    label: sectionNames[passage.section] || "Filing passage",
    sub: filing?.period_end ? `${filing.form || "10-K"}, fiscal year ended ${dateText(filing.period_end)}` : "SEC filing excerpt",
    text: passage.text,
    links: [[passage.url, "Open in SEC filing"]],
  };
}

function appendHighlighted(node, text, quotes) {
  const lower = text.toLowerCase();
  const ranges = [];
  for (const quote of quotes) {
    const at = quote.length >= 8 ? lower.indexOf(quote.toLowerCase()) : -1;
    if (at >= 0) ranges.push([at, at + quote.length]);
  }
  ranges.sort((a, b) => a[0] - b[0]);
  let cursor = 0;
  for (const [start, end] of ranges) {
    if (start < cursor) continue;
    node.append(text.slice(cursor, start), element("mark", "", text.slice(start, end)));
    cursor = end;
  }
  node.append(text.slice(cursor));
}

function fillSourceBody(body, entry) {
  const { record } = entry;
  if (record.value) body.append(element("p", "source-figure", record.value));
  if (record.text) {
    const text = element("p", "source-text");
    appendHighlighted(text, normalizeText(record.text), [...entry.quotes]);
    body.append(text);
  }
  const facts = (record.facts || []).filter(([, value]) => value);
  if (facts.length) {
    const list = element("dl", "source-facts");
    for (const [term, value] of facts) list.append(element("dt", "", term), element("dd", "", value));
    body.append(list);
  }
  appendLinks(body, (record.links || []).filter(([url]) => url));
}

function renderEvidencePanel(citations) {
  const panel = element("aside", "evidence-panel");
  panel.id = "evidence-panel";
  panel.setAttribute("aria-labelledby", "evidence-heading");
  const head = element("div", "evidence-head");
  const heading = element("h2", "", citations.records.length ? `Sources (${citations.records.length})` : "Sources");
  heading.id = "evidence-heading";
  heading.tabIndex = -1;
  const close = element("button", "icon-button evidence-close");
  close.type = "button";
  close.setAttribute("aria-label", "Close sources");
  close.innerHTML = '<svg aria-hidden="true"><use href="#icon-close"/></svg>';
  head.append(heading, close);
  const list = element("ol", "evidence-list");
  const items = new Map();
  for (const entry of citations.records) {
    const item = element("li", "source-item");
    const toggle = element("button", "source-toggle");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", "false");
    const label = element("span", "source-label", entry.record.label);
    if (entry.record.sub) label.append(element("span", "source-sub", entry.record.sub));
    toggle.append(element("span", "source-number", String(entry.number)), label);
    const body = element("div", "source-body");
    body.id = `source-body-${entry.number}`;
    body.hidden = true;
    toggle.setAttribute("aria-controls", body.id);
    fillSourceBody(body, entry);
    toggle.addEventListener("click", () => select(entry.number, toggle.getAttribute("aria-expanded") !== "true"));
    item.append(toggle, body);
    list.append(item);
    items.set(entry.number, { item, toggle, body });
  }
  if (!citations.records.length) {
    list.append(element("li", "evidence-empty", "This report does not cite SEC passages or figures."));
  }
  panel.append(head, list);
  const scrim = element("div", "evidence-scrim");
  let returnFocus = null;
  const drawer = () => matchMedia("(max-width: 1180px)").matches;
  function setOpen(open) {
    panel.dataset.open = String(open);
    scrim.dataset.open = String(open);
    if (open) heading.focus({ preventScroll: true });
    else if (returnFocus) {
      returnFocus.focus();
      returnFocus = null;
    }
  }
  function select(number, expand = true, trigger = null) {
    for (const [n, parts] of items) {
      const on = expand && n === number;
      parts.item.dataset.open = String(on);
      parts.toggle.setAttribute("aria-expanded", String(on));
      parts.body.hidden = !on;
    }
    for (const button of citations.buttons) {
      button.setAttribute("aria-expanded", String(expand && button.dataset.source === String(number)));
    }
    if (trigger && drawer()) {
      returnFocus = trigger;
      setOpen(true);
    }
    const target = items.get(number);
    if (expand && target) {
      const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
      target.item.scrollIntoView({ block: "nearest", behavior: reduce ? "auto" : "smooth" });
    }
  }
  citations.bind((number, trigger) => select(number, true, trigger));
  close.addEventListener("click", () => setOpen(false));
  scrim.addEventListener("click", () => setOpen(false));
  panel.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && panel.dataset.open === "true") {
      event.preventDefault();
      setOpen(false);
    }
  });
  return {
    panel,
    scrim,
    openList(trigger) {
      returnFocus = trigger;
      setOpen(true);
    },
  };
}

const findingLabels = {
  reported_fact: "Reported figure",
  calculation: "Calculated by MALAMO",
  filing_statement: "From the filing",
  management_explanation: "Management’s explanation",
  interpretation: "Interpretation",
};
const coverageLabels = { answered: "Answered", partial: "Partly answered", unknown: "Not answered" };
const REMOVED_NOTE = /^(?:Finding \d+|The summary) was removed/;

// How much of the question the validated evidence answers, independent of
// whether the run finished or was interrupted.
function answerCoverage({ kind, report }) {
  if (report.agent) {
    const { agent } = report;
    if (!agent.findings.length) return "none";
    const open = agent.parts.some((part) => part.origin === "question" && part.status !== "answered");
    return open || agent.unknowns.length || report.interruption ? "partial" : "answered";
  }
  if (report.status === "failed") return "none";
  if (kind === "ask" && !report.claims?.length && !report.passages?.length) return "none";
  return report.status === "complete" ? "answered" : "partial";
}
const coverageBadges = {
  answered: ["Answered", "status-complete"],
  partial: ["Partly answered", "status-partial"],
  none: ["No supported answer", "status-none"],
};
const UNRESOLVED_NOTE = /^Unresolved: /;

function reportSection(title, note = "") {
  const section = element("section", "report-section");
  const heading = element("div", "section-heading");
  heading.append(element("h2", "", title));
  if (note) heading.append(element("p", "section-note", note));
  section.append(heading);
  return section;
}

function renderFinding(finding, recordFor, citations) {
  const item = element("div", "finding");
  item.append(element("p", "finding-kind", findingLabels[finding.kind] || "Finding"));
  const text = element("p", "finding-text", finding.text);
  appendCitations(text, finding.evidence_ids.map((id) => citations.cite(recordFor(id), finding.quote)));
  item.append(text);
  if (finding.kind === "management_explanation" && finding.quote) {
    item.append(element("blockquote", "finding-quote", `“${normalizeText(finding.quote)}”`));
  }
  return item;
}

function listText(items) {
  if (items.length < 2) return items.join("");
  return `${items.slice(0, -1).join("; ")} and ${items.at(-1)}`;
}

function renderCoverage(parts) {
  const list = element("ul", "coverage-list");
  list.setAttribute("aria-label", "Question coverage");
  for (const part of parts) {
    const row = element("li", `coverage-item coverage-${part.status}`);
    const mark = element("span", "coverage-mark");
    mark.setAttribute("aria-hidden", "true");
    const copy = element("span", "coverage-copy", sentenceCase(part.part));
    if (part.detail && part.status !== "answered") copy.append(element("span", "coverage-detail", part.detail));
    row.append(mark, copy, element("span", "coverage-status", coverageLabels[part.status] || part.status));
    list.append(row);
  }
  return list;
}

function agentRecords(agent) {
  const evidence = new Map(agent.evidence.map((record) => [record.id, record]));
  const records = new Map();
  return (id) => {
    if (!evidence.has(id)) return null;
    if (!records.has(id)) records.set(id, agentRecord(evidence.get(id), evidence));
    return records.get(id);
  };
}

function renderAgentAnswer(agent, citations, recordFor) {
  const answer = reportSection("Answer");
  if (agent.summary) {
    answer.append(
      element("p", "answer-summary", agent.summary),
      element("p", "answer-summary-note", "Written by Gemini from the validated findings below. Every figure in it was checked against them."),
    );
  }
  const questionParts = agent.parts.filter((part) => part.origin === "question");
  const unanswered = questionParts.some((part) => part.status !== "answered");
  if (questionParts.length > 1 || unanswered) answer.append(renderCoverage(questionParts));
  // With a summary, the findings support it in their own section.
  const section = agent.summary ? reportSection("Findings", "Each checked against its cited SEC evidence") : answer;

  // Findings are grouped under the part they answer, in the order of the parts.
  const order = new Map(agent.parts.map((part, index) => [part.requirement_id ? `req:${part.requirement_id}` : `part:${part.part.toLowerCase()}`, index]));
  const statusOf = new Map(agent.parts.map((part) => [part.requirement_id ? `req:${part.requirement_id}` : `part:${part.part.toLowerCase()}`, part.status]));
  const groups = new Map();
  for (const finding of agent.findings) {
    const requirement = finding.requirement_ids?.find((id) => order.has(`req:${id}`));
    const key = requirement ? `req:${requirement}` : `part:${finding.part.toLowerCase()}`;
    if (!groups.has(key)) groups.set(key, { title: finding.part, items: [] });
    groups.get(key).items.push(finding);
  }
  const sorted = [...groups].sort(([a], [b]) => (order.get(a) ?? 999) - (order.get(b) ?? 999));
  if (!sorted.length) {
    section.append(element("p", "empty-answer", "MALAMO could not support an answer to this question with validated evidence."));
  }
  for (const [key, group] of sorted) {
    const block = element("div", "answer-part");
    if (sorted.length > 1) {
      const heading = element("div", "part-heading");
      heading.append(element("h3", "", sentenceCase(group.title)));
      const status = statusOf.get(key);
      if (status && status !== "answered") heading.append(element("span", `coverage coverage-${status}`, coverageLabels[status]));
      block.append(heading);
    }
    for (const finding of group.items) block.append(renderFinding(finding, recordFor, citations));
    section.append(block);
  }
  return section === answer ? { answer } : { answer, findings: section };
}

function percentText(value) {
  if (value === null || value === undefined || value === "") return null;
  const number = Number(value);
  if (!Number.isFinite(number)) return null;
  return `${number > 0 ? "+" : number < 0 ? "-" : ""}${Math.abs(number).toFixed(1)}%`;
}

function changeTone(value) {
  const number = Number(value);
  return number > 0 ? "gain" : number < 0 ? "loss" : "";
}

// The agent's own record for a figure, so the table and the findings share
// one numbered source; saved fixed-plan reports cite the financial facts.
function keyFigureSource(change, end, ids, financial, agentRecord) {
  if (agentRecord) {
    const found = agentRecord(`calc:${change.metric}:${end}`)
      || agentRecord.byFigure?.(change.metric, end);
    if (found) return [found];
  }
  return ids.map((id) => factRecord(id, financial?.evidence?.[id], change.metric));
}

function renderKeyFigures(changes, financial, citations, agentRecord = null) {
  const section = reportSection("Key figures", "Reported in 10-K filings; changes calculated by MALAMO");
  const table = element("table", "figures-table");
  const [first] = changes;
  const sameYears = changes.every((c) => c.earlier_end === first.earlier_end && c.later_end === first.later_end);
  const head = element("tr");
  const columns = ["Metric", sameYears ? `FY ${first.earlier_end.slice(0, 4)}` : "Earlier", sameYears ? `FY ${first.later_end.slice(0, 4)}` : "Later", "Change", "% change", ""];
  for (const label of columns) {
    const cell = element("th", label ? (label === "% change" ? "figure-percent" : "") : "figure-bar-cell", label);
    cell.scope = "col";
    if (!label) cell.append(element("span", "visually-hidden", "Comparison"));
    head.append(cell);
  }
  const thead = element("thead");
  thead.append(head);
  const body = element("tbody");
  let ratios = false;
  for (const change of changes) {
    const row = element("tr");
    const name = element("th", "", metricNames[change.metric] || change.metric);
    name.scope = "row";
    const sources = [
      ...keyFigureSource(change, change.earlier_end, change.earlier_evidence_ids, financial, agentRecord),
      ...keyFigureSource(change, change.later_end, change.later_evidence_ids, financial, agentRecord),
    ];
    appendCitations(name, sources.map((record) => citations.cite(record)));
    const earlier = element("td", "", amount(change.earlier_value, change.unit));
    earlier.title = amount(change.earlier_value, change.unit, { exact: true });
    const later = element("td", "", amount(change.later_value, change.unit));
    later.title = amount(change.later_value, change.unit, { exact: true });
    const diff = element("td", `figure-change ${changeTone(change.absolute_change)}`.trim(), amount(change.absolute_change, change.unit, { delta: true }));
    diff.title = amount(change.absolute_change, change.unit, { exact: true, delta: true });
    const relative = percentText(change.percent_change);
    const percent = element("td", `figure-change figure-percent ${relative ? changeTone(change.percent_change) : "figure-na"}`.trim(), relative || "—");
    if (relative) percent.title = `${change.percent_change}%`;
    else {
      percent.title = change.unit === "percent" ? "Ratios change in percentage points" : "Not meaningful from a zero or negative base";
      percent.setAttribute("aria-label", "Not applicable");
    }
    // Narrow screens show the percentage under the amount, in one column.
    if (relative) diff.append(element("span", `figure-change-stacked ${changeTone(change.percent_change)}`.trim(), relative));
    if (change.unit === "percent") ratios = true;
    const bars = element("td", "figure-bar-cell");
    const values = [Number(change.earlier_value), Number(change.later_value)];
    if (change.unit === "USD" && values.every((value) => Number.isFinite(value) && value >= 0) && Math.max(...values) > 0) {
      const top = Math.max(...values);
      const pair = element("div", "figure-bars");
      pair.setAttribute("aria-hidden", "true");
      values.forEach((value, index) => {
        const bar = element("span", `figure-bar ${index ? "later" : ""}`.trim());
        bar.style.width = `${Math.max(2, (value / top) * 100)}%`;
        pair.append(bar);
      });
      bars.append(pair);
    }
    row.append(name, earlier, later, diff, percent, bars);
    body.append(row);
  }
  table.append(thead, body);
  const wrap = element("div", "fact-table-wrap");
  wrap.append(table);
  section.append(wrap);
  const ends = [...new Set(changes.flatMap((c) => [c.earlier_end, c.later_end]))].sort().map(dateText);
  const caption = element("p", "figures-caption", `Fiscal years ended ${listText(ends)}.`);
  if (ratios) caption.append(" Margins change in percentage points (pp).");
  caption.append(element("span", "bar-note", " The lighter bar is the earlier year."));
  section.append(caption);
  return section;
}

function renderFollowUps(report) {
  const questions = report.agent?.follow_up_questions || [];
  if (!questions.length || !report.issuer) return null;
  const section = reportSection("Suggested follow-up questions", "Opens Research with the question filled in");
  const list = element("ul", "follow-up-list");
  for (const question of questions) {
    const item = element("li");
    item.append(action(question, () => beginFollowUp(report, question), "follow-up-question"));
    list.append(item);
  }
  section.append(list);
  return section;
}

function renderLimits(items) {
  const unique = [...new Set(items.filter(Boolean))];
  if (!unique.length) return null;
  const section = reportSection("What this report can’t tell you");
  const list = element("ul", "limits");
  for (const item of unique) list.append(element("li", "", item));
  section.append(list);
  return section;
}

function renderNotice(payload) {
  const { report } = payload;
  const stop = report.interruption;
  const coverage = answerCoverage(payload);
  if (report.agent ? coverage === "answered" && !stop : report.status === "complete" && !payload.research_fallback) return null;
  const failed = report.status === "failed";
  const notice = element("div", `notice ${failed ? "notice-failed" : ""}`.trim());
  let title = "Partly answered";
  let text = "Parts of the question are not supported by the evidence MALAMO found. They are marked below.";
  if (report.agent) {
    const parts = report.agent.parts.filter((part) => part.origin === "question");
    const open = parts.filter((part) => part.status !== "answered").length;
    text = open
      ? `${open} of ${parts.length} ${parts.length === 1 ? "part" : "parts"} of the question ${open === 1 ? "isn't" : "aren't"} supported by validated evidence. ${open === 1 ? "It's" : "They're"} marked in the answer below.`
      : "The evidence leaves some questions open. They're listed under What this report can't tell you.";
  }
  if (coverage === "none") {
    title = "No supported answer";
    text = "MALAMO did not find SEC evidence that supports an answer to this question, so this report has no findings."
      + (stop ? ` The run also stopped early: ${stop.reason}` : "")
      + (stop?.retryable ? " You can resume it when Gemini is available." : "");
  } else if (stop) {
    title = failed ? "This research could not finish" : "This investigation stopped early";
    text = `${stop.reason}${stop.retryable ? " You can resume it when Gemini is available." : ""}`;
  } else if (failed) {
    title = "Research unavailable";
    text = "MALAMO could not produce findings for this question.";
  } else if (report.status === "complete") {
    title = "Showing the filing evidence";
    text = payload.research_fallback;
  }
  notice.append(element("p", "notice-title", title), element("p", "", text));
  if (report.agent && stop?.recovery_id && stop.retryable) {
    notice.append(action("Resume investigation", () => resumeRun(stop.recovery_id), "button-secondary button-compact"));
  }
  return notice;
}

function disclosure(title, content) {
  const details = element("details", "disclosure");
  details.append(element("summary", "", title));
  const body = element("div", "disclosure-body");
  body.append(content);
  details.append(body);
  return details;
}

const runOutcomes = {
  answered: "Finished. Gemini completed its answer.",
  abstained: "Finished. Gemini found the evidence insufficient to answer.",
  invalid_final: "Stopped. No finding in Gemini's answer passed validation.",
  attempt_budget: "Stopped at the Gemini request limit.",
  deadline: "Stopped at the time limit.",
  context_limit: "Stopped at the context size limit.",
  model_error: "Stopped by a Gemini error.",
  invalid_scope: "Stopped. The question is outside the research scope.",
  configuration: "Stopped. The run could not be configured.",
};

function renderAgentSteps(agent, coverage) {
  const wrap = element("div");
  const usage = agent.usage;
  const summary = element("dl", "run-details");
  const rows = [
    ["Execution", runOutcomes[agent.stop_reason] || sentenceCase((agent.stop_reason || agent.phase).replaceAll("_", " "))],
    ["Answer coverage", coverageBadges[coverage]?.[0]],
    ["Gemini requests", `${usage.generation_attempts} of ${usage.generation_attempt_limit} allowed`
      + (usage.generation_attempts_unknown ? ` (${usage.generation_attempts_unknown} unknown)` : "")],
    ["Tool calls", `${usage.tool_invocations} of ${usage.tool_invocation_limit} allowed`],
    ["Time", `${(usage.time_used_ms / 1000).toFixed(1)} s of ${(usage.time_limit_ms / 1000).toFixed(0)} s`],
    ["Reported tokens", usage.input_tokens == null ? null
      : `${usage.input_tokens.toLocaleString("en-US")} in, ${(usage.output_tokens ?? 0).toLocaleString("en-US")} out, ${(usage.thinking_tokens ?? 0).toLocaleString("en-US")} thinking`],
    ["Model", agent.model],
    ["Run ID", agent.run_id],
  ];
  for (const [label, value] of rows) {
    if (value != null) summary.append(element("dt", "", label), element("dd", "", value));
  }
  const steps = element("ol", "run-steps");
  for (const step of agent.actions) {
    const row = element("li");
    const retrieval = { hybrid: "Keyword and semantic search.", keyword_fallback: "Keyword search only; semantic search was unavailable." }[step.retrieval] || "";
    const found = step.new_evidence_ids.length;
    row.append(
      element("strong", "", step.tool === "annual_financials" ? stepTitles.research : stepTitles.ask),
      element("p", "", step.purpose),
      element("p", "result-meta", `${sentenceCase(step.outcome)}. ${found} new ${found === 1 ? "item" : "items"} of evidence. ${retrieval}`.trim()),
    );
    steps.append(row);
  }
  wrap.append(summary);
  if (steps.childElementCount) wrap.append(steps);
  return wrap;
}

function renderMethod(payload, trace, validation) {
  const { report } = payload;
  const method = element("section", "method");
  method.append(
    element("h2", "", "How this report was built"),
    element("p", "", "The research steps, exact figures and SEC documents behind this report."),
  );
  let traceDetails = null;
  if (report.agent) method.append(disclosure("Research steps", renderAgentSteps(report.agent, answerCoverage(payload))));
  if (trace) {
    traceDetails = disclosure("Trace a reported figure", trace.section);
    method.append(traceDetails);
  }
  if (report.planning_trace && !report.agent) method.append(disclosure("Run details", renderRunDetails(report)));
  if (validation.length) {
    const list = element("ul", "limits");
    for (const note of validation) list.append(element("li", "", note));
    const wrap = element("div");
    wrap.append(element("p", "result-meta", "MALAMO removes any statement that its cited evidence does not support. Removed statements don't change the answer coverage unless a part of the question is left unanswered."), list);
    method.append(disclosure(`Statements removed during validation (${validation.length})`, wrap));
  }
  const sources = new Set((report.sources || []).map((source) => `${source.url} ${source.sha256}`));
  method.append(disclosure(`SEC documents retrieved (${sources.size})`, renderSources(report.sources)));
  return { method, traceDetails };
}

function renderLegacyAnswer(payload, citations, reports) {
  const { report } = payload;
  const ask = reports.find(([tool]) => tool === "ask")?.[1];
  const passages = new Map((ask?.passages || []).map((passage) => [passage.id, passage]));
  const claims = report.synthesis?.claims?.length ? report.synthesis.claims : ask?.claims || [];
  const explanations = report.metric_explanations || [];
  if (!claims.length && !explanations.length) return [];
  const section = reportSection("Answer");
  for (const claim of claims) {
    const item = element("div", "finding");
    item.append(element("p", "finding-kind", "Summary by Gemini"));
    const text = element("p", "finding-text", claim.text);
    const passage = passages.get(claim.passage_id ?? claim.evidence_id);
    const record = passage ? passageRecord(passage, ask.filing)
      : claim.url ? {
        key: `claim:${claim.url}:${claim.quote || claim.text}`,
        label: "Filing passage",
        sub: claim.period_end ? `10-K, fiscal year ended ${dateText(claim.period_end)}` : "SEC filing",
        text: claim.quote || "",
        links: [[claim.url, "Open in SEC filing"]],
      } : null;
    appendCitations(text, [citations.cite(record, claim.quote)]);
    item.append(text);
    section.append(item);
  }
  for (const explanation of explanations) {
    const item = element("div", "finding");
    item.append(element("p", "finding-kind", `Management’s explanation of ${(metricNames[explanation.metric] || explanation.metric).toLowerCase()}`));
    const quote = element("blockquote", "finding-quote", `“${normalizeText(explanation.quote)}”`);
    const passage = passages.get(explanation.passage_id);
    const record = passage ? passageRecord(passage, ask?.filing) : {
      key: `explanation:${explanation.url}:${explanation.quote}`,
      label: "Management discussion",
      sub: explanation.period_end ? `10-K, fiscal year ended ${dateText(explanation.period_end)}` : "SEC filing",
      text: explanation.quote,
      links: [[explanation.url, "Open in SEC filing"]],
    };
    appendCitations(quote, [citations.cite(record, explanation.quote)]);
    item.append(quote);
    section.append(item);
  }
  return [section];
}

function renderResult(payload, { saved = false, focus = false } = {}) {
  const { kind, report } = payload;
  const citations = createCitations();
  const reports = kind === "investigate" ? (report.results || []).map(({ tool, result }) => [tool, result]) : [[kind, report]];
  const financial = reports.find(([tool]) => tool === "research")?.[1];
  const trace = financial?.fiscal_years?.length ? renderTrace(financial) : null;
  let traceDetails = null;
  const openTrace = trace ? (metric, periodEnd) => {
    trace.selectFigure(metric, periodEnd);
    traceDetails.open = true;
    traceDetails.scrollIntoView({ block: "start" });
  } : null;

  const body = [];
  const agent = report.agent;
  const recordFor = agent ? agentRecords(agent) : null;
  if (recordFor) {
    const figures = new Map();
    for (const record of agent.evidence) {
      if (record.kind === "reported_fact" && record.metric && record.period_end) figures.set(`${record.metric}:${record.period_end}`, record.id);
    }
    recordFor.byFigure = (metric, end) => (figures.has(`${metric}:${end}`) ? recordFor(figures.get(`${metric}:${end}`)) : null);
  }
  const answer = agent ? renderAgentAnswer(agent, citations, recordFor) : null;
  if (answer) body.push(answer.answer);
  else body.push(...renderLegacyAnswer(payload, citations, reports));
  if (report.metric_changes?.length) body.push(renderKeyFigures(report.metric_changes, financial, citations, recordFor));
  if (answer?.findings) body.push(answer.findings);
  for (const [tool, item] of reports) {
    if (tool === "research" && !report.metric_changes?.length && item.fiscal_years?.length) {
      const section = reportSection(kind === "research" ? "Annual financials" : "Annual figures");
      section.append(renderFinancial(item, openTrace));
      body.push(section);
    } else if (tool === "research" && item.fiscal_years?.length > 2) {
      const section = reportSection("Annual trend");
      section.append(renderAnnualTrend(item.fiscal_years));
      body.push(section);
    } else if (tool === "ask" && !agent && !(report.synthesis?.claims?.length || item.claims?.length) && item.passages?.length) {
      const section = reportSection("Relevant filing passages", item.filing ? `${item.filing.form} filed ${dateText(item.filing.filed_on)}` : "");
      for (const passage of item.passages) section.append(renderPassage(passage));
      body.push(section);
    } else if (tool === "compare") {
      const section = reportSection("How the filings differ");
      section.append(renderComparison(item));
      body.push(section);
    }
  }

  const notes = new Set(report.notes || []);
  for (const [, item] of reports) for (const note of item.notes || []) notes.add(note);
  const validation = [...notes].filter((note) => REMOVED_NOTE.test(note));
  const general = [...notes].filter((note) => !REMOVED_NOTE.test(note) && !(agent && UNRESOLVED_NOTE.test(note)));
  const limits = renderLimits([...(agent?.unknowns || []), ...(agent?.limitations || []), ...general]);
  if (limits) body.push(limits);
  const followUps = renderFollowUps(report);
  if (followUps) body.push(followUps);
  if (!body.length) body.push(element("p", "empty-answer", "This run did not return findings."));

  const built = renderMethod(payload, trace, validation);
  traceDetails = built.traceDetails;
  const evidence = renderEvidencePanel(citations);
  const header = renderReportHeader(payload, saved, citations, evidence);
  const main = element("article", "report-main");
  main.setAttribute("aria-labelledby", "report-question");
  const notice = renderNotice(payload);
  main.append(header, ...(notice ? [notice] : []), ...body, built.method);
  const layout = element("div", "report-layout");
  layout.append(main, evidence.panel);
  ui["result-content"].replaceChildren(layout, evidence.scrim);
  setStage("report");
  state.current = payload;
  markRecent();
  window.scrollTo({ top: 0 });
  if (focus) header.querySelector(".report-question").focus({ preventScroll: true });
}

function renderReportHeader(payload, saved, citations, evidence) {
  const { kind, report } = payload;
  const header = element("header", "report-header");
  const company = element("p", "report-company");
  const name = report.issuer?.name ? displayName(report.issuer.name) : report.ticker || report.company_query || "Research report";
  company.append(element("span", "", name));
  if (report.issuer?.ticker) company.append(element("span", "issuer-ticker", report.issuer.ticker));
  const [label, tone] = coverageBadges[answerCoverage(payload)];
  company.append(element("span", `status-badge ${tone}`, label));
  if (report.interruption) company.append(element("span", "status-badge status-partial", "Interrupted"));
  const question = element("h1", "report-question", report.question || (kind === "research" ? "Annual financial brief" : workflows[kind]));
  question.id = "report-question";
  question.tabIndex = -1;
  const facts = element("p", "report-facts");
  facts.append(element("span", "", workflows[kind]));
  if (report.as_of) facts.append(element("span", "", `Filings through ${dateText(report.as_of)}`));
  if (report.mode === "offline") facts.append(element("span", "", "Offline snapshot"));
  header.append(company, question, facts);
  const earlier = report.agent?.earlier_research?.question;
  if (earlier) {
    const context = element("p", "report-follow-up", "Follow-up to ");
    context.append(element("q", "", earlier));
    header.append(context);
  }
  const actions = resultActions(payload, saved);
  if (citations.records.length) {
    const open = element("button", "button button-quiet evidence-open", `Sources (${citations.records.length})`);
    open.type = "button";
    open.setAttribute("aria-controls", "evidence-panel");
    open.addEventListener("click", () => evidence.openList(open));
    actions.insertBefore(open, actions.querySelector(".menu"));
  }
  header.append(actions);
  if (payload.save_error) header.append(element("p", "result-meta", payload.save_error));
  return header;
}

async function openReport(reportId, { feedback = null, button = null } = {}) {
  if (state.busy) {
    const message = "Wait for the current investigation to finish.";
    if (feedback) feedback.textContent = message;
    else announce(message);
    return;
  }
  if (button) button.disabled = true;
  try {
    const payload = await fetchJSON(`/api/reports/${encodeURIComponent(reportId)}`);
    switchView("research");
    renderResult(payload, { saved: true, focus: true });
    announce("Saved report opened.");
  } catch (error) {
    if (feedback) feedback.textContent = failure(error);
    else announce(failure(error));
  } finally {
    if (button) button.disabled = false;
  }
}

function markRecent() {
  const current = state.view === "research" ? state.current?.report_id : null;
  for (const link of ui["recent-reports"].querySelectorAll(".recent-link")) {
    link.setAttribute("aria-current", String(Boolean(current) && link.dataset.reportId === current));
  }
}

async function loadRecent() {
  let entries;
  try {
    entries = await fetchJSON("/api/reports");
  } catch {
    return;
  }
  const recent = entries.slice(0, 6);
  ui["recent-reports"].closest(".sidebar-recent").hidden = !recent.length;
  ui["recent-reports"].replaceChildren(...recent.map((entry) => {
    const item = element("li");
    const link = element("button", "recent-link");
    link.type = "button";
    link.dataset.reportId = entry.report_id;
    link.title = entry.question || workflows[entry.kind];
    link.append(element("span", "recent-company", entry.company), element("span", "recent-question", entry.question || workflows[entry.kind]));
    link.addEventListener("click", () => void openReport(entry.report_id));
    item.append(link);
    return item;
  }));
  markRecent();
}

async function showLibrary() {
  switchView("library");
  const currentLoad = ++state.libraryLoad;
  ui["saved-list"].replaceChildren(element("p", "empty-state", "Loading saved reports…"));
  try {
    const entries = await fetchJSON("/api/reports");
    if (state.view !== "library" || state.libraryLoad !== currentLoad) return;
    if (!entries.length) {
      ui["saved-list"].replaceChildren(element("p", "card empty-state", "Reports you save appear here. Run an investigation to create your first one."));
      return;
    }
    const rows = document.createDocumentFragment();
    for (const entry of entries) {
      const row = element("article", "library-row");
      const copy = element("div", "library-copy");
      const feedback = element("p", "library-meta");
      feedback.setAttribute("role", "status");
      copy.append(
        element("h2", "section-title", `${entry.company}, ${workflows[entry.kind].toLowerCase()}`),
        element("p", "library-meta", `Saved ${dateText(entry.saved_at)}`),
      );
      if (entry.question) copy.append(element("p", "question-summary", entry.question));
      copy.append(feedback);
      const open = action("Open report", () => void openReport(entry.report_id, { feedback, button: open }), "button-secondary button-compact");
      row.append(copy, open);
      rows.append(row);
    }
    ui["saved-list"].replaceChildren(rows);
  } catch (error) {
    if (state.view === "library" && state.libraryLoad === currentLoad) {
      const notice = element("p", "card empty-state state-error", failure(error));
      notice.setAttribute("role", "alert");
      ui["saved-list"].replaceChildren(notice);
    }
  }
}

function metricCard(label, value, context, { tone = "", fraction = null, trace = null } = {}) {
  const card = element("div", "metric-card");
  const figure = element(trace ? "button" : "p", `metric-value ${tone}`.trim(), value);
  if (trace) {
    figure.type = "button";
    figure.classList.add("metric-trace");
    figure.setAttribute("aria-label", `Trace ${label.toLowerCase()} for ${context}, ${value}`);
    figure.title = "View the exact figure and its SEC evidence";
    figure.addEventListener("click", trace);
  }
  card.append(
    element("p", "metric-label", label),
    figure,
    element("p", "metric-period", context),
  );
  if (fraction !== null) {
    const scale = element("div", "figure-scale");
    const track = element("div", "figure-track");
    const fill = element("span", "figure-fill");
    fill.style.width = `${fraction * 100}%`;
    scale.setAttribute("aria-hidden", "true");
    track.append(fill);
    scale.append(track);
    card.append(scale);
  }
  return card;
}

function changeSources(change, financial) {
  const filings = new Map();
  for (const id of [...change.earlier_evidence_ids, ...change.later_evidence_ids]) {
    const fact = financial?.evidence?.[id];
    if (!fact) continue;
    const url = fact.statement_url || fact.filing.url;
    if (!filings.has(url)) filings.set(url, new Set());
    filings.get(url).add(dateText(fact.period_end));
  }
  return [...filings].map(([url, dates]) => [
    url, `10-K ${dates.size === 1 ? "figure" : "figures"} for ${[...dates].join(" and ")}`,
  ]);
}

function renderChanges(changes, financial, openTrace) {
  const section = element("div", "result-card");
  section.append(element("h3", "section-title", "Changes in financial figures"));
  for (const change of changes) {
    const name = metricNames[change.metric] || change.metric;
    const periods = [
      [change.earlier_end, change.earlier_value, change.earlier_evidence_ids],
      [change.later_end, change.later_value, change.later_evidence_ids],
    ];
    const values = periods.map(([, value]) => Number(value));
    const upper = Math.max(...values);
    const fractions = upper > 0 && values.every((value) => value >= 0 && Number.isFinite(value))
      ? values.map((value) => value / upper)
      : [null, null];
    const grid = element("div", "metric-grid change-grid");
    for (const [index, [end, value, evidence]] of periods.entries()) {
      grid.append(metricCard(name, amount(value, change.unit), `FY ended ${dateText(end)}`, {
        fraction: fractions[index],
        trace: openTrace && evidence.length ? () => openTrace(change.metric, end) : null,
      }));
    }
    const delta = Number(change.absolute_change);
    grid.append(metricCard(
      "Year-over-year change",
      amount(change.absolute_change, change.unit, { delta: true }),
      `${change.earlier_end.slice(0, 4)} → ${change.later_end.slice(0, 4)}`,
      { tone: delta > 0 ? "gain" : delta < 0 ? "loss" : "" },
    ));
    section.append(grid);
    appendLinks(section, changeSources(change, financial));
  }
  return section;
}

function renderAnnualTrend(years) {
  const region = element("section", "annual-trend");
  const heading = element("div", "trend-heading");
  const label = element("label", "trend-picker");
  label.append(element("span", "", "Trend metric"));
  const picker = element("select");
  for (const key of trendMetrics) {
    picker.append(new Option(metricNames[key], key));
  }
  label.append(picker);
  heading.append(element("h4", "", "Annual trend"), label);
  const chart = element("ol", "trend-series");
  chart.setAttribute("aria-live", "polite");
  region.append(heading, chart);

  function updateTrend() {
    const metrics = years.map((year) => year.metrics[picker.value]);
    const values = metrics.map((metric) =>
      metric?.value == null ? null : Number(metric.value));
    const numeric = values.filter(Number.isFinite);
    const min = Math.min(0, ...numeric);
    const max = Math.max(0, ...numeric);
    const range = max - min || 1;
    const scale = (value) => (value - min) / range * 100;
    chart.setAttribute("aria-label", `${metricNames[picker.value]} by fiscal year`);
    chart.replaceChildren(...years.map((year, index) => {
      const row = element("li", "trend-row");
      const track = element("span", "trend-track");
      track.setAttribute("aria-hidden", "true");
      track.style.setProperty("--zero", `${scale(0)}%`);
      const value = values[index];
      if (Number.isFinite(value)) {
        const bar = element("span", value < 0 ? "trend-bar trend-negative" : "trend-bar");
        bar.style.insetInlineStart = `${scale(Math.min(value, 0))}%`;
        bar.style.width = `${Math.abs(value) / range * 100}%`;
        track.append(bar);
      }
      const metric = metrics[index];
      const figure = element("strong", "trend-amount", amount(metric?.value, metric?.unit));
      figure.title = amount(metric?.value, metric?.unit, { exact: true });
      row.append(element("span", "trend-date", dateText(year.end)), track, figure);
      return row;
    }));
  }

  picker.addEventListener("change", updateTrend);
  updateTrend();
  return region;
}

function renderFinancial(report, openTrace) {
  const section = element("div", "result-card");
  const years = report.fiscal_years || [];
  if (!years.length) {
    section.append(element("p", "empty-state", "No financial figures were available for this run."));
    return section;
  }
  const latest = years.at(-1);
  const highlights = element("div", "metric-grid");
  for (const key of trendMetrics) {
    const metric = latest.metrics[key];
    highlights.append(metricCard(
      metricNames[key], amount(metric?.value, metric?.unit), `FY ended ${dateText(latest.end)}`,
      { trace: openTrace && metric?.value != null && metric.evidence_ids.length
        ? () => openTrace(key, latest.end) : null },
    ));
  }
  section.append(highlights);
  section.append(renderAnnualTrend(years));
  const wrapper = element("div", "fact-table-wrap");
  const table = element("table", "fact-table");
  const head = element("thead");
  const dates = element("tr");
  for (const label of ["Metric", ...years.map((year) => dateText(year.end))]) {
    const header = element("th", "", label);
    header.scope = "col";
    dates.append(header);
  }
  head.append(dates);
  const rows = element("tbody");
  const filings = new Map();
  for (const [key, label] of Object.entries(metricNames)) {
    if (!years.some((year) => year.metrics[key])) continue;
    const row = element("tr");
    const header = element("th", "", label);
    header.scope = "row";
    row.append(header);
    for (const year of years) {
      const metric = year.metrics[key];
      row.append(element("td", "", amount(metric?.value, metric?.unit)));
      for (const id of metric?.evidence_ids || []) {
        const filing = report.evidence[id]?.filing;
        if (filing) filings.set(filing.url, `${filing.form} filed ${dateText(filing.filed_on)}`);
      }
    }
    rows.append(row);
  }
  table.append(head, rows);
  wrapper.append(table);
  section.append(wrapper);
  appendLinks(section, filings);
  return section;
}

function renderPassage(passage) {
  const quote = element("div", "excerpt");
  quote.append(
    element("h4", "section-title", sectionNames[passage.section] || "Filing excerpt"),
    element("blockquote", "", filingQuote(passage.text)),
  );
  appendLinks(quote, [[passage.url, "Read in SEC filing"]]);
  return quote;
}

function renderFilingAnswer(report) {
  const section = element("div", "result-card");
  if (report.claims?.length) {
    section.append(element("h3", "section-title", "Gemini summary"));
    const summary = element("ul", "report-content");
    for (const claim of report.claims) {
      const row = element("li", "", claim.text);
      const source = report.passages.find((passage) => passage.id === claim.evidence_id);
      if (source) appendLinks(row, [[source.url, "Read supporting passage"]]);
      summary.append(row);
    }
    section.append(summary);
  }
  if (report.passages?.length) {
    section.append(element("h3", "section-title", "SEC filing excerpts"));
    for (const passage of report.passages) section.append(renderPassage(passage));
  } else if (report.filing) {
    section.append(element("h3", "section-title", "Selected filing"));
  }
  if (report.filing) {
    appendLinks(section, [[report.filing.url, `${report.filing.form} filed ${dateText(report.filing.filed_on)}`]]);
  }
  return section;
}

function renderComparison(report) {
  const section = element("div", "result-card comparison-card");
  if (!report.filings?.length) {
    section.append(element("p", "empty-state", "No comparable filings were available."));
    return section;
  }

  const columns = element("div", "comparison-grid");
  const byPassage = new Map();
  for (const { filing, note, passages } of report.filings) {
    const column = element("article", "comparison-filing");
    column.append(element("h4", "comparison-period", `Fiscal year ended ${dateText(filing.period_end)}`));
    appendLinks(column, [[filing.url, `${filing.form} filed ${dateText(filing.filed_on)}`]]);
    if (note) column.append(element("p", "result-meta", note));
    for (const passage of passages) {
      byPassage.set(passage.id, passage);
      column.append(renderPassage(passage));
    }
    columns.append(column);
  }
  section.append(columns);

  if (report.matches?.length) {
    const matches = element("details", "comparison-matches");
    matches.append(element("summary", "", `Wording matches (${report.matches.length})`));
    for (const match of report.matches) {
      const pair = element("div", "excerpt");
      pair.append(element("h4", "section-title", match.kind === "repeated" ? "Wording in both filings" : "Similar disclosures"));
      const excerpts = element("div", "comparison-grid");
      for (const [id, label, quote] of [
        [match.earlier_id, "Earlier filing", match.earlier_text],
        [match.later_id, "Later filing", match.later_text],
      ]) {
        const excerpt = element("div");
        excerpt.append(element("blockquote", "", quote));
        appendLinks(excerpt, [[byPassage.get(id)?.url, label]]);
        excerpts.append(excerpt);
      }
      pair.append(excerpts);
      matches.append(pair);
    }
    section.append(matches);
  }
  return section;
}

function renderTrace(report) {
  const section = element("div", "result-card");
  const controls = element("div", "trace-controls");
  const yearLabel = element("label", "", "Fiscal year ended");
  const yearPicker = element("select");
  yearLabel.append(yearPicker);
  const metricLabel = element("label", "", "Metric");
  const metricPicker = element("select");
  metricLabel.append(metricPicker);
  const years = [...report.fiscal_years].reverse();
  for (const year of years) yearPicker.append(new Option(dateText(year.end), year.end));
  controls.append(yearLabel, metricLabel);
  const output = element("div", "report-content");
  section.append(controls, output);

  function updateFacts() {
    const metrics = years.find((year) => year.end === yearPicker.value)?.metrics;
    const metric = metrics?.[metricPicker.value];
    if (!metric) {
      output.replaceChildren(element("p", "empty-state", "No stored figure matches this selection."));
      return;
    }
    const facts = document.createDocumentFragment();
    facts.append(element("p", "metric-value", amount(metric.value, metric.unit, { exact: true })));
    if (metric.formula) {
      const formula = element("p", "result-meta", "Formula ");
      formula.append(element("code", "", metric.formula));
      facts.append(formula);
    }
    if (metric.note) facts.append(element("p", "result-meta", metric.note));
    for (const [label, ids] of [
      ["Supporting fact", metric.evidence_ids],
      ["Alternative fact", metric.alternative_evidence_ids],
    ]) {
      for (const id of ids || []) {
        const fact = report.evidence[id];
        if (!fact) continue;
        const card = element("div", "excerpt");
        card.append(
          element("h4", "section-title", label),
          element("p", "", amount(fact.original_value, fact.unit, { exact: true })),
          element("p", "result-meta", `${fact.concept} · ${fact.period_start} to ${fact.period_end}`),
        );
        if (String(fact.original_value) !== String(fact.normalized_value)) {
          card.append(element("p", "result-meta", `Normalized figure ${amount(fact.normalized_value, fact.unit, { exact: true })}`));
        }
        appendLinks(card, [[fact.statement_url || fact.filing.url, `${fact.filing.form} filed ${dateText(fact.filing.filed_on)}`], [fact.source.url, "Raw SEC data"]]);
        facts.append(card);
      }
    }
    output.replaceChildren(facts);
  }

  function updateMetrics(preferred = metricPicker.value) {
    const metrics = years.find((year) => year.end === yearPicker.value)?.metrics || {};
    metricPicker.replaceChildren(...Object.keys(metrics).map((key) => new Option(metricNames[key] || key, key)));
    if (Object.hasOwn(metrics, preferred)) metricPicker.value = preferred;
    updateFacts();
  }
  yearPicker.addEventListener("change", () => updateMetrics());
  metricPicker.addEventListener("change", updateFacts);
  updateMetrics();
  return {
    section,
    selectFigure(metric, periodEnd) {
      yearPicker.value = periodEnd;
      updateMetrics(metric);
    },
  };
}

function sourceTitle(url) {
  if (/company_tickers\.json$/i.test(url)) return "SEC company ticker index";
  if (/\/submissions\/CIK/i.test(url)) return "Issuer submissions";
  if (/\/companyfacts\/CIK/i.test(url)) return "Company Facts";
  return "SEC filing";
}

function renderSources(sources) {
  const section = element("div", "result-card");
  const list = element("ul", "source-list");
  const shown = new Set();
  for (const source of sources || []) {
    const version = `${source.url} ${source.sha256}`;
    if (shown.has(version)) continue;
    shown.add(version);
    const row = element("li", "excerpt");
    const link = secLink(source.url, sourceTitle(source.url));
    row.append(link || element("strong", "", sourceTitle(source.url)));
    row.append(element("p", "result-meta", `Retrieved ${dateText(source.retrieved_at)}`));
    if (source.sha256) {
      const details = element("details");
      details.append(element("summary", "", "SHA-256 checksum"), element("code", "", source.sha256));
      row.append(details);
    }
    list.append(row);
  }
  section.append(list.childElementCount ? list : element("p", "empty-state", "This run did not retrieve source documents."));
  return section;
}

function renderRunDetails(report) {
  const trace = report.planning_trace;
  const usage = report.planning_usage;
  const section = element("div", "result-card");
  const summary = element("dl", "run-details");
  const planner = { rules: "Local rules", gemini: "Gemini", fallback: "Local fallback", provided: "Provided plan", interrupted: "Interrupted" };
  const cost = (value) => value == null
    ? "Unavailable"
    : Number(value).toLocaleString("en-US", {
      style: "currency", currency: "USD", maximumFractionDigits: 7,
    });
  const rows = [
    ["Planner", planner[trace.outcome]],
    ["Planning time", `${trace.elapsed_ms.toLocaleString("en-US")} ms`],
    ["Model requested", trace.requested_model],
    ["Planning requests", trace.attempted ? "1" : "0"],
    ["Reported tokens", usage?.total_tokens?.toLocaleString("en-US")],
    ["Estimated planning cost", cost(trace.estimated_cost_usd)],
  ];
  if (report.synthesis) {
    const synthesis = report.synthesis;
    rows.push(
      ["Summary", synthesis.outcome === "written" ? "Accepted"
        : synthesis.outcome === "written_with_gaps" ? "Partial summary" : "Showing filing evidence"],
      ["Summary requests", synthesis.request_attempts],
      ["Summary time", `${synthesis.elapsed_ms.toLocaleString("en-US")} ms`],
      ["Reported summary tokens", synthesis.usage?.total_tokens?.toLocaleString("en-US")],
      [synthesis.request_attempts > 1 ? "Estimated cost for reported summary tokens" : "Estimated summary cost",
        cost(synthesis.estimated_cost_usd)],
    );
  }
  for (const [label, value] of rows) {
    if (value == null) continue;
    summary.append(element("dt", "", label), element("dd", "", value));
  }
  section.append(summary);
  if (trace.fallback_reason) {
    section.append(element("p", "run-fallback", trace.fallback_reason));
  }
  const steps = element("ol", "run-steps");
  for (const step of report.results) {
    const row = element("li");
    const detail = `${step.result.status[0].toUpperCase()}${step.result.status.slice(1)}`
      + (step.elapsed_ms == null ? "" : ` · ${step.elapsed_ms.toLocaleString("en-US")} ms`);
    row.append(element("strong", "", toolNames[step.tool]), element("p", "result-meta", detail));
    steps.append(row);
  }
  if (steps.childElementCount) section.append(steps);
  return section;
}

ui["nav-research"].addEventListener("click", () => switchView("research"));
ui["new-research"].addEventListener("click", startNewResearch);
ui["follow-up-clear"].addEventListener("click", () => {
  clearFollowUp();
  ui.question.focus();
});
document.querySelector(".brand").addEventListener("click", (event) => {
  event.preventDefault();
  startNewResearch();
});
ui["theme-switch"].addEventListener("click", (event) => {
  const button = event.target.closest("[data-theme-choice]");
  if (button) chooseTheme(button.dataset.themeChoice);
});
ui["theme-switch"].addEventListener("keydown", (event) => {
  // A radio group: arrow keys move and select, as in a native one.
  const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
  if (!step) return;
  event.preventDefault();
  const buttons = [...ui["theme-switch"].querySelectorAll("[data-theme-choice]")];
  const index = buttons.findIndex((button) => button.dataset.themeChoice === themeChoice());
  const next = buttons[(index + step + buttons.length) % buttons.length];
  chooseTheme(next.dataset.themeChoice);
  next.focus();
});
// Another tab changed the appearance.
addEventListener("storage", (event) => {
  if (event.key === THEME_KEY || event.key === null) {
    const value = event.key ? event.newValue : null;
    applyTheme(value === "light" || value === "dark" ? value : "system");
  }
});
document.addEventListener("click", (event) => {
  // The path still holds elements a click handler has just replaced.
  const path = event.composedPath();
  for (const open of document.querySelectorAll("details.menu[open], details.research-options[open]")) {
    if (!path.includes(open)) open.open = false;
  }
  if (ui["sidebar-chats"].dataset.open === "true" && !path.includes(ui["sidebar-chats"]) && !path.includes(ui["chat-history-toggle"])) {
    closeChatDrawer();
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  for (const open of document.querySelectorAll("details.menu[open], details.research-options[open]")) {
    open.open = false;
    open.querySelector("summary").focus();
  }
});
ui.question.addEventListener("input", () => { if (state.starter && ui.question.value !== state.starter.question) state.starter = null; });
ui["nav-assistant"].addEventListener("click", () => {
  switchView("assistant");
  ui["assistant-question"].focus();
});
ui["nav-library"].addEventListener("click", () => { void showLibrary(); });
ui["new-chat"].addEventListener("click", () => {
  switchView("assistant");
  newChat();
});
ui["chat-history-toggle"].addEventListener("click", () => {
  const open = ui["sidebar-chats"].dataset.open !== "true";
  ui["sidebar-chats"].dataset.open = String(open);
  ui["chat-history-toggle"].setAttribute("aria-expanded", String(open));
  if (open) (ui["chat-list"].querySelector("[aria-current=\"true\"]") || ui["new-chat"]).focus();
});
ui["company-tool"].addEventListener("click", () => toggleCompanyPanel());
ui["assistant-company-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  const query = ui["assistant-company"].value;
  ui["assistant-company"].value = "";
  void sendChatMessage(query, "company_search");
});
ui["assistant-browse-companies"].addEventListener("click", () => {
  void sendChatMessage("Browse companies", "company_more", { restart_browse: true });
});
ui["assistant-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  void sendChatMessage(ui["assistant-question"].value);
});
ui["assistant-question"].addEventListener("input", resizeComposer);
ui["assistant-question"].addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    void sendChatMessage(ui["assistant-question"].value);
  }
});
ui["assistant-view"].addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !ui["company-panel"].hidden) {
    toggleCompanyPanel(false);
    ui["company-tool"].focus();
  }
});
ui["sidebar-chats"].addEventListener("keydown", (event) => {
  if (event.key === "Escape" && ui["sidebar-chats"].dataset.open === "true") {
    closeChatDrawer();
    ui["chat-history-toggle"].focus();
  }
});
for (const button of ui["assistant-prompts"].querySelectorAll("[data-assistant-action]")) {
  button.addEventListener("click", () => void sendChatMessage(button.textContent, button.dataset.assistantAction));
}
ui["research-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  void runResearch();
});
ui.workflow.addEventListener("change", () => {
  if (ui.workflow.value !== "investigate") state.followUp = null;
  syncForm();
});
ui.source.addEventListener("change", () => {
  state.sourceChanged = true;
  syncForm(true);
  if (issuerPicker.selected) void checkIssuer();
});
ui.gemini.addEventListener("change", () => { state.useGemini = ui.gemini.checked; });
document.querySelectorAll("[data-example]").forEach((button) => {
  button.addEventListener("click", () => runExample(button.dataset.example));
});

renderStarters();
renderChatStarters();
syncThemeSwitch();
switchView(recall(VIEW_KEY) === "assistant" ? "assistant" : "research");
setStage("compose");
syncForm();
renderChat();
void loadRecent();
void loadChats().then(() => {
  const saved = recall(CHAT_KEY);
  if (saved && chat.list.some((entry) => entry.id === saved)) void openChat(saved, { focus: false });
});
function renderGuestNote() {
  const minutes = state.config?.session?.idle_minutes;
  if (minutes) {
    ui["guest-text"].textContent = `Your chats and reports are temporary. They're deleted when you close this tab or stay inactive for ${minutes} minutes. Download reports you want to keep.`;
  }
  const notice = tabStorage(SESSION_NOTICE_KEY);
  if (notice) {
    tabStorage(SESSION_NOTICE_KEY, null);
    ui["guest-alert"].textContent = notice === "ended"
      ? "Session ended. This is a new, empty workspace."
      : "Your previous guest session expired. This is a new, empty workspace.";
    ui["guest-alert"].hidden = false;
  }
}

function confirmEndSession(actions, trigger) {
  const prompt = element("p", "guest-confirm", "Delete this session's chats and reports?");
  const end = action("End session", async () => {
    end.disabled = true;
    try {
      await checkResponse(await apiFetch("/api/session", { method: "DELETE" }));
      restartSession("ended");
    } catch (error) {
      prompt.textContent = failure(error);
      end.disabled = false;
    }
  }, "guest-end guest-end-confirm");
  const cancel = action("Cancel", () => {
    actions.replaceChildren(trigger);
    trigger.focus();
  }, "guest-end");
  actions.replaceChildren(prompt, end, cancel);
  cancel.focus();
}

ui["end-session"].addEventListener("click", () => confirmEndSession(ui["guest-actions"], ui["end-session"]));
ui["library-end-session"].addEventListener("click", () => confirmEndSession(ui["library-guest-actions"], ui["library-end-session"]));
renderGuestNote();

void fetchJSON("/api/config").then((config) => {
  state.config = config;
  renderGuestNote();
  showSnapshotExamples(config.snapshot_tickers ?? []);
  if (!state.busy && !state.sourceChanged) {
    ui.source.value = "live";
    syncForm(true);
  } else {
    syncForm();
  }
  if (!liveReady()) showError(`Live research is not configured. ${syncConnection()}`);
}).catch((error) => {
  showError(failure(error));
  showChatStatus(failure(error));
});
