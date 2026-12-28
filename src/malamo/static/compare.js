// Compare: two companies, one question. Loaded after app.js and uses its helpers.
const compare = Object.fromEntries([
  "form", "question", "button", "hint", "error", "examples", "example-list", "progress", "result",
].map((name) => [name, byId(`compare-${name}`)]));
const newComparison = byId("new-comparison");
const comparisonState = { busy: false, timer: 0 };

class CompanyField {
  constructor(number) {
    this.input = byId(`compare-company-${number}`);
    this.list = byId(`compare-options-${number}`);
    this.status = byId(`compare-status-${number}`);
    this.issuer = null;
    this.ready = false;
    this.options = [];
    this.active = -1;
    this.request = 0;
    this.timer = 0;
    this.input.addEventListener("input", () => {
      this.clear();
      this.search();
    });
    this.input.addEventListener("keydown", (event) => this.key(event));
    this.input.addEventListener("blur", () => this.close());
  }

  say(message, tone = "") {
    this.status.textContent = message;
    this.status.dataset.tone = tone;
  }

  clear() {
    this.issuer = null;
    this.ready = false;
    this.request += 1;
    delete this.input.dataset.state;
    syncComparison();
  }

  close() {
    this.list.hidden = true;
    this.input.setAttribute("aria-expanded", "false");
    this.input.removeAttribute("aria-activedescendant");
  }

  search() {
    clearTimeout(this.timer);
    const query = this.input.value.trim();
    this.close();
    this.say("");
    if (!query) return;
    const request = this.request;
    this.timer = setTimeout(async () => {
      try {
        const { issuers } = await fetchJSON(`/api/issuers?${new URLSearchParams({ q: query, mode: "live" })}`);
        if (request === this.request) this.show(issuers, query);
      } catch (error) {
        if (request === this.request) this.say(failure(error), "error");
      }
    }, 150);
  }

  show(issuers, query) {
    this.options = issuers;
    if (!issuers.length) {
      this.say(`No SEC-registered company matches “${query}”.`, "warning");
      return;
    }
    this.list.replaceChildren(...issuers.map((issuer, index) => {
      const option = element("li", "issuer-option");
      option.id = `${this.list.id}-${index}`;
      option.setAttribute("role", "option");
      option.append(element("span", "issuer-name", issuer.name), element("span", "issuer-ticker", issuer.ticker));
      option.addEventListener("mousedown", (event) => event.preventDefault());
      option.addEventListener("click", () => void this.choose(issuer));
      return option;
    }));
    this.list.hidden = false;
    this.input.setAttribute("aria-expanded", "true");
    this.highlight(0);
  }

  highlight(index) {
    const options = [...this.list.children];
    this.active = (index + options.length) % options.length;
    options.forEach((option, position) => option.setAttribute("aria-selected", String(position === this.active)));
    this.input.setAttribute("aria-activedescendant", options[this.active].id);
    options[this.active].scrollIntoView({ block: "nearest" });
  }

  key(event) {
    if (this.list.hidden) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      this.highlight(this.active + (event.key === "ArrowDown" ? 1 : -1));
    } else if (event.key === "Enter") {
      event.preventDefault();
      void this.choose(this.options[this.active]);
    } else if (event.key === "Escape") {
      event.preventDefault();
      this.close();
    }
  }

  async choose(issuer) {
    this.clear();
    const request = this.request;
    this.issuer = issuer;
    this.input.value = `${displayName(issuer.name)} (${issuer.ticker})`;
    this.input.dataset.state = "checking";
    this.close();
    this.say("Checking its SEC filings…");
    try {
      const { latest_filing: filing } = await fetchJSON(`/api/issuers/${issuer.cik}?${new URLSearchParams({ ticker: issuer.ticker, mode: "live" })}`);
      if (request !== this.request) return;
      this.ready = true;
      this.input.dataset.state = "eligible";
      this.say(`Latest ${filing.form} filed ${dateText(filing.filed_on)}.`, "ok");
    } catch (error) {
      if (request !== this.request) return;
      this.input.dataset.state = "ineligible";
      this.say(failure(error), error.status === 422 ? "warning" : "error");
    }
    syncComparison();
  }
}

function comparisonBlocker() {
  if (state.config && !(state.config.comparison_configured && liveReady())) return "Live comparisons are not available here. You can open an example.";
  if (!companyFields.every((field) => field.ready)) return "Choose two companies.";
  if (companyFields[0].issuer.cik === companyFields[1].issuer.cik) return "Choose two different companies.";
  return compare.question.value.trim().length < 8 ? "Enter a question." : "";
}

