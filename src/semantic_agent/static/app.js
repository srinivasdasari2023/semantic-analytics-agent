"use strict";

const $ = (id) => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";
const COLOURS = ["--s1", "--s2", "--s3", "--s4", "--s5"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
let dataset = null;
let conversation = "";

// All text from data is set with textContent, so nothing in a file can become markup.
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  Object.assign(node, props);
  node.append(...children);
  return node;
}

function shape(tag, attributes, text) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

async function call(path, options = {}) {
  const headers = { ...options.headers };
  if ($("token").value) headers.Authorization = `Bearer ${$("token").value}`;
  const response = await fetch(path, { ...options, headers });
  if (response.status === 401) {
    $("token").hidden = false;
    $("token").focus();
    throw new Error("This server needs an access token. Enter it at the top and try again.");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof body.detail === "string" ? body.detail : "The request failed.";
    throw new Error(detail);
  }
  return body;
}

const post = (path, body) =>
  call(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
  });

function add(node) {
  $("log").append(node);
  node.scrollIntoView({ block: "nearest" });
  return node;
}

function busy(on) {
  $("demo").disabled = $("files").disabled = on;
  $("question").disabled = $("send").disabled = on || !dataset;
}

async function open(request, message) {
  busy(true);
  const waiting = add(el("div", { className: "reply" }, el("p", { textContent: message })));
  try {
    dataset = await request();
    conversation = Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
    showModel();
    waiting.replaceChildren(el("p", { textContent: dataset.about }), choices(dataset.suggestions));
  } catch (error) {
    waiting.replaceChildren(el("p", { textContent: error.message }));
  }
  busy(false);
  if (dataset) $("question").focus();
}

function choices(options) {
  const box = el("div", { className: "options" });
  for (const text of options) box.append(el("button", { textContent: text, onclick: () => ask(text) }));
  return box;
}

async function ask(text) {
  if (!dataset || $("send").disabled) return;
  busy(true);
  add(el("div", { className: "asked", textContent: text }));
  const box = add(el("div", { className: "reply" }, el("p", { textContent: "Working it out…" })));
  try {
    const reply = await post(`datasets/${dataset.id}/ask`, { question: text, conversation });
    box.replaceChildren(...render(reply));
  } catch (error) {
    box.replaceChildren(el("p", { textContent: error.message }));
  }
  box.scrollIntoView({ block: "nearest" });
  busy(false);
  $("question").focus();
}

// ---- values ----

function figure(value, unit) {
  if (value === null || value === undefined) return "no value";
  if (typeof value !== "number") return String(value);
  const places = (n) => value.toLocaleString("en-US", { minimumFractionDigits: n, maximumFractionDigits: n });
  if (unit === "share") return `${(value * 100).toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}%`;
  if (unit === "percent") return `${places(1)}%`;
  if (Number.isInteger(value)) return places(0);
  return Math.abs(value) >= 1 || unit === "money" ? places(2) : value.toPrecision(3);
}

function short(value, unit) {
  if (unit === "share" || unit === "percent") {
    return `${+(value * (unit === "share" ? 100 : 1)).toFixed(1)}%`;
  }
  return value.toLocaleString("en-US", { notation: Math.abs(value) >= 10000 ? "compact" : "standard", maximumFractionDigits: 2 });
}

function when(value, grain) {
  if (value === null) return "no date";
  const [year, month, day] = String(value).slice(0, 10).split("-").map(Number);
  if (!day) return String(value);
  if (grain === "year") return String(year);
  if (grain === "quarter") return `Q${Math.ceil(month / 3)} ${year}`;
  if (grain === "month") return `${MONTHS[month - 1]} ${year}`;
  return `${day} ${MONTHS[month - 1]} ${year}`;
}

function cell(value, column, grain) {
  if (column.kind === "time") return when(value, grain);
  if (value === null) return column.kind === "metric" ? "no value" : "(not recorded)";
  if (typeof value === "boolean") return value ? "yes" : "no";
  return column.kind === "group" ? String(value) : figure(value, column.unit);
}

