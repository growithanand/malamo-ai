const byId = (id) => document.getElementById(id);
const ui = Object.fromEntries([
  "nav-assistant", "nav-research", "nav-library", "research-view", "library-view", "saved-list",
  "assistant-view", "assistant-start", "assistant-context", "assistant-prompts", "assistant-messages",
  "assistant-form", "assistant-question",
  "assistant-submit", "assistant-status", "assistant-library", "assistant-example",
  "assistant-companies", "assistant-company-form", "assistant-company", "assistant-lookup-mode",
  "assistant-lookup-option", "assistant-company-submit", "assistant-example-companies", "assistant-browse-companies",
  "research-form", "workflow", "company", "question", "question-field", "source",
  "cutoff", "gemini", "gemini-field", "gemini-note", "run-button", "activity", "form-error",
  "result", "result-content", "config-note", "announcement", "composer-heading",
  "composer", "evidence-preview", "research-heading", "view-label",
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
  reviewing: "Reviewing answer",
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
    label: "Try Microsoft example",
    workflow: "investigate",
    company: "MSFT",
    question: "How did Microsoft's operating cash flow change, and what did management report about it?",
  },
  apple: {
    label: "Try Apple",
    workflow: "investigate",
    company: "AAPL",
    question: "What does Apple disclose about component supply risks?",
  },
  homeDepot: {
    label: "Try Home Depot example",
    workflow: "investigate",
    company: "HD",
    question: "How did Home Depot's operating cash flow change, and what did management say drove the change?",
  },
  unionPacific: {
    label: "Try Union Pacific",
    workflow: "ask",
    company: "UNP",
    question: "How does Union Pacific define free cash flow in its latest 10-K?",
  },
};
const state = { config: null, busy: false, view: "assistant", followUp: null, exploreDraft: null, libraryLoad: 0, useGemini: true, sourceChanged: false };
const assistant = { context: { kind: "unscoped" }, questions: [], history: [], topics: [], browse: null, performanceMeasure: null, busy: false };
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

async function checkResponse(response) {
  if (response.ok) return response;
  const payload = await response.json().catch(() => null);
  throw new Error(payload?.message || `Request failed (${response.status}).`);
}

async function fetchJSON(url, options) {
  const response = await checkResponse(await fetch(url, options));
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
  ui["view-label"].textContent = { assistant: "Explore", research: "Research workspace", library: "Report library" }[view];
  if (view !== "library") state.libraryLoad++;
  syncConnection();
}

function syncAssistant() {
  const scoped = assistant.context.kind !== "unscoped";
  ui["assistant-start"].hidden = scoped;
  ui["assistant-context"].hidden = !scoped;
  ui["assistant-prompts"].hidden = assistant.context.kind !== "report";
  // The workspace chooses its data source: Live SEC when configured.
  ui["assistant-lookup-option"].hidden = true;
  ui["assistant-submit"].disabled = assistant.busy;
  ui["assistant-submit"].textContent = assistant.busy ? "Working…" : "Ask Assistant";
  ui["assistant-company-submit"].disabled = assistant.busy;
  ui["assistant-form"].setAttribute("aria-busy", String(assistant.busy));
  for (const button of ui["assistant-view"].querySelectorAll("[data-assistant-action], [data-learn-prompt], [data-company-example]")) {
    button.disabled = assistant.busy;
  }
  syncConnection();
}

function setAssistantContext(context, payload = null) {
  const previous = assistant.context;
  const next = context.kind === "report" ? { kind: "report", report_id: context.report_id }
    : context.kind === "company" ? { kind: "company", ticker: context.ticker, mode: context.mode, as_of: context.as_of }
    : { kind: "unscoped" };
  if (JSON.stringify(previous) !== JSON.stringify(next)) {
    assistant.context = next;
    assistant.questions = [];
    assistant.history = [];
    ui["assistant-status"].hidden = true;
  }
  ui["assistant-context"].replaceChildren();
  if (context.kind !== "unscoped") {
    const company = context.issuer?.name || payload?.report.ticker || payload?.report.company_query || "Saved research";
    const identity = element("div", "assistant-context-copy");
    const mode = context.mode === "live" ? "Live SEC" : "Offline snapshot";
    identity.append(
      element("h2", "section-title", company),
      element("p", "result-meta", `${mode} · Filings through ${dateText(context.as_of)}`),
    );
    if (context.question) identity.append(element("p", "question-summary", context.question));
    const actions = element("div", "assistant-actions");
    if (payload) {
      actions.append(
        action("Open report", () => {
          switchView("research");
          renderReportActivity(payload);
          renderResult(payload, { saved: true, focus: true });
        }, "button-secondary button-compact"),
      );
    }
    actions.append(action("Clear context", () => openAssistant(), "button-quiet button-compact"));
    ui["assistant-context"].append(identity, actions);
  }
  syncAssistant();
}

function openAssistant(payload = null, navigate = true) {
  const context = payload?.report_id
    ? { ...payload.report, kind: "report", report_id: payload.report_id }
    : { kind: "unscoped" };
  setAssistantContext(context, payload);
  if (navigate) {
    switchView("assistant");
    ui["assistant-question"].focus();
  }
}

function renderAssistantEvidence(item, quote = item.text) {
  const card = element("details", "assistant-source");
  card.append(element("summary", "", item.label));
  if (quote) card.append(element(item.kind === "filing" ? "blockquote" : "p", "", quote));
  appendLinks(card, item.sources.map(({ url, label }) => [url, label]), item.kind === "education");
  return card;
}