function syncComparison() {
  const blocker = comparisonBlocker();
  compare.button.disabled = comparisonState.busy || Boolean(blocker);
  compare.hint.textContent = blocker;
  compare.hint.hidden = !blocker;
}

function setComparisonStage(stage) {
  ui["compare-view"].dataset.stage = stage;
  compare.examples.hidden = stage !== "compose" || !compare["example-list"].childElementCount;
  compare.progress.hidden = stage !== "running";
  compare.result.hidden = stage !== "report";
  newComparison.hidden = stage !== "report";
  window.scrollTo({ top: 0 });
}

function showComparisonError(message = "") {
  compare.error.textContent = message;
  compare.error.hidden = !message;
}

function companyTitle(name, ticker, tag = "h3") {
  const title = element(tag, "", displayName(name));
  title.append(element("span", "issuer-ticker", ticker));
  return title;
}

// Progress: the agent's own steps, with both investigations side by side.
function startComparison(question, issuers) {
  const run = { issuer: null, question, workflow: "compare", started: Date.now() };
  const plan = element("ol", "progress-steps");
  const write = element("ol", "progress-steps");
  const lanes = element("div", "compare-lanes");
  const messages = new Map(issuers.map((issuer) => [issuer.ticker, []]));
  let planned = false;
  let writing = false;
  function render() {
    plan.replaceChildren(progressStep(planned ? "complete" : "running", "Splitting the question by company"));
    lanes.replaceChildren(...issuers.map((issuer) => {
      const lane = element("section", "compare-lane");
      const steps = element("ol", "progress-steps");
      const seen = messages.get(issuer.ticker);
      seen.forEach((message, index) => {
        const last = index === seen.length - 1;
        const ended = /^(?:Complete|Partial) answer\b/.test(message);
        const status = last && !writing && !ended ? "running" : message.startsWith("Partial answer") ? "partial" : "complete";
        steps.append(progressStep(status, message));
      });
      if (!seen.length) steps.append(progressStep("queued", "Waiting for its question"));
      lane.append(companyTitle(issuer.name, issuer.ticker), steps);
      return lane;
    }));
    write.replaceChildren(progressStep(writing ? "running" : "queued", "Comparing the figures and writing the answer"));
  }
  render();
  const header = progressHeader(run, true);
  header.querySelector(".progress-question").removeAttribute("id");
  compare.progress.replaceChildren(header, plan, lanes, write);
  clearInterval(comparisonState.timer);
  comparisonState.timer = setInterval(() => {
    header.querySelector(".progress-clock").textContent = elapsedText(Date.now() - run.started);
  }, 1000);
  setComparisonStage("running");
  return ({ company, message }) => {
    if (company) {
      planned = true;
      const seen = messages.get(company);
      if (seen && seen.at(-1) !== message) seen.push(message);
    } else if (message.startsWith("Writing")) {
      writing = true;
    }
    render();
  };
}

function comparedFigures(row, names) {
  const block = element("div", "compare-figures");
  block.append(element("p", "compare-measure", sentenceCase(row.label)));
  const pair = element("div", "compare-pair");
  for (const figure of row.figures) {
    const cell = element("div", "compare-value");
    cell.dataset.higher = String(row.higher === figure.ticker);
    cell.append(
      element("p", "compare-name", names[figure.ticker]),
      element("strong", "", figure.value),
      element("p", "", `Year to ${dateText(figure.fiscal_year_end)}${row.higher === figure.ticker ? ", higher" : ""}`),
    );
    for (const url of figure.source_urls) {
      const link = secLink(url, "SEC data");
      if (link) cell.append(link);
    }
    pair.append(cell);
  }
  block.append(pair);
  return block;
}

function comparisonTable(rows, companies) {
  const table = element("table", "fact-table");
  const head = element("tr");
  head.append(...["Measure", "Fiscal year", ...companies.map((company) => company.ticker)].map((title) => element("th", "", title)));
  const body = element("tbody");
  for (const row of rows) {
    const line = element("tr");
    const label = element("th", "", sentenceCase(row.label));
    label.scope = "row";
    line.append(label, element("td", "", row.figures[0].fiscal_year_end.slice(0, 4)), ...row.figures.map((figure) => element("td", "", figure.value)));
    body.append(line);
  }
  const header = element("thead");
  header.append(head);
  table.append(header, body);
  const wrap = element("div", "fact-table-wrap");
  wrap.append(table);
  return wrap;
}

