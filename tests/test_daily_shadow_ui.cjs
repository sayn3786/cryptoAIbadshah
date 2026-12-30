// All requests intercepted. Run with Playwright and Node.
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const root = path.resolve(__dirname,"..");
const sample = {n:12,avg_r:.22,win_pct:58.3};
const groups = tags => Object.fromEntries(tags.split(" ").map(t=>[t,sample]));
const checkpoint = {as_of:"2026-12-30T11:21:44.356791+00:00",prepared_rows:122,training_ready:false,model_fitted:false,
  rejected_reasons:{MISSING_ACCEPTED_RECEIPT:86,LABEL_NOT_MATURE:5},feature_version:"daily_stored_technicals_core_v2",
  label_version:"post_receipt_next_hour_24h_spot_20bps_v1",coverage:Object.fromEntries(
    ["train","validation","test"].map((k,i)=>[k,{publication_days:i?0:35,proposed_minimum_days:i?20:60}]))};
const forward = {enabled:true,closed:24,open:2,win_rate_pct:54.5,pnl_usd:18,opposite_pnl_usd:-24,verdict:"Collecting"};
const lean = {real_closed:24,shadow_closed:19,real_avg_usd:.75,shadow_avg_usd:1.12,verdict:"Collecting"};
const picks = {n:16,switched_n:3,real_avg_r:.14,shadow_avg_r:.23,avg_r:.18,verdict:"Collecting",read_n:12,kept_n:7,on:true};
(async()=>{
  const browser = await chromium.launch({channel:process.env.PLAYWRIGHT_CHANNEL || undefined});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(4000);
    const errors=[],calls=[];
    let role="superadmin",fail=false;
    page.on("pageerror",e=>errors.push(e.message));
    await page.route("**/*",route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      if(url.host!=="test.invalid")return route.abort();
      if(req.method()!=="GET")errors.push(req.method());
      if(p.startsWith("/dashboard/"))return route.fulfill({path:path.join(root,p)});
      calls.push(url.pathname+url.search);
      const reply=json=>route.fulfill({json});
      if(p==="/api/auth/me")return reply({user:role?{role}:null});
      if(p==="/api/hl/1d/live")return reply({configured:false});
      if(p==="/api/hl/1d"){
        const network=url.searchParams.get("net");
        if(fail && network==="testnet")return route.fulfill({status:503,json:{}});
        return reply({network,record:{closed:36,open:2,win_pct:58.3,avg_r:.22,pnl_usd:network==="mainnet"?105:48},
          stats:{profit_factor:1.42,max_drawdown_usd:37},summary:{exposure_usd:320},trades:[],
          dollar_shadow:{shorts:groups("FALLING FLAT RISING"),need:30},
          stable_shadow:{longs:groups("SHRINKING STEADY GROWING"),need:30},
          vol_shadow:{bands:groups("COMPRESSION NORMAL EXPANSION"),need:60}});
      }
      if(p==="/api/hl/1d/shadows"){
        if(url.search)return reply({...picks,t:picks,r:picks,o:picks,available:40,universe:49});
        return reply({checkpoint,paper:{rsi:{enabled:true,closed:6,open:1,win_pct:50,avg_ret_pct:1.25,to_check:24},signal:forward,reversal:forward,liquidation:lean,stable:lean,premium:lean,
          size:{reduced:3,trades:16,pnl_full_usd:8,pnl_capped_usd:11,dd_full_usd:12,dd_capped_usd:9}}});
      }
      errors.push(p);return route.abort();
    });
    await page.goto("https://test.invalid/dashboard/mainnet.html");
    const text=id=>page.locator(id).innerText();
    await page.waitForSelector("#dsBooks progress");
    assert.match(await text("#dsBooks"),/Mainnet.*105.00.*Testnet.*48.00.*35 \/ 60/s);
    assert.match(await text("#dsPaper"),/Triple RSI.*1.25%/);
    assert(!calls.some(c=>c.includes("study=picks")));
    await page.click("#dsPicksLoad");
    await page.waitForSelector("#dsPicks table");
    assert.equal(await page.locator("#dsPicks tbody tr").count(),4);
    if(process.env.DS_PREVIEW)await page.locator("#dsTime").evaluate(n=>n.textContent="Synthetic preview · sample book and study results");
    for(const width of [1360,390]){
      await page.setViewportSize({width,height:920});
      assert(await page.locator("#dailyShadow").evaluate(n=>n.scrollWidth<=n.clientWidth));
      if(process.env.DS_PREVIEW)await page.locator("#dailyShadow").screenshot({path:process.env.DS_PREVIEW+width+".png"});
    }
    const before=calls.length;
    const file=async d=>page.setInputFiles("#dsFile",{name:"checkpoint.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify(d))});
    await file({...checkpoint,prepared_rows:123});
    await page.waitForFunction(()=>document.querySelector("#dsBooks").textContent.includes("123 rows"));
    await file({});
    await page.waitForFunction(()=>document.querySelector("#dsFileStatus").textContent.includes("Invalid"));
    assert.equal(calls.length,before);
    fail=true;
    await page.click("#dsRefresh");
    await page.waitForSelector("#dsRefresh:enabled");
    assert.match(await text("#dsBooks"),/Unavailable/);
    role="admin";fail=false;calls.length=0;
    await page.reload();
    await page.waitForSelector("#dsBooks progress");
    assert(!calls.some(c=>c.includes("net=mainnet")));
    assert(!/Mainnet/.test(await text("#dsBooks")));
    role=null;calls.length=0;
    await page.reload();await page.waitForSelector("#login");
    assert(!calls.some(c=>c.includes("/api/hl")));
    assert.deepEqual(errors,[]);
    console.log("Role isolation, comparison, on-demand picks, local files, failed reads, GET only and responsive layout passed");
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
