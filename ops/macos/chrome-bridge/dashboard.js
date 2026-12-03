const el = id => document.getElementById(id);
const number = new Intl.NumberFormat();
const format = value => value == null ? "—" : number.format(value);
const set = (id, text) => { el(id).textContent = text; };

function node(tag, text, css) {
  const result = document.createElement(tag);
  if (text != null) result.textContent = text;
  if (css) result.className = css;
  return result;
}

function draw(samples) {
  const canvas = el("throughput");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const context = canvas.getContext("2d");
  context.scale(ratio, ratio);
  context.font = "12px -apple-system, sans-serif";
  const pad = {left: 38, right: 6, top: 12, bottom: 24};
  if (!samples.length) {
    context.fillStyle = "#625449";
    context.fillText("Waiting for a timed Qwen response", 0, 26);
    return;
  }
  const plotHeight = height - pad.top - pad.bottom;
  const plotWidth = width - pad.left - pad.right;
  const max = Math.max(5, Math.ceil(Math.max(...samples.map(row => row.rate)) / 5) * 5);
  const end = Date.now();
  const cutoff = end - 3_600_000;
  const atX = sample => pad.left + Math.max(0, Math.min(1, (Date.parse(sample.at) - cutoff) / 3_600_000)) * plotWidth;
  const atY = rate => pad.top + (1 - rate / max) * plotHeight;
  [0, max / 2, max].forEach(value => {
    const y = atY(value);
    context.strokeStyle = "#d6c5a8";
    context.beginPath(); context.moveTo(pad.left, y); context.lineTo(width - pad.right, y); context.stroke();
    context.fillStyle = "#625449";
    context.fillText(String(value), 0, y + 4);
  });
  context.fillText("60 min ago", pad.left, height - 4);
  context.fillText("Now", width - 32, height - 4);
  context.strokeStyle = "#94622c";
  context.lineWidth = 2;
  context.beginPath();
  samples.forEach((row, index) => {
    if (index) context.lineTo(atX(row), atY(row.rate));
    else context.moveTo(atX(row), atY(row.rate));
  });
  context.stroke();
  context.fillStyle = "#94622c";
  const last = samples.at(-1);
  context.beginPath(); context.arc(atX(last), atY(last.rate), 3, 0, 2 * Math.PI); context.fill();
}

function drawActivity(id, hours, key, color) {
  const canvas = el(id);
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  ctx.font = '12px "Source Sans 3", sans-serif';
  const chartTop = 10, chartBottom = height - 22, left = 31;
  const step = (width - left - 3) / hours.length;
  const max = Math.max(5, Math.ceil(Math.max(...hours.map(hour => hour[key])) / 5) * 5);
  for (const value of [0, max / 2, max]) {
    const y = chartBottom - value / max * (chartBottom - chartTop);
    ctx.strokeStyle = "#d6c5a8";
    ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(width, y); ctx.stroke();
    ctx.fillStyle = "#625449"; ctx.fillText(value.toLocaleString(), 0, y + 4);
  }
  const label = new Intl.DateTimeFormat(undefined, {hour: "numeric"});
  hours.forEach((hour, i) => {
    const bar = hour[key] / max * (chartBottom - chartTop);
    ctx.fillStyle = color;
    ctx.fillRect(left + i * step + 1, chartBottom - bar, Math.max(1, step - 3), bar);
    if (i % 6 === 0) {
      ctx.fillStyle = "#625449";
      ctx.fillText(label.format(new Date(hour.at)), left + i * step, height - 4);
    }
  });
  canvas.setAttribute("aria-label", `${key} by hour: ${hours.map(hour =>
    `${label.format(new Date(hour.at))}: ${hour[key]}`).join(", ")}`);
}

function details(id, counts) {
  el(id).replaceChildren(...counts.map(([label, value]) => {
    const row = node("div");
    row.append(node("dt", label), node("dd", value ?? "—"));
    return row;
  }));
}

function drawCharts(payload) {
  draw(payload.model.samples.filter(row => row.rate !== null));
  drawActivity("article-chart", payload.activity.hours, "articles", "#94622c");
  drawActivity("reaction-chart", payload.activity.hours, "reactions", "#415d47");
}