// ---- one reply ----

function render(reply) {
  const parts = [el("p", { textContent: reply.text })];
  const chart = reply.chart && draw(reply);
  if (chart) parts.push(chart);
  if (reply.rows.length > 1 || reply.columns.length > 2) {
    const grid = table(reply);
    parts.push(chart ? el("details", {}, el("summary", { textContent: "Show the figures" }), grid) : grid);
  }
  if (reply.notes.length) {
    parts.push(el("ul", { className: "notes" }, ...reply.notes.map((n) => el("li", { textContent: n }))));
  }
  if (reply.options.length) parts.push(choices(reply.options));
  if (reply.sql) {
    const values = Object.keys(reply.params).length ? `\n\n-- values: ${JSON.stringify(reply.params)}` : "";
    parts.push(el("details", {},
      el("summary", { textContent: "How this was worked out" }),
      el("pre", { textContent: reply.sql + values })));
  }
  return parts;
}

function table(reply) {
  const numeric = (c) => !["group", "time"].includes(c.kind);
  const head = el("tr", {}, ...reply.columns.map((c) =>
    el("th", { textContent: c.label, scope: "col", className: numeric(c) ? "num" : "" })));
  const rows = reply.rows.map((row) => el("tr", {}, ...row.map((value, i) =>
    el("td", {
      textContent: cell(value, reply.columns[i], reply.grain),
      className: typeof value === "number" && numeric(reply.columns[i]) ? "num" : "",
    }))));
  return el("div", { className: "scroll", tabIndex: 0 },
    el("table", {}, el("thead", {}, head), el("tbody", {}, ...rows)));
}

// ---- charts ----

function draw(reply) {
  const at = (kind) => reply.columns.findIndex((c) => c.kind === kind);
  const driver = at("change") >= 0 && reply.query?.kind === "drivers";
  const measure = driver ? at("change") : at("metric");
  const unit = reply.columns[at("metric")].unit;
  return reply.chart === "line"
    ? line(reply, at("time"), at("group"), at("running") >= 0 ? at("running") : measure, unit)
    : bars(reply, at("group") >= 0 ? at("group") : at("time"), measure, unit);
}

function tooltip(event, text) {
  const tip = $("tip");
  tip.textContent = text;
  tip.style.whiteSpace = "pre";
  tip.hidden = false;
  const left = Math.min(event.clientX + 14, innerWidth - tip.offsetWidth - 8);
  tip.style.left = `${Math.max(8, left)}px`;
  tip.style.top = `${Math.max(8, event.clientY - tip.offsetHeight - 10)}px`;
}
const hideTip = () => { $("tip").hidden = true; };

const cut = (text, size) => (text.length > size ? `${text.slice(0, size - 1)}…` : text);

function bars(reply, label, measure, unit) {
  const rows = reply.rows.filter((r) => typeof r[measure] === "number").slice(0, 15);
  if (rows.length < 2) return null;
  const width = 760, left = 190, right = 90, step = 28;
  const low = Math.min(0, ...rows.map((r) => r[measure]));
  const high = Math.max(0, ...rows.map((r) => r[measure]));
  // Room on the left for the figures of negative bars.
  const start = left + (low < 0 ? 80 : 0);
  const x = (v) => start + ((v - low) / (high - low || 1)) * (width - start - right);
  const height = rows.length * step + 4;
  const name = reply.columns[measure].label;
  const svg = shape("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": `Bar chart of ${name}` });
  rows.forEach((row, i) => {
    const y = i * step + 2, value = row[measure], text = cell(row[label], reply.columns[label], reply.grain);
    const from = x(Math.min(0, value)), size = Math.max(1, Math.abs(x(value) - x(0)));
    const r = Math.min(4, size), up = value >= 0, end = up ? from + size : from, base = up ? from : from + size;
    const inner = up ? end - r : end + r;
    const group = shape("g", {});
    group.append(
      shape("rect", { x: 0, y, width, height: step, fill: "transparent" }),
      shape("text", { x: left - 10, y: y + 18, "text-anchor": "end" }, cut(text, 26)),
      shape("path", {
        d: `M${base} ${y + 5}H${inner}Q${end} ${y + 5} ${end} ${y + 5 + r}V${y + 23 - r}Q${end} ${y + 23} ${inner} ${y + 23}H${base}Z`,
        style: "fill: var(--s1)",
      }),
      shape("text", { x: end + (up ? 6 : -6), y: y + 18, class: "value", "text-anchor": up ? "start" : "end" }, short(value, unit)),
    );
    group.addEventListener("pointermove", (e) => tooltip(e, `${text}\n${name}: ${figure(value, unit)}`));
    group.addEventListener("pointerleave", hideTip);
    svg.append(group);
  });
  svg.append(shape("line", { x1: x(0), x2: x(0), y1: 0, y2: height, style: "stroke: var(--line)" }));
  const box = el("div", {}, svg);
  if (reply.rows.length > rows.length) {
    box.append(el("p", { className: "sub", textContent: `The chart shows ${rows.length} of ${reply.rows.length} rows.` }));
  }
  return box;
}

