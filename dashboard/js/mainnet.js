/* 1D Live Book — the 1D picks' Hyperliquid book (mainnet or testnet), admin only.
 *
 * Reads GET /api/hl/1d?net= (the book: record, stats, trades, switches) and
 * GET /api/hl/1d/live?net= (the account on Hyperliquid now). Its own sign-in
 * (POST /api/auth/login) and two owner actions: pause / resume new trades and
 * close a position. Every value from the API is inserted as TEXT, never HTML.
 */
(function () {
  "use strict";

  var REFRESH_MS = 30000;
  var S = { net: "mainnet", book: null, live: null, timer: null, busy: false, role: null, formFilled: false };
  try { var saved = localStorage.getItem("mn_net"); if (saved === "testnet" || saved === "mainnet") S.net = saved; }
  catch (_) {}

  // ── DOM helpers (text only) ──────────────────────────────────────────────
  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function num(v) { if (v === null || v === undefined || v === "") return null; var n = Number(v); return isFinite(n) ? n : null; }
  function usd(v, signed) {
    var n = num(v);
    if (n === null) return "—";
    var s = Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return (signed ? (n > 0 ? "+" : n < 0 ? "−" : "") : (n < 0 ? "−" : "")) + "$" + s;
  }
  function px(v) { var n = num(v); return n === null ? "—" : n.toLocaleString(undefined, { maximumSignificantDigits: 6 }); }
  function pct(v, signed) { var n = num(v); return n === null ? "—" : (signed && n > 0 ? "+" : "") + n.toFixed(2) + "%"; }
  function sc(v) { var n = num(v); return n === null ? "" : n > 0 ? "pos" : n < 0 ? "neg" : ""; }
  function when(t) {
    if (!t) return "—";
    var d = new Date(typeof t === "number" ? t : Date.parse(t));
    if (isNaN(d)) return "—";
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" }) + " " +
      String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  }
  function dur(ms) {
    if (!(ms > 0)) return "—";
    var h = Math.round(ms / 3600000);
    return h < 48 ? h + "h" : (h / 24).toFixed(1) + "d";
  }
  function side(d) {
    var s = String(d || "").toUpperCase();
    var long = s === "LONG" || s === "L";
    return el("span", long ? "side-long" : "side-short", long ? "LONG" : "SHORT");
  }
  function toast(msg) {
    var t = $("toast"); t.textContent = msg; t.style.display = "block";
    clearTimeout(toast._t); toast._t = setTimeout(function () { t.style.display = "none"; }, 4500);
  }

  // table(cols, rows): cols = [{h, r?, txt?}], rows = arrays of cells (string | Node | {v, cls})
  // How far the next target and the stop are from the mark (in the trade's own
  // direction), and whether TP1 has filled: the live position is smaller than
  // the book's filled size (TP1 closed part of it). Display only.
  function progress(p, r) {
    var mark = num(p.mark_px), entry = num(p.entry_px), sl = num(p.sl_px);
    var isLong = String(p.side || r.direction || "").toLowerCase().indexOf("long") === 0;
    var away = function (t) { return mark && t != null ? (isLong ? (t - mark) : (mark - t)) / mark * 100 : null; };
    var size0 = num(r.size), sizeNow = num(p.size);
    var book = (r.tps || []).map(num).filter(function (t) { return t; });
    var live = (p.tp_all_px || []).map(num).filter(function (t) { return t; });
    // smaller than filled AND TP1's own order gone from Hyperliquid: a partly
    // filled ENTRY is smaller too, but its TP1 is still resting (TAO, Dec 9)
    var tp1Live = book.length && live.some(function (t) { return Math.abs(t - book[0]) / book[0] < 0.002; });
    var tp1Hit = !!(size0 && sizeNow && sizeNow < size0 * 0.97 && !tp1Live);
    var ahead = (live.length ? live : book).filter(function (t) { return away(t) > 0; })
      .sort(function (a, b) { return away(a) - away(b); });
    var nxt = ahead[0], label = "TP";
    if (nxt != null && book.length) {
      var k = 0, best = Infinity;
      book.forEach(function (t, i) { var d = Math.abs(t - nxt); if (d < best) { best = d; k = i; } });
      label = "TP" + (k + 1);
    }
    var stopAway = sl != null && mark ? (isLong ? (mark - sl) : (sl - mark)) / mark * 100 : null;
    var atEntry = sl != null && entry && Math.abs(sl - entry) / entry < 0.003;
    var status = tp1Hit ? (atEntry ? "✅ TP1 hit · stop at entry (no loss)" : "✅ TP1 hit · stop moving to entry")
                        : r.shock_ms ? "⚡ half closed on a fast drop · rest keeps its stop & targets"
                        : "working toward TP1";
    return { next: nxt == null ? "—" : { v: label + " · " + away(nxt).toFixed(2) + "%", cls: "pos" },
             stop: stopAway == null ? "—" : { v: stopAway.toFixed(2) + "%", cls: stopAway < 2 ? "neg" : "" },
             status: status, cls: tp1Hit ? "pos" : "muted" };
  }

  // ── Listen (insight_voice): the latest close + the live book, spoken on demand ──
  var _audio = null;
  function speakPhone(text) {
    if (!window.speechSynthesis) { toast("This browser cannot speak - the text is shown above."); return; }
    window.speechSynthesis.cancel();
    var u = new SpeechSynthesisUtterance(text);
    u.lang = "en-US"; u.rate = 1.0;
    var v = (window.speechSynthesis.getVoices() || []).filter(function (x) { return /^en/i.test(x.lang); });
    if (v.length) u.voice = v[0];
    window.speechSynthesis.speak(u);
  }
  function listen() {
    var btn = $("listen"), cap = $("listenText");
    if (_audio && !_audio.paused) { _audio.pause(); btn.textContent = "🔊 Listen"; return; }
    if (window.speechSynthesis && window.speechSynthesis.speaking) {
      window.speechSynthesis.cancel(); btn.textContent = "🔊 Listen"; return;
    }
    btn.disabled = true; btn.textContent = "… preparing";
    // phones only allow sound started by a tap: unlock the player and the voice NOW
    _audio = new Audio();
    _audio.play().catch(function () {});
    if (window.speechSynthesis) { try { window.speechSynthesis.speak(new SpeechSynthesisUtterance("")); } catch (e) {} }
    // the words first (captions + the phone-voice fallback), then the natural voice if set up
    get("/api/insight").then(function (res) {
      var text = res.j && res.j.text;
      if (!res.ok || !text) throw new Error((res.j && res.j.error) || "unavailable");
      cap.textContent = "🔊 " + text; cap.style.display = "";
      if (res.j.tts !== "elevenlabs") { speakPhone(text); return null; }
      return fetch("/api/insight?audio=1", { credentials: "same-origin" }).then(function (r) {
        var ct = r.headers.get("content-type") || "";
        if (!r.ok || ct.indexOf("audio") !== 0) { speakPhone(text); return null; }
        return r.blob().then(function (b) {
          _audio.src = URL.createObjectURL(b);
          _audio.onended = function () { btn.textContent = "🔊 Listen"; };
          return _audio.play().then(function () { btn.textContent = "⏹ Stop"; })
            .catch(function () { speakPhone(text); });
        });
      });
    }).catch(function (e) { toast("Listen: " + e.message); })
      .finally(function () { btn.disabled = false; if (btn.textContent === "… preparing") btn.textContent = "🔊 Listen"; });
  }

  // ── Ask (ask_assistant): type or say a question, the answer is shown and spoken ──
  var _askHistory = [];
  function playAnswer(text, tts) {
    if (tts !== "elevenlabs") { speakPhone(text); return; }
    fetch("/api/speak", { method: "POST", credentials: "same-origin",
                          headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: text }) })
      .then(function (r) {
        var ct = r.headers.get("content-type") || "";
        if (!r.ok || r.status === 204 || ct.indexOf("audio") !== 0) { speakPhone(text); return null; }
        return r.blob().then(function (b) {
          _audio.src = URL.createObjectURL(b);
          return _audio.play().catch(function () { speakPhone(text); });
        });
      }).catch(function () { speakPhone(text); });
  }
  // ── Private mode: an open model (WebLLM) runs in this browser; data stays on the device ──
  var WEBLLM_URL = "https://cdn.jsdelivr.net/npm/@mlc-ai/web-llm@0.2.89/+esm";
  var _engine = null, _engineLoading = null;
  function privateModel() {
    // the 3B model needs ~2.5 GB of GPU memory; smaller devices get the 1.5B one
    var mem = navigator.deviceMemory || 8;
    return mem <= 4 ? "Qwen2.5-1.5B-Instruct-q4f16_1-MLC" : "Qwen2.5-3B-Instruct-q4f16_1-MLC";
  }
  function loadEngine() {
    if (_engine) return Promise.resolve(_engine);
    if (_engineLoading) return _engineLoading;
    var st = $("askPrivStatus");
    if (!navigator.gpu) return Promise.reject(new Error("This device or browser can't run Private mode (no WebGPU). Turn it off to use the cloud model."));
    st.textContent = "Loading the on-device model (first time downloads ~1-2 GB, then it is cached)…";
    _engineLoading = import(WEBLLM_URL).then(function (webllm) {
      return webllm.CreateMLCEngine(privateModel(), {
        initProgressCallback: function (r) {
          st.textContent = "On-device model: " + (r && r.text ? r.text : "loading…");
        }
      }, { context_window_size: 8192 });   // the whole 1D close + 4 chat turns fit (~300 MB more GPU memory)
    }).then(function (eng) {
      _engine = eng; st.textContent = "🔒 On-device model ready (" + privateModel().split("-Instruct")[0] + ").";
      return eng;
    }).catch(function (e) { _engineLoading = null; st.textContent = ""; throw e; });
    return _engineLoading;
  }
  // Like a chat: the last 4 exchanges are remembered (follow-ups work) and the
  // answer streams in word by word. The data is fetched fresh for each question.
  var PRIVATE_TURNS = 4, PRIVATE_MAX_TOKENS = 450;
  function askPrivate(q, onText) {
    return Promise.all([loadEngine(), get("/api/ask/context?q=" + encodeURIComponent(q))]).then(function (x) {
      var eng = x[0], res = x[1];
      if (!res.ok || !res.j || !res.j.context) throw new Error((res.j && res.j.error) || "data unavailable");
      var msgs = [{ role: "system", content: res.j.system + "\n\nDATA:\n" + res.j.context }];
      _askHistory.slice(-PRIVATE_TURNS).forEach(function (h) {
        msgs.push({ role: "user", content: h.q }); msgs.push({ role: "assistant", content: String(h.a).slice(0, 700) });
      });
      msgs.push({ role: "user", content: q });
      return eng.chat.completions.create({ messages: msgs, temperature: 0.3, max_tokens: PRIVATE_MAX_TOKENS,
                                           stream: true }).then(function (stream) {
        var text = "", it = stream[Symbol.asyncIterator]();
        function next() {
          return it.next().then(function (r) {
            if (r.done) return text;
            var d = r.value && r.value.choices && r.value.choices[0] && r.value.choices[0].delta;
            if (d && d.content) { text += d.content; if (onText) onText(text); }
            return next();
          });
        }
        return next();
      });
    }).then(function (t) {
      return (t || "").trim() || "I couldn't put an answer together from the data.";
    });
  }
  function isPrivate() { var c = $("askPrivate"); return !!(c && c.checked); }

  function ask(q) {
    q = (q || "").trim();
    if (!q) return;
    if (isPrivate()) return askOnDevice(q);
    var log = $("askLog"), send = $("askSend");
    // unlock sound on the tap (phones)
    _audio = new Audio(); _audio.play().catch(function () {});
    if (window.speechSynthesis) { try { window.speechSynthesis.cancel(); window.speechSynthesis.speak(new SpeechSynthesisUtterance("")); } catch (e) {} }
    var row = el("div", "", "");
    row.style.marginBottom = "8px";
    row.appendChild(el("div", "muted", "You: " + q));
    var a = el("div", "", "… thinking");
    row.appendChild(a);
    log.insertBefore(row, log.firstChild);
    send.disabled = true; $("askInput").value = "";
    fetch("/api/ask", { method: "POST", credentials: "same-origin",
                        headers: { "Content-Type": "application/json", Accept: "application/json" },
                        body: JSON.stringify({ question: q, history: _askHistory.slice(-3) }) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (!res.ok || !res.j.answer) { a.textContent = "⚠ " + ((res.j && res.j.error) || "No answer"); return; }
        a.textContent = "🔊 " + res.j.answer;
        _askHistory.push({ q: q, a: res.j.answer });
        playAnswer(res.j.answer, res.j.tts);
      })
      .catch(function () { a.textContent = "⚠ Network error"; })
      .finally(function () { send.disabled = false; });
  }
  function askOnDevice(q) {
    var log = $("askLog"), send = $("askSend");
    if (window.speechSynthesis) { try { window.speechSynthesis.cancel(); window.speechSynthesis.speak(new SpeechSynthesisUtterance("")); } catch (e) {} }
    var row = el("div", "", "");
    row.style.marginBottom = "8px";
    row.appendChild(el("div", "muted", "You (🔒 private): " + q));
    var a = el("div", "", "… thinking on this device");
    row.appendChild(a);
    log.insertBefore(row, log.firstChild);
    send.disabled = true; $("askInput").value = "";
    askPrivate(q, function (t) { a.textContent = "🔒 " + t; }).then(function (ans) {
      a.textContent = "🔒 " + ans;
      _askHistory.push({ q: q, a: ans });
      speakPhone(ans);                                // the phone's voice: the answer stays on the device too
    }).catch(function (e) { a.textContent = "⚠ " + e.message; })
      .finally(function () { send.disabled = false; });
  }

  function setupAsk() {
    var f = $("askForm");
    if (!f) return;
    var pc = $("askPrivate");
    try { pc.checked = localStorage.getItem("ask_private") === "1"; } catch (e) {}
    pc.addEventListener("change", function () {
      try { localStorage.setItem("ask_private", pc.checked ? "1" : "0"); } catch (e) {}
      if (pc.checked) loadEngine().catch(function (e) { toast(e.message); pc.checked = false; });
      else $("askPrivStatus").textContent = "";
    });
    f.addEventListener("submit", function (ev) { ev.preventDefault(); ask($("askInput").value); });
    var SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) return;                                   // no voice input on this browser: typing only
    var mic = $("askMic");
    mic.style.display = "";
    mic.addEventListener("click", function () {
      var rec = new SR();
      rec.lang = "en-US"; rec.interimResults = false; rec.maxAlternatives = 1;
      mic.textContent = "🔴";
      rec.onresult = function (e) {
        var t = e.results && e.results[0] && e.results[0][0] && e.results[0][0].transcript;
        if (t) { $("askInput").value = t; ask(t); }
      };
      rec.onerror = function () { toast("Didn't catch that - try again or type it."); };
      rec.onend = function () { mic.textContent = "🎤"; };
      try { rec.start(); } catch (e) { mic.textContent = "🎤"; }
    });
  }

  function table(host, cols, rows, emptyMsg) {
    clear(host);
    if (!rows.length) { host.appendChild(el("div", "empty", emptyMsg)); return; }
    var t = el("table"), thead = el("thead"), hr = el("tr");
    cols.forEach(function (c) { var th = el("th", c.r ? "r" : "", c.h); hr.appendChild(th); });
    thead.appendChild(hr); t.appendChild(thead);
    var tb = el("tbody");
    rows.forEach(function (row) {
      var tr = el("tr");
      row.forEach(function (cell, i) {
        var c = cols[i] || {};
        var td = el("td", (c.r ? "r " : "") + (c.txt ? "txt" : ""));
        if (cell && cell.nodeType) td.appendChild(cell);
        else if (cell && typeof cell === "object") { td.textContent = cell.v; if (cell.cls) td.className += " " + cell.cls; }
        else td.textContent = cell === null || cell === undefined ? "—" : String(cell);
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    });
    t.appendChild(tb); host.appendChild(t);
  }

  // ── closed-trades filter (period / coin / side / result, paged) ──────────
  var CF_PAGE = 20;
  var CF = { p: "all", from: "", to: "", coin: "", side: "", res: "", shown: CF_PAGE };
  try { var cfs = JSON.parse(localStorage.getItem("mn_cf") || "null");
        if (cfs && typeof cfs === "object") ["p", "from", "to", "coin", "side", "res"].forEach(function (k) {
          if (typeof cfs[k] === "string") CF[k] = cfs[k]; }); } catch (_) {}
  function cfSave() {
    try { localStorage.setItem("mn_cf", JSON.stringify({ p: CF.p, from: CF.from, to: CF.to, coin: CF.coin,
                                                         side: CF.side, res: CF.res })); } catch (_) {}
  }
  function dayStart(d) { var x = new Date(d); x.setHours(0, 0, 0, 0); return x.getTime(); }
  function dateMs(v) {                       // "YYYY-MM-DD" -> local midnight
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(v || "");
    return m ? new Date(+m[1], +m[2] - 1, +m[3]).getTime() : null;
  }
  // [from, to) in ms for the chosen period, by the time the trade CLOSED (local time)
  function cfRange(now) {
    var today = dayStart(now), DAY = 86400000;
    if (CF.p === "today") return [today, Infinity];
    if (CF.p === "yesterday") return [today - DAY, today];
    if (CF.p === "7d") return [today - 6 * DAY, Infinity];
    if (CF.p === "30d") return [today - 29 * DAY, Infinity];
    if (CF.p === "custom") {
      var f = dateMs(CF.from), t = dateMs(CF.to);
      return [f == null ? -Infinity : f, t == null ? Infinity : t + DAY];
    }
    return [-Infinity, Infinity];
  }
  function cfMatch(r, rng) {
    var t = r.closed_ms || r.filled_ms || 0;
    if (t < rng[0] || t >= rng[1]) return false;
    if (CF.coin && String(r.coin || "").toUpperCase().indexOf(CF.coin.trim().toUpperCase()) < 0) return false;
    var s = String(r.direction || "").toUpperCase(), isLong = s === "LONG" || s === "L";
    if (CF.side && (CF.side === "LONG") !== isLong) return false;
    if (CF.res === "win" || CF.res === "loss") {
      var p = num(r.pnl_usd);
      if (p === null || (CF.res === "win" ? p <= 0 : p > 0)) return false;
    }
    return true;
  }
  function renderClosed() {
    var all = S.closed || [], rng = cfRange(Date.now());
    var rows = all.filter(function (r) { return cfMatch(r, rng); });
    var pnl = 0, wins = 0, nP = 0, rSum = 0, nR = 0;
    rows.forEach(function (r) {
      var p = num(r.pnl_usd); if (p != null) { pnl += p; nP++; if (p > 0) wins++; }
      var m = num(r.r_mult); if (m != null) { rSum += m; nR++; }
    });
    var sum = $("cfSum");
    if (sum) sum.textContent = rows.length + " of " + all.length + " trades" +
      (nP ? " · won " + wins + "/" + nP + " (" + Math.round(100 * wins / nP) + "%) · P&L " + usd(pnl, true) : "") +
      (nR ? " · avg " + (rSum / nR > 0 ? "+" : "") + (rSum / nR).toFixed(2) + "R" : "");
    var show = rows.slice(0, CF.shown).map(function (r) {
      return [when(r.filled_ms), when(r.closed_ms), r.coin, side(r.direction), px(r.fill_px || r.entry), px(r.exit_px),
        r.pnl_usd == null ? { v: "pending", cls: "muted" } : { v: usd(r.pnl_usd, true), cls: sc(r.pnl_usd) },
        r.r_mult == null ? "—" : { v: (r.r_mult > 0 ? "+" : "") + r.r_mult + "R", cls: sc(r.r_mult) },
        dur((r.closed_ms || 0) - (r.filled_ms || 0)), r.reason || "—"];
    });
    table($("closedTbl"), [{ h: "Filled" }, { h: "Closed" }, { h: "Coin" }, { h: "Side" }, { h: "Entry", r: 1 },
      { h: "Exit", r: 1 }, { h: "P&L", r: 1 }, { h: "R", r: 1 }, { h: "Held", r: 1 }, { h: "Why it closed", txt: 1 }],
      show, all.length ? "No closed trades match these filters." : "No closed trades yet.");
    var more = $("cfMore");
    if (more) {
      var left = rows.length - show.length;
      more.style.display = left > 0 ? "" : "none";
      more.textContent = "Show " + Math.min(left, CF_PAGE) + " more (" + left + " left)";
    }
  }
  function cfSync() {
    var pb = $("cfPeriod"); if (!pb) return;
    Array.prototype.forEach.call(pb.querySelectorAll("[data-p]"), function (b) {
      b.classList.toggle("on", b.getAttribute("data-p") === CF.p);
    });
    $("cfCustom").style.display = CF.p === "custom" ? "" : "none";
    $("cfFrom").value = CF.from; $("cfTo").value = CF.to;
    $("cfCoin").value = CF.coin; $("cfSide").value = CF.side; $("cfRes").value = CF.res;
  }
  function cfChanged() { CF.shown = CF_PAGE; cfSave(); cfSync(); renderClosed(); }
  function bindClosedFilter() {
    var pb = $("cfPeriod"); if (!pb) return;
    pb.addEventListener("click", function (e) {
      var b = e.target.closest ? e.target.closest("[data-p]") : null;
      if (b) { CF.p = b.getAttribute("data-p"); cfChanged(); }
    });
    $("cfFrom").addEventListener("change", function () { CF.from = this.value; cfChanged(); });
    $("cfTo").addEventListener("change", function () { CF.to = this.value; cfChanged(); });
    $("cfCoin").addEventListener("input", function () { CF.coin = this.value; cfChanged(); });
    $("cfSide").addEventListener("change", function () { CF.side = this.value; cfChanged(); });
    $("cfRes").addEventListener("change", function () { CF.res = this.value; cfChanged(); });
    $("cfMore").addEventListener("click", function () { CF.shown += CF_PAGE; renderClosed(); });
    cfSync();
  }

  // ── auth ─────────────────────────────────────────────────────────────────
  const dailyShadow = window.initDailyShadow?.({ $, el, usd, sc, when });
  function show(which) {
    if (which !== "app") dailyShadow?.reset();
    $("login").style.display = which === "login" ? "block" : "none";
    $("gate").style.display = which === "gate" ? "block" : "none";
    $("app").style.display = which === "app" ? "block" : "none";
    if (which !== "app" && S.timer) { clearInterval(S.timer); S.timer = null; }
  }
  function signedOut() {
    fetch("/api/auth/me", { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        var u = j && (j.user || j);
        show(u && u.username ? "gate" : "login");
      }).catch(function () { show("login"); });
  }
  if ($("listen")) $("listen").addEventListener("click", listen);
  setupAsk();
  $("loginForm").addEventListener("submit", function (ev) {
    ev.preventDefault();
    $("loginErr").textContent = "";
    fetch("/api/auth/login", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ username: $("u").value, password: $("p").value }) })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (x) {
        if (!x.ok) { $("loginErr").textContent = (x.j && x.j.error) || "Sign-in failed"; return; }
        $("p").value = "";
        start();
      }).catch(function () { $("loginErr").textContent = "Network error"; });
  });
  function logout() {
    fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" })
      .finally(function () { show("login"); });
  }
  $("logout").addEventListener("click", logout);
  $("gateLogout").addEventListener("click", logout);

  // ── load ─────────────────────────────────────────────────────────────────
  function get(url) {
    return fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (r) {
      if (r.status === 401 || r.status === 403) { var e = new Error("auth"); e.auth = true; throw e; }
      return r.json().catch(function () { return null; }).then(function (j) { return { ok: r.ok, status: r.status, j: j }; });
    });
  }
  function load() {
    var net = S.net;
    Promise.all([get("/api/hl/1d?net=" + net), get("/api/hl/1d/live?net=" + net + "&days=90")])
      .then(function (res) {
        if (net !== S.net) return;                     // the tab changed meanwhile
        show("app");
        if (!res[0].ok) throw new Error((res[0].j && res[0].j.error) || "book HTTP " + res[0].status);
        S.book = res[0].j;
        dailyShadow?.update(S.role, net, S.book);
        S.live = res[1].ok ? res[1].j : { error: "Hyperliquid read failed (HTTP " + res[1].status + ")" };
        $("warn").style.display = "none";
        $("updated").textContent = "updated " + when(Date.now());
        render();
      })
      .catch(function (e) {
        if (e && e.auth) { signedOut(); return; }
        var w = $("warn"); w.style.display = "block";
        w.textContent = (e && e.message || "network error") + " · retrying in 30 s.";
      });
  }
  // superadmin -> their own MAINNET book only; admin (the operator) -> testnet only
  function start() {
    fetch("/api/auth/me", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        var u = j && j.user;
        // no session: the server tokens never reach a browser, so sign in
        if (!u) { show("login"); return; }
        S.role = u.role;
        if (u.role !== "superadmin" && u.role !== "admin") { show("gate"); return; }
        // superadmin: both tabs (their own mainnet book + the testnet book);
        // admin: the testnet book only - the live one is superadmin's
        var nets = u.role === "superadmin" ? ["mainnet", "testnet"] : ["testnet"];
        if (nets.indexOf(S.net) < 0) S.net = nets[0];
        document.querySelectorAll(".tabs button").forEach(function (btn) {
          btn.style.display = nets.indexOf(btn.getAttribute("data-net")) >= 0 ? "" : "none";
        });
        load();
        if (S.timer) clearInterval(S.timer);
        S.timer = setInterval(load, REFRESH_MS);
      })
      .catch(function () { show("login"); });
  }

  // ── render ───────────────────────────────────────────────────────────────
  var SKIP = {
    BAD_LEVELS: "levels not usable", NOT_ON_HYPERLIQUID: "not listed on Hyperliquid",
    COIN_BUSY: "already trading this coin", RECENTLY_CLOSED: "a trade on this coin the same way closed under 48 hours ago", ALREADY_PLACED: "another run already placed it",
    THIN_BOOK: "order book too thin (spread over 0.5% or under $10k within 1%)", PRICE_MOVED_ON: "price already past the stop or TP1",
    MAX_EXPOSURE: "would go over the max exposure", INSUFFICIENT_MARGIN: "not enough margin",
    BELOW_MIN_NOTIONAL: "size under Hyperliquid's $10 minimum",
    HALVING_MID_SHORT: "no new shorts 6-18 months after a BTC halving (switch on)"
  };
  function skipTxt(code) {
    code = String(code || "");
    if (SKIP[code]) return SKIP[code];
    if (code.indexOf("TRACKER_") === 0) return "the tracker already ended it (" + code.slice(8).toLowerCase() + ")";
    return code;
  }

  function render() {
    var b = S.book || {}, live = S.live || {}, net = S.net;
    var g = b.gate || {}, rec = b.record || {}, st = b.stats || {}, conf = b.config || {}, sum = b.summary || {};
    var trades = Array.isArray(b.trades) ? b.trades : [];

    $("top").className = "top" + (net === "mainnet" ? " mainnet" : "");
    document.querySelectorAll(".tabs button").forEach(function (btn) {
      btn.setAttribute("aria-pressed", btn.getAttribute("data-net") === net ? "true" : "false");
    });

    // status pill + banner
    var on = !!g.ok, mode = g.mode;
    var label, dot;
    if (!on) { label = "OFF"; dot = "bad"; }
    else if (b.blocked === "PAUSED") { label = "READY · TRADING OFF"; dot = "warn"; }
    else if (b.blocked === "DAILY_LOSS_STOP") { label = "DAILY LOSS STOP"; dot = "bad"; }
    else if (b.blocked === "DRIFT") { label = "DRIFT ALARM · NEW TRADES STOPPED"; dot = "bad"; }
    else if (mode === "test") { label = "ON · TEST (one trade)"; dot = "warn"; }
    else { label = net === "mainnet" ? "LIVE · REAL MONEY" : "ON · testnet"; dot = "ok"; }
    var pill = $("status"); clear(pill);
    pill.appendChild(el("span", "dot " + dot)); pill.appendChild(el("span", "", label));

    var ban = $("banner"); clear(ban);
    if (!on) {
      ban.className = "banner off";
      ban.appendChild(el("b", "", "The " + net + " book is OFF — it places nothing. "));
      ban.appendChild(document.createTextNode(b.source === "dashboard"
        ? "To start: connect your Hyperliquid account in the box below. Still missing:"
        : net === "mainnet"
          ? "To start real-money trading, set these in Vercel (Settings → Environment Variables), then redeploy:"
          : "Why:"));
      var ul = el("ul");
      (g.reasons || []).forEach(function (r) { ul.appendChild(el("li", "mono small", r)); });
      ban.appendChild(ul);
      if (net === "mainnet" && b.source !== "dashboard") {
        ban.appendChild(el("div", "muted small",
          "HL_1D_MAINNET_EXECUTE=test places ONE trade first, then only follows it — the safest first step. " +
          "The agent key can trade but cannot withdraw; never paste it anywhere but Vercel."));
      }
    } else if (b.blocked) {
      ban.className = "banner stop";
      ban.appendChild(el("b", "", b.blocked === "PAUSED" ? "Trading is OFF. "
        : b.blocked === "DRIFT" ? "Drift alarm. " : "Daily loss stop hit. "));
      var dr = b.drift || {};
      ban.appendChild(document.createTextNode(b.blocked === "PAUSED"
        ? "The book is set up and ready but opens no new trade. Press “Turn trading ON” to start; open trades are still managed."
        : b.blocked === "DRIFT"
        ? "Live results have fallen well below what the backtest expects: " + (dr.why || "") + ". No new trades; " +
          "open trades are still managed. Check the record, then turn trading OFF and ON again to resume (the count restarts)."
        : "Trades closed in the last 24h lost " + usd(b.loss_24h_usd) + " (limit " + usd(conf.daily_loss_usd) +
          "). No new trades until that rolls off; open trades are still managed."));
    } else {
      ban.className = "banner " + (net === "mainnet" ? "live" : "off");
      ban.appendChild(el("b", "", net === "mainnet" ? "Live on mainnet — real money. " : "Running on testnet. "));
      ban.appendChild(document.createTextNode("Each morning's 1D picks are placed as limit orders with the stop and last " +
        "target attached; TP1/TP2 take a third each, the stop moves to entry after TP1, and anything open 7 days closes."));
    }

    // KPIs
    var acctVal = live.account_value_usd, upnl = live.unrealized_pnl_usd;
    var k = $("kpis"); clear(k);
    function kpi(label, val, cls, note) {
      var c = el("div", "card kpi");
      c.appendChild(el("div", "label", label));
      c.appendChild(el("div", "val " + (cls || ""), val));
      if (note) c.appendChild(el("div", "note", note));
      k.appendChild(c);
    }
    // One honest balance: on a unified account the spot USDC IS the balance and
    // the "perps value" is only what orders / positions tie up (never added twice).
    var bal = live.balance || {};
    kpi("Account balance", live.configured === false ? "not set" : usd(bal.total_usd != null ? bal.total_usd
        : (num(acctVal) || 0) + (num(live.spot_usdc) || 0)), "",
      live.configured === false ? "" : live.error ? live.error :
        "in orders / positions " + usd(bal.in_use_usd) + " · free " + usd(bal.free_usd) +
        (bal.unified ? " · unified account" : ""));
    kpi("Open P&L", usd(upnl, true), sc(upnl), (live.positions || []).length + " open positions");
    kpi("Closed P&L", usd(rec.pnl_usd, true), sc(rec.pnl_usd), (rec.closed || 0) + " closed trades, fees in");
    kpi("Win rate", rec.win_pct == null ? "—" : rec.win_pct + "%", "", (rec.wins || 0) + " wins of " + (rec.closed || 0));
    kpi("Profit factor", st.profit_factor == null ? "—" : String(st.profit_factor),
      st.profit_factor == null ? "" : st.profit_factor >= 1 ? "pos" : "neg", "won $ ÷ lost $ · above 1 = profitable");
    kpi("Avg win / loss", (st.avg_win_usd == null ? "—" : usd(st.avg_win_usd)) + " / " +
      (st.avg_loss_usd == null ? "—" : usd(st.avg_loss_usd)), "", "avg R " + (rec.avg_r == null ? "—" : rec.avg_r));
    kpi("Exposure", usd(sum.exposure_usd), "", "cap " + usd(conf.max_exposure_usd));
    if (net === "mainnet") {
      kpi("Lost last 24h", usd(b.loss_24h_usd), num(b.loss_24h_usd) > 0 ? "neg" : "",
        "stop at " + usd(conf.daily_loss_usd));
    }
    kpi("Max drawdown", usd(st.max_drawdown_usd), num(st.max_drawdown_usd) > 0 ? "neg" : "", "worst dip from a high");
    // dollar shadow check: record only, changes no trade
    var ds = b.dollar_shadow || {}, dsh = ds.shorts || {};
    if (dsh.FALLING) {
      var fl = dsh.FALLING;
      kpi("Dollar shadow (shorts)", fl.n ? (fl.avg_r == null ? "—" : fl.avg_r + "R") : "—",
        ds.verdict === "AGREES" ? "neg" : "",
        "dollar falling: " + fl.n + "/" + ds.need + " closed · rest avg " +
        (ds.rest_avg_r == null ? "—" : ds.rest_avg_r + "R") +
        (ds.verdict ? " · " + (ds.verdict === "AGREES" ? "live agrees with the test" : "live does not agree") : " · record only"));
    }
    var ss = b.stable_shadow || {}, ssl = ss.longs || {};
    if (ssl.SHRINKING) {
      var sk = ssl.SHRINKING;
      kpi("Stablecoin shadow (longs)", sk.n ? (sk.avg_r == null ? "—" : sk.avg_r + "R") : "—",
        ss.verdict === "AGREES" ? "neg" : "",
        "supply shrinking: " + sk.n + "/" + ss.need + " closed · rest avg " +
        (ss.rest_avg_r == null ? "—" : ss.rest_avg_r + "R") +
        (ss.verdict ? " · " + (ss.verdict === "AGREES" ? "live agrees with the test" : "live does not agree") : " · record only"));
    }
    var vs = b.vol_shadow || {}, vsb = vs.bands || {};
    if (vsb.COMPRESSION) {
      var cp = vsb.COMPRESSION;
      kpi("Volatility shadow", cp.n ? (cp.avg_r == null ? "—" : cp.avg_r + "R") : "—",
        vs.verdict === "AGREES" ? "pos" : "",
        "compression: " + cp.n + "/" + vs.need + " closed · rest avg " +
        (vs.rest_avg_r == null ? "—" : vs.rest_avg_r + "R") +
        (vs.verdict ? " · " + (vs.verdict === "AGREES" ? "live agrees with the test" : "live does not agree") : " · record only"));
    }

    // settings + controls
    $("acct").textContent = (b.data_owner ? "data owner " + b.data_owner + " · " : "") +
      (b.account ? "account " + b.account : "no account set");
    var s = $("settings"); clear(s);
    function kv(a, v) { s.appendChild(el("div", "k", a)); s.appendChild(el("div", "v", v)); }
    kv("Network", net.toUpperCase());
    kv("Switch", mode === "off" ? "off" : mode);
    kv("Risk per trade", usd(conf.risk_usd) + " lost at the stop");
    kv("Leverage", (conf.leverage || "—") + "×");
    kv("Max exposure", usd(conf.max_exposure_usd));
    if (net === "mainnet") kv("Daily loss stop", usd(conf.daily_loss_usd));
    kv("Best / worst trade", usd(st.best_usd, true) + " / " + usd(st.worst_usd, true));
    var pb = $("pauseBtn");
    pb.textContent = b.paused ? "▶ Turn trading ON" : "⏹ Turn trading OFF";
    pb.className = "btn " + (b.paused ? "go" : "danger");
    pb.disabled = !on && !!b.paused;          // nothing to turn on until the Vercel switches are set

    renderConn(b);

    // equity curve
    drawCurve(st.curve || []);

    // open positions (live) — joined to the book for the planned stop/targets
    var byCoin = {};
    trades.forEach(function (r) { if (r.state === "open") byCoin[String(r.coin).toUpperCase()] = r; });
    var openRows = (live.positions || []).map(function (p) {
      var r = byCoin[String(p.coin).toUpperCase()] || {};
      var btn = el("button", "btn sm danger", "Close");
      btn.type = "button";
      btn.addEventListener("click", function () { closePos(p.coin); });
      var tps = (p.tp_all_px && p.tp_all_px.length ? p.tp_all_px : r.tps || []).map(px).join(" / ");
      var heldMs = r.filled_ms ? Date.now() - r.filled_ms : null;
      var pr = progress(p, r);
      return [p.coin, side(p.side), px(p.entry_px), px(p.mark_px), { v: pct(p.move_pct, true), cls: sc(p.move_pct) },
        usd(p.position_value_usd), (p.leverage || "—") + "×", { v: usd(p.unrealized_pnl_usd, true), cls: sc(p.unrealized_pnl_usd) },
        pr.next, pr.stop, { v: pr.status, cls: pr.cls },
        p.sl_px != null ? px(p.sl_px) : { v: "NO STOP", cls: "neg" }, tps || "—", px(p.liquidation_px),
        r.filled_ms ? when(r.filled_ms) : "—", dur(heldMs), btn];
    });
    table($("openTbl"), [{ h: "Coin" }, { h: "Side" }, { h: "Entry", r: 1 }, { h: "Mark", r: 1 }, { h: "Move", r: 1 },
      { h: "Size", r: 1 }, { h: "Lev", r: 1 }, { h: "Open P&L", r: 1 }, { h: "To target", r: 1 }, { h: "To stop", r: 1 },
      { h: "Status", txt: 1 }, { h: "Stop", r: 1 }, { h: "Targets" },
      { h: "Liq.", r: 1 }, { h: "Opened" }, { h: "Held", r: 1 }, { h: "" }], openRows,
      live.configured === false ? "No account set for this book." : live.error ? live.error : "No open positions.");

    // waiting to fill
    var pend = trades.filter(function (r) { return r.state === "pending"; }).map(function (r) {
      var left = r.placed_ms ? r.placed_ms + 24 * 3600000 - Date.now() : null;
      return [r.coin, side(r.direction), px(r.entry), px(r.sl), (r.tps || []).map(px).join(" / "),
        usd(r.notional_usd), usd(r.risk_usd), when(r.placed_ms), left > 0 ? dur(left) : "now"];
    });
    table($("pendTbl"), [{ h: "Coin" }, { h: "Side" }, { h: "Limit", r: 1 }, { h: "Stop", r: 1 }, { h: "Targets" },
      { h: "Size", r: 1 }, { h: "Risk", r: 1 }, { h: "Placed" }, { h: "Expires in", r: 1 }], pend, "Nothing waiting to fill.");

    // closed trades (newest first), filtered by the bar above the table
    S.closed = trades.filter(function (r) { return r.filled_ms && (r.state === "closed" || r.pnl_usd != null); })
      .sort(function (a, c) { return (c.closed_ms || 0) - (a.closed_ms || 0); });
    renderClosed();

    // by coin
    var coins = (st.by_coin || []).slice().sort(function (a, c) { return c.pnl_usd - a.pnl_usd; }).map(function (c) {
      return [c.coin, c.trades, Math.round(100 * c.wins / c.trades) + "%", { v: usd(c.pnl_usd, true), cls: sc(c.pnl_usd) }];
    });
    table($("coinTbl"), [{ h: "Coin" }, { h: "Trades", r: 1 }, { h: "Win", r: 1 }, { h: "P&L", r: 1 }], coins,
      "No closed trades yet.");

    // last pass
    var lp = b.last_pass || {}, host = $("lastPass"); clear(host);
    $("lastAt").textContent = lp.at ? "ran " + when(lp.at) : "";
    if (!lp.at) host.appendChild(el("div", "empty", on ? "No run recorded yet." : "The book is off, so it has not run."));
    else if (lp.error) host.appendChild(el("div", "neg", "Last run failed: " + lp.error));
    else {
      host.appendChild(el("div", "muted small", "Today's 1D picks:"));
      var chips = el("div", "chips");
      (lp.picks_today || []).forEach(function (p) { chips.appendChild(el("span", "chip", p)); });
      if (!(lp.picks_today || []).length) chips.appendChild(el("span", "muted small", "none"));
      host.appendChild(chips);
      host.appendChild(el("div", "small", "Placed this run: " + (lp.placed || 0) + (lp.blocked ? " · new trades blocked: " +
        (lp.blocked === "PAUSED" ? "paused" : "daily loss stop") : "")));
      if (!lp.blocked && lp.mode === "test" && lp.test_used_by && !(lp.placed || 0) && (lp.picks_today || []).length)
        host.appendChild(el("div", "muted small", "Not placed: the switch is in TEST mode (one real trade, then only " +
          "follow it) and that trade is " + lp.test_used_by + ". Set HL_1D_MAINNET_EXECUTE=1 in Vercel to trade every pick."));
      var sk = lp.skipped || {}, keys = Object.keys(sk);
      if (keys.length) {
        var wt = lp.waits || {};
        var rows = keys.map(function (sym) {
          var w = wt[sym], since = w && w.since_ms ? " · waiting since " + when(w.since_ms) : "";
          return [sym, { v: skipTxt(sk[sym]) + since, cls: "" }];
        });
        var w = el("div", "tbl-wrap"); host.appendChild(w);
        table(w, [{ h: "Skipped" }, { h: "Why", txt: 1 }], rows, "");
      }
      (lp.errors || []).forEach(function (e) {
        host.appendChild(el("div", "neg small", "⚠ " + (e.coin || "") + " " + (e.step || "") + ": " + (e.error || "")));
      });
    }

    // never filled
    var unf = trades.filter(function (r) { return r.state === "cancelled" && !r.filled_ms; })
      .sort(function (a, c) { return (c.placed_ms || 0) - (a.placed_ms || 0); }).map(function (r) {
        return [when(r.placed_ms), r.coin, side(r.direction), px(r.entry), r.reason || "—"];
      });
    table($("unfilledTbl"), [{ h: "Placed" }, { h: "Coin" }, { h: "Side" }, { h: "Limit", r: 1 }, { h: "Why", txt: 1 }],
      unf, "None.");
  }

  function renderConn(b) {
    var card = $("connCard"), c = b.connection;
    if (!c) { card.style.display = "none"; return; }
    card.style.display = "";
    $("connState").textContent = "data owner " + (c.data_owner || "—") + " · " + (c.has_key
      ? "connected · agent " + String(c.agent_address || "").slice(0, 6) + "…" + String(c.agent_address || "").slice(-4)
      : "not connected");
    if (!c.can_store_keys) {
      $("connErr").textContent = "The server cannot store keys: the app's APP_SECRET_KEY is not set.";
    }
    if (S.formFilled) return;                  // never overwrite what is being typed
    var st = c.settings || {};
    $("cAddr").value = c.account_address || "";
    $("cRisk").value = st.risk_usd != null ? st.risk_usd : "";
    $("cLev").value = st.leverage != null ? st.leverage : "";
    $("cExp").value = st.max_exposure_usd != null ? st.max_exposure_usd : "";
    $("cLoss").value = st.daily_loss_usd != null ? st.daily_loss_usd : "";
    $("cMode").value = st.mode || "test";
    S.formFilled = true;
  }
  $("connForm").addEventListener("submit", function (ev) {
    ev.preventDefault();
    if (S.busy) return;
    $("connErr").textContent = "";
    var body = { net: "mainnet", account_address: $("cAddr").value.trim(),
      settings: { risk_usd: $("cRisk").value, leverage: $("cLev").value, max_exposure_usd: $("cExp").value,
                  daily_loss_usd: $("cLoss").value, mode: $("cMode").value } };
    var k = $("cKey").value.trim();
    if (k) body.agent_key = k;
    S.busy = true;
    post("/api/hl/1d/account", body).then(function (x) {
      $("cKey").value = "";                    // never keep the key in the page
      if (!x.ok) { $("connErr").textContent = x.j.error || "Could not save"; return; }
      toast("Saved");
      S.formFilled = false;
      load();
    }).finally(function () { S.busy = false; });
  });
  $("connRemove").addEventListener("click", function () {
    if (S.busy || !confirm("Remove your agent key? The book stops placing and managing trades on your account " +
      "until you add one again. Open positions stay on Hyperliquid with their stop and targets.")) return;
    S.busy = true;
    post("/api/hl/1d/account", { remove_key: true }).then(function (x) {
      toast(x.ok ? "Key removed" : "Failed: " + (x.j.error || "error"));
      load();
    }).finally(function () { S.busy = false; });
  });
  ["cAddr", "cRisk", "cLev", "cExp", "cLoss", "cMode"].forEach(function (id) {
    $(id).addEventListener("input", function () { S.formFilled = true; });
  });

  function drawCurve(curve) {
    var svg = $("curve"); clear(svg);
    var NS = "http://www.w3.org/2000/svg";
    var W = svg.clientWidth || 500, H = 190, P = 28;
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    if (!curve.length) {
      var t = document.createElementNS(NS, "text");
      t.setAttribute("x", W / 2); t.setAttribute("y", H / 2); t.setAttribute("text-anchor", "middle");
      t.setAttribute("fill", "#94a3b8"); t.setAttribute("font-size", "13"); t.textContent = "No closed trades yet";
      svg.appendChild(t); $("curveNote").textContent = ""; return;
    }
    var pts = [{ pnl: 0 }].concat(curve);
    var ys = pts.map(function (p) { return p.pnl; });
    var lo = Math.min.apply(null, ys.concat([0])), hi = Math.max.apply(null, ys.concat([0]));
    if (hi === lo) { hi += 1; lo -= 1; }
    function X(i) { return P + (W - 2 * P) * (i / (pts.length - 1 || 1)); }
    function Y(v) { return H - P - (H - 2 * P) * ((v - lo) / (hi - lo)); }
    var zero = document.createElementNS(NS, "line");
    zero.setAttribute("x1", P); zero.setAttribute("x2", W - P); zero.setAttribute("y1", Y(0)); zero.setAttribute("y2", Y(0));
    zero.setAttribute("stroke", "#334155"); zero.setAttribute("stroke-dasharray", "4 4"); svg.appendChild(zero);
    var last = ys[ys.length - 1];
    var path = document.createElementNS(NS, "polyline");
    path.setAttribute("points", pts.map(function (p, i) { return X(i).toFixed(1) + "," + Y(p.pnl).toFixed(1); }).join(" "));
    path.setAttribute("fill", "none"); path.setAttribute("stroke", last >= 0 ? "#10b981" : "#ef4444");
    path.setAttribute("stroke-width", "2.2"); path.setAttribute("stroke-linejoin", "round"); svg.appendChild(path);
    [[hi, "top"], [lo, "bottom"]].forEach(function (a) {
      var t = document.createElementNS(NS, "text");
      t.setAttribute("x", 2); t.setAttribute("y", Y(a[0]) + (a[1] === "top" ? 10 : -2));
      t.setAttribute("fill", "#64748b"); t.setAttribute("font-size", "10"); t.textContent = usd(a[0]);
      svg.appendChild(t);
    });
    $("curveNote").textContent = "now " + usd(last, true) + " after " + curve.length + " trades";
  }

  // ── actions ──────────────────────────────────────────────────────────────
  function post(url, body) {
    return fetch(url, { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(body) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { return { ok: r.ok, j: j }; }); });
  }
  $("pauseBtn").addEventListener("click", function () {
    if (S.busy || !S.book) return;
    var pause = !S.book.paused;
    var msg = pause ? "Turn trading OFF on the " + S.net + " book? No new trades; open trades keep their stop and targets."
                    : "Turn trading ON on the " + S.net + " book?" + (S.net === "mainnet"
                      ? "\n\nREAL MONEY: each morning's 1D picks will be placed at " + usd((S.book.config || {}).risk_usd) +
                        " risk per trade." : "");
    if (!confirm(msg)) return;
    S.busy = true;
    post("/api/hl/1d/pause", { net: S.net, paused: pause }).then(function (x) {
      toast(x.ok ? (pause ? "Trading OFF" : "Trading ON") : "Failed: " + (x.j.error || "error"));
      load();
    }).finally(function () { S.busy = false; });
  });
  function closePos(coin) {
    if (S.busy) return;
    var real = S.net === "mainnet" ? " — REAL MONEY" : "";
    if (!confirm("Close the whole " + coin + " position at market on " + S.net + real + "?\nIts stop and targets are cancelled.")) return;
    S.busy = true;
    post("/api/hl/1d/close", { net: S.net, coin: coin }).then(function (x) {
      toast(x.ok ? coin + " closed" : "Close failed: " + (x.j.error || "error"));
      load();
    }).finally(function () { S.busy = false; });
  }
  document.querySelectorAll(".tabs button").forEach(function (btn) {
    btn.addEventListener("click", function () {
      S.net = btn.getAttribute("data-net");
      try { localStorage.setItem("mn_net", S.net); } catch (_) {}
      S.book = S.live = null; S.closed = [];
      load();
    });
  });

  bindClosedFilter();
  start();
})();
