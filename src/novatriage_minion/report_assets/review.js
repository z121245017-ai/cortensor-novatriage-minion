"use strict";
const byId = id => document.getElementById(id);
const data = JSON.parse(byId("data").textContent);
const report = JSON.parse(data.json);
const audit = report.solidity_audit || report;
const { view } = data;
const findings = audit.findings;
const query = byId("query");
const openOnly = byId("open");
const key = "novatriage.review.v1." + data.id;

function append(parent, tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  parent.append(node);
}

document.title = view.target + " · NovaTriage";
byId("verdict").textContent = view.verdict.replaceAll("_", " ");
byId("verdict").dataset.level = view.verdict;
byId("tier").textContent = view.tier;
byId("target").textContent = view.target;
byId("summary").textContent = view.summary;
byId("score").textContent = view.score;
byId("meter").dataset.level = view.tier;
byId("meter").setAttribute("stroke-dasharray", view.score + " 100");

byId("gaps").hidden = !view.gaps.length;
for (const gap of view.gaps) append(document.querySelector("#gaps ul"), "li", gap);
for (const [name, value] of view.evidence) {
  append(byId("evidence"), "dt", name);
  append(byId("evidence"), "dd", value);
}
for (const step of report.delegations || []) {
  append(byId("history"), "li", [step.agent_name, step.run_state, step.summary].join(" · "));
  document.querySelector("details").hidden = false;
}

// Local file storage varies by browser. Keep the checklist usable without it.
const storage = byId("storage");
function restore() {
  try {
    const saved = JSON.parse(localStorage.getItem(key) || "[]");
    if (Array.isArray(saved) && saved.every(i => Number.isInteger(i) && i >= 0 && i < findings.length)) {
      storage.textContent = "Progress is local to this browser.";
      return new Set(saved);
    }
  } catch {
    // Disabled storage and invalid JSON must never obscure the report.
  }
  storage.textContent = "No saved progress could be restored.";
  return new Set();
}

function save() {
  try {
    if (reviewed.size) localStorage.setItem(key, JSON.stringify([...reviewed]));
    else localStorage.removeItem(key);
    storage.textContent = "Progress saved in this browser.";
  } catch {
    storage.textContent = "Storage unavailable. Progress lasts until you close or reload this tab.";
  }
}

const reviewed = restore();
const rows = findings.map((item, index) => {
  const row = byId("row").content.firstElementChild.cloneNode(true);
  row.querySelector(".title").textContent = item.title;
  const tag = row.querySelector(".tag");
  tag.textContent = tag.dataset.level = item.severity;
  row.querySelector(".reference").textContent = "L" + item.line + " · " + item.rule_id;
  row.querySelector("pre").textContent = item.snippet;
  row.querySelector("pre").hidden = !item.snippet;
  row.querySelector("p").textContent = item.remediation;
  const box = row.querySelector("input");
  box.checked = reviewed.has(index);
  box.addEventListener("change", () => {
    if (box.checked) reviewed.add(index);
    else reviewed.delete(index);
    save();
    update();
    if (row.hidden) {
      const next = rows.slice(index + 1).find(r => !r.row.hidden);
      (next?.box || openOnly).focus();
    }
  });
  byId("items").append(row);
  return { row, box, text: row.textContent.toLowerCase() };
});

function update() {
  const term = query.value.toLowerCase().trim();
  let visible = 0;
  for (const { row, box, text } of rows) {
    row.classList.toggle("reviewed", box.checked);
    row.hidden = (openOnly.checked && box.checked) || !text.includes(term);
    if (!row.hidden) visible++;
  }
  const total = rows.length;
  byId("count").textContent = visible === total ? total : visible + " of " + total;
  byId("total").textContent = reviewed.size + " / " + total;
  const bar = document.querySelector("progress");
  bar.max = total || 1;
  bar.value = reviewed.size;
  byId("empty").hidden = visible !== 0;
  byId("reset").hidden = !total;
  if (!total) {
    document.querySelector("#empty p").textContent = "No findings were recorded in this scan.";
  } else if (openOnly.checked && reviewed.size === total) {
    document.querySelector("#empty p").textContent = "Every finding has been reviewed.";
  } else {
    document.querySelector("#empty p").textContent = "No matching findings. Try another title, rule or line.";
  }
}

byId("progress").hidden = byId("filter").hidden = query.parentElement.hidden = !rows.length;
function clearFilters() {
  query.value = "";
  openOnly.checked = false;
  update();
  query.focus();
}
byId("reset").addEventListener("click", clearFilters);
query.addEventListener("input", update);
openOnly.addEventListener("change", update);
document.addEventListener("keydown", event => {
  if (!rows.length || event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
  if (event.key === "/" && event.target !== query) {
    event.preventDefault();
    query.focus();
  } else if (event.key === "Escape" && (query.value || openOnly.checked)) {
    event.preventDefault();
    clearFilters();
  }
});
update();

// Downloads use the exact CLI bytes, independent of filters and review progress.
function download(content, type, extension) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([content], { type: type + ";charset=utf-8" }));
  link.download = "novatriage-" + data.id.slice(0, 10) + extension;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
byId("json").onclick = () => download(data.json, "application/json", ".json");
byId("markdown").onclick = () => download(data.markdown, "text/markdown", ".md");