function ticks(low, high) {
  const rough = (high - low || 1) / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= rough);
  const out = [];
  for (let i = Math.floor(low / step); i <= Math.ceil(high / step); i++) out.push(i * step);
  return out;
}

function line(reply, time, group, measure, unit) {
  const rows = reply.rows.filter((r) => r[time] !== null && typeof r[measure] === "number");
  const times = [...new Set(rows.map((r) => r[time]))].sort();
  const names = group < 0 ? [null] : [...new Set(rows.map((r) => r[group]))];
  // More lines than this cannot be told apart, so the table is shown instead.
  if (times.length < 2 || names.length > COLOURS.length) return null;
  const width = 760, height = 260, left = 62, right = 20, top = 12, bottom = 30;
  const values = rows.map((r) => r[measure]);
  const scale = ticks(Math.min(0, ...values), Math.max(...values, 0));
  const low = scale[0], high = scale[scale.length - 1];
  // Position by date, so that missing periods leave a gap of the right width.
  const day = (t) => Date.parse(String(t).slice(0, 10));
  const first = day(times[0]), span = day(times[times.length - 1]) - first || 1;
  const x = (t) => left + ((day(t) - first) / span) * (width - left - right);
  const y = (v) => top + ((high - v) / (high - low || 1)) * (height - top - bottom);
  const title = reply.columns[measure].label;
  const svg = shape("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": `Line chart of ${title}` });
  for (const v of scale) {
    svg.append(
      shape("line", { x1: left, x2: width - right, y1: y(v), y2: y(v), style: "stroke: var(--line)" }),
      shape("text", { x: left - 8, y: y(v) + 4, "text-anchor": "end" }, short(v, unit)),
    );
  }
  const every = Math.ceil(times.length / 7);
  times.forEach((t, i) => {
    if (i % every) return;
    svg.append(shape("text", { x: x(t), y: height - 8, "text-anchor": i ? "middle" : "start" }, when(t, reply.grain)));
  });
  names.forEach((name, i) => {
    const points = rows.filter((r) => group < 0 || r[group] === name).sort((a, b) => (a[time] < b[time] ? -1 : 1));
    const colour = `var(${COLOURS[i]})`;
    svg.append(shape("path", {
      d: points.map((r, n) => `${n ? "L" : "M"}${x(r[time])} ${y(r[measure])}`).join(""),
      style: `fill: none; stroke: ${colour}; stroke-width: 2; stroke-linejoin: round`,
    }));
    const last = points[points.length - 1];
    svg.append(shape("circle", { cx: x(last[time]), cy: y(last[measure]), r: 4, style: `fill: ${colour}; stroke: var(--surface); stroke-width: 2` }));
  });
  const cross = shape("line", { y1: top, y2: height - bottom, style: "stroke: var(--muted); visibility: hidden" });
  const plot = shape("rect", { x: left, y: 0, width: width - left, height, fill: "transparent" });
  plot.addEventListener("pointermove", (e) => {
    const box = svg.getBoundingClientRect();
    const here = ((e.clientX - box.left) / box.width) * width;
    const near = times.reduce((a, b) => (Math.abs(x(b) - here) < Math.abs(x(a) - here) ? b : a));
    cross.setAttribute("x1", x(near));
    cross.setAttribute("x2", x(near));
    cross.style.visibility = "visible";
    const lines = rows.filter((r) => r[time] === near).map((r) =>
      `${group < 0 ? title : r[group] ?? "(not recorded)"}: ${figure(r[measure], unit)}`);
    tooltip(e, [when(near, reply.grain), ...lines].join("\n"));
  });
  plot.addEventListener("pointerleave", () => { cross.style.visibility = "hidden"; hideTip(); });
  svg.append(cross, plot);
  const box = el("div", {});
  if (names.length > 1) {
    box.append(el("div", { className: "legend" }, ...names.map((name, i) => {
      const mark = el("i");
      mark.style.background = `var(${COLOURS[i]})`;
      return el("span", {}, mark, String(name ?? "(not recorded)"));
    })));
  }
  box.append(svg);
  return box;
}