function render(payload) {
  const {data, chrome, model, activity, translation_workers, at} = payload;
  const generation = model.samples.filter(row => row.rate !== null);
  const latestGeneration = generation.at(-1);
  const latestSample = model.samples.at(-1);
  set("events", format(data.events));
  set("reports", `${format(data.reports)} articles · ${format(data.recent_reports)} in 24 h`);
  set("reactions", format(data.reactions));
  set("recent-reactions", `${format(data.recent_reactions)} posted in 24 h`);
  set("visits", format(chrome.pages_opened));
  set("visit-detail", chrome.pages_opened == null ? "Waiting for a Chrome scan" :
    `${format(chrome.pages_read)} with results · ${format(chrome.pages_blocked)} blocked`);
  set("speed", latestGeneration ? latestGeneration.rate.toFixed(1) : "—");
  set("speed-detail", latestGeneration ? `Est. tok/s last · ${model.median.toFixed(1)} median` : "Waiting for a generation sample");
  set("translation-workers", translation_workers == null ? "Worker count unavailable" :
    `${translation_workers} active ${translation_workers === 1 ? "worker" : "workers"}`);
  set("translations-summary", `${format(data.translations.reduce((sum, [,count]) => sum + count, 0))} cached translations · ${format(data.translated_titles)} headlines · ${data.translations.length} languages`);
  const max = Math.max(1, ...data.translations.map(([,count]) => count));
  el("languages").replaceChildren(...data.translations.map(([language,count]) => {
    const progress = node("progress");
    progress.value = count;
    progress.max = max;
    progress.setAttribute("aria-label", `${language}: ${format(count)} cached translations`);
    const row = node("div", null, "bar");
    row.append(node("span", language), progress, node("span", format(count)));
    return row;
  }));
  drawCharts(payload);
  const seconds = value => value == null ? null : value.toFixed(1) + " s";
  details("model-stats", [
    ["First token · median", seconds(model.first_p50)],
    ["Request latency · p95", seconds(model.latency_p95)],
    ["End-to-end · last", latestSample ? latestSample.effective.toFixed(1) + " tok/s" : null],
  ]);
  set("model-summary", latestGeneration ?
    `${generation.length} generation samples · Last: ${latestGeneration.task} · Speed is estimated from the streamed output window.` :
    `${model.requests} requests recorded · Waiting for first and last output timings.`);
  set("activity-detail", activity.platforms.length ?
    activity.platforms.map(([platform, count]) => `${platform} ${format(count)}`).join("  ·  ") :
    "No reactions posted in this window.");
  const stages = [
    ["URL visits", chrome.pages_opened], ["Pages with results", chrome.pages_read],
    ["Candidates", chrome.reaction_candidates], ["Reviewed", chrome.reviewed], ["Saved", chrome.saved],
  ];
  el("pipeline").replaceChildren(...stages.map(([label,value], index) => {
    const max = index < 2 ? chrome.pages_opened : Math.max(chrome.reaction_candidates || 0, chrome.reviewed || 0, chrome.saved || 0);
    const progress = node("progress");
    progress.max = Math.max(1, max || 0);
    progress.value = value || 0;
    progress.setAttribute("aria-label", `${label}: ${format(value)}`);
    const heading = node("span");
    heading.append(node("span", label), node("strong", format(value)));
    const stage = node("div", null, "stage");
    stage.append(heading, progress);
    return stage;
  }));
  details("discovery", [
    ["Site rate-limit or access notices", format(chrome.pages_blocked)],
    ["Local review queue busy responses", format(chrome.queue_busy)],
    ["Trending hashtag observations", format(chrome.hashtags)],
    ["Tracked publisher feeds", format(data.feeds)],
    ["Verified discussion URLs", format(data.threads)],
  ]);
  el("sources").replaceChildren(...data.sources.map(([source, state, detail]) => {
    const row = node("div", null, "source");
    const heading = node("header");
    const label = {"Public Reddit and X collection": "Direct Reddit and X results",
      "Public Reddit and X poll": "Direct Reddit and X worker"}[source] || source;
    heading.append(node("strong", label), node("span", state, state === "connected" ? "pill" : "pill warn"));
    row.append(heading, node("p", detail));
    return row;
  }));
  set("db-state", data.snapshot ? "Checkpointed snapshot" : "Live SQLite");
  set("updated", new Date(at).toLocaleTimeString());
  set("connection", "Connected");
  el("connection").className = "pill";
}

