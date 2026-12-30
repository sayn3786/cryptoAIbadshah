// Only admin-session report GETs. No access to trading controls or monitoring tokens.
window.initScalpShadow = function ({ $, el, add, usd, dayTime, signCls }) {
  const names = {
    "btc-fast": "ML + BTC fast reversal", rf: "Random Forest V1",
    paired: "V1 vs two-stage", signal: "Short signals", chop: "CHOP at entry",
    expiry: "Dynamic expiry"
  };
  const reports = {};
  const refresh = $("mlRefresh");
  let authorized = false, last = 0;
  const count = (n, noun) => n + " " + noun + (n === 1 ? "" : "s");
  const pct = n => Number.isFinite(n) ? (100 * n).toFixed(1) + "%" : "—";
  const score = n => Number.isFinite(n) ? (100 * n).toFixed(2) + "%" : "—";
  const note = text => el("p", "muted small", text);
  const money = n => el("span", "mono " + signCls(n), usd(n, true));
  const key = e => JSON.stringify([e.symbol, e.slot, e.placed]);
  const latest = events => events.reduce((a, b) => !a || b.slot >= a.slot ? b : a, null);
  const decision = skip => skip == null ? "Unscored" : skip ? "Skip" : "Keep";
  const status = d => d?.status?.replaceAll("_", " ") || "unavailable";
  const valid = d => Array.isArray(d?.events) && Number.isInteger(d.count);
  function table(label, columns, rows) {
    const t = el("table");
    t.setAttribute("aria-label", label);
    const header = t.createTHead().insertRow();
    for (const title of columns) {
      const th = el("th", "", title);
      th.scope = "col";
      header.append(th);
    }
    const body = t.createTBody();
    for (const values of rows) {
      const row = body.insertRow();
      for (const value of values) row.insertCell().append(value ?? "—");
    }
    const box = add(el("div", "scroll tall"), t);
    box.tabIndex = 0;
    return box;
  }
  function card(id, d) {
    const box = el("article", "ml-panel");
    const label = id === "chop" && valid(d) ? "RF sample" : status(d);
    box.append(add(el("div", "ml-row"), el("h3", "", names[id]), el("span", "ml-state", label)));
    if (!valid(d)) {
      box.append(note(d?.status === "inactive" ? "Study disabled" :
        d?.status === "sign_in_required" ? "Admin sign-in required" : "Report unavailable · retry refresh"));
      return box;
    }
    const line = (a, b) => box.append(add(el("div", "ml-row small"), el("span", "muted", a),
      typeof b === "string" ? el("span", "mono", b) : b));
    if (id === "chop") {
      const rows = d.outcomes || [];
      const known = rows.filter(e => Number.isFinite(e.features?.chop));
      box.append(note("Closed V1 Shorts · " + (rows.length - known.length) + " missing readings"));
      for (const high of [false, true]) {
        const group = known.filter(e => (e.features.chop >= 55) === high);
        const wins = group.filter(e => e.net > 0).length;
        line((high ? "≥55" : "<55") + " · " + count(group.length, "trade") + " · " + pct(wins / group.length),
          money(group.length ? group.reduce((sum, e) => sum + e.net, 0) : null));
      }
      return box;
    }
    if (id === "signal") {
      const closed = d.events.filter(e => e.status === "closed" && Number.isFinite(e.net_bps));
      box.append(note(count(d.count, "setup") + " · " + d.events.filter(e => e.decision === "rejected").length +
        " rejected · " + count(closed.length, "simulated exit")));
      for (const skip of [false, true, null]) {
        const g = closed.filter(e => e.would_skip === skip);
        if (skip === null && !g.length) continue;
        line(decision(skip) + " · " + g.length + " closed", g.length ?
          (g.reduce((s,e) => s + e.net_bps, 0) / g.length).toFixed(1) + " bp avg" : "—");
      }
      return box;
    }
    const bar = el("progress");
    bar.max = d.goal;
    bar.value = d.count;
    bar.setAttribute("aria-label", names[id] + " captured");
    box.append(bar);
    const expiry = id === "expiry";
    line(expiry ? "Extension events" : d.resolved + " resolved", el("strong", "", d.count + " / " + d.goal));
    if (expiry) {
      box.append(note(count(d.distinct_trades, "distinct trade") + " · 8h baseline"));
      const lastEvent = d.events.at(-1);
      if (lastEvent) line("Latest trigger", lastEvent.reason === "tp1_be" ? "TP1 · break-even" : String(lastEvent.reason).replaceAll("_", " "));
      return box;
    }
    const e = latest(d.events);
    if (!e) box.append(note("Waiting for the first qualifying Short"));
    else {
      box.append(note("Latest · " + e.symbol + " Short · " + dayTime(e.placed)));
      if (id === "paired") {
        line("V1 / two-stage", score(e.v1) + " / " + score(e.two_stage));
        line("Different decisions", String(d.disagreements));
      } else {
        line("V1 · " + score(e.probability), decision(e.would_skip));
        if (id === "btc-fast") line("BTC reversal", e.reversal ? "Yes" : "No");
      }
    }
    return box;
  }
  function compare() {
    const rows = [];
    for (const id of ["btc-fast", "rf", "paired"]) {
      const d = reports[id];
      if (!valid(d) || !d.resolved || !d.actual) continue;
      const options = id === "paired" ? [["Paired · V1", d.v1], ["Paired · two-stage", d.two_stage]] : [[names[id], d]];
      for (const [title, model] of options) {
        const kept = model.retained_only;
        const wins = d.outcomes.filter(o => o.net > 0).length;
        const pair = (a,b) => a + " → " + b;
        rows.push([title, pair(d.actual.trades, kept.trades), money(d.actual.net), money(kept.net),
          money(kept.net - d.actual.net), pair(pct(wins / d.resolved), pct((wins-model.missed_winners)/kept.trades)),
          pair(usd(d.actual.max_drawdown), usd(kept.max_drawdown)), pair(usd(d.actual.fees), usd(kept.fees)),
          model.avoided_losses + " · " + usd(model.avoided_usd), model.missed_winners + " · " + usd(model.missed_usd)]);
      }
    }
    $("mlCompare").replaceChildren(el("h3", "", "Closed Shorts · actual → kept"),
      note("40% cutoff · Compare within each row. Studies overlap and start on different dates. Skipped trades are removed without replacements."),
      rows.length ? table("Study results", ["Study", "Trades", "Actual net", "Kept net", "Change", "Win rate",
        "Max drawdown", "Fees", "Losses avoided", "Winners missed"], rows) : note("No settled comparisons available yet."));
  }
  function history() {
    const id = $("mlStudy").value, d = reports[id], box = $("mlEvents");
    if (!valid(d) || !d.events.length) {
      box.replaceChildren(note(valid(d) ? "No decisions yet" : status(d)));
      return;
    }
    const simulation = id === "signal";
    const settled = new Map((simulation ? [] : d.outcomes).map(o => [key(o), o]));
    const rows = [...d.events].sort((a,b) => b.slot-a.slot).map(e => {
      const outcome = settled.get(key(e));
      const row = [dayTime(e.placed ?? e.slot), e.symbol];
      if (id === "paired") {
        for (const p of [e.v1,e.two_stage]) row.push(score(p) + " · " + decision(p < d.threshold));
      } else {
        row.push(score(e.probability), decision(e.would_skip));
        if (id === "btc-fast") row.push(e.reversal ? "Yes" : "No");
        if (simulation) row.push([e.decision,e.reason].filter(Boolean).join(" · "));
      }
      row.push(simulation ? (Number.isFinite(e.net_bps) ? e.net_bps.toFixed(1) + " bp" : e.status) :
        outcome ? money(outcome.net) : "Pending");
      return row;
    });
    const cols = ["Local time", "Short", "V1", id === "paired" ? "Two-stage" : "Shadow"];
    if (id === "btc-fast") cols.push("BTC reversal");
    if (simulation) cols.push("Book decision");
    cols.push(simulation ? "Simulated" : "Actual net");
    box.replaceChildren(table("Short decisions", cols, rows));
  }
  async function read(id) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 20000);
    try {
      const response = await fetch("/api/hl/scalp/" + id + "-shadow", {
        method: "GET", credentials: "same-origin", cache: "no-store", signal: controller.signal
      });
      if ([401,403].includes(response.status)) return {status:"sign_in_required"};
      if (response.ok) {
        const d = await response.json();
        if (d?.status === "inactive") return d;
        if (!valid(d) || d.count !== d.events.length || d.events.some(e => !e)) return {status:"unavailable"};
        if (id !== "expiry" && id !== "signal" &&
            (!Array.isArray(d.outcomes) || d.outcomes.length !== d.resolved ||
             !d.actual || (id === "paired" ? !d.v1?.retained_only || !d.two_stage?.retained_only : !d.retained_only))) {
          return {status:"unavailable"};
        }
        return d;
      }
    } catch (_) {
      // A single unavailable study must not hide the others.
    } finally { clearTimeout(timer); }
    return {status:"unavailable"};
  }
  async function load() {
    if (!authorized || refresh.disabled || document.hidden) return;
    refresh.disabled = true;
    $("mlUpdated").textContent = "Refreshing…";
    try {
      await Promise.all(Object.keys(names).filter(k => k !== "chop").map(async id => {
        reports[id] = await read(id);
      }));
      reports.chop = reports.rf;
      $("mlCards").replaceChildren(...Object.keys(names).map(id => card(id, reports[id])));
      compare();
      history();
      $("mlUpdated").textContent = "Checked " + dayTime(Date.now()) + " · every 5 min";
    } catch (_) {
      $("mlUpdated").textContent = "Incomplete reports · retry refresh";
    } finally {
      last = Date.now();
      refresh.disabled = false;
    }
  }
  refresh.addEventListener("click", load);
  $("mlStudy").addEventListener("change", history);
  document.addEventListener("scalp-book-ready", () => {
    authorized = true;
    if (Date.now() - last >= 300000) load();
  });
};
