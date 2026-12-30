// Session-only research views. No credentials, persistence or trading actions.
window.initDailyShadow = function ({ $, el, usd, sc, when }) {
  let generation = 0, last = 0, role, local, snapshot, current, books = {};
  const labels = {mainnet:"Mainnet", testnet:"Testnet"};
  const empty = "Unavailable";
  const n = Number.isFinite;
  const pct = v => n(v) ? v.toFixed(1) + "%" : "—";
  const risk = v => n(v) ? v + "R" : "—";
  const note = text => el("p","muted small",text);
  const pnl = v => el("span",sc(v),usd(v,true));
  const line = (name,value) => {
    const row = el("div","ds-line small");
    row.append(el("span","muted",name),value ?? "—");
    return row;
  };
  function table(title, cols, rows) {
    const box = el("div","tbl-wrap"), t = el("table");
    t.setAttribute("aria-label", title);
    const head = t.createTHead().insertRow();
    for (const col of cols) {
      const th = el("th","",col);
      th.scope = "col";
      head.append(th);
    }
    const body = t.createTBody();
    for (const values of rows) {
      const tr = body.insertRow();
      for (const value of values) tr.insertCell().append(value ?? "—");
    }
    box.tabIndex = 0;
    box.append(t);
    return box;
  }
  function tile(title) {
    const box = el("article","ds-tile");
    box.append(el("h3","",title));
    return box;
  }
  function bookTile(net) {
    const box = tile(labels[net]), b = books[net], rec = b?.record;
    if (!rec) box.append(note(empty));
    else {
      const stats = b.stats || {};
      box.append(note("Retained book · " + rec.closed + " closed · " + rec.open + " open"),
        line("Closed P&L",el("strong",sc(rec.pnl_usd),usd(rec.pnl_usd,true))),
        line("Win rate",pct(rec.win_pct)), line("Average return",risk(rec.avg_r)),
        line("Profit factor",stats.profit_factor),line("Max drawdown",usd(stats.max_drawdown_usd)),
        line("Exposure",usd(b.summary?.exposure_usd)));
    }
    return box;
  }
  const phases = {train:"Training", validation:"Validation", test:"Test"};
  function mlTile() {
    const box = tile("Offline ML readiness"), d = local || snapshot;
    if (!d) { box.append(note(empty)); return box; }
    box.append(note((local ? "Local file" : "Snapshot") + " · " + d.as_of.slice(0,10) + " UTC · " + d.prepared_rows + " rows"));
    for (const [key,title] of Object.entries(phases)) {
      const c = d.coverage[key], bar = el("progress");
      bar.max = c.proposed_minimum_days;
      bar.value = c.publication_days;
      bar.setAttribute("aria-label", title + " publication days");
      box.append(line(title,c.publication_days + " / " + bar.max + " days"),bar);
    }
    box.append(el("div","ds-status",d.model_fitted ? "Model fitted" : d.training_ready ? "Ready to train" : "Collecting data"),
      note((d.rejected_reasons.MISSING_ACCEPTED_RECEIPT || 0) + " missing receipts · " +
        (d.rejected_reasons.LABEL_NOT_MATURE || 0) + " awaiting outcomes"));
    return box;
  }
  const studies = [
    ["Dollar · Shorts","dollar_shadow","shorts",["FALLING","FLAT","RISING"]],
    ["Stablecoin supply · Longs","stable_shadow","longs",["SHRINKING","STEADY","GROWING"]],
    ["Volatility · both sides","vol_shadow","bands",["COMPRESSION","NORMAL","EXPANSION"]]
  ];
  function renderBooks() {
    const nets = role === "superadmin" ? ["mainnet","testnet"] : ["testnet"];
    $("dsBooks").replaceChildren(...nets.map(bookTile),mlTile());
    const rows = [];
    for (const [title,key,groups,tags] of studies) {
      for (const tag of tags) {
        rows.push([title,tag === tags[0] ? el("b","ds-status",tag) : tag,...nets.map(net => {
          const g = books[net]?.[key]?.[groups]?.[tag];
          return !g ? empty : g.n + " · " + pct(g.win_pct) + " · " + risk(g.avg_r);
        })]);
      }
      rows.push([el("b","","Study status"),tags[0] + " vs rest",...nets.map(net => {
        const d = books[net]?.[key];
        return d ? d.verdict || "Need " + d.need + " per group" : empty;
      })]);
    }
    $("dsConditions").replaceChildren(table("Market conditions",["Study","Group",...nets.map(k=>labels[k])],rows));
    const bands = [["Below 70",0,70],["70–79.99",70,80],["80–89.99",80,90],["90+",90,Infinity],["Missing",null,null]];
    $("dsStrength").replaceChildren(note("Filled trades with recorded P&L · count, win rate and net"),
      table("Strength",["Score",...nets.map(k=>labels[k])],bands.map(([title,a,b])=>[title,...nets.map(net=>{
        const trades = books[net]?.trades;
        if (!Array.isArray(trades)) return empty;
        const group = trades.filter(t=>t.filled_ms && n(t.pnl_usd) &&
          (a === null ? !n(t.strength) : n(t.strength) && t.strength >= a && t.strength < b));
        return group.length ? group.length + " · " + pct(100*group.filter(t=>t.pnl_usd>0).length/group.length) +
          " · " + usd(group.reduce((sum,t)=>sum+t.pnl_usd,0),true) : "—";
      })])));
  }
  function paper(p) {
    const rows = [["Engine signal",p.signal],["Reversal patterns",p.reversal]].map(([name,d])=>
      [name,d?.closed,d?.open,pct(d?.win_rate_pct),pnl(d?.pnl_usd),pnl(d?.opposite_pnl_usd),
        !d ? empty : d.enabled ? d.verdict : "Disabled"]);
    const leans = [["Liquidation",p.liquidation],["Coinbase premium",p.premium],["Stablecoin supply",p.stable]];
    const size = p.size, rsi = p.rsi;
    $("dsPaper").replaceChildren(note("Paper win rates use target and stop exits. Opposite uses the same candles with direction reversed."),
      table("Paper studies",["Study","Closed","Open","Win rate","Net","Opposite","Status"],rows),
      table("Directional studies",["Study","Baseline trades","Shadow trades","Baseline avg","Shadow avg","Status"],
        leans.map(([name,d])=>[name,d?.real_closed,d?.shadow_closed,pnl(d?.real_avg_usd),pnl(d?.shadow_avg_usd),d?.verdict ?? empty])),
      note(rsi ? "Triple RSI · " + (rsi.enabled ? "enabled" : "disabled") + " · " +
        rsi.closed + " closed · " + rsi.open + " open · " + pct(rsi.win_pct) + " wins · " +
        (n(rsi.avg_ret_pct) ? rsi.avg_ret_pct.toFixed(2) + "%" : "—") + " average return · " +
        rsi.to_check + " remaining for review" : "Triple RSI unavailable"),
      note(size ? "Position size cap · " + size.reduced + " reduced of " + size.trades +
        " · Net " + usd(size.pnl_full_usd,true) + " → " + usd(size.pnl_capped_usd,true) +
        " · Drawdown " + usd(size.dd_full_usd) + " → " + usd(size.dd_capped_usd) : "Position size cap unavailable"));
  }
  async function read(path) {
    const controller = new AbortController();
    const timer = setTimeout(()=>controller.abort(),60000);
    try {
      const res = await fetch("/api/hl/1d" + path,{method:"GET",credentials:"same-origin",cache:"no-store",signal:controller.signal});
      if (res.ok) return await res.json();
    } catch (_) {
      // Keep failures local to this report.
    } finally { clearTimeout(timer); }
    return null;
  }
  async function refresh(manual=false) {
    if (!role || $("dsRefresh").disabled || document.hidden) return;
    const token = generation;
    $("dsRefresh").disabled = true;
    $("dsTime").textContent = "Reading studies…";
    try {
      const nets = role === "superadmin" ? ["mainnet","testnet"] : ["testnet"];
      const [report,...results] = await Promise.all([read("/shadows"),...nets.map(net=>
        !manual && net === current.network ? current : read("?net=" + net))]);
      if (generation !== token) return;
      books = {};
      nets.forEach((net,i)=>{ if (results[i]?.network === net) books[net] = results[i]; });
      snapshot = report?.checkpoint;
      renderBooks();
      paper(report?.paper || {});
      $("dsTime").textContent = "Checked " + when(Date.now()) + " · every 5 min · " +
        (role === "superadmin" ? "Each network has its own history and sizing." : "Mainnet requires superadmin access.");
    } catch (_) {
      $("dsTime").textContent = "Incomplete reports · refresh to retry";
    } finally {
      if (generation === token) { last = Date.now(); $("dsRefresh").disabled = false; }
    }
  }
  $("dsRefresh").onclick = () => refresh(true);
  $("dsPicksLoad").onclick = async () => {
    if (!role) return;
    const token = generation, button = $("dsPicksLoad"), box = $("dsPicks");
    button.disabled = true;
    box.textContent = "Reading published picks and closed candles…";
    const d = await read("/shadows?study=picks");
    if (token !== generation) return;
    button.disabled = false;
    if (!d?.o || !d.r || !d.t) { box.textContent = "Pick studies unavailable. Retry later."; return; }
    const rows = [
      ["TP1 · weak BTC",d.n,d.switched_n + " changed",risk(d.real_avg_r),risk(d.shadow_avg_r),d.verdict],
      ["TP1 · all markets",d.o.n,d.o.switched_n + " changed",risk(d.o.real_avg_r),risk(d.o.avg_r),d.o.verdict],
      ...[["30-day relative strength",d.t],["7-day reversal",d.r]].map(([name,g])=>
        [name,d.n,g.read_n + " scored · " + g.kept_n + " kept",risk(d.real_avg_r),
          g.on && g.read_n ? risk(g.avg_r) : "—",g.on && g.read_n ? g.verdict : "No rank coverage"])
    ];
    box.replaceChildren(note("Checked " + when(Date.now()) + " · " + d.available + "/" + d.universe +
      " candle histories · Unranked picks retained." + (d.at_limit ? " Limited to latest 1,000 records." : "")),
      table("Pick studies",["Rule","Closed","Coverage","Actual avg","Shadow avg","Status"],rows));
  };
  $("dsFile").onchange = async e => {
    const token = generation, file = e.target.files[0];
    if (!file || !role) return;
    try {
      if (file.size > 100000) throw Error();
      const d = JSON.parse(await file.text());
      if (token !== generation) return;
      const count = x => Number.isSafeInteger(x) && x >= 0;
      if (d.feature_version !== "daily_stored_technicals_core_v2" ||
          d.label_version !== "post_receipt_next_hour_24h_spot_20bps_v1" ||
          !n(Date.parse(d.as_of)) || !count(d.prepared_rows) || typeof d.training_ready !== "boolean" ||
          typeof d.model_fitted !== "boolean" || !Object.values(d.rejected_reasons).every(count) ||
          !Object.keys(phases).every(k=>count(d.coverage[k].publication_days) &&
            d.coverage[k].proposed_minimum_days === (k==="train"?60:20))) throw Error();
      if (Date.parse(d.as_of) < Date.parse((local || snapshot)?.as_of)) throw Error();
      local = d;
      renderBooks();
      $("dsFileStatus").textContent = "Viewing local checkpoint";
    } catch (_) {
      if (token === generation) $("dsFileStatus").textContent = "Invalid 1D checkpoint. Previous view retained.";
    }
  };
  function reset() {
    generation++;
    role = current = snapshot = local = null;
    books = {};
    last = 0;
    for (const id of ["dsBooks","dsConditions","dsStrength","dsPaper","dsPicks","dsFileStatus","dsTime"]) $(id).replaceChildren();
    $("dsFile").value = "";
    $("dsRefresh").disabled = $("dsPicksLoad").disabled = false;
  }
  return {reset,update(next,net,book) {
    if (role !== next) reset();
    if (!["superadmin","admin"].includes(next) || book.network !== net) return;
    role = next;
    current = book;
    if (Date.now()-last >= 300000) refresh();
  }};
};
