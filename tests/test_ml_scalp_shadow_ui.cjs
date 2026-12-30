// Synthetic admin session. Every network request is intercepted.
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const root = path.resolve(__dirname, "..");
const event = {slot:1798558200000, placed:1798558290447, symbol:"INJ", probability:.55,
  would_skip:true, reversal:true, features:{chop:55}, v1:.55, two_stage:.35};
const metrics = {retained_only:{trades:0,net:0,fees:0,max_drawdown:0}, missed_winners:0,
  avoided_losses:1,missed_usd:0,avoided_usd:7};
const trade = {status:"tracking",count:1,goal:50,resolved:1,threshold:.4,events:[event],
  outcomes:[{...event,net:-7}],actual:{trades:1,net:-7,fees:.5,max_drawdown:7},...metrics};
const fixtures = {
  "btc-fast": trade,
  rf: {...trade,...{retained_only:trade.actual,avoided_losses:0,avoided_usd:0},events:[{...event,would_skip:false}]},
  paired:{...trade,disagreements:1,v1:{...metrics,retained_only:trade.actual,avoided_losses:0,avoided_usd:0},two_stage:metrics},
  expiry:{status:"tracking",goal:30,count:1,distinct_trades:1,events:[{reason:"tp1_be"}]},
  signal:{status:"tracking",count:1,events:[{...event,status:"closed",net_bps:-8,decision:"rejected",reason:"<img src=x>"}]}
};
(async () => {
  const browser = await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_CHANNEL || undefined});
  try {
    const page = await browser.newPage({viewport:{width:1340,height:1000}});
    let mode = "full";
    const errors = [], requests = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", route => {
      const req = route.request(), url = new URL(req.url());
      if (url.host !== "test.invalid") return route.abort();
      const p = url.pathname;
      if (p.startsWith("/dashboard/")) return route.fulfill({path:path.join(root,p)});
      if (req.method() !== "GET") errors.push(req.method());
      if (p === "/api/hl/scalp") return route.fulfill({status:mode==="logout"?401:200,json:{runs:[],open:{}}});
      if (p === "/api/hl/runtime") return route.fulfill({json:{}});
      requests.push(p);
      const id = p.split("/").pop().replace(/-shadow$/,"");
      if (!fixtures[id]) errors.push(p);
      if (mode === "partial" && id === "rf") return route.fulfill({status:503,json:{}});
      if (mode === "partial" && id === "expiry") return route.fulfill({status:403,json:{}});
      if (mode === "partial" && id === "paired") return route.fulfill({json:{status:"inactive"}});
      if (mode === "partial" && id === "btc-fast") return route.fulfill({json:{...trade,count:0,resolved:0,events:[],outcomes:[]}});
      return route.fulfill({json:fixtures[id]});
    });
    await page.goto("https://test.invalid/dashboard/scalp.html");
    await page.waitForSelector("#mlCompare table",{timeout:5000});
    const content = selector => page.locator(selector).innerText();
    assert.equal(await page.locator(".ml-panel").count(),6);
    assert.equal(await page.locator("#mlCompare tbody tr").count(),4);
    assert.match(await content("#mlCompare"),/\+\$7.00/);
    assert.match(await content("#mlCards"),/≥55 · 1 trade/);
    assert.match(await content("#mlCards"),/1 rejected/);
    await page.click("#mlDetails summary");
    assert.match(await content("#mlEvents"),/55.00%.*Skip.*Yes/s);
    await page.selectOption("#mlStudy","paired");
    assert.match(await content("#mlEvents"),/Keep.*Skip/s);
    await page.selectOption("#mlStudy","signal");
    assert.match(await content("#mlEvents"),/<img src=x>/);
    assert.equal(await page.locator("#mlEvents img").count(),0);
    await page.selectOption("#mlStudy","btc-fast");
    if (process.env.SHADOW_PREVIEW) {
      await page.locator("#mlUpdated").evaluate(n => { n.textContent = "Synthetic preview · sample trades"; });
    }
    for (const width of [1340,390]) {
      await page.setViewportSize({width,height:960});
      assert(await page.locator("#mlShadow").evaluate(n => n.scrollWidth <= n.clientWidth));
      if (process.env.SHADOW_PREVIEW) await page.locator("#mlShadow").screenshot({path:process.env.SHADOW_PREVIEW+width+".png"});
    }
    mode="partial";
    await page.click("#mlRefresh");
    await page.waitForSelector("#mlRefresh:enabled");
    for (const msg of ["Report unavailable","Admin sign-in required","Study disabled","Waiting for the first","1 rejected"])
      assert((await content("#mlCards")).includes(msg),msg);
    mode="logout";
    await page.reload();
    await page.waitForSelector("#gate");
    assert.equal(requests.length,10);
    assert.deepEqual(errors,[]);
    console.log("Desktop, mobile, report isolation, text safety, GET requests and sign-in gate passed");
  } finally { await browser.close(); }
})().catch(e => {console.error(e); process.exitCode=1;});