let latest;
async function refresh() {
  try {
    const response = await fetch("/console/status", {cache: "no-store", signal: AbortSignal.timeout(4500)});
    if (!response.ok) throw new Error();
    latest = await response.json();
    render(latest);
  } catch {
    set("connection", latest ? "Stale · retrying" : "Unavailable · retrying");
    el("connection").className = "pill warn";
  } finally {
    setTimeout(refresh, 5000);
  }
}
window.addEventListener("resize", () => { if (latest) drawCharts(latest); });
refresh();

const tagState = {kind: "hashtag", tag: "", query: "", request: 0};

function selectTag(kind, tag = "") {
  tagState.kind = kind;
  tagState.tag = tag;
  tagState.query = "";
  el("tag-search").value = "";
  el("hashtag-mode").setAttribute("aria-pressed", String(kind === "hashtag"));
  el("keyword-mode").setAttribute("aria-pressed", String(kind === "keyword"));
  loadTags();
}

function tagButton(label, handle, selected, trending = false) {
  const button = node("button", label, trending ? "trend" : "");
  button.type = "button";
  if (selected != null) button.setAttribute("aria-pressed", String(selected));
  button.addEventListener("click", handle);
  return button;
}

function paintTags({tags, selected, emotions, reactions}) {
  el("tag-options").replaceChildren(...tags.map(tag => tagButton(
    `${tag.label} · ${format(tag.count)}${tag.trending ? " · X trend" : ""}`,
    () => { tagState.tag = tag.id; loadTags(); }, tag.id === selected?.id, tag.trending)));
  set("tag-heading", selected ? `Emotions · ${selected.label}` : "Emotions by tag");
  const scope = tagState.kind === "hashtag" ? "Exact hashtags in reaction text." : "Context from the associated story and its tags.";
  set("tag-detail", selected ? `${format(selected.count)} distinct reactions. ${scope}` : `No matching tags. ${scope}`);
  el("tag-emotions").replaceChildren(...emotions.map(([emotion, count]) => {
    const bar = node("div", null, "bar");
    const progress = node("progress");
    progress.value = count;
    progress.max = selected.count;
    progress.setAttribute("aria-label", `${emotion}: ${count} of ${selected.count}`);
    bar.append(node("span", emotion), progress, node("span", format(count)));
    return bar;
  }));
  el("tag-reactions").replaceChildren(...reactions.map(reaction => {
    const item = node("article", null, "reaction-row");
    const meta = [reaction.platform, reaction.emotion, new Date(reaction.at).toLocaleString()].join(" · ");
    const title = node("strong", reaction.title);
    if (reaction.url) {
      const link = node("a", meta);
      link.href = reaction.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      item.append(title, node("br"), link);
    } else {
      item.append(title, node("br"), node("span", meta));
    }
    const chips = node("div", null, "reaction-tags");
    chips.append(...reaction.hashtags.map(tag => tagButton("#" + tag, () => selectTag("hashtag", tag))));
    chips.append(...reaction.keywords.map(term => tagButton(term.label, () => selectTag("keyword", term.id))));
    item.append(node("p", reaction.text), chips);
    return item;
  }));
}

async function loadTags() {
  const request = ++tagState.request;
  const params = new URLSearchParams({kind: tagState.kind, tag: tagState.tag, q: tagState.query});
  try {
    const response = await fetch("/console/tags?" + params, {signal: AbortSignal.timeout(5000)});
    if (!response.ok) throw new Error();
    const payload = await response.json();
    if (request === tagState.request) paintTags(payload);
  } catch {
    if (request === tagState.request) set("tag-detail", "Tags are temporarily unavailable.");
  }
}

el("hashtag-mode").addEventListener("click", () => selectTag("hashtag"));
el("keyword-mode").addEventListener("click", () => selectTag("keyword"));
let tagTimer;
el("tag-search").addEventListener("input", event => {
  tagState.query = event.target.value;
  tagState.tag = "";
  clearTimeout(tagTimer);
  tagTimer = setTimeout(loadTags, 180);
});
loadTags();
setInterval(loadTags, 30_000);