function renderAssistantAnswer(answer) {
  const item = element("article", "assistant-turn assistant-reply");
  item.append(element("h3", "assistant-speaker", "MALAMO"));
  const { context } = answer;
  if (context.issuer) {
    item.append(element("p", "result-meta", `${context.issuer.ticker} · Filings through ${dateText(context.as_of)}`));
  }
  if (answer.response_mode === "error") {
    item.append(element("p", "assistant-notice", answer.failure_kind === "provider" ? "Gemini service error" : "Answer verification failed"));
  }
  if (answer.message) item.append(element("p", "", answer.message));
  if (answer.general_explanation) {
    const section = element("div", "assistant-claim");
    section.append(
      element("h4", "assistant-speaker", "Gemini explanation · general knowledge"),
      element("p", "", answer.general_explanation),
    );
    item.append(section);
  }
  const evidence = new Map(answer.evidence.map((entry) => [entry.id, entry]));
  const cited = new Set();
  for (const claim of answer.claims) {
    const source = evidence.get(claim.evidence_id);
    if (!source) continue;
    cited.add(source.id);
    item.append(
      element("p", "assistant-claim", claim.text),
      renderAssistantEvidence(source, claim.quote === claim.text ? "" : claim.quote),
    );
  }
  for (const source of evidence.values()) {
    if (cited.has(source.id)) continue;
    const detail = renderAssistantEvidence(source);
    if (source.kind === "figure") detail.open = true;
    item.append(detail);
  }
  if (answer.hypothetical_example) {
    const example = element("div", "assistant-hypothetical");
    example.append(
      element("h4", "", "Hypothetical example"),
      element("p", "", answer.hypothetical_example),
    );
    item.append(example);
  }
  if (answer.companies.length) {
    const list = element("div", "assistant-actions assistant-claim");
    for (const company of answer.companies) {
      list.append(action(`${company.name} (${company.ticker})`, () => {
        void askAssistant(company.ticker, "company", answer.browse?.mode || ui["assistant-lookup-mode"].value);
      }, "button-secondary button-compact"));
    }
    item.append(list);
  }
  if (answer.has_more_companies) {
    item.append(action("Show more companies", () => {
      void askAssistant("Show more companies", "company_more", answer.browse.mode);
    }, "button-secondary button-compact"));
  }
  if (answer.outcome === "company_discovery") {
    const list = element("div", "assistant-actions assistant-claim");
    for (const [label, measure] of [["Check sales growth", "sales_growth"], ["Check profit growth", "profit_growth"], ["Find a company", null]]) {
      list.append(action(label, () => {
        assistant.performanceMeasure = measure;
        ui["assistant-companies"].open = true;
        ui["assistant-company"].focus();
      }, "button-secondary button-compact"));
    }
    item.append(list);
  }
  if (answer.suggested_report_id) {
    item.append(action("Discuss saved report", async () => {
      try {
        openAssistant(await fetchJSON(`/api/reports/${encodeURIComponent(answer.suggested_report_id)}`));
      } catch (error) {
        ui["assistant-status"].textContent = failure(error);
        ui["assistant-status"].hidden = false;
      }
    }, "button-secondary button-compact"));
  }
  if (answer.proposal || (context.issuer && answer.research_question)) {
    const proposal = answer.proposal || {
      workflow: "investigate", issuer: context.issuer, question: answer.research_question,
      mode: context.mode, as_of: context.as_of,
    };
    const suggestion = element("div", "assistant-suggestion");
    suggestion.append(
      element("p", "", proposal.question || "Review annual financial figures"),
      action(proposal.workflow === "investigate" ? "Prepare investigation" : `Prepare ${workflows[proposal.workflow].toLowerCase()}`, () => {
        prepareExploreResearch(proposal.issuer.ticker, proposal.question, proposal.mode, proposal.as_of, proposal.workflow);
      }, "button-secondary button-compact"),
    );
    item.append(suggestion);
  }
  if (answer.model_requests) item.append(element("p", "result-meta", `Gemini requests: ${answer.model_requests}`));
  return item;
}

async function askAssistant(question, intent = "question", lookupMode = undefined, browse = assistant.browse) {
  const text = question.trim();
  if (!text || assistant.busy) return;
  const context = assistant.context;
  const prior = assistant.questions.slice(-3);
  const message = element("article", "assistant-turn assistant-user");
  message.append(element("h3", "assistant-speaker", "You"), element("p", "", intent === "company" ? `Explore ${text}` : text));
  ui["assistant-messages"].append(message);
  if (intent === "question") ui["assistant-question"].value = "";
  ui["assistant-status"].hidden = true;
  assistant.busy = true;
  syncAssistant();
  try {
    const answer = await fetchJSON("/api/assistant", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        context, question: text, action: intent, prior_questions: prior, prior_topics: assistant.topics,
        history: assistant.history, browse, performance_measure: assistant.performanceMeasure,
        lookup_mode: lookupMode || (context.kind === "unscoped" ? ui["assistant-lookup-mode"].value : undefined),
      }),
    });
    if (assistant.context !== context) return;
    if (answer.response_mode === "error") {
      const reply = renderAssistantAnswer(answer);
      ui["assistant-messages"].append(reply);
      if (intent === "question" && !ui["assistant-question"].value) ui["assistant-question"].value = text;
      if (state.view === "assistant") reply.scrollIntoView({ block: "nearest" });
      return;
    }
    if (answer.browse) assistant.browse = answer.browse;
    if (answer.context.kind === "company") setAssistantContext(answer.context);
    if ((intent === "question" || answer.browse) && assistant.context === context) {
      assistant.questions = [...prior, text].slice(-3);
      const summary = answer.general_explanation || answer.message || (answer.claims[0]?.text ?? "");
      const displayed = answer.companies.map(({ name, ticker }) => `${name} (${ticker})`).join(", ");
      assistant.history = [...assistant.history, { question: text, answer: [summary, displayed].filter(Boolean).join(" ").slice(0, 600) }].slice(-3);
    }
    if (answer.outcome === "company_discovery") assistant.performanceMeasure = answer.performance_measure;
    if (answer.topic_ids?.length) assistant.topics = answer.topic_ids;
    if (answer.outcome === "company_selected") {
      assistant.performanceMeasure = null;
      ui["assistant-companies"].open = false;
      ui["assistant-company"].value = "";
      if (state.view === "assistant") ui["assistant-question"].focus();
    }
    const reply = renderAssistantAnswer(answer);
    ui["assistant-messages"].append(reply);
    if (state.view === "assistant") reply.scrollIntoView({ block: "nearest" });
  } catch (error) {
    if (assistant.context === context) {
      ui["assistant-status"].textContent = failure(error);
      ui["assistant-status"].hidden = false;
      if (intent === "company") ui["assistant-company"].focus();
      if (intent === "question" && !ui["assistant-question"].value) ui["assistant-question"].value = text;
    }
  } finally {
    assistant.busy = false;
    syncAssistant();
  }
}

