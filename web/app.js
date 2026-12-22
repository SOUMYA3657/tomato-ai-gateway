const $ = (s) => document.querySelector(s),
  page = $("#page"),
  drawer = $("#drawer");
let health = {},
  stats = {},
  admin = null,
  token = "",
  key = "",
  tab = "Overview",
  timer;
const esc = (x) =>
  String(x ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const money = (x) => "₹" + Number(x || 0).toFixed(5);
const percent = (a, b) => (b ? ((100 * a) / b).toFixed(1) + "%" : "—");
const chip = (text, kind = "") =>
  `<span class="tag ${kind}">${esc(text)}</span>`;
const panel = (s) => `<section class="panel">${s}</section>`;
const heading = (h, p, extra = "") =>
  `<div class="title"><div><h1>${h}</h1><p>${p}</p></div>${extra}</div>`;
const button = (text, id, cls = "primary") =>
  `<button class="${cls}" id="${id}">${text}</button>`;
const pre = (x) =>
  `<pre>${esc(typeof x === "string" ? x : JSON.stringify(x, null, 2))}</pre>`;
const table = (head, rows) =>
  `<div class="scroll"><table><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
const row = (cells, attr = "") =>
  `<tr ${attr}>${cells.map((c) => `<td>${c}</td>`).join("")}</tr>`;
const field = (name, label, val = "", type = "text") =>
  `<label>${label}<input name="${name}" type="${type}" step="any" value="${esc(val)}"></label>`;
const area = (name, label, val = "", lines = 4) =>
  `<label>${label}<textarea name="${name}" rows="${lines}">${esc(val)}</textarea></label>`;
const select = (name, label, opts, val) =>
  `<label>${label}<select name="${name}">${opts.map((o) => `<option ${o === val ? "selected" : ""}>${esc(o)}</option>`).join("")}</select></label>`;
function notify(msg) {
  clearTimeout(timer);
  $("#toast").textContent = msg;
  $("#toast").style.display = "block";
  timer = setTimeout(() => ($("#toast").style.display = "none"), 4800);
}
function modal(html) {
  $("#inside").innerHTML = html;
  drawer.showModal();
}
$(".close").onclick = () => drawer.close();
async function api(url, method = "GET", body) {
  const headers = { "Content-Type": "application/json" };
  if (url.startsWith("/api/admin")) headers.Authorization = "Bearer " + token;
  const r = await fetch(url, { method, headers, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok)
    throw Error(
      data.detail || data.error?.message || "Request failed (" + r.status + ")",
    );
  return data;
}
function bind(selector, fn, event = "onclick") {
  const el = $(selector);
  el[event] = async (e) => {
    e.preventDefault();
    const b = e.submitter || el;
    b.disabled = true;
    try {
      await fn(e);
    } catch (err) {
      if (drawer.open) drawer.close();
      notify(err.message);
    } finally {
      b.disabled = false;
    }
  };
}
const icons = {
  Overview: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  Playground: "M5 4v16l15-8z",
  Traces: "M2 12h5l3-8 4 16 3-8h5",
  "Refund agent": "M4 7h16v13H4z M9 12v2 M15 12v2 M12 3v4 M2 11v5 M22 11v5",
  "Prompts & evals": "M4 4h16v16H4z M8 9h8 M8 13h5 M8 16h3",
  "Teams & keys":
    "M2 20v-3q0-4 7-4t7 4v3 M9 3a4 4 0 1 0 .01 0 M16 4q7 3 0 7 M18 14q4 1 4 6",
};
$("#nav").innerHTML = Object.keys(icons)
  .map(
    (k) =>
      `<button data-tab="${k}"><svg viewBox="0 0 24 24"><path d="${icons[k]}"/></svg>${k}</button>`,
  )
  .join("");
$("#nav").onclick = (e) => {
  const el = e.target.closest("button");
  if (el) go(el.dataset.tab);
};
function name(id) {
  return esc(
    admin?.teams.find((x) => x.id === id)?.name ||
      stats.names[id] ||
      "Unauthenticated",
  );
}
function traces(n = 80) {
  const data = stats.recent.slice(0, n);
  if (!data.length)
    return '<div class="empty">Send a request in Playground or run a refund to see traces here.</div>';
  return table(
    [
      "Time",
      "Team",
      "Route",
      "Provider",
      "Latency",
      "Tokens",
      "Cost",
      "Cache",
      "Status",
    ],
    data.map((t) =>
      row(
        [
          new Date(t.ts * 1000).toLocaleTimeString(),
          name(t.team),
          esc(t.route),
          esc(t.provider || "—") + (t.fallback ? " ↪" : ""),
          t.ms + " ms",
          t.tokens,
          money(t.inr),
          chip(t.cache, t.cache === "hit" ? "good" : ""),
          chip(t.status, t.status >= 400 ? "warn" : "good"),
        ],
        `data-id="${t.id}" tabindex="0"`,
      ),
    ),
  );
}
const traceLinks = (ids) =>
  ids.map((id) => id
    ? `<button class="bare mono" data-trace="${esc(id)}">${esc(id)}</button>`
    : "<span>No trace returned</span>").join("<br>");
async function viewTrace(el) {
  if (!el) return;
  const id = el.dataset.id || el.dataset.trace;
  try {
    const t = stats.recent.find((x) => x.id === id) ||
      await api("/api/traces/" + encodeURIComponent(id));
    modal(
      "<h2>Request trace</h2><p>Metadata only. Message content stays out of traces.</p>" +
        pre(t),
    );
  } catch (err) {
    notify(err.message);
  }
}
page.addEventListener("click", (e) =>
  viewTrace(e.target.closest("tr[data-id],button[data-trace]")),
);
page.addEventListener("keydown", (e) => {
  if (e.key === "Enter") viewTrace(e.target.closest("tr[data-id]"));
});
function overview() {
  const s = stats.summary,
    peak = Math.max(1, ...stats.hourly.map((h) => h.count));
  const cards = [
    [
      "Requests",
      s.count.toLocaleString(),
      s.fallbacks + (s.fallbacks === 1 ? " fallback" : " fallbacks"),
    ],
    [
      "Latency · p95",
      Math.round(s.p95) + " ms",
      "p50  ·  " + Math.round(s.p50) + " ms",
    ],
    ["Total spend", money(s.spend), s.tokens.toLocaleString() + " tokens"],
    [
      "Cache hit rate",
      percent(s.hits, s.eligible),
      s.hits + " hits / " + s.eligible + " eligible",
    ],
  ];
  const teams = stats.teams.sort((a, b) => b.spend - a.spend);
  page.innerHTML =
    heading(
      "Gateway overview",
      "Last 24 hours · " +
        (health.mode === "mock"
          ? "Simulated provider usage"
          : "Provider usage at configured rates"),
      button("▷  Run demo", "demo"),
    ) +
    `<div class="cards">${cards.map(([label, value, sub]) => panel(`<span class="muted">${label}</span><div class="metric">${value}</div><small>${sub}</small>`)).join("")}</div>
 <div class="split"><section class="panel"><div class="flex"><h2>Request volume</h2>${chip("Error rate  " + percent(s.errors, s.count), s.errors ? "warn" : "good")}</div>
 <div class="chart">${stats.hourly.map((h, i) => `<div class="bar" title="${24 - i}h ago · ${h.count} requests" style="height:${(h.count / peak) * 100}%"></div>`).join("")}</div><div class="flex axis"><span>24h ago</span><span>18h</span><span>12h</span><span>6h</span><span>Now</span></div></section>
 ${panel(`<div class="flex"><h2>Spend by team</h2>${chip(teams.length + (teams.length === 1 ? " team" : " teams"))}</div><br><div class="scroll" style="max-height:192px">${teams.map((t) => `<div class="flex"><b>${name(t.label)}</b><span>${money(t.spend)}</span></div><div class="track"><div style="width:${(100 * t.spend) / (s.spend || 1)}%"></div></div>`).join("") || '<div class="empty">No team spend yet.</div>'}</div>`)}</div>` +
    panel(
      `<div class="flex"><h2>Recent requests</h2>${button("All traces →", "all", "bare")}</div>${traces(6)}`,
    );
  bind("#all", () => go("Traces"));
  bind("#demo", async () => {
    if (!health.hooks)
      throw Error("Enable evaluation hooks for the quick demo.");
    if (
      health.mode === "live" &&
      !confirm(
        "Run three requests using a new trial key? Provider charges apply.",
      )
    )
      return;
    key = (await api("/api/eval/team", "POST", {})).api_key;
    for (const [q, chaos] of [
      ["What is the capital of France?", ""],
      ["Please what is the capital of France?", ""],
      ["Reply with OK.", "groq"],
    ]) {
      const r = await chat(q, "auto", false, chaos);
      if (!r.ok) throw Error((await r.json()).error.message);
    }
    await new Promise((done) => setTimeout(done, 300));
    await go("Overview");
    notify("Three requests complete. Open a trace for details.");
  });
}
async function chat(q, model, stream, chaos, route = "default") {
  const headers = {
    Authorization: "Bearer " + key,
    "Content-Type": "application/json",
  };
  if (chaos) headers["X-Tomato-Chaos"] = "fail-provider=" + chaos;
  return fetch("/v1/chat/completions", {
    method: "POST",
    headers,
    body: JSON.stringify({
      model,
      messages: [{ role: "user", content: q }],
      stream,
      stream_options: { include_usage: true },
      route,
      temperature: 0,
    }),
  });
}
function playground() {
  page.innerHTML =
    heading(
      "Playground",
      "Test policy routing, cache reuse and provider outages.",
      health.hooks ? button("Create trial key", "trial", "") : "",
    ) +
    `<div class="pair">${panel(`<form id="chat">${field("key", "Team API key", key, "password")}<div class="fields">${select("model", "Model", ["auto", ...Object.values(health.models)])}${field("route", "Route", "default")}</div>${select("chaos", "Simulate an outage", health.hooks ? ["None", ...Object.keys(health.models)] : ["None"])}${area("q", "User message", "What is the capital of France?")}<div class="flex"><span><input id="stream" type="checkbox"> Stream SSE</span>${button("Send request →", "send")}</div></form>`)}
 ${panel('<h2>Response</h2><p id="meta">Send a message to see the provider and cache decision.</p><pre id="output">Waiting for a request…</pre>')}</div>`;
  if (health.hooks)
    bind("#trial", async () => {
      key = (await api("/api/eval/team", "POST", {})).api_key;
      $("[name=key]").value = key;
      modal(
        "<h2>Trial key</h2><p>Copy it now. The server stores only its hash.</p>" +
          pre(key),
      );
    });
  bind(
    "#chat",
    async (e) => {
      const f = Object.fromEntries(new FormData(e.target)),
        stream = $("#stream").checked;
      key = f.key;
      const out = $("#output");
      out.textContent = "";
      const r = await chat(
        f.q,
        f.model,
        stream,
        f.chaos === "None" ? "" : f.chaos,
        f.route,
      );
      $("#meta").textContent = [
        "Provider " + r.headers.get("x-tomato-provider"),
        "Cache " + r.headers.get("x-tomato-cache"),
        "Fallback " + r.headers.get("x-tomato-fallback"),
        r.headers.get("x-request-id"),
      ].join(" · ");
      if (!stream || !r.ok) {
        out.textContent = JSON.stringify(await r.json(), null, 2);
        return;
      }
      const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
      let tail = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        tail += value;
        const lines = tail.split("\n");
        tail = lines.pop();
        for (const line of lines) {
          if (!line.startsWith("data: ") || line === "data: [DONE]") continue;
          const part = JSON.parse(line.slice(6));
          out.textContent +=
            part.choices?.[0]?.delta?.content ||
            part.error?.message ||
            (part.usage ? "\n\n" + part.usage.total_tokens + " tokens" : "");
        }
      }
    },
    "onsubmit",
  );
}
async function refund() {
  const orders = await api("/api/orders");
  page.innerHTML =
    heading(
      "Refund agent",
      "Mock orders · Delivered within seven days · One refund per order",
      admin ? button("Reset orders", "reset", "") : "",
    ) +
    `<div class="pair"><div class="stack">${orders.map((o) => panel(`<div class="flex"><h2>${o.id} · ₹${o.amount}</h2>${chip(o.refunded ? "Refunded" : o.status.replace("_", " "), o.refunded ? "good" : "")}</div><p>${o.days} days since order</p><br>${button("Request refund", "run" + o.id, "")}`)).join("")}</div>
 ${panel('<h2>Agent activity</h2><div id="activity"><p>Choose an order to inspect tool calls and trace IDs.</p></div>')}</div>`;
  if (admin)
    bind("#reset", async () => {
      await api("/api/admin/reset", "POST");
      await refund();
    });
  for (const o of orders)
    bind("#run" + o.id, async () => {
      $("#activity").textContent = "Waiting for gateway and tool decisions…";
      try {
        const r = await api("/api/refund/" + o.id, "POST");
        await refund();
        $("#activity").innerHTML =
          r.steps
            .map((step) => `<br><b>${esc(step.tool)}</b>${pre(step.result)}`)
            .join("") +
          "<h3>Agent reply</h3>" +
          pre(r.answer) +
          "<h3>Trace IDs</h3>" +
          traceLinks(r.traces);
      } catch (err) {
        $("#activity").textContent = err.message;
        throw err;
      }
    });
}
function locked() {
  return panel(
    "<h2>Admin access required</h2><p>Use your server admin token to edit platform settings.</p>",
  );
}
function teams() {
  page.innerHTML = heading(
    "Teams & keys",
    "Lifetime budgets apply across each team’s keys.",
    admin ? button("New team", "new") : "",
  );
  if (!admin) {
    page.innerHTML += locked();
    return;
  }
  page.innerHTML += panel(
    `<h2>Platform spend · ${money(admin.teams.reduce((sum, t) => sum + t.spent, 0))} / ₹${admin.cap}</h2>` +
      table(
        ["Team", "Routing", "RPM", "Tokens", "Spend / budget", "Keys", ""],
        admin.teams.map((t) =>
          row([
            esc(t.name),
            esc(t.policy),
            t.rpm,
            t.used + " / " + t.token_budget,
            money(t.spent) + " / ₹" + t.budget_inr,
            t.keys.filter((k) => k.active).length,
            button("Manage", "edit" + t.id, "bare"),
          ]),
        ),
      ),
  );
  bind("#new", () => edit());
  admin.teams.forEach((t) => bind("#edit" + t.id, () => edit(t)));
}
async function reveal(obj) {
  drawer.close();
  await go(tab);
  if (obj.api_key) {
    key = obj.api_key;
    modal(
      "<h2>New team key</h2><p>Copy now. Loaded into the Playground for this session.</p>" +
        pre(key),
    );
  }
}
function edit(t = {}) {
  const policies = ["cheapest", "fastest", "quality"];
  modal(
    `<h2>${t.id ? "Manage team" : "New team"}</h2><br><form id="edit"><div class="fields">${field("name", "Team name", t.name)}${select("policy", "Default policy", policies, t.policy)}
 ${[
   ["rpm", "Requests / minute", 60],
   ["budget_inr", "Budget (₹)", 10],
   ["token_budget", "Token budget", 100000],
   ["threshold", "Cosine threshold", 0.91],
   ["ttl", "Cache TTL (seconds)", 600],
   ["ab", "B traffic (%)", 0],
   ["shadow", "Shadow traffic (%)", 0],
 ]
   .map(([k, l, d]) => field(k, l, t[k] ?? d, "number"))
   .join("")}</div>
 ${field("blocked_topics", "Blocked topics, comma separated", t.blocked_topics?.join(", "))}${field("routes", "Route policies as JSON", JSON.stringify(t.routes || { refund: "quality" }))}
 ${button("Save settings", "save")}</form>` +
      (t.id && !t.service
        ? `<br><div class="flex"><h2>API keys</h2>${button("Issue key", "issue", "")}</div>` +
          t.keys
            .map(
              (k, i) =>
                `<div class="flex"><code>••••${esc(k.suffix)}</code>${k.active ? button("Revoke", "revoke" + i, "bare") : "Revoked"}</div>`,
            )
            .join("")
        : ""),
  );
  bind(
    "#edit",
    async (e) => {
      const v = Object.fromEntries(new FormData(e.target));
      v.routes = JSON.parse(v.routes);
      v.blocked_topics = v.blocked_topics
        .split(",")
        .map((x) => x.trim())
        .filter(Boolean);
      await reveal(
        await api(
          "/api/admin/teams" + (t.id ? "/" + t.id : ""),
          t.id ? "PUT" : "POST",
          v,
        ),
      );
    },
    "onsubmit",
  );
  if (t.id && !t.service) {
    bind("#issue", async () =>
      reveal(await api("/api/admin/keys/" + t.id, "POST")),
    );
    t.keys.forEach((k, i) => {
      if (k.active)
        bind("#revoke" + i, async () => {
          if (confirm("Revoke this key?"))
            await reveal(
              await api("/api/admin/keys/" + t.id + "/" + k.suffix, "DELETE"),
            );
        });
    });
  }
}
async function prompts() {
  const runs = admin?.jobs || (await api("/api/runs"));
  page.innerHTML = heading(
    "Prompts & evals",
    "Compare two versions across both models. Refresh to see job progress.",
  );
  if (admin) {
    page.innerHTML += `<div class="pair"><div class="stack">${panel(
      "<h2>Prompt registry</h2>" +
        admin.prompts
          .map(
            (p, i) =>
              `<br><div class="flex"><b>${esc(p.name)} · v${p.version}</b>${p.live ? chip("Live", "good") : button("Promote", "live" + i, "bare")}</div>${pre(p.template)}`,
          )
          .join("") +
        `<form id="prompt">${field("name", "Prompt name", "triage")}${area("template", "New version", "Classify as TRACK or REFUND. Reply with a label only. Issue: {{issue}}")}${button("Add version", "version", "")}</form>`,
    )}</div><div class="stack">
 ${panel(
   `<h2>Start evaluation</h2><br><form id="experiment">${select("name", "Prompt", [...new Set(admin.prompts.map((p) => p.name))])}${select(
     "dataset",
     "Dataset",
     admin.datasets.map((d) => d.name),
   )}<div class="fields">${field("a", "Version A", 1, "number")}${field("b", "Version B", 2, "number")}</div>${button("Queue comparison", "start")}</form>`,
 )}
 ${panel(`<h2>Dataset editor</h2><br><form id="dataset">${field("name", "Dataset name", admin.datasets[0].name)}${area("cases", "Cases · JSON", JSON.stringify(JSON.parse(admin.datasets[0].cases), null, 2), 7)}${button("Save dataset", "savecases", "")}</form>`)}</div></div>`;
    for (const [id, path] of [
      ["prompt", "prompts"],
      ["dataset", "datasets"],
      ["experiment", "runs"],
    ])
      bind(
        "#" + id,
        async (e) => {
          const v = Object.fromEntries(new FormData(e.target));
          if (v.cases) v.cases = JSON.parse(v.cases);
          await api("/api/admin/" + path, "POST", v);
          await go(tab);
          notify("Saved");
        },
        "onsubmit",
      );
    admin.prompts.forEach((p, i) => {
      if (!p.live)
        bind("#live" + i, async () => {
          await api("/api/admin/prompts/" + p.name + "/" + p.version, "POST");
          await go(tab);
        });
    });
  } else page.innerHTML += locked() + "<br>";
  page.insertAdjacentHTML(
    "beforeend",
    '<div class="stack">' +
      (runs
        .map((r) =>
          panel(
            `<div class="flex"><h2>${esc(r.name)} / ${esc(r.dataset)}</h2>${chip(r.status, r.status === "done" ? "good" : "")}</div><small>Run ${esc(r.id)}</small>` +
              table(
                [
                  "Version",
                  "Model",
                  "Accuracy",
                  "Mean latency",
                  "Cost",
                  "Errors",
                  "Request IDs",
                ],
                r.result.map((v) =>
                  row([
                    "v" + v.version,
                    esc(v.model),
                    percent(v.accuracy, 1),
                    v.mean_ms + " ms",
                    money(v.inr),
                    v.errors,
                    `<details><summary>${v.cases} cases</summary>${traceLinks(v.traces)}</details>`,
                  ]),
                ),
              ),
          ),
        )
        .join("") || panel("No evaluation runs yet.")) +
      "</div>",
  );
}
function tracePage() {
  page.innerHTML =
    heading(
      "Traces",
      "Latest 80 requests · Select a row for the provider attempts and request ID.",
    ) +
    panel(traces()) +
    "<br>" +
    panel(
      "<h2>Routing experiments</h2><p>A and B show traffic split results. Shadow compares exact text with the primary response.</p>" +
        table(
          ["Arm", "Requests", "Errors", "p95", "Spend", "Exact matches"],
          stats.experiments.map((a) =>
            row([
              esc(a.label),
              a.count,
              a.errors,
              a.p95 + " ms",
              money(a.spend),
              a.label === "shadow" ? percent(a.matches, a.compared) : "—",
            ]),
          ),
        ) +
        `<p>Trace queue · ${health.queue} pending · ${health.dropped} dropped</p>`,
    );
}
async function go(next) {
  tab = next;
  $("#crumb").textContent = tab;
  document
    .querySelectorAll("[data-tab]")
    .forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  try {
    [health, stats, admin] = await Promise.all([
      api("/healthz"),
      api("/api/metrics"),
      token ? api("/api/admin") : null,
    ]);
    $("#mode").innerHTML = chip(
      health.mode === "live" ? "Live providers" : "Offline simulator",
      health.mode === "live" ? "good" : "warn",
    );
    $("#status").innerHTML = '<i class="dot"></i> Gateway ready';
    $("#unlock").textContent = admin ? "Lock admin" : "Admin access";
    await {
      Overview: overview,
      "Teams & keys": teams,
      "Prompts & evals": prompts,
      "Refund agent": refund,
      Traces: tracePage,
      Playground: playground,
    }[tab]();
  } catch (err) {
    notify(err.message);
    $("#status").textContent = "Refresh needed";
  }
}
$("#refresh").onclick = () => go(tab);
$("#unlock").onclick = () => {
  if (token) {
    token = "";
    admin = null;
    key = "";
    go(tab);
    return;
  }
  modal(
    `<h2>Admin access</h2><p>The token stays in this tab’s memory.</p><br><form id="auth">${field("secret", "Admin token", "", "password")}${button("Unlock", "login")}</form>`,
  );
  bind(
    "#auth",
    async (e) => {
      token = e.target.secret.value;
      try {
        await api("/api/admin");
      } catch (err) {
        token = "";
        throw err;
      }
      drawer.close();
      $("#inside").innerHTML = "";
      await go(tab);
    },
    "onsubmit",
  );
};
drawer.addEventListener("close", () => {
  if (!drawer.open) $("#inside").innerHTML = "";
});
go(tab);