// ---- the detected model ----

function item(title, sub, ...more) {
  return el("li", {}, title, el("div", { className: "sub", textContent: sub }), ...more);
}

function linkItem(rel) {
  const title = `${rel.table}.${rel.column} → ${rel.parent}`;
  const sub = `${Math.round(rel.confidence * 100)}% confidence. ${rel.evidence}`;
  if (rel.active) return item(title, sub);
  return item(title, sub, el("button", {
    textContent: "Use this link",
    onclick: () => open(
      () => post(`datasets/${dataset.id}/links`, { table: rel.table, column: rel.column }),
      "Adding the link…"),
  }));
}

function showModel() {
  const { model } = dataset;
  const parts = [];
  const section = (title, items) => {
    if (items.length) parts.push(el("h2", { textContent: `${title} (${items.length})` }), el("ul", {}, ...items));
  };
  section("Tables", model.tables.map((t) =>
    item(t.name, `${t.rows.toLocaleString("en-US")} rows. Key: ${(t.key ?? []).join(" + ") || "none found"}`)));
  section("Links in use", model.relationships.filter((r) => r.active).map(linkItem));
  section("Possible links, not used", model.relationships.filter((r) => !r.active).map(linkItem));
  section("Metrics", model.metrics.map((m) => item(m.label, m.reason ? `${m.table}: ${m.reason}` : m.table)));
  section("Changed while reading", model.notes.map((n) => el("li", { textContent: n })));
  parts.push(el("h2", { textContent: "Correct the model" }), el("p", {
    className: "sub",
    textContent: "Download it as YAML, edit it, and start the program with --model.",
  }), el("button", { textContent: "Download model", onclick: download }));
  $("model").replaceChildren(...parts);
}

async function download() {
  const token = $("token").value;
  const response = await fetch(`datasets/${dataset.id}/model.yaml`, token ? { headers: { Authorization: `Bearer ${token}` } } : {});
  if (!response.ok) return;
  const url = URL.createObjectURL(await response.blob());
  el("a", { href: url, download: "semantic-model.yaml" }).click();
  URL.revokeObjectURL(url);
}

$("demo").onclick = () => open(() => post("datasets/demo"), "Creating the example company…");
$("files").onchange = () => {
  const body = new FormData();
  for (const file of $("files").files) body.append("files", file);
  $("files").value = "";
  open(() => call("datasets", { method: "POST", body }), "Reading the files…");
};
$("form").onsubmit = (event) => {
  event.preventDefault();
  const text = $("question").value.trim();
  if (!text) return;
  $("question").value = "";
  ask(text);
};

// Data given on the command line is already open under this name.
async function start() {
  try {
    const found = await call("datasets/start");
    open(async () => found, "Opening…");
  } catch (error) {
    if (!$("token").hidden) add(el("div", { className: "reply" }, el("p", { textContent: error.message })));
  }
}
$("token").onchange = () => { if (!dataset) start(); };
start();
