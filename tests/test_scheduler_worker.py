"""
The Cloudflare scheduler Worker (cloudflare/hl-manage-worker/worker.js).

Runs the Worker's exported functions in Node with a fake fetch: which jobs are
due at which UTC minute, the path + header each job sends, retry only on
timeouts / platform errors, a missing token skips only its own jobs, and no
token ever reaches the log summary. Skipped when Node isn't installed.
"""
import json
import os
import shutil
import subprocess

import pytest

WORKER = os.path.abspath(os.path.join(os.path.dirname(__file__), "..",
                                      "cloudflare", "hl-manage-worker", "worker.js"))
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")

HARNESS = r"""
const w = await import(process.argv[1]);
console.log = () => {};          // the scheduled handler logs; keep stdout for the JSON result
const at = (h, m) => new Date(Date.UTC(2026, 8, 26, h, m));
const out = {};
out.due = Object.fromEntries([[0,2],[0,3],[0,5],[0,7],[0,8],[0,15],[0,48],[4,2],[4,12],[4,32],[4,35],
  [8,7],[12,7],[16,15],[3,59],[13,33],[0,10],[0,20],[1,15],[1,30],[5,15],[2,10]].map(([h,m]) => [`${h}:${m}`, w.dueJobs(at(h,m))]));

const calls = [];
let script = [];                          // queued statuses per path
globalThis.fetch = async (url, opts) => {
  const path = new URL(url).pathname;
  calls.push({ path, method: opts.method, headers: opts.headers, body: opts.body || null });
  const q = script.filter(s => s.path === path);
  const status = q.length ? script.splice(script.indexOf(q[0]), 1)[0].status : 200;
  return { status, json: async () => ({ ok: status === 200, ran: true, skipped_reason: null,
                                        secret_echo: "must-not-log",
                                        hl_auto_execute: { ran: true, attempted: 1, executed: 1,
                                                           results: [{ cloid: "0xsecret" }] } }) };
};
const env = { APP_URL: "https://app.example/", HL_MANAGE_TOKEN: "manage-token-123456",
              SCHEDULER_TOKEN: "sched-token-1234567" };
const noSleep = async () => {};

out.at0003 = await w.runDue(at(0, 3), env, noSleep);
out.calls0003 = calls.splice(0);

script = [{ path: "/api/cron/close", status: 504 }];
out.retry = await w.runDue(at(0, 8), env, noSleep);
out.retryCalls = calls.splice(0).filter(c => c.path === "/api/cron/close").length;

script = [{ path: "/api/cron/close", status: 401 }];
out.noRetry401 = (await w.runDue(at(0, 13), env, noSleep)).find(r => r.job === "close");
calls.splice(0);

out.missing = await w.runDue(at(0, 3), { APP_URL: env.APP_URL, HL_MANAGE_TOKEN: env.HL_MANAGE_TOKEN }, noSleep);
out.missingCalls = calls.splice(0).map(c => c.path);

// ML research: JSON body, and the old script's retry rule (503 is final).
script = [{ path: "/api/research/ml/collect", status: 503 }];
out.ml503 = (await w.runDue(at(0, 10), env, noSleep)).find(r => r.job === "ml-collect");
out.mlCall = calls.splice(0).find(c => c.path === "/api/research/ml/collect");
script = [{ path: "/api/research/ml/label", status: 504 }];
out.ml504 = (await w.runDue(at(1, 15), env, noSleep)).find(r => r.job === "ml-label");
calls.splice(0);

// Problem alerts: rules, and a real send through the scheduled handler.
out.alerts = {
  close401at48: w.alertFor({ job: "close", status: 401, attempts: 1 }, at(0, 48)),
  close401at03: w.alertFor({ job: "close", status: 401, attempts: 1 }, at(0, 3)),
  mgrAt30:    w.alertFor({ job: "manage", status: 0, attempts: 1 }, at(4, 30)),
  mgrAt31:    w.alertFor({ job: "manage", status: 0, attempts: 1 }, at(4, 31)),
  mlOff:      w.alertFor({ job: "ml-collect", status: 503, error_code: "FEATURE_DISABLED" }, at(4, 10)),
  ok:         w.alertFor({ job: "daily", status: 200 }, at(0, 7)),
  falseOk:    w.alertFor({ job: "telegram", status: 200, ok: false }, at(4, 37)),
  close504:   w.alertFor({ job: "close", status: 504, attempts: 2 }, at(0, 48)),
};
const tg = [];
globalThis.fetch = async (url, opts) => {
  if (String(url).startsWith("https://api.telegram.org/")) {
    tg.push({ url: String(url), body: JSON.parse(opts.body) }); return { ok: true };
  }
  return { status: 401, json: async () => ({ error_code: "AUTH_REQUIRED" }) };
};
let wait;
await w.default.scheduled({ scheduledTime: Date.UTC(2026, 8, 27, 0, 48) },
  { ...env, TELEGRAM_BOT_TOKEN: "bot-token-x", TELEGRAM_ALERT_CHAT_ID: "777" },
  { waitUntil: p => { wait = p; } });
await wait;
out.tg = tg.map(t => ({ chat: t.body.chat_id, text: t.body.text }));
const tg2 = tg.length;
await w.default.scheduled({ scheduledTime: Date.UTC(2026, 8, 27, 0, 48) }, env,
  { waitUntil: p => { wait = p; } });
await wait;
out.tgWithoutSecrets = tg.length - tg2;

out.extra = w.extraChats({ TELEGRAM_ALERT_CHAT_ID: "777", TELEGRAM_EXTRA_CHAT_IDS: " -100888, 777,,-100888 , -100999" });
const tg3 = tg.length;
await w.default.scheduled({ scheduledTime: Date.UTC(2026, 8, 27, 0, 48) },
  { ...env, TELEGRAM_BOT_TOKEN: "bot-token-x", TELEGRAM_ALERT_CHAT_ID: "777",
    TELEGRAM_EXTRA_CHAT_IDS: "-100888" },
  { waitUntil: p => { wait = p; } });
await wait;
out.tgExtra = tg.slice(tg3).map(t => t.body.chat_id);

// The hourly monitor's failure must reach the alert path on its actual tick.
const monitorCases = [[5, 500], [5, 401], [5, 200], [35, 500]];
out.monitor = [];
for (const [minute, status] of monitorCases) {
  let monitorCalls = 0;
  const alerts = [];
  globalThis.fetch = async (url, opts) => {
    const u = new URL(url);
    if (u.origin === "https://api.telegram.org") {
      alerts.push(JSON.parse(opts.body).text);
      return { ok: true };
    }
    if (u.origin !== "https://app.example") throw new Error("unexpected fetch");
    const monitor = u.pathname === "/api/signals/monitor";
    if (monitor) monitorCalls++;
    const code = monitor ? status : 200;
    return { status: code, json: async () => ({ ok: code === 200 }) };
  };
  await w.default.scheduled({ scheduledTime: at(4, minute).getTime() },
    { ...env, TELEGRAM_BOT_TOKEN: "bot-token-x", TELEGRAM_ALERT_CHAT_ID: "777" },
    { waitUntil: p => { wait = p; } });
  await wait;
  out.monitor.push({ minute, status, monitorCalls, alerts });
}

out.publicFetch = (await w.default.fetch()).status;
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("w")
    mod = d / "worker.mjs"
    shutil.copy(WORKER, mod)
    run = subprocess.run([NODE, "--input-type=module", "-e", HARNESS, str(mod)],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_schedule(result):
    due = result["due"]
    assert result["alerts"]["falseOk"] is not None
    assert due["0:2"] == ["manage"]                       # the 4H publish is retired
    assert due["0:3"] == ["manage", "close"]              # right after the 00:00 UTC close
    assert due["0:8"] == ["manage", "close"] and due["0:48"] == ["manage", "close"]
    assert due["0:5"] == ["manage", "monitor"]
    assert due["0:7"] == ["manage"]
    assert due["0:15"] == ["manage", "patterns"]
    assert due["4:12"] == ["manage"] and due["4:32"] == ["manage"]
    assert due["4:35"] == ["manage"]                      # hourly since Dec 17 2026
    assert due["8:7"] == ["manage"] and due["12:7"] == ["manage"]
    assert due["16:15"] == ["manage"]                     # daily list runs at 00:15 only
    assert due["3:59"] == ["manage"] and due["13:33"] == ["manage"]
    assert due["0:10"] == ["manage", "ml-collect"] and due["2:10"] == ["manage", "ml-collect"]
    assert due["1:15"] == ["manage", "ml-label"] and due["5:15"] == ["manage", "ml-label"]
    assert due["0:20"] == ["manage", "tao-snapshot"]
    assert due["1:30"] == ["manage", "etf-snapshot", "market-snapshot"]


def test_each_job_posts_its_path_with_its_own_narrow_header(result):
    by_path = {c["path"]: c for c in result["calls0003"]}
    assert by_path["/api/hl/manage"]["headers"] == {"x-hl-manage-token": "manage-token-123456"}
    assert by_path["/api/cron/close"]["headers"] == {"x-scheduler-token": "sched-token-1234567"}
    assert all(c["method"] == "POST" for c in result["calls0003"])


def test_close_retries_a_timeout_once(result):
    close = next(r for r in result["retry"] if r["job"] == "close")
    assert result["retryCalls"] == 2 and close["status"] == 200 and close["attempts"] == 2


def test_auth_failures_are_not_retried(result):
    assert result["noRetry401"]["status"] == 401 and result["noRetry401"]["attempts"] == 1


def test_missing_scheduler_token_skips_only_its_jobs(result):
    by_job = {r["job"]: r for r in result["missing"]}
    assert "SCHEDULER_TOKEN is not configured" in by_job["close"]["error"]
    assert by_job["manage"]["status"] == 200
    assert result["missingCalls"] == ["/api/hl/manage"]


def test_logs_are_an_allow_listed_summary(result):
    text = json.dumps(result["at0003"])
    assert "token" not in text and "must-not-log" not in text and "app.example" not in text


def test_no_public_http_surface(result):
    assert result["publicFetch"] == 404


def test_ml_jobs_send_their_body_and_do_not_retry_a_503(result):
    call = result["mlCall"]
    assert json.loads(call["body"]) == {"symbols": ["BTC", "ETH"], "source": "okx", "write": True}
    assert call["headers"]["Content-Type"] == "application/json"
    assert result["ml503"]["status"] == 503 and result["ml503"]["attempts"] == 1
    assert result["ml504"]["status"] == 200 and result["ml504"]["attempts"] == 2


def test_problem_alert_rules(result):
    a = result["alerts"]
    assert "close failed at 00:48 UTC" in a["close401at48"] and "token mismatch" in a["close401at48"]
    assert a["close401at03"] is None                   # later calls may still recover
    assert a["mgrAt30"] and a["mgrAt31"] is None       # every-minute job: at most twice an hour
    assert a["mlOff"] is None and a["ok"] is None
    assert "after 2 attempts" in a["close504"] and "60 s timeout" in a["close504"]


def test_alerts_go_straight_to_the_private_chat(result):
    # At 00:48 both manage (m%30 != 0 → throttled) and close run; only close alerts.
    assert result["tg"] == [{"chat": "777", "text": result["tg"][0]["text"]}]
    assert "close failed" in result["tg"][0]["text"]
    assert result["tgWithoutSecrets"] == 0             # no secrets → logged only


def test_alerts_also_copy_to_the_extra_private_chats(result):
    assert result["extra"] == ["-100888", "-100999"]   # no blanks, no repeats, not the main chat
    assert result["tgExtra"] == ["777", "-100888"]

@pytest.mark.parametrize("case, expected_calls, should_alert", [(0, 1, True), (1, 1, True),
                                                               (2, 1, False), (3, 0, False)])
def test_hourly_monitor_alerts_on_the_scheduled_tick(result, case, expected_calls, should_alert):
    run = result["monitor"][case]
    assert run["monitorCalls"] == expected_calls
    assert len(run["alerts"]) == int(should_alert)
    if should_alert:
        assert "monitor failed at 04:05 UTC" in run["alerts"][0]
        assert f"HTTP {run['status']}" in run["alerts"][0]