function localDate() {
  const clock = new Date();
  return [clock.getFullYear(), clock.getMonth() + 1, clock.getDate()]
    .map((part) => String(part).padStart(2, "0")).join("-");
}

function updateRunLabel() {
  const arrow = element("span", "", "→");
  arrow.setAttribute("aria-hidden", "true");
  ui["run-button"].replaceChildren(
    document.createTextNode(state.busy ? "Running…" : runLabels[ui.workflow.value] || "Run research"),
    arrow,
  );
}

function syncForm(resetDate = false) {
  const isBrief = ui.workflow.value === "research";
  ui["composer-heading"].textContent = state.followUp
    ? "Follow-up question" : `New ${(workflows[ui.workflow.value] || "research").toLowerCase()}`;
  updateRunLabel();
  ui["question-field"].hidden = isBrief;
  ui.question.required = !isBrief;
  const offline = ui.source.value === "offline";
  const upperBound = offline ? state.config?.snapshot_date : localDate();
  ui.cutoff.max = upperBound || "";
  if (resetDate || !ui.cutoff.value || (upperBound && ui.cutoff.value > upperBound)) {
    ui.cutoff.value = upperBound || "";
  }

  const supportsGemini = ui.workflow.value === "ask" && !state.config?.offline_only;
  // Gemini is used whenever it is configured; there is no per-request switch.
  ui["gemini-field"].hidden = true;
  ui.gemini.disabled = !supportsGemini || offline || !state.config?.gemini_configured;
  ui.gemini.checked = !ui.gemini.disabled && state.useGemini;
  ui["gemini-note"].textContent = offline || !state.config?.gemini_configured
    ? "Requires Live SEC and a Gemini API key."
    : "One API request when supporting excerpts are available.";
  syncConnection();
}

function syncConnection() {
  const offline = ui.source.value === "offline";
  const upperBound = offline ? state.config?.snapshot_date : localDate();
  let label = offline ? "Offline snapshot" : "Live SEC";
  let mode = offline ? "offline" : "live";
  let detail = offline && upperBound ? `Filings through ${dateText(upperBound)}` : "";
  if (!offline && state.config?.live_configured === false) {
    label = "Live SEC setup needed";
    mode = "setup";
    detail = "Set MALAMO_SEC_USER_AGENT before using live SEC data.";
  }
  if (state.view === "assistant" && state.config) {
    const gemini = state.config.gemini_configured;
    label = state.config.offline_only ? "Offline demo" : gemini ? "Gemini active" : "Gemini unavailable";
    mode = gemini ? "live" : state.config.offline_only ? "offline" : "setup";
    detail = gemini
      ? "Gemini answers conversational questions. Company facts require SEC evidence."
      : state.config.offline_only ? "Local examples and saved SEC evidence."
        : "Load your Gemini key for live Explore answers.";
  }
  ui["config-note"].textContent = label;
  ui["config-note"].dataset.mode = mode;
  ui["config-note"].title = detail;
}

function renderActivity(event) {
  const content = document.createDocumentFragment();
  ui.activity.dataset.status = event.status;
  if (event.planner) {
    const planner = event.planner === "agent" ? "Gemini research agent"
      : event.planner === "gemini" ? "Gemini planner" : "Local planner";
    content.append(element("p", "planner-label", planner));
  }
  if (event.steps?.length) {
    const list = element("ol", "timeline");
    for (const step of event.steps) {
      const row = element("li", `timeline-item step-${step.status}`);
      const icon = element("span", "step-icon", toolMarks[step.tool] || "•");
      icon.setAttribute("aria-hidden", "true");
      const body = element("div", "step-body");
      body.append(element("strong", "step-title", toolNames[step.tool] || workflows[step.tool] || "Research"));
      if (step.focus) body.append(element("p", "step-focus", step.focus));
      row.append(icon, body, pill(step.status));
      list.append(row);
    }
    content.append(list);
  } else {
    const line = element("div", "activity-state");
    line.append(pill(event.status));
    if (event.message) line.append(element("p", "", event.message));
    content.append(line);
  }
  ui.activity.replaceChildren(content);
}

function renderEvidencePreview(kind, report) {
  const preview = ui["evidence-preview"];
  const answer = kind === "ask" ? report : report.results?.find(({ tool }) => tool === "ask")?.result;
  const cited = report.metric_explanations?.[0] || report.synthesis?.claims?.[0] || report.claims?.[0];
  const passageId = cited?.passage_id ?? cited?.evidence_id;
  const passage = answer?.passages?.find(({ id }) => id === passageId) ?? (!cited ? answer?.passages?.[0] : null);
  const text = cited?.quote || passage?.text;
  const link = secLink(cited?.url || passage?.url, "Open in SEC filing");
  preview.hidden = !text || !link;
  if (preview.hidden) return;

  const period = cited?.period_end ?? (passage ? answer.filing?.period_end : null);
  const heading = element("h2", "", "Filing evidence");
  heading.id = "evidence-heading";
  preview.replaceChildren(
    heading,
    element("p", "evidence-meta", period ? `10-K · Year ended ${dateText(period)}` : "SEC filing excerpt"),
    element("blockquote", "evidence-quote", filingQuote(text)),
    link,
  );
}

function renderReportActivity(payload) {
  const { kind, report } = payload;
  const steps = (report.results || []).map(({ tool, focus, result }) => ({ tool, focus, status: result.status }));
  renderActivity({
    status: report.status,
    planner: kind === "investigate" && steps.length ? report.planner : null,
    steps,
    message: workflows[kind],
  });
  renderEvidencePreview(kind, report);

  const documents = new Map((report.sources || []).map(({ url }) => [url, sourceTitle(url)]));
  if (!documents.size) return;
  const evidence = element("details", "activity-evidence");
  evidence.open = ui["evidence-preview"].hidden;
  const heading = element("summary", "", "SEC sources");
  heading.append(element("span", "source-count", documents.size));
  const list = element("ul");
  for (const [url, label] of documents) {
    const link = secLink(url, label);
    if (!link) continue;
    const row = element("li");
    row.append(link);
    list.append(row);
  }
  evidence.append(heading, list);
  ui.activity.append(evidence);
}

