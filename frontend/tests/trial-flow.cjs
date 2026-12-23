// Browser smoke test with isolated responses; no live company or Tally writes.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const fs=require('node:fs');
const path=require('node:path');
(async()=>{
 let browser,server;
 try {
  if(!process.env.TRIAL_TEST_EXTERNAL_SERVER){
   let occupied=false;
   try{await fetch('http://127.0.0.1:3116');occupied=true;}catch{}
   assert(!occupied,'Test port 3116 is in use; stop the previous test server or set TRIAL_TEST_EXTERNAL_SERVER=1');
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
  const page=await context.newPage();
  page.setDefaultTimeout(8000);
  const errors=[];
  page.on("pageerror",e=>errors.push(e.message));
  const stub={plan:"trial",owner:true,used:1,documents:25,pages:0,active_clients:0,pages_allocated:2,pending:0,
    clients:1,seats:2,end:"2035-01-01T00:00:00Z",tenant_id:"demo"};
  let googleSignup,emailSignup;
  await page.route("**/*",async route=>{
    const address=new URL(route.request().url());
    if(address.hostname==="accounts.google.com")return route.fulfill({contentType:"application/javascript",body:`
      window.google={accounts:{id:{
        initialize:o=>window.googleCallback=o.callback,
        renderButton:host=>{
          if(location.pathname!=="/login")return;
          host.textContent="Continue with Google";
          host.style.cssText="width:200px;line-height:40px;text-align:center;border:1px solid #dadce0;border-radius:4px";
        }
      }}}
    `});
    if(address.hostname==="challenges.cloudflare.com")return route.fulfill({contentType:"application/javascript",body:"window.turnstile={render:(host,o)=>{window.challenge=o;return 'id'},remove:()=>{}}"});
    if(address.pathname.startsWith("/api/v1/")){
      const endpoint=address.pathname.slice(8);
      if(route.request().method()==="POST" && endpoint==="auth/trial" && route.request().postDataJSON().google_token)
        return route.fulfill({json:{sent:false,google_proof:"x".repeat(43),name:"Test Google"},headers:{"Access-Control-Allow-Origin":"*"}});
      if(route.request().method()==="POST" && endpoint==="auth/trial/verify" && route.request().postDataJSON().google_proof)
        googleSignup=route.request().postDataJSON();
      else if(route.request().method()==="POST" && endpoint==="auth/trial/verify")
        emailSignup=route.request().postDataJSON();
      const data=endpoint==="auth/trial/verify"?{access_token:"test",user_id:"owner",role:"ca_admin",tenant_id:"demo",email:"test@example.org"}:
        endpoint==="tally-queue"?{clients:[],count:0}:endpoint==="auth/trial"?{sent:true}:endpoint==="subscription"?stub:
        endpoint==="admin/turnstile"?{verified:true,hostname:"127.0.0.1"}:
        endpoint==="admin/subscriptions/demo"?{usage:[],events:[],tokens:0,connectors:0,estimated_usd:null,
          bills:[{period:"2026-01-01T00:00:00Z",month:"2026-02",plan:"pro",kind:"overage",quantity:20,unit_cents:9,total_cents:180,status:"issued"}]}:
        endpoint==="admin/subscriptions"?{metrics:{total:1,annual_cents:0,converted:0},items:[{...stub,name:"Example Firm"}]}:[];
      return route.fulfill({json:data,headers:{"Access-Control-Allow-Origin":"*","Access-Control-Allow-Headers":"*","Access-Control-Allow-Methods":"*"}});
    }
    if(address.hostname==="127.0.0.1")return route.continue();
    return route.abort();
  });
  await page.goto("http://127.0.0.1:3116/login");
  const invite=page.getByRole("link",{name:"Start a 7-day free trial"});
  await invite.waitFor();
  assert.equal(await invite.getAttribute("href"),"/signup");
  if(process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID)await page.getByText("Continue with Google").waitFor();
  for(const width of [320,390,768,1366]){
    await page.setViewportSize({width,height:900});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),"Login overflow "+width);
    if([390,1366].includes(width))await page.locator('section[aria-labelledby="access-title"]').screenshot({path:"test-results/login-"+width+".png"});
  }
  await invite.click();
  await page.waitForURL("**/signup");
  await page.goto("http://127.0.0.1:3116/login");
  await page.getByRole("button",{name:"Request access"}).click();
  await page.getByText("Open email draft").waitFor();
  await invite.click();
  await page.waitForURL("**/signup");
  if(process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID){
    await page.waitForFunction(()=>window.googleCallback && window.challenge);
    await page.evaluate(()=>{
      window.googleCallback({credential:"test."+btoa(JSON.stringify({email:"tester@gmail.com"}))+".stub"});
      window.challenge.callback("stub");
    });
    await page.getByRole("button",{name:"Continue with Google"}).click();
    await page.getByText("Enter your firm details").waitFor();
    assert.equal(await page.locator('input[name="name"]').inputValue(),"Test Google");
    assert.equal(await page.locator('input[name="code"],input[name="password"]').count(),0);
    for(const [key,value] of Object.entries({country:"India",firm:"Google test"}))
      await page.locator('input[name="'+key+'"]').fill(value);
    const mobile=page.getByLabel("Mobile number",{exact:true});
    assert(await mobile.evaluate(el=>el.validity.valueMissing));
    await mobile.fill("1234567890");
    assert(!await mobile.evaluate(el=>el.checkValidity()));
    await mobile.fill("+91 98765-43210");
    await page.locator("input[type=checkbox]").check();
    await page.getByRole("button",{name:"Start 7-day free trial"}).click();
    await page.waitForURL("**/workspace");
    assert.equal(googleSignup.google_proof,"x".repeat(43));
    assert.equal(googleSignup.terms_version,"2");
    assert.equal(googleSignup.mobile,"+919876543210");
    assert.equal(googleSignup.accepted,true);
    assert(!googleSignup.password && !googleSignup.code);
    await context.clearCookies();
    await page.evaluate(()=>localStorage.clear());
    await page.goto("http://127.0.0.1:3116/signup");
  }
  await page.getByLabel("Business email").fill("test@example.org");
  const send=page.getByRole("button",{name:"Send verification code"});
  await page.waitForFunction(()=>window.challenge?.action==="signup");
  assert(await send.isDisabled());
  await page.evaluate(()=>window.challenge.callback("expired"));
  await page.waitForFunction(()=>!document.querySelector('button[type=submit],form button:not([type])').disabled);
  await page.evaluate(()=>window.challenge["expired-callback"]());
  await page.waitForFunction(()=>document.querySelector('button[type=submit],form button:not([type])').disabled);
  await page.evaluate(()=>{window.oldChallenge=window.challenge;window.challenge["error-callback"]()});
  await page.getByRole("button",{name:"Retry security check"}).click();
  await page.waitForFunction(()=>window.challenge!==window.oldChallenge);
  await page.evaluate(()=>window.oldChallenge.callback("stale"));
  assert(await send.isDisabled());
  await page.evaluate(()=>window.challenge.callback("stub"));
  await send.click();
  for(const [key,value] of Object.entries({code:"012345",name:"Test Owner",country:"UAE",firm:"Example Firm",password:"Example-123456"})){
    await page.locator('input[name="'+key+'"]').fill(value);
  }
  await page.locator("input[type=checkbox]").check();
  await page.getByLabel("Mobile country code").selectOption("+971");
  const phone=page.getByLabel("Mobile number",{exact:true});
  for(const value of ["+919876543210","0511234567","050123456","05012345678"]){
    await phone.fill(value);
    assert(!await phone.evaluate(el=>el.checkValidity()));
  }
  await phone.fill("050 123 4567");
  await page.setViewportSize({width:390,height:844});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.getByRole("button",{name:"Start 7-day free trial"}).click();
  await page.waitForURL("**/workspace");
  assert.equal(emailSignup.mobile,"+971501234567");
  await page.getByRole("button",{name:"Request a plan upgrade"}).click();
  await page.getByRole("button",{name:/Upgrade requested/}).waitFor();
  await page.goto("http://127.0.0.1:3116/workspace-demo");
  await page.getByText("Show proposal").click();
  await page.getByText("Simulate approval").click();
  await page.getByText("Simulated posting complete").waitFor();
  await page.goto("http://127.0.0.1:3116/admin/subscriptions");
  await page.getByText("Example Firm").click();
  const csv=await page.getByText("Download CSV").getAttribute("href");
  assert(decodeURIComponent(csv).includes("2026-02,pro,overage,20,0.09,1.80,issued"));
  await page.locator('select[name="action"]').selectOption("activate");
  await page.locator('select[name="plan"]').selectOption("pro");
  await page.getByText(/15,000 documents/).waitFor();
  await page.locator('select[name="plan"]').selectOption("enterprise");
  assert(await page.locator('input[name="enterprise_usd"]').isVisible());
  await page.evaluate(()=>localStorage.setItem("clearbook_user",JSON.stringify({role:"super_admin"})));
  await page.goto("http://127.0.0.1:3116/admin/turnstile");
  await page.getByRole("button",{name:"Test Turnstile"}).click();
  await page.waitForFunction(()=>window.challenge?.action==="signup");
  await page.evaluate(()=>window.challenge.callback("admin-test"));
  await page.getByRole("button",{name:"Verify challenge"}).click();
  await page.getByText("Signup challenge verified for 127.0.0.1.").waitFor();
  await page.goto("http://127.0.0.1:3116/");
  const compact=page.locator("#pricing");
  assert.equal(await compact.locator("article").count(),4);
  assert(!/per extra document|Cost calculator/.test(await compact.innerText()));
  assert.equal(await compact.getByRole("link",{name:"Compare all plans"}).getAttribute("href"),"/pricing");
  for(const width of [320,390,768,1366]){
    await page.setViewportSize({width,height:860});
    assert(await compact.evaluate(el=>el.scrollWidth<=el.clientWidth),"Compact overflow "+width);
    if(width===1366||width===390)await compact.screenshot({path:"test-results/plans-"+width+".png"});
  }
  await compact.getByRole("link",{name:"Compare all plans"}).click();
  await page.waitForURL("**/pricing");
  assert.equal(await page.locator("#compare tbody tr").count(),11);
  await page.getByText("How do you count multipage invoices and retries?").click();
  assert(await page.getByText(/A 12-page invoice/).isVisible());
  await page.getByText("How do you count multipage invoices and retries?").click();
  await page.getByLabel("Documents per year").fill("5001");
  await page.getByText("$2,000.15",{exact:true}).waitFor();
  await page.getByLabel("Documents per year").fill("15001");
  await page.getByText("$4,500.09",{exact:true}).waitFor();
  await page.getByLabel("Active clients").fill("6");
  await page.getByText(/Pro covers 6/).waitFor();
  assert.equal(await page.locator("#calculator h3").count(),1);
  await page.getByLabel("Active clients").fill("5");
  await page.getByLabel("Documents per year").fill("50000");
  await page.getByText(/Pro saves/).waitFor();
  await page.getByLabel("Documents per year").fill("-1");
  await page.getByText(/Enter whole numbers/).waitFor();
  await page.getByLabel("Documents per year").fill("20000");
  await page.getByText("$4,250",{exact:true}).waitFor();
  await page.getByText("$4,950",{exact:true}).waitFor();
  await page.getByLabel("Active clients").fill("13");
  await page.getByText(/Request an Enterprise quote/).waitFor();
  for(const width of [320,390,768,1366]){
    await page.setViewportSize({width,height:860});
    if(width===320){
      const region=page.getByRole("region",{name:"Plan comparison"});
      assert(await region.evaluate(el=>{el.scrollLeft=el.scrollWidth;return el.scrollLeft>0}));
      await region.evaluate(el=>{el.scrollLeft=0});
    }
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),"Pricing overflow "+width);
    if(width===390){
      await page.evaluate(()=>{document.activeElement.blur();window.scrollTo({top:0,behavior:"instant"})});
      await page.screenshot({path:"test-results/pricing-mobile.png",fullPage:true});
    }
  }
  await page.getByLabel("Active clients").fill("5");
  await page.evaluate(()=>{document.activeElement.blur();window.scrollTo({top:0,behavior:"instant"})});
  await page.screenshot({path:"test-results/pricing.png",fullPage:true});
  assert.deepEqual(errors,[]);
  console.log("Trial, upgrade request, sample and dashboard passed");
 } finally {
  if(browser)await browser.close();
  if(server&&server.exitCode===null){
   if(process.platform==='win32')server.kill('SIGKILL');
   else process.kill(-server.pid,'SIGTERM');
  }
 }
})().catch(error=>{console.error(error);process.exitCode=1;});
