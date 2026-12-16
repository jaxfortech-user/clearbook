// Browser smoke test with isolated responses; no live company or Tally writes.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const fs=require('node:fs');
const path=require('node:path');
(async()=>{
 let browser,server;
 try {
  if(!process.env.REPORT_TEST_EXTERNAL_SERVER){
   let occupied=false;
   try{await fetch('http://127.0.0.1:3116');occupied=true;}catch{}
   assert(!occupied,'Test port 3116 is in use; stop the previous test server or set REPORT_TEST_EXTERNAL_SERVER=1');
   server=spawn(process.execPath,[require.resolve('next/dist/bin/next'),'start','--hostname','127.0.0.1','--port','3116'],{stdio:'ignore',windowsHide:true,detached:process.platform!=='win32'});
   let available=false;
   for(let i=0;i<100;i++){
    try{available=(await fetch('http://127.0.0.1:3116')).ok;}catch{}
    if(available)break;
    await new Promise(resolve=>setTimeout(resolve,100));
   }
   assert(available,'The isolated frontend test server did not start');
  }
  fs.mkdirSync('test-results',{recursive:true});
  browser=await chromium.launch({headless:true});
  const context=await browser.newContext({viewport:{width:1700,height:1000}});
  await context.addCookies([{name:'clearbook_token',value:'isolated-test',url:'http://127.0.0.1:3116'}]);
  await context.addInitScript(()=>{localStorage.setItem('clearbook_token','isolated-test');if(!localStorage.getItem('clearbook_user'))localStorage.setItem('clearbook_user',JSON.stringify({user_id:'test-ca',email:'ca@example.test',role:'ca_admin',full_name:'Test Accountant'}));});

  const reads=[], errors=[];
  await context.route("**/api/v1/**", async route=>{
    const url=new URL(route.request().url());
    if(route.request().method()==="OPTIONS") return route.fulfill({status:204,headers:{"Access-Control-Allow-Origin":"*","Access-Control-Allow-Headers":"*","Access-Control-Allow-Methods":"GET, POST, OPTIONS"}});
    let json=[];
    if(url.pathname.endsWith("/clients/")) json=[{id:"demo",name:"Demo LLC",tally_company:"Demo LLC"}];
    if(url.pathname.endsWith("/connector/connectors")) json={connectors:[],unassigned_clients:[]};
    if(url.pathname.endsWith("/dashboard")) json={stats:{activeClients:1},recentActivity:[]};
    if(url.pathname.endsWith("/clients/demo")) json={id:"demo",name:"Demo LLC",status:"active"};
    if(url.pathname.endsWith("/documents/demo")) json={id:"demo",client_id:"demo",file_name:"Sample.pdf",document_type:"purchase_invoice",status:"uploaded"};
    if(url.pathname.endsWith("/vouchers/demo")) json={id:"demo",client_id:"demo",status:"draft",voucher_type:"Purchase",entries:[],stock_items:[],total_amount:10};
    if(url.pathname.includes("checklist")) json={summary:{complete:0,na:0,total:0},items:[]};
    if(url.pathname.includes("reconciliation")) json=[];
    if(url.pathname.includes("tally-queue")) json={count:0,clients:[]};
    if(url.pathname.includes("/reports/") || url.pathname.includes("/tally-setup/")){
      reads.push(url.pathname);
      json={...Object.fromEntries(url.searchParams),view:url.pathname.split("/").pop(),source:"tally_live",
        company:"Demo LLC",metrics:{Vouchers:1},rows:[{Ledger:"Sample",Debit:10,_entries:[{Ledger:"Cash",Debit:10}]}]};
    }
    return route.fulfill({json,headers:{"Access-Control-Allow-Origin":"*"}});
  });
  const page=await context.newPage();
  page.setDefaultTimeout(6000);
  page.on("pageerror",e=>errors.push(e.message));
  const base="http://127.0.0.1:3116";
  await page.goto(base+"/reports/day-book");
  const links=page.locator(".sidebar-finance .sidebar-nested a");
  await links.first().waitFor({state:"attached"});
  const paths=await links.evaluateAll(nodes=>nodes.map(n=>n.pathname).filter(p=>!p.startsWith("/settings")));
  assert.equal(new Set(paths).size,29);
  async function checkHeader(path){
    const heading=page.locator(".workspace-heading h1");
    await heading.waitFor();
    const brand=await heading.evaluate(node=>({
      background:getComputedStyle(node.closest("header")).backgroundImage,
      title:getComputedStyle(node).color,
      accent:getComputedStyle(node.parentElement,"::before").backgroundColor,
    }));
    assert.match(brand.background,/linear-gradient.*rgb\(23, 37, 75\).*rgb\(52, 85, 166\)/,path);
    assert.equal(brand.title,"rgb(255, 255, 255)",path);
    assert.equal(brand.accent,"rgb(232, 183, 89)",path);
  }
  for(const path of paths){
    await page.goto(base+path);
    await page.locator('option[value="demo"]').first().waitFor({state:"attached"});
    assert.equal(await page.locator('.sidebar-nested [aria-current="page"]').count(),1,path);
    await checkHeader(path);
    assert.deepEqual(reads,[],path+" started an unsolicited read");
  }
  for(const path of ["/reports","/reports/ageing","/reports/expense-analysis","/reports/sales-analysis","/settings/ledgers","/clients","/documents","/vouchers","/settings/parties","/settings/connectors","/settings/tally?clientId=demo","/dashboard","/review","/clients/demo","/documents/demo","/vouchers/demo"]){
    await page.goto(base+path);
    await page.locator(".app-sidebar").waitFor();
    await page.locator('[role="status"] .workspace-header').waitFor({state:"hidden"});
    await checkHeader(path);
    assert.deepEqual(errors,[],path);
  }
  await page.goto(base+"/reports/day-book");
  await page.getByRole("button",{name:"Read Tally"}).click();
  await page.getByRole("button",{name:/Details for Sample/}).click();
  await page.getByText("Cash",{exact:true}).waitFor();
  assert.deepEqual(reads,["/api/v1/reports/views/day-book"]);
  for(const th of await page.locator("thead th").all()){
    assert.deepEqual(await th.evaluate(el=>[getComputedStyle(el).backgroundColor,getComputedStyle(el).color]),
      ["rgb(34, 52, 94)","rgb(255, 255, 255)"]);
  }
  await page.setViewportSize({width:390,height:840});
  await page.locator(".app-sidebar").waitFor({state:"hidden"});
  await checkHeader("Mobile Day Book");
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
  for(const path of ["/chat","/","/login","/products/jaxfor-finance","/admin/tenants"]){
    if(path==="/admin/tenants") await page.evaluate(()=>localStorage.setItem("clearbook_user",JSON.stringify({role:"super_admin",user_id:"test-admin"})));
    await page.goto(base+path);
    const header=page.locator(path==="/chat" ? 'header[aria-label="Ria"]' : "header").first();
    await header.waitFor();
    assert.match(await header.evaluate(el=>getComputedStyle(el).backgroundImage),/linear-gradient.*rgb\(23, 37, 75\)/,path);
    assert.equal(new URL(page.url()).pathname,path);
  }
  assert.deepEqual(errors,[]);
  console.log("All 29 report links, workspace and public headers, manual reads, detail expansion and mobile layout passed");
 } finally {
  if(browser)await browser.close();
  if(server&&server.exitCode===null){
   if(process.platform==='win32')server.kill('SIGKILL');
   else process.kill(-server.pid,'SIGTERM');
  }
 }
})().catch(error=>{console.error(error);process.exitCode=1;});
