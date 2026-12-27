// Independent browser smoke with no external network access.
const {chromium}=require("playwright-core")
const {spawn}=require("node:child_process")
const assert=require("node:assert/strict")
;(async()=>{
 const base="http://127.0.0.1:3117",root="/api/v1/validation"
 const server=spawn(process.execPath,[require.resolve("next/dist/bin/next"),"start","--hostname","127.0.0.1","--port","3117"],{windowsHide:true,stdio:"ignore"})
 let browser
 try{
  for(let i=0;i<100;i++){
   if(server.exitCode!==null)throw Error("Cannot start isolated test server")
   try{if((await fetch(base)).ok)break}catch{}
   await new Promise(r=>setTimeout(r,150))
  }
  browser=await chromium.launch()
  const page=await browser.newPage({viewport:{width:1400,height:940}})
  const errors=[]
  page.on("pageerror",e=>errors.push(e.message))
  page.setDefaultTimeout(8000)
  await page.context().addCookies([{name:"clearbook_token",value:"fixture",url:base}])
  await page.addInitScript(()=>{
    localStorage.setItem("clearbook_token","fixture")
    localStorage.setItem("clearbook_user",JSON.stringify({role:"ca_admin",user_id:"a",email:"a@example.test"}))
  })
  const docs=[{name:"source.pdf",layout:"pdf",hash:"a".repeat(64),id:"one"}]
  const group={name:"Independent company",id:"c",documents:docs,catalog:"cold"}
  let run=null,me="a"
  await page.route("**/*",async route=>{
    const req=route.request(),url=new URL(req.url()),p=url.pathname
    if(!p.startsWith("/api/"))return url.origin===base?route.continue():route.abort()
    const headers={"access-control-allow-origin":"*","access-control-allow-headers":"*","access-control-allow-methods":"GET,POST,PUT,OPTIONS"}
    if(req.method()==="OPTIONS")return route.fulfill({status:204,headers})
    let body=[]
    if(p==="/api/v1/tally-queue")body={count:0,clients:[],companies:[],stale:false}
    if(p===root&&req.method()==="GET")body={me,people:[{id:"a",name:"A"},{id:"b",name:"B",admin:true}],admin:true,companies:[{...group,count:1}],history:run?[run]:[],more:false}
    if(p===root+"/company/c")body={documents:docs,more:false}
    if(p===root&&req.method()==="POST"){
      const {name,mode}=req.postDataJSON()
      run={name,mode,created:new Date().toISOString(),id:"r",version:2,state:"draft",author:"a",groups:[group],total:1,answers:{},events:[],tasks:{}}
      body=run
    }
    if(p===root+"/r"){
      if(req.method()==="PUT"){run.answers=req.postDataJSON().answers;run.version++}
      body=run
    }
    if(p===root+"/r/actions"){
      const {action,version}=req.postDataJSON()
      assert.equal(version,run.version)
      run.version++
      run.state=({submit:"submitted",approve:"approved",start:"complete"})[action]
      if(action==="start")run.report={passed:true,results:[{company:"c",assessment:"current",documents:1,passed:true,exact_documents:1,metrics:{coverage:{correct:1,missing:0,extra:0,f1:1,precision:1,recall:1}},discrepancies:[],confidence:[],exclusions:{},observations:{[docs[0].hash]:{...run.answers.one,confidence:{},exclusions:[]}}}]}
      body=run
    }
    await route.fulfill({headers,json:body})
  })
  const click=name=>page.getByRole("button",{name,exact:true}).click()
  await page.goto(base+"/validation")
  if(process.env.VALIDATION_DEBUG){
    await page.waitForTimeout(1500)
    console.log(page.url(),(await page.locator("body").innerText()).slice(-650),errors)
  }
  await click("New benchmark")
  await page.getByLabel("Run name").fill("Blind run")
  await page.getByRole("button",{name:/Independent company/}).click()
  await page.getByText(/0 of 1 selected/).click()
  await page.getByLabel("Company setup").selectOption("cold")
  await click("Select page (1)")
  await click("Prepare answers")
  await page.getByLabel("Document type").fill("receipt")
  await click("Save answer")
  await page.getByText("1 of 1 answers saved").waitFor()
  await page.getByLabel(/I verified the saved/).check()
  await page.getByLabel("Document type").fill("payment_voucher")
  assert(await page.getByRole("button",{name:"Submit to senior reviewer"}).isDisabled())
  assert(await page.getByLabel(/I verified the saved/).isDisabled())
  await page.getByLabel("Document type").fill("receipt")
  await click("Save answer")
  await page.getByLabel(/I verified the saved/).check()
  await click("Submit to senior reviewer")
  await page.getByText(/different firm administrator/).waitFor()
  assert.equal(await page.getByText("Freeze expected answers").count(),0)
  me="b"
  await page.reload()
  await page.getByRole("button",{name:/Blind run/}).click()
  await page.getByLabel(/I independently checked/).check()
  await click("Freeze expected answers")
  await click("Run validation")
  await page.getByText("Accuracy report",{exact:true}).waitFor()
  await page.setViewportSize({width:390,height:844})
  await page.waitForTimeout(250)
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1))
  assert.deepEqual(errors,[])
  console.log("Validation wizard, role change, report and mobile width passed")
 }finally{
  if(browser)await browser.close()
  if(server.exitCode===null)server.kill()
 }
})().catch(e=>{console.error(e);process.exitCode=1})
