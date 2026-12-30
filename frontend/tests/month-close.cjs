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
   exceptions:[{document_id:'broken',file:'broken.pdf',title:'Check the original document',guidance:'',message:'This file could not be read.',ask:{title:'Can you upload a clearer copy?',why:'Jaxfor could not read this file.',fields:[],confirm:false,seen:null,fingerprint:'f1'}},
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
  const reading={document_id:'read',file:'PI-7.pdf',title:'Check the original document',guidance:'',message:'The extracted document needs a field review.',party:'Bay Test Computers LLC',amount:'1890.00',
   ask:{title:'Did Jaxfor read this document correctly?',why:'Some details were hard to read.',confirm:true,seen:'2026-05-05T10:00:00',fingerprint:'c'.repeat(64),
    fields:[{name:'invoice_number',label:'Document number',value:'BA-7'},{name:'line_items.0.quantity',label:'Line 1 quantity',value:'7'}]}};
  const choice=(key,title,value,label,action='upload',documents=[])=>({key,title,why:'Because it matters.',action,documents,options:value?[{value,label}]:[],answer:null});
  const papers={received:[{name:'Supplier bills',count:8},{name:'Payments',count:3}],items:[choice('gap:1','Payments: PAY-2604-003 is missing','unused','Cancelled or never used'),
   choice('statement','The bank statement is not here yet','','','statement'),choice('bills','Did every supplier send their bill?','complete','Yes, every bill is here')]};
  let current=structuredClone(start),guide={received:papers.received,items:[],open:0};const calls=[];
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
    if(url.pathname.endsWith('/month/2026-05/documents'))body={...guide,open:guide.items.filter(i=>!i.answer).length};
    if(url.pathname.endsWith('/file-url'))body={url:base+'/source-preview.png'};
    if(url.pathname.endsWith('/documents/answer')){const sent=request.postDataJSON();calls.push(['answer',sent]);
     guide={...guide,items:guide.items.map(i=>i.key===sent.key?{...i,answer:sent.value&&{value:sent.value,by:'staff@example.test',at:'2026-05-31T10:00:00'}}:i)};body={message:'Saved.'};}
    const asked=/\/questions\/(\w+)(\/reply)?$/.exec(url.pathname);
    if(asked){const text=request.postDataJSON().text;calls.push([asked[2]?'reply':'ask',text]);
     current={...current,exceptions:current.exceptions.map(e=>e.document_id!==asked[1]?e:{...e,asked:asked[2]?{...e.asked,reply:text,replied_by:'ca@example.test'}:{text,by:'staff@example.test',at:'2026-05-31T10:00:00',reply:null,replied_by:null}})};body={message:asked[2]?'Reply saved.':'Sent to your CA.'};}
    if(url.pathname.endsWith('/hand-over')){const done=request.postDataJSON().done;calls.push(['ready',done]);current={...current,ready:done?{text:'ready',by:'staff@example.test',at:'2026-05-31T10:00:00',reply:null,replied_by:null}:null};body={message:'Noted.'};}
    if(url.pathname.endsWith('/corrections')){calls.push(['correct',request.postDataJSON()]);body={id:'read'};}
    if(url.pathname==='/api/v1/documents/read')body={id:'read',updated_at:'2026-05-05T10:00:09'};
    if(url.pathname.endsWith('/source-review/read')){calls.push(['confirm',request.postDataJSON()]);current={...current,exceptions:current.exceptions.filter(e=>e.document_id!=='read')};body={message:'ok'};}
    const decided=/\/month\/decisions\/(\w+)\/(\w+)$/.exec(url.pathname);
    if(decided){calls.push([decided[1],request.postDataJSON()]);current={...current,exceptions:current.exceptions.filter(e=>e.document_id!==decided[1])};body={message:'Saved.'};}
    const action=/\/month\/2026-05\/(approve|resume|stop)$/.exec(url.pathname);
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
  const area=page=>page.getByRole('region',{name:'Month approval'});
  const step=(page,name)=>page.getByRole('navigation',{name:'Month steps'}).getByRole('button',{name:new RegExp('^(\\d ?)?'+name)});
  const wide=page=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);

  // A bookkeeper works from the left: documents, then questions, then hands the month over.
  current={...structuredClone(start),stopped:[],resumable:0,exceptions:[reading,start.exceptions[0],start.exceptions[1]]};guide=structuredClone(papers);
  let page=await open('staff',1500),month=area(page);
  await month.getByRole('heading',{name:'Is May 2026 complete?'}).waitFor();
  await month.getByRole('heading',{name:'Payments: PAY-2604-003 is missing'}).waitFor();
  assert.equal(await month.getByText('The bank statement is not here yet').count(),1);
  await page.screenshot({path:'test-results/month-documents.png',fullPage:true,animations:'disabled'});
  await month.getByRole('button',{name:'Cancelled or never used'}).click();
  await month.getByText('Your answers (1)').click();
  await month.getByRole('button',{name:/^Change/}).click();
  await month.getByRole('heading',{name:'Payments: PAY-2604-003 is missing'}).waitFor();
  assert.deepEqual(calls.splice(0),[['answer',{key:'gap:1',value:'unused'}],['answer',{key:'gap:1',value:null}]]);
  const chooser=page.waitForEvent('filechooser');await month.getByRole('button',{name:'Upload files'}).first().click();await chooser;
  assert.equal(await month.getByRole('heading',{name:'Is May 2026 complete?'}).count(),1,'Answers never move the person to another step');
  await step(page,'Fix').click();
  await month.getByRole('heading',{name:'Question 1 of 3'}).waitFor();
  await month.getByRole('heading',{name:'Did Jaxfor read this document correctly?'}).waitFor();
  assert.equal(await month.getByRole('img',{name:'Document PI-7.pdf'}).count()+await month.getByTitle('Document PI-7.pdf').count(),1,'The document sits beside the question');
  await page.screenshot({path:'test-results/month-question.png',fullPage:true,animations:'disabled'});
  const save=month.getByRole('button',{name:'Save corrections'}),matches=month.getByRole('button',{name:'Everything matches the document'});
  assert.equal(await save.isDisabled(),true);
  await month.getByLabel('Document number').fill('BA-2604-007');await month.getByLabel('Line 1 quantity').fill('1');
  assert.equal(await matches.isDisabled(),true,'Unsaved changes cannot be confirmed as matching');
  await save.click();await month.getByText('Saved. Jaxfor is checking this document again.').waitFor();
  assert.deepEqual(calls.splice(0),[['correct',{fields:{invoice_number:'BA-2604-007'},expected_updated_at:'2026-05-05T10:00:00'}],
   ['correct',{line_edit:{index:0,column:'quantity',value:'1'},expected_updated_at:'2026-05-05T10:00:09'}]]);
  await page.reload();await page.getByRole('combobox',{name:'Company',exact:true}).selectOption('one');await step(page,'Fix').click();
  await matches.click();await month.getByRole('heading',{name:'Question 1 of 2'}).waitFor();
  assert.deepEqual(calls.splice(0),[['confirm',{reviewed:true,fingerprint:'c'.repeat(64)}]]);
  await month.getByRole('heading',{name:'Can you upload a clearer copy?'}).waitFor();
  await month.getByText('Not sure? Ask the CA').click();
  await month.getByLabel('What are you unsure about?').fill('Is this the right file?');
  await month.getByRole('button',{name:'Send to the CA'}).click();
  await month.getByRole('heading',{name:'Question 1 of 1'}).waitFor();
  await month.getByRole('heading',{name:'Does the business keep this item, or use it up?'}).waitFor();
  assert.equal(await month.getByRole('button',{name:'Save decision'}).count(),0,'Only a CA decides asset treatment');
  await month.getByText('All documents with a question (2)').click();
  await month.getByText('With the CA',{exact:true}).waitFor();
  await step(page,'Check').click();
  await month.getByText(/2 documents have a question/).waitFor();
  await month.getByText(/3 document checks are not answered/).waitFor();
  await month.getByText('Those documents are not in the totals below and will not be posted yet.').waitFor();
  await month.getByRole('button',{name:'Tell the CA this month is ready'}).click();
  await month.getByText('You told the CA that this month is ready.').waitFor();
  await step(page,'Post').click();
  await month.getByText(/A CA administrator approves the month/).waitFor();
  assert.equal(await month.getByRole('button',{name:/Approve|Resume/}).count(),0);
  assert.deepEqual(calls.splice(0),[['ask','Is this the right file?'],['ready',true]]);
  await page.context().close();

  // The CA sees the parked question, replies, decides, and approves once.
  current={...structuredClone(start),ready:current.ready,exceptions:start.exceptions.map((e,n)=>n?e:{...e,asked:{text:'Is this the right file?',by:'staff@example.test',at:'2026-05-31T10:00:00',reply:null,replied_by:null}})};
  guide={received:papers.received,items:[],open:0};
  page=await open('ca_admin',1500);month=area(page);
  await month.getByRole('heading',{name:'May 2026: 3 entries ready, 3 documents to check'}).waitFor();
  assert.equal(await page.getByText('Decisions by impact').isVisible(),false,'Detailed counts stay folded away');
  await step(page,'Fix').click();
  await month.getByRole('heading',{name:'Question 1 of 3'}).waitFor();
  await month.getByLabel('Your reply').fill('Yes, scan it again');await month.getByRole('button',{name:'Send reply'}).click();
  await month.getByText('Yes, scan it again').waitFor();
  assert.deepEqual(calls.splice(0),[['reply','Yes, scan it again']]);
  await month.getByRole('button',{name:'Skip for now'}).click();
  await month.getByRole('radio',{name:'Expense',exact:true}).check();
  const decide=month.getByRole('button',{name:'Save decision'});
  assert.equal(await decide.isDisabled(),true,'An expense needs its own ledger');
  await month.getByRole('radio',{name:/Asset the business/}).check();await decide.click();
  await month.getByRole('heading',{name:/^Question \d of 2$/}).waitFor();
  assert.deepEqual(calls.at(-1),['tools',{seen:'2026-05-05T10:00:00',treatment:'capitalize',ledger:'Equipment',reason:'Used in the business for more than one year'}]);
  if(!await month.getByRole('radio',{name:/we sent them back/}).count())await month.getByRole('button',{name:'Skip for now'}).click();
  await month.getByRole('radio',{name:/we sent them back/}).check();
  assert.equal(await decide.isDisabled(),true,'Two locations need a choice');
  await month.getByRole('combobox',{name:/Drive belt/}).selectOption({label:'Van, batch B2'});await decide.click();
  await month.getByRole('heading',{name:'Question 1 of 1'}).waitFor();
  assert.deepEqual(calls.at(-1),['back',{seen:'2026-05-25T10:00:00',moved:true,places:{belt:{godown:'Van',batch:'B2'}}}]);
  await step(page,'Check').click();
  await month.getByText(/Debits and credits agree at 6,510.00/).waitFor();
  await month.getByText('Every entry',{exact:true}).click();
  await month.getByText('Posts after WB-1').waitFor();await month.getByText('Changed since you approved it').waitFor();
  await page.screenshot({path:'test-results/month-check.png',fullPage:true,animations:'disabled'});
  calls.length=0;await step(page,'Post').click();
  await month.getByText('staff@example.test marked this month ready for approval.').waitFor();
  await month.getByText(/1 document is held/).waitFor();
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

  // Company setup is asked once and opens in place.
  current=setting;
  page=await open('ca_admin',1500);month=area(page);
  await month.getByRole('heading',{name:'May 2026: 2 setup steps to finish, then 1 document to check'}).waitFor();
  await month.getByRole('heading',{name:'Set up this company once'}).waitFor();
  assert.equal(await month.getByText('Is this company registered for VAT?').count(),1,'One company question appears once');
  assert.equal(await month.getByText('Oasis Test Bank').count(),1,'One missing account appears once');
  await month.getByText('Brass Willow Imports LLC').waitFor();await month.getByText('Glass jar 750 ml').waitFor();
  await month.getByText(/29 documents are waiting for these steps/).waitFor();
  await month.getByText('Show 18 documents').click();
  assert.equal(await month.getByRole('link',{name:/^PI-/}).count(),18,'Every held document stays reachable');
  await page.getByRole('region',{name:'Company setup'}).waitFor();
  await page.screenshot({path:'test-results/month-setup.png',fullPage:true,animations:'disabled'});
  await step(page,'Fix').click();
  assert.equal(await page.getByRole('region',{name:'Company setup'}).count(),0);
  await page.getByRole('button',{name:'Review Tally masters',exact:true}).click();
  await month.getByRole('heading',{name:'Set up this company once'}).waitFor();
  await page.context().close();

  // On a phone, and with every step reachable.
  current={...setting,exceptions:[...setting.exceptions.slice(0,18),reading]};guide=structuredClone(papers);
  page=await open('staff',390);month=area(page);
  await month.getByRole('heading',{name:'Is May 2026 complete?'}).waitFor();
  for(const [name,heading] of [['Documents',/complete/],['Set up',/Set up this company/],['Fix',/Question 1 of 1/],['Check',/totals/],['Post',/Your CA approves/],['Bank',/bank statement/]]){
   await step(page,name).click();await month.getByRole('heading',{level:3,name:heading}).waitFor();
   assert.equal(await wide(page),true,name+' fits a phone');
   if(name==='Fix')await page.screenshot({path:'test-results/month-question-phone.png',fullPage:true,animations:'disabled'});
   if(name==='Set up')await month.getByText(/A CA administrator completes company setup/).waitFor();
  }
  await page.context().close();
  assert.deepEqual(errors,[]);
  console.log('Month approval browser checks passed');
 }finally{
  await browser?.close();
  if(server)try{process.platform==='win32'?server.kill():process.kill(-server.pid);}catch{}
 }
})().catch(e=>{console.error(e);process.exit(1);});