async function readResearch(payload, onEvent) {
  const response = await checkResponse(await fetch("/api/research", {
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
  ui["run-button"].disabled = busy;
  updateRunLabel();
  ui["research-form"].setAttribute("aria-busy", String(busy));
  document.querySelectorAll("[data-example]").forEach((button) => { button.disabled = busy; });
}

function prepareExploreResearch(company, question, mode, cutoff, workflow = "investigate") {
  if (state.busy) {
    ui["assistant-status"].textContent = "Wait for the current investigation to finish.";
    ui["assistant-status"].hidden = false;
    return;
  }
  state.exploreDraft = assistant.context;
  state.followUp = null;
  state.sourceChanged = true;
  ui.workflow.value = workflow;
  ui.company.value = company;
  ui.question.value = question;
  ui.source.value = mode;
  ui.cutoff.value = cutoff || "";
  state.useGemini = Boolean(state.config?.gemini_configured);
  syncForm();
  switchView("research");
  ui.composer.open = true;
  showError();
  (workflow === "research" ? ui.company : ui.question).focus();
  announce("Review the company, question, and filing cutoff. Confirm to start research.");
}

async function runResearch() {
  if (state.busy || !ui["research-form"].reportValidity()) return;
  const payload = {
    workflow: ui.workflow.value,
    company: ui.company.value.trim(),
    question: ui.question.value.trim(),
    mode: ui.source.value,
    as_of: ui.cutoff.value || undefined,
    use_gemini: ui.workflow.value === "investigate" && ui.source.value === "live"
      ? undefined
      : ui.gemini.checked && !ui.gemini.disabled,
  };
  if (!payload.company || (payload.workflow !== "research" && !payload.question)) {
    showError("Enter a company and a research question.");
    return;
  }
  if (payload.workflow === "research") delete payload.question;
  if (state.followUp?.ticker === payload.company.toUpperCase() && payload.workflow === "ask") {
    payload.cik = state.followUp.cik;
  }
  const exploreDraft = state.exploreDraft;
  showError();
  setBusy(true);
  ui["evidence-preview"].hidden = true;
  renderActivity({ status: "running", message: "Starting research." });
  announce("Starting research.");
  let result;
  let recoveryId;
  let runId;
  try {
    await readResearch(payload, (event) => {
      if (event.type === "activity") {
        if (event.recovery_id) recoveryId = event.recovery_id;
        if (event.run_id) runId = event.run_id;
        renderActivity({
          ...event,
          message: event.status === "reviewing" ? "The reviewer is checking the draft against the evidence."
            : event.status === "summarizing" ? "Gemini is drafting a summary from the retrieved excerpts."
            : event.status === "planning" ? "Resolving the company and choosing research tools." : "Retrieving SEC material.",
        });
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
    renderReportActivity(result);
    renderResult(result, { saved: result.saved, focus: state.view === "research" });
    if (exploreDraft && state.exploreDraft === exploreDraft) {
      state.exploreDraft = null;
      if (result.report_id && result.report.issuer && assistant.context === exploreDraft) {
        openAssistant(result, state.view === "research");
        const reply = element("article", "assistant-turn assistant-reply");
        reply.append(
          element("h3", "assistant-speaker", `${result.report.issuer.ticker} · ${workflows[result.kind]} · ${statuses[result.report.status]}`),
          element("p", "", result.report.question || "Annual financial figures"),
          element("p", "result-meta", `Report attached · Filings through ${dateText(result.report.as_of)}`),
        );
        if (result.review) {
          reply.append(element("p", "result-meta", reviewOutcomes[result.review.outcome][1]));
        }
        if (result.research_fallback) {
          reply.append(element("p", "assistant-notice", `Research fallback · ${result.research_fallback}`));
        }
        ui["assistant-messages"].append(reply);
      }
    }
    announce(`Research ${statuses[result.report.status]?.toLowerCase() || "finished"}.`);
  } catch (error) {
    const message = failure(error);
    showError(message);
    renderActivity({ status: "failed", message });
    if (runId) {
      ui.activity.append(action("Resume investigation", () => resumeRun(runId)));
    } else if (recoveryId) {
      ui.activity.append(action("Retry synthesis", () => retrySynthesis(recoveryId)));
    }
    announce("Research failed.");
  } finally {
    setBusy(false);
  }
}

async function resumeRun(runId) {
  if (state.busy) return;
  showError();
  setBusy(true);
  try {
    const result = await fetchJSON(`/api/runs/${runId}/resume`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    switchView("research");
    renderReportActivity(result);
    renderResult(result, { saved: result.saved, focus: true });
    announce(result.report.interruption ? "Investigation interrupted." : "Investigation finished.");
  } catch (error) {
    showError(failure(error));
    announce("Resuming the investigation failed.");
  } finally {
    setBusy(false);
  }
}

async function retrySynthesis(recoveryId) {
  if (state.busy) return;
  showError();
  setBusy(true);
  try {
    const result = await fetchJSON(`/api/investigations/${recoveryId}/synthesis`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    switchView("research");
    renderReportActivity(result);
    renderResult(result, { saved: result.saved, focus: true });
    announce(result.report.interruption ? "Synthesis interrupted." : "Synthesis finished.");
  } catch (error) {
    showError(failure(error));
    announce("Synthesis retry failed.");
  } finally {
    setBusy(false);
  }
}

function liveReady() {
  return Boolean(state.config?.live_configured && state.config?.gemini_configured);
}

function runExample(name) {
  const example = Object.hasOwn(examples, name) ? examples[name] : null;
  if (!example || state.busy) return;
  state.exploreDraft = null;
  state.followUp = null;
  ui.workflow.value = example.workflow;
  ui.company.value = example.company;
  ui.question.value = example.question;
  ui.source.value = liveReady() ? "live" : "offline";
  syncForm(true);
  void runResearch();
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
  const company = first?.[1].company || tickers[0] || "";
  if (ui.company.value === ui.company.defaultValue) ui.company.value = company;
  ui.company.placeholder = company ? `e.g. ${company}` : "Company or ticker";
  ui.question.placeholder = first?.[1].question || "Ask about the company's filings";
  ui["assistant-example-companies"].replaceChildren(...tickers.slice(0, 6).map((ticker) => {
    const option = action(ticker, () => void askAssistant(ticker, "company", "offline"), "button-quiet button-compact");
    option.dataset.companyExample = ticker;
    return option;
  }));
  ui["assistant-example"].hidden = !first;
}

function beginFollowUp(report) {
  if (!report.issuer) return;
  state.exploreDraft = null;
  state.followUp = report.issuer;
  ui.workflow.value = "ask";
  ui.company.value = report.issuer.ticker;
  ui.question.value = "";
  ui.source.value = report.mode;
  ui.cutoff.value = report.as_of;
  syncForm();
  switchView("research");
  ui.composer.open = true;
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

function resultActions(payload, saved, onSaved) {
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
      save.textContent = "Saved";
      discuss.textContent = "Discuss with Assistant";
      save.classList.remove("button-primary", "button-secondary");
      save.classList.add("button-quiet");
      feedback.textContent = "Added to saved reports.";
      onSaved?.(report_id);
      return reportId;
    } catch (error) {
      feedback.textContent = failure(error);
      save.disabled = false;
    } finally {
      discuss.disabled = false;
    }
  }
  const save = action(saved ? "Saved" : "Save report", persist, saved ? "button-quiet" : "button-secondary");
  const discuss = action(reportId ? "Discuss with Assistant" : "Save and discuss", async () => {
    const id = await persist();
    if (id) openAssistant({ ...payload, report_id: id });
  }, "button-primary");
  save.disabled = saved;
  if (canFollowUp) actions.append(discuss, action("Search filings", () => beginFollowUp(report)));
  actions.append(save);
  actions.append(
    action("Download Markdown", () => download(`${filename}.md`, markdown, "text/markdown;charset=utf-8")),
    action("Download JSON", () => download(`${filename}.json`, JSON.stringify(report, null, 2) + "\n", "application/json")),
    feedback,
  );
  return actions;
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

function renderInvestigationAnswer(report, financial) {
  const section = element("div", "result-card investigation-answer");
  section.append(element("h3", "section-title", "Answer"));
  const explanations = new Map(report.metric_explanations.map((item) => [item.metric, item]));
  for (const change of report.metric_changes) {
    const item = element("div", "answer-item");
    const name = metricNames[change.metric] || change.metric;
    const before = amount(change.earlier_value, change.unit, { exact: true });
    const after = amount(change.later_value, change.unit, { exact: true });
    const delta = Number(change.absolute_change);
    const direction = delta > 0 ? "rose" : "fell";
    const size = change.unit === "percent"
      ? `${Math.abs(delta).toLocaleString("en-US", { maximumFractionDigits: 4 })} percentage points`
      : amount(String(change.absolute_change).replace(/^-/, ""), change.unit, { exact: true });
    const changeText = delta === 0 ? "was unchanged" : `${direction} by ${size}`;
    item.append(element("p", "", `${name} ${changeText}, from ${before} for the year ended ${dateText(change.earlier_end)} to ${after} for the year ended ${dateText(change.later_end)}.`));
    appendLinks(item, changeSources(change, financial));
    const explanation = explanations.get(change.metric);
    if (explanation) {
      const quote = element("div", "excerpt");
      quote.append(element("h4", "section-title", "Management’s explanation"), element("blockquote", "", filingQuote(explanation.quote)));
      appendLinks(quote, [[explanation.url, "Read in SEC filing"]]);
      item.append(quote);
    }
    section.append(item);
  }
  return section;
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
  section.append(element("h3", "section-title", "Annual financials"));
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
  section.append(element("h3", "section-title", "Annual filing comparison"));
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

function reviewCitation(id, quote, url, periodEnd) {
  const citation = element("details", "review-citation");
  const period = periodEnd ? ` · 10-K for year ended ${dateText(periodEnd)}` : "";
  citation.append(
    element("summary", "", `${id}${period}`),
    element("blockquote", "", filingQuote(quote)),
  );
  appendLinks(citation, [[url, "Read in SEC filing"]]);
  return citation;
}

const reviewOutcomes = {
  accepted: ["complete", "Original accepted"],
  revised: ["complete", "Revision proposed"],
  partial: ["partial", "Coverage incomplete"],
  review_failed: ["failed", "Review failed"],
  skipped: ["partial", "Review skipped"],
};

function renderReviewResult(review, report, openTrace) {
  const coverageLabels = {
    answered: "Answered in original",
    missing_from_draft: "Missing from original",
    missing_from_evidence: "Missing from saved evidence",
  };
  const result = element("div", "review-result report-content");
  const [tone, label] = reviewOutcomes[review.outcome];
  const status = element("div", "review-status");
  status.append(
    element("span", `status-pill status-${tone}`, label),
    element("span", "result-meta", "Original retained"),
  );
  result.append(status);

  if (review.assessment?.decision === "revise" && review.claims?.length) {
    const claims = element("ul", "review-list");
    for (const claim of review.claims) {
      const row = element("li");
      row.append(
        element("p", "", claim.text),
        reviewCitation(claim.evidence_id, claim.quote, claim.url, claim.period_end),
      );
      claims.append(row);
    }
    const title = review.outcome === "partial" ? "Partial revision" : "Proposed revision";
    result.append(element("h4", "review-subheading", title), claims);
  }

  const checks = review.assessment?.coverage || [];
  if (checks.length) {
    const excerpts = new Map();
    for (const { result: step } of report.results) {
      const filings = step.filing ? [step] : step.filings || [];
      for (const { filing, passages } of filings) {
        for (const passage of passages) excerpts.set(passage.id, { passage, filing });
      }
    }
    const calculations = new Map(report.metric_changes.map((change, index) => [`C${index + 1}`, change]));
    const coverage = element("ul", "review-list");
    for (const check of checks) {
      const row = element("li");
      row.append(
        element("strong", "", check.requested_part),
        element("p", "result-meta", coverageLabels[check.status]),
        element("p", "", check.detail),
      );
      for (const id of check.evidence_ids) {
        const excerpt = excerpts.get(id);
        const change = calculations.get(id);
        if (excerpt) {
          const { passage, filing } = excerpt;
          row.append(reviewCitation(id, passage.text, passage.url, filing.period_end));
        } else if (change) {
          const title = `${id} · ${metricNames[change.metric] || change.metric}`;
          row.append(openTrace
            ? action(title, () => openTrace(change.metric, change.later_end))
            : element("p", "result-meta", title));
        }
      }
      coverage.append(row);
    }
    result.append(element("h4", "review-subheading", "Question coverage"), coverage);
  }

  if (review.notes.length) {
    const notes = element("ul", "review-list");
    for (const note of review.notes) notes.append(element("li", "", note));
    result.append(element("h4", "review-subheading", "Review notes"), notes);
  }
  if (review.requests.length) {
    const requests = review.requests.map(({ stage, model, elapsed_ms }) =>
      `${stage === "revision" ? "Revision" : "Review"} · ${model} · ${(elapsed_ms / 1000).toFixed(1)} s`);
    result.append(element("p", "result-meta", requests.join(" / ")));
  }
  return result;
}

function renderAnswerReview(payload, openTrace) {
  const config = state.config;
  const available = config?.review_configured && payload.review_eligible
    && (!payload.review || payload.review.outcome === "review_failed");
  if (!available && !payload.review && !payload.review_load_error) return null;

  const card = element("section", "result-card review-card");
  const heading = element("h3", "section-title", "Answer review");
  const toolbar = element("div", "review-toolbar");
  const status = element("p", "result-meta");
  const output = element("div", "review-output");
  status.setAttribute("role", "status");
  status.textContent = payload.review_save_error || payload.review_load_error || "";
  toolbar.append(heading);
  card.append(toolbar);

  let reportId = payload.report_id;
  const detail = element("p", "result-meta");
  function showReview(review) {
    output.replaceChildren(renderReviewResult(review, payload.report, openTrace));
  }
  if (payload.review) showReview(payload.review);

  const button = action(payload.review ? "Retry review" : "Review saved answer", async () => {
    button.disabled = true;
    status.textContent = "Reviewing the saved SEC evidence…";
    try {
      const { review, review_save_error } = await fetchJSON(
        `/api/reports/${encodeURIComponent(reportId)}/review`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" },
      );
      showReview(review);
      status.textContent = review_save_error || "Review saved.";
      if (review.outcome !== "review_failed") button.remove();
    } catch (error) {
      status.textContent = failure(error);
    } finally {
      button.disabled = false;
    }
  });
  function setReportId(id) {
    reportId = id;
    button.disabled = !reportId;
    detail.textContent = reportId
      ? `Checks saved SEC evidence using up to ${config.review_request_limit} Gemini requests.`
      : "Save the investigation to enable review.";
  }
  if (available) {
    setReportId(reportId);
    toolbar.append(button);
    card.append(detail);
  }
  card.append(status, output);
  return { card, setReportId: available ? setReportId : null };
}

const findingTitles = {
  reported_fact: "Reported facts",
  calculation: "Calculations by MALAMO",
  management_explanation: "Management's explanation",
  interpretation: "Interpretation",
};

function agentEvidenceLabel(record) {
  if (record.kind === "calculation") return `${record.metric.replaceAll("_", " ")} · ${record.formula}`;
  if (record.kind === "reported_fact") return `10-K figure for ${dateText(record.period_end)}`;
  return `10-K passage for year ended ${dateText(record.period_end)}`;
}

function renderAgentFindings(agent) {
  const section = element("div", "result-card investigation-answer");
  section.append(element("h3", "section-title", "Findings"));
  const evidence = new Map(agent.evidence.map((record) => [record.id, record]));
  if (!agent.findings.length) section.append(element("p", "empty-state", "No supported findings."));
  for (const [kind, title] of Object.entries(findingTitles)) {
    const items = agent.findings.filter((finding) => finding.kind === kind);
    if (!items.length) continue;
    const list = element("ul", "report-content answer-claims");
    for (const finding of items) {
      const row = element("li", "", finding.text);
      if (finding.quote) row.append(element("div", "excerpt", filingQuote(finding.quote)));
      // Facts and calculations are already rendered from the cited records.
      const rendered = finding.kind === "reported_fact" || finding.kind === "calculation";
      for (const line of rendered ? [] : finding.verified || []) row.append(element("p", "result-meta", `Verified: ${line}`));
      const links = [];
      for (const id of finding.evidence_ids) {
        const record = evidence.get(id);
        if (record?.source_url) links.push([record.source_url, agentEvidenceLabel(record)]);
        else if (record) row.append(element("p", "result-meta", agentEvidenceLabel(record)));
      }
      appendLinks(row, links);
      list.append(row);
    }
    section.append(element("h4", "result-meta", title), list);
  }
  const extra = [
    ...agent.parts
      .filter((part) => part.status !== "answered")
      .map((part) => `${part.part}: ${part.status}${part.detail ? ` (${part.detail})` : ""}`),
    ...agent.unknowns.map((item) => `Unknown: ${item}`),
    ...agent.limitations,
  ];
  if (extra.length) {
    const list = element("ul", "report-content");
    for (const item of extra) list.append(element("li", "", item));
    section.append(element("h4", "result-meta", "Limits of this answer"), list);
  }
  return section;
}

function renderAgentTrace(agent) {
  const section = element("div", "result-card");
  section.append(element("h3", "section-title", "Investigation trace"));
  const usage = agent.usage;
  const summary = element("dl", "run-details");
  const rows = [
    ["Run ID", agent.run_id],
    ["Stopped", (agent.stop_reason || agent.phase).replaceAll("_", " ")],
    ["Collection ended", agent.collection_stop?.replaceAll("_", " ")],
    ["Generation attempts", `${usage.generation_attempts} of ${usage.generation_attempt_limit}`
      + (usage.generation_attempts_unknown ? ` (${usage.generation_attempts_unknown} unknown)` : "")],
    ["Tool invocations", `${usage.tool_invocations} of ${usage.tool_invocation_limit}`],
    ["Time", `${(usage.time_used_ms / 1000).toFixed(1)} s of ${(usage.time_limit_ms / 1000).toFixed(0)} s`],
    ["Reported tokens", usage.input_tokens == null ? null
      : `${usage.input_tokens} in · ${usage.output_tokens ?? "?"} out · ${usage.thinking_tokens ?? "?"} thinking`],
  ];
  for (const [label, value] of rows) {
    if (value == null) continue;
    summary.append(element("dt", "", label), element("dd", "", value));
  }
  section.append(summary);
  const steps = element("ol", "run-steps");
  for (const step of agent.actions) {
    const row = element("li");
    row.append(
      element("strong", "", step.tool === "annual_financials" ? toolNames.research : toolNames.ask),
      element("p", "", step.purpose),
      element("p", "result-meta", `${step.outcome} · ${step.new_evidence_ids.length} new evidence`
        + ({ hybrid: " · hybrid search", keyword_fallback: " · keyword search only (semantic search unavailable)" }[step.retrieval] || "")),
    );
    steps.append(row);
  }
  if (steps.childElementCount) section.append(steps);
  return section;
}

function renderFindings(payload, openTrace) {
  const { kind, report } = payload;
  const findings = element("div", "finding-grid");
  const reports = kind === "investigate"
    ? report.results.map(({ tool, result }) => [tool, result])
    : [[kind, report]];
  if (report.agent) findings.append(renderAgentFindings(report.agent));
  const hasSummary = Boolean(report.synthesis?.claims?.length);
  const financial = reports.find(([tool]) => tool === "research")?.[1];
  const answer = report.metric_explanations?.length ? renderInvestigationAnswer(report, financial) : null;
  if (hasSummary) {
    const section = element("div", "result-card investigation-answer");
    const claims = element("ul", "report-content answer-claims");
    for (const claim of report.synthesis.claims) {
      const row = element("li", "", claim.text);
      const label = claim.period_end ? `10-K for year ended ${dateText(claim.period_end)}` : "Read supporting passage";
      appendLinks(row, [[claim.url, label]]);
      claims.append(row);
    }
    section.append(element("h3", "section-title", "Gemini summary"), claims);
    findings.append(section);
  } else if (answer) {
    findings.append(answer);
  }
  const notes = new Set(report.notes);
  for (const [, item] of reports) for (const note of item.notes || []) notes.add(note);
  const hasGap = report.status === "partial" || report.status === "failed";
  if (hasGap) {
    const gap = element("div", `result-card coverage-gap coverage-${report.status}`);
    const title = report.status === "failed" ? "Research unavailable"
      : report.interruption ? "Research interrupted" : "Evidence gap";
    gap.append(element("h3", "section-title", title));
    if (!notes.size) notes.add("The available evidence is incomplete.");
    if (notes.size === 1) {
      gap.append(element("p", "report-content", notes.values().next().value));
    } else {
      const list = element("ul", "report-content");
      for (const note of notes) list.append(element("li", "", note));
      gap.append(list);
    }
    findings.append(gap);
  }
  for (const [tool, item] of reports) {
    if (tool === "research") {
      findings.append(report.metric_changes?.length
        ? renderChanges(report.metric_changes, item, openTrace) : renderFinancial(item, openTrace));
    } else if (tool === "ask" && (item.filing || item.claims?.length || item.passages?.length)) {
      findings.append(renderFilingAnswer(item));
    } else if (tool === "compare") {
      findings.append(renderComparison(item));
    }
  }
  if (answer && hasSummary) findings.append(answer);
  if (!hasGap && notes.size) {
    const card = element("div", "result-card analysis-notes");
    const list = element("ul", "report-content");
    for (const note of notes) list.append(element("li", "", note));
    card.append(element("h3", "section-title", "Coverage notes"), list);
    findings.append(card);
  }
  if (!findings.childElementCount) findings.append(element("p", "empty-state", "This run did not return findings."));
  return findings;
}

function renderTrace(report) {
  const section = element("div", "result-card");
  section.append(element("h3", "section-title", "Trace figures"));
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
  section.append(element("h3", "section-title", "SEC source documents"));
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
  section.append(element("h3", "section-title", "Run details"));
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

function renderTabs(tabs) {
  const wrapper = element("div");
  const strip = element("div", "findings-tabs");
  strip.setAttribute("role", "tablist");
  strip.setAttribute("aria-label", "Report details");
  const buttons = [];
  const panels = [];
  const activate = (selected, focus = false) => {
    buttons.forEach((button, index) => {
      const active = index === selected;
      button.setAttribute("aria-selected", String(active));
      button.tabIndex = active ? 0 : -1;
      panels[index].hidden = !active;
    });
    if (focus) buttons[selected].focus();
  };
  tabs.forEach(([label, content], index) => {
    const button = action(label, () => activate(index), "findings-tab");
    const panel = element("div", "result-panel");
    button.id = `findings-tab-${index}`;
    button.setAttribute("role", "tab");
    button.setAttribute("aria-controls", `findings-panel-${index}`);
    panel.id = `findings-panel-${index}`;
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", button.id);
    panel.tabIndex = 0;
    panel.append(content);
    button.addEventListener("keydown", (event) => {
      const target = {
        ArrowLeft: (index + tabs.length - 1) % tabs.length,
        ArrowRight: (index + 1) % tabs.length,
        Home: 0,
        End: tabs.length - 1,
      }[event.key];
      if (target === undefined) return;
      event.preventDefault();
      activate(target, true);
    });
    buttons.push(button);
    panels.push(panel);
    strip.append(button);
  });
  wrapper.append(strip, ...panels);
  activate(0);
  return {
    node: wrapper,
    open(label) {
      const index = tabs.findIndex(([title]) => title === label);
      if (index >= 0) activate(index, true);
    },
  };
}

function renderResult(payload, { saved = false, focus = false } = {}) {
  const { kind, report } = payload;
  const header = element("header", "result-header");
  const title = element("div");
  const company = report.issuer?.name || report.ticker || report.company_query || "Research report";
  const heading = element("h2", "result-title", company);
  heading.tabIndex = -1;
  const meta = [workflows[kind], report.mode === "offline" ? "Offline snapshot" : "Live SEC"];
  if (report.as_of) meta.push(`Filings through ${dateText(report.as_of)}`);
  const identity = element("div", "result-identity");
  if (report.issuer?.ticker) identity.append(element("span", "report-ticker", report.issuer.ticker));
  identity.append(heading, pill(report.status));
  title.append(element("p", "result-meta", meta.join(" · ")), identity);
  if (report.question) title.append(element("p", "question-summary", report.question));
  if (payload.research_fallback) title.append(element("p", "assistant-notice", `Research fallback · ${payload.research_fallback}`));
  if (report.interruption) {
    const stop = report.interruption;
    const retry = stop.retryable ? " Retry when Gemini is available." : "";
    title.append(element("p", "assistant-notice", `Interrupted at ${stop.stage} · ${stop.reason}${retry}`));
    if (report.agent && stop.recovery_id && stop.retryable) {
      title.append(action("Resume investigation", () => resumeRun(stop.recovery_id)));
    } else if (!report.agent && stop.recovery_id) {
      title.append(action("Retry synthesis", () => retrySynthesis(stop.recovery_id)));
    }
  }
  if (payload.save_error) title.append(element("p", "result-meta", payload.save_error));
  const financial = kind === "research" ? report : report.results?.find((step) => step.tool === "research")?.result;
  const trace = financial?.fiscal_years?.length ? renderTrace(financial) : null;
  const openTrace = trace ? (metric, periodEnd) => {
    trace.selectFigure(metric, periodEnd);
    reportTabs.open("Trace figures");
  } : null;
  const review = renderAnswerReview(payload, openTrace);
  header.append(title, resultActions(payload, saved, review?.setReportId));
  const tabs = [["Findings", renderFindings(payload, openTrace)]];
  if (trace) tabs.push(["Trace figures", trace.section]);
  if (review) tabs.push(["Answer review", review.card]);
  if (report.planning_trace) tabs.push(["Run details", renderRunDetails(report)]);
  if (report.agent) tabs.push(["Investigation trace", renderAgentTrace(report.agent)]);
  tabs.push(["Sources", renderSources(report.sources)]);
  const reportTabs = renderTabs(tabs);
  ui["result-content"].replaceChildren(header, reportTabs.node);
  ui["research-heading"].classList.add("visually-hidden");
  ui.composer.open = false;
  ui.result.hidden = false;
  if (focus) heading.focus();
}

async function openSaved(reportId, button, feedback) {
  if (state.busy) {
    feedback.textContent = "Wait for the current investigation to finish.";
    return;
  }
  const currentLoad = state.libraryLoad;
  button.disabled = true;
  feedback.textContent = "";
  try {
    const payload = await fetchJSON(`/api/reports/${encodeURIComponent(reportId)}`);
    if (state.view !== "library" || state.libraryLoad !== currentLoad) return;
    switchView("research");
    renderReportActivity(payload);
    renderResult(payload, { saved: true, focus: true });
    announce("Saved report opened.");
  } catch (error) {
    feedback.textContent = failure(error);
  } finally {
    button.disabled = false;
  }
}

async function showLibrary() {
  switchView("library");
  const currentLoad = ++state.libraryLoad;
  ui["saved-list"].replaceChildren(element("p", "empty-state", "Loading saved reports…"));
  try {
    const entries = await fetchJSON("/api/reports");
    if (state.view !== "library" || state.libraryLoad !== currentLoad) return;
    if (!entries.length) {
      ui["saved-list"].replaceChildren(element("p", "card empty-state", "Save a research report to find it here."));
      return;
    }
    const rows = document.createDocumentFragment();
    for (const entry of entries) {
      const row = element("article", "library-row");
      const copy = element("div", "library-copy");
      const feedback = element("p", "library-meta");
      feedback.setAttribute("role", "status");
      copy.append(
        element("h3", "section-title", `${entry.company} · ${workflows[entry.kind]}`),
        element("p", "library-meta", `Saved ${dateText(entry.saved_at)}`),
      );
      if (entry.question) copy.append(element("p", "question-summary", entry.question));
      copy.append(feedback);
      const open = action("Open report", () => { void openSaved(entry.report_id, open, feedback); });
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

ui["nav-research"].addEventListener("click", () => switchView("research"));
ui["nav-assistant"].addEventListener("click", () => switchView("assistant"));
ui["nav-library"].addEventListener("click", () => { void showLibrary(); });
ui["assistant-library"].addEventListener("click", () => { void showLibrary(); });
ui["assistant-example"].addEventListener("click", () => {
  const button = document.querySelector("[data-example]:not([hidden])");
  const example = examples[button?.dataset.example];
  if (example) {
    const live = state.config?.live_configured;
    prepareExploreResearch(example.company, example.question, live ? "live" : "offline", live ? "" : state.config?.snapshot_date);
  }
});
ui["assistant-company-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  void askAssistant(ui["assistant-company"].value, "company_search", ui["assistant-lookup-mode"].value, null);
});
ui["assistant-browse-companies"].addEventListener("click", () => {
  void askAssistant("Browse companies", "company_more", ui["assistant-lookup-mode"].value, null);
});
for (const button of ui["assistant-start"].querySelectorAll("[data-learn-prompt]")) {
  button.addEventListener("click", () => void askAssistant(button.textContent));
}
ui["assistant-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  void askAssistant(ui["assistant-question"].value);
});
for (const button of ui["assistant-prompts"].querySelectorAll("[data-assistant-action]")) {
  button.addEventListener("click", () => void askAssistant(button.textContent, button.dataset.assistantAction));
}
ui["research-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  void runResearch();
});
ui.workflow.addEventListener("change", () => {
  if (ui.workflow.value !== "ask") state.followUp = null;
  syncForm();
});
ui.source.addEventListener("change", () => {
  state.sourceChanged = true;
  syncForm(true);
});
ui.gemini.addEventListener("change", () => { state.useGemini = ui.gemini.checked; });
ui.company.addEventListener("input", () => {
  if (state.followUp && ui.company.value.trim().toUpperCase() !== state.followUp.ticker) {
    state.followUp = null;
    syncForm();
  }
});
document.querySelectorAll("[data-example]").forEach((button) => {
  button.addEventListener("click", () => runExample(button.dataset.example));
});

syncForm();
void fetchJSON("/api/config").then((config) => {
  state.config = config;
  ui["assistant-lookup-mode"].value = config.live_configured ? "live" : "offline";
  showSnapshotExamples(config.snapshot_tickers ?? []);
  if (config.offline_only) ui.source.querySelector('[value="live"]').hidden = true;
  if (!state.busy && !state.sourceChanged && liveReady()) {
    ui.source.value = "live";
    syncForm(true);
  } else {
    syncForm();
  }
  syncAssistant();
}).catch((error) => {
  showError(failure(error));
  ui["assistant-status"].textContent = failure(error);
  ui["assistant-status"].hidden = false;
});
