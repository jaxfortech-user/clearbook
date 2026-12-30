// The one-approval month screen, with isolated responses. No live company or Tally writes.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const fs=require('node:fs');
(async()=>{
 let browser,server;
 const base='http://127.0.0.1:3106';
 try{
  server=spawn(process.execPath,[require.resolve('next/dist/bin/next'),'start','--hostname','127.0.0.1','--port','3106'],{stdio:'ignore',windowsHide:true,detached:process.platform!=='win32'});
  for(let i=0;i<150;i++){try{if((await fetch(base)).ok)break;}catch{}await new Promise(r=>setTimeout(r,100));}
  fs.mkdirSync('test-results',{recursive:true});
  browser=await chromium.launch({headless:true});
  const entry=(id,type,reference,party,amount,vat,lines,extra={})=>({document_id:id,file:reference+'.pdf',type,date:'2026-05-04',party,reference,original:'',amount,vat,currency:'AED',lines,...extra});
  const row=(ledger,debit,amount)=>({ledger,debit,amount,bill:''});
  const clean=[entry('rent','Purchase','WB-1','Willow Test Properties LLC','3150.00','150.00',[row('Rent Expense',true,'3000.00'),row('Input VAT 5%',true,'150.00'),row('Willow Test Properties LLC',false,'3150.00')]),
   entry('pay','Payment','PV-1','Willow Test Properties LLC','3150.00','0.00',[row('Willow Test Properties LLC',true,'3150.00'),row('Test Bank',false,'3150.00')],{after:['WB-1'],changed:true})];
  const stopped=[entry('sale','Sales','SI-1','Orchid Test Courier LLC','210.00','10.00',[row('Orchid Test Courier LLC',true,'210.00'),row('Service Revenue',false,'200.00'),row('Output VAT 5%',false,'10.00')],{message:'Source changed.'})];
  const start={months:['2026-05','2026-04'],month:'2026-05',clean,stopped,waiting:[],posting:0,posted:1,supporting:7,preparing:0,version:'a'.repeat(64),resumable:1,
   exceptions:[{document_id:'broken',file:'broken.pdf',title:'Check the original document',guidance:'',message:'This file could not be read.'},
    {document_id:'tools',file:'SW-1.pdf',title:'Is this an asset or an expense?',message:'',party:'Summit Test Tools LLC',amount:'2100.00',decision:{kind:'asset',seen:'2026-05-05T10:00:00',lines:['Diagnostic scan tool'],capitalize:['Equipment'],expense:['Repairs'],suggested:'Equipment'}},
    {document_id:'back',file:'CN-1.pdf',title:'Did you send these goods back?',message:'',party:'Cobalt Test Supplies LLC',amount:'68.25',decision:{kind:'return',seen:'2026-05-25T10:00:00',original:'CF-1',supplier:true,lines:[{key:'belt',name:'Drive belt',quantity:'1',unit:'Pcs',chosen:false,places:[{godown:'Main Location',batch:'Primary Batch'},{godown:'Van',batch:'B2'}]}]}}],later:[{document_id:'bank',file:'BANK.pdf'}],
   summary:{groups:[{type:'Purchase',count:1,amount:'3150.00',vat:'150.00'},{type:'Sales',count:1,amount:'210.00',vat:'10.00'},{type:'Payment',count:1,amount:'3150.00',vat:'0.00'}],
    ledgers:[{ledger:'Rent Expense',debit:'3000.00',credit:'0.00'}],debit:'6510.00',credit:'6510.00',balanced:true},run:null};
  const need=(id,setup,message)=>({document_id:id,file:id+'.pdf',title:setup.kind==='policy'?'Is this company registered for VAT?':'Which Tally account should represent it?',guidance:'',message,setup});
  const account=(...list)=>({kind:'masters',topic:null,needs:list.map(name=>({type:'account',name}))});
  const setting={...start,clean:[],stopped:[],resumable:0,exceptions:[
   ...Array.from({length:18},(_,i)=>need('PI-'+(i+1),{kind:'policy',topic:'tax_registration',needs:[]},'Verify company tax registration before preparing this document.')),
   ...Array.from({length:9},(_,i)=>need('RC-'+(i+1),account('Oasis Test Bank'),"Ledger 'Oasis Test Bank' is missing.")),
   need('PV-1',account('Oasis Test Bank','Brass Willow Imports LLC'),"Ledger 'Oasis Test Bank' is missing."),
   need('SI-9',{kind:'masters',topic:null,needs:[{type:'item',name:'Glass jar 750 ml'}]},'Match or create Glass jar 750 ml in company Tally Setup'),
   start.exceptions[0]]};
  let current=structuredClone(start);const calls=[];
  const open=async(role,width)=>{
   const context=await browser.newContext({viewport:{width,height:1000}});
   await context.addCookies([{name:'clearbook_token',value:'isolated-test',url:base}]);
   await context.addInitScript(r=>{localStorage.setItem('clearbook_token','isolated-test');localStorage.setItem('clearbook_user',JSON.stringify({user_id:'u',email:'ca@example.test',role:r,full_name:'Test',tenant_id:'t'}));},role);
   await context.route('**/*',async route=>{
    const request=route.request(),url=new URL(request.url());
    if(!url.pathname.startsWith('/api/v1/'))return url.hostname==='127.0.0.1'?route.continue():route.abort();
    const headers={'access-control-allow-origin':'*','access-control-allow-headers':'*','access-control-allow-methods':'GET,POST,OPTIONS'};
    if(request.method()==='OPTIONS')return route.fulfill({status:204,headers});
    let body=[],status=200;
    if(url.pathname==='/api/v1/clients/')body=[{id:'one',name:'Sample Company'}];
    if(url.pathname.endsWith('/tally-workspaces'))body=[{id:'one',primary:true,pc_name:'Test PC',tally_company:'Sample Company',online:true}];
    if(url.pathname==='/api/v1/tally-queue')body={count:0,stale:false,oldest_minutes:0,companies:[]};
    if(url.pathname.endsWith('/autopilot'))body={company_id:'one',source_version:'v1',tasks:[],counts:{all:4},setup:{}};
    if(url.pathname==='/api/v1/accounting-review/one')body={items:[],total:0,company:'Sample Company',counts:{all:0}};
    if(url.pathname.endsWith('/batch-analysis/refresh'))body={documents:0,relationships:[],findings:[],summary:{strong_candidates:0,candidates:0,conflicts:0,missing_support:0}};
    if(url.pathname.endsWith('/one/month'))body=current;
    const decided=/\/month\/decisions\/(\w+)\/(\w+)$/.exec(url.pathname);
    if(decided){calls.push([decided[1],request.postDataJSON()]);current={...current,exceptions:current.exceptions.filter(e=>e.document_id!==decided[1])};body={message:'Saved.'};}
    const action=/\/month\/2026-05\/(\w+)$/.exec(url.pathname);
    if(action){
     calls.push([action[1],request.postDataJSON()]);
     if(calls.filter(c=>c[0]==='approve').length===1&&action[1]==='approve'){status=409;body={detail:'The month changed while you were reviewing it. Check the updated summary and approve again.'};current={...current,version:'b'.repeat(64)};}
     else{
      body={message:action[1]==='resume'?'Resuming.':action[1]==='stop'?'Stopped.':'Approved. Entries post in order, and you can close this page.'};
      current={...start,clean:[],stopped:[],resumable:0,run:{state:'running',total:3,posted:1,stages:[{name:'Purchases and expenses',total:1,posted:1},{name:'Sales',total:1,posted:0},{name:'Receipts, payments and journals',total:1,posted:0}],items:[{document_id:'sale',file:'SI-1.pdf',reference:'SI-1',state:'posting',message:''}]}};
     }
    }
    return route.fulfill({status,headers,contentType:'application/json',body:JSON.stringify(body)});
   });
   const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
   await page.goto(base+'/review');
   await page.getByRole('combobox',{name:'Company',exact:true}).selectOption('one');
   return page;
  };
  const errors=[];
  const page=await open('ca_admin',1500),month=page.getByRole('region',{name:'Month approval'});
  await month.getByRole('heading',{name:'May 2026: 3 entries ready for one approval'}).waitFor();
  await month.getByText('This file could not be read.').waitFor();
  await month.getByText(/Debits and credits agree at 6,510.00/).waitFor();
  await month.getByText('Every entry',{exact:true}).click();
  await month.getByText('Posts after WB-1').waitFor();
  await month.getByText('Changed since you approved it').waitFor();
  assert.equal(await page.getByText('Decisions by impact').isVisible(),false,'Detailed counts stay folded away');
  await page.screenshot({path:'test-results/month.png',fullPage:true,animations:'disabled'});
  await month.getByRole('radio',{name:'Expense',exact:true}).check();
  const save=month.getByRole('button',{name:'Save decision'});
  assert.equal(await save.first().isDisabled(),true,'An expense needs its own ledger');
  await month.getByRole('radio',{name:/Asset the business/}).check();
  await save.first().click();
  await month.getByText('Is this an asset or an expense?').waitFor({state:'detached'});
  assert.deepEqual(calls.at(-1),['tools',{seen:'2026-05-05T10:00:00',treatment:'capitalize',ledger:'Equipment',reason:'Used in the business for more than one year'}]);
  await month.getByRole('radio',{name:/we sent them back/}).check();
  assert.equal(await save.isDisabled(),true,'Two locations need a choice');
  await month.getByRole('combobox',{name:/Drive belt/}).selectOption({label:'Van, batch B2'});
  await save.click();
  await month.getByText('Did you send these goods back?').waitFor({state:'detached'});
  assert.deepEqual(calls.at(-1),['back',{seen:'2026-05-25T10:00:00',moved:true,places:{belt:{godown:'Van',batch:'B2'}}}]);
  calls.length=0;
  const approve=month.getByRole('button',{name:'Approve and post 3 entries'}),tick=month.getByRole('checkbox');
  assert.equal(await month.getByRole('button',{name:'Resume all'}).count(),0,'One approval already covers the stopped entry');
  assert.equal(await approve.isDisabled(),true);
  await tick.check();await approve.click();
  await month.getByRole('alert').getByText(/month changed/).waitFor();
  assert.equal(await tick.isChecked(),false,'A changed month needs a new review');
  await tick.check();await approve.click();
  await month.getByRole('heading',{name:'Posting May 2026: 1 of 3 done'}).waitFor();
  assert.deepEqual(calls.map(c=>c[1].version[0]),['a','b']);
  assert.equal(await month.getByRole('button',{name:/Approve/}).count(),0);
  await page.screenshot({path:'test-results/month-posting.png',fullPage:true,animations:'disabled'});
  current={...start,clean:[],stopped:[],exceptions:[],resumable:2,run:{state:'needs_attention',total:3,posted:1,stages:[{name:'Sales',total:2,posted:1}],items:[
   {document_id:'rent',file:'WB-1.pdf',reference:'WB-1',state:'failed',message:'Tally did not accept this entry.'},{document_id:'pay',file:'PV-1.pdf',reference:'PV-1',state:'waiting',message:'Waiting for WB-1.'}]}};
  await month.getByRole('button',{name:'Resume all'}).click();
  assert.equal(calls.at(-1)[0],'resume');
  await page.context().close();
  current=setting;
  const fresh=await open('ca_admin',1500),area=fresh.getByRole('region',{name:'Month approval'}),setup=area.getByRole('group',{name:'Company setup'});
  await area.getByRole('heading',{name:'May 2026: 2 setup steps to finish, then 1 document to check'}).waitFor();
  assert.equal(await area.getByText('Is this company registered for VAT?').count(),1,'One company question appears once');
  assert.equal(await setup.getByText('Oasis Test Bank').count(),1,'One missing account appears once');
  await setup.getByText('Brass Willow Imports LLC').waitFor();await setup.getByText('Glass jar 750 ml').waitFor();
  await setup.getByText(/29 documents are waiting for these steps/).waitFor();
  await area.getByRole('heading',{name:'Needs your decision (1)'}).waitFor();
  assert.equal(await area.getByText('No exceptions').count(),0);
  await setup.getByText('Show 18 documents').click();
  assert.equal(await setup.getByRole('link',{name:/^PI-/}).count(),18,'Every held document stays reachable');
  await fresh.screenshot({path:'test-results/month-setup.png',fullPage:true,animations:'disabled'});
  await setup.getByRole('button',{name:'Review Tally masters'}).click();
  await fresh.getByRole('button',{name:'Close master review'}).waitFor();
  await fresh.context().close();
  current={...setting,exceptions:setting.exceptions.slice(0,18)};
  const helper=await open('staff',390),waiting=helper.getByRole('region',{name:'Month approval'});
  await waiting.getByRole('heading',{name:'May 2026: 1 setup step to finish'}).waitFor();
  await waiting.getByText('A CA administrator completes company setup.').waitFor();
  assert.equal(await waiting.getByText('No exceptions').count(),0,'Waiting setup is never shown as a clean month');
  assert.equal(await helper.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await helper.screenshot({path:'test-results/month-setup-phone.png',fullPage:true,animations:'disabled'});
  await helper.context().close();
  current=structuredClone(start);
  const staff=await open('staff',390),view=staff.getByRole('region',{name:'Month approval'});
  await view.getByText('A CA administrator approves the month.').waitFor();
  assert.equal(await view.getByRole('button',{name:/Approve|Resume|Save/}).count(),0);
  assert(await staff.evaluate(()=>document.querySelector('[aria-label="Month approval"]').scrollWidth<=document.querySelector('[aria-label="Month approval"]').clientWidth+1));
  await staff.screenshot({path:'test-results/month-mobile.png',fullPage:true,animations:'disabled'});
  assert.deepEqual(errors,[]);
  console.log('Month approval browser checks passed');
 }finally{
  await browser?.close();
  if(server)try{process.platform==='win32'?server.kill():process.kill(-server.pid);}catch{}
 }
})().catch(e=>{console.error(e);process.exit(1);});