function renderComparisonResult(result) {
  const names = Object.fromEntries(result.companies.map((company) => [company.ticker, displayName(company.name)]));
  const rows = Object.fromEntries(result.rows.map((row) => [row.id, row]));
  const quotes = Object.fromEntries(result.quotes.map((quote) => [quote.id, quote]));

  const header = element("header", "report-header");
  const company = element("p", "report-company", Object.values(names).join(" and ") || "Comparison");
  const [label, tone] = result.status === "complete" ? ["Complete", "status-complete"]
    : result.status === "partial" ? ["Partly answered", "status-partial"] : ["Not answered", "status-failed"];
  company.append(element("span", `status-badge ${tone}`, label));
  const facts = element("p", "report-facts");
  if (result.run_on) facts.append(element("span", "", `Saved from a live run on ${dateText(result.run_on)}`));
  facts.append(element("span", "", "Two research tasks in parallel"));
  if (result.estimated_cost_usd) facts.append(element("span", "", `Estimated Gemini cost $${Number(result.estimated_cost_usd).toFixed(2)}`));
  const actions = element("div", "result-actions");
  const filename = `comparison-${Object.keys(names).join("-").toLowerCase()}.md`;
  actions.append(action("Download", () => download(filename, result.markdown, "text/markdown;charset=utf-8")));
  header.append(company, element("h1", "report-question", result.question), facts, actions);

  const answer = reportSection("Answer");
  const shown = new Set();
  for (const statement of result.statements) {
    const block = element("div", "compare-statement");
    block.append(element("p", "finding-text", statement.text));
    for (const { row_id: id } of statement.rows) {
      if (!shown.has(id)) block.append(comparedFigures(rows[id], names));
      shown.add(id);
    }
    for (const id of statement.quote_ids) {
      const quote = quotes[id];
      block.append(element("blockquote", "finding-quote", `“${normalizeText(quote.text)}”`));
      appendLinks(block, [[quote.url, `${names[quote.ticker]} 10-K`]]);
    }
    answer.append(block);
  }
  if (!result.statements.length) answer.append(element("p", "empty-answer", "No statement could be supported with the evidence found."));
  compare.result.replaceChildren(header, answer);

  if (result.unanswered.length) {
    const open = reportSection("Not answered");
    const list = element("ul", "limits");
    for (const item of result.unanswered) list.append(element("li", "", item));
    open.append(list);
    compare.result.append(open);
  }
  const details = element("section", "report-section");
  if (result.rows.length) details.append(disclosure("All matching figures", comparisonTable(result.rows, result.companies)));
  const notes = element("ul", "limits");
  for (const note of [
    "Gemini split the question, chose what to look up and worded the answer. It may not write figures.",
    "MALAMO researched each company separately. Python matched the fiscal years, calculated the figures and checked each statement against them.",
    ...result.notes,
  ]) notes.append(element("li", "", note));
  details.append(disclosure("How this comparison was made", notes));
  compare.result.append(details);
  setComparisonStage("report");
  compare.result.focus({ preventScroll: true });
}

async function runComparison() {
  if (comparisonState.busy || comparisonBlocker()) return;
  const question = compare.question.value.trim();
  const issuers = companyFields.map((field) => field.issuer);
  comparisonState.busy = true;
  syncComparison();
  showComparisonError();
  const onProgress = startComparison(question, issuers);
  let result = null;
  try {
    await readResearch({ question, companies: issuers.map(({ ticker, cik }) => ({ ticker, cik })) }, (event) => {
      if (event.type === "activity") onProgress(event);
      else if (event.type === "error") throw new Error(event.message);
      else result = event.comparison;
    }, "/api/compare");
    if (!result) throw new Error("The connection ended before the comparison finished.");
    renderComparisonResult(result);
    announce("The comparison is ready.");
  } catch (error) {
    setComparisonStage("compose");
    showComparisonError(failure(error));
  } finally {
    clearInterval(comparisonState.timer);
    comparisonState.busy = false;
    syncComparison();
  }
}

async function loadComparisonExamples() {
  const response = await checkResponse(await fetch("/comparisons.json?v=1"));
  compare["example-list"].replaceChildren(...(await response.json()).map((example) => {
    const button = element("button", "starter");
    button.type = "button";
    button.append(
      element("span", "starter-title", example.companies.map((company) => displayName(company.name)).join(" and ")),
      element("span", "starter-text", example.question),
    );
    button.addEventListener("click", () => renderComparisonResult(example));
    return button;
  }));
  if (ui["compare-view"].dataset.stage === "compose") compare.examples.hidden = false;
}

const companyFields = [1, 2].map((number) => new CompanyField(number));
compare.question.addEventListener("input", syncComparison);
compare.form.addEventListener("submit", (event) => {
  event.preventDefault();
  void runComparison();
});
newComparison.addEventListener("click", () => {
  setComparisonStage("compose");
  companyFields[0].input.focus();
});
ui["nav-compare"].addEventListener("click", () => {
  switchView("compare");
  syncComparison();
});
syncComparison();
void loadComparisonExamples().catch(() => {});
