// Browser smoke test with isolated responses; no live company or Tally writes.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const fs=require('node:fs');
const path=require('node:path');
(async()=>{
 let browser,server;
 try {
  if(!process.env.REVIEW_TEST_EXTERNAL_SERVER){
   let occupied=false;
   try{await fetch('http://127.0.0.1:3105');occupied=true;}catch{}
   assert(!occupied,'Test port 3105 is in use; stop the previous test server or set REVIEW_TEST_EXTERNAL_SERVER=1');
   server=spawn(process.execPath,[require.resolve('next/dist/bin/next'),'start','--hostname','127.0.0.1','--port','3105'],{stdio:'ignore',windowsHide:true,detached:process.platform!=='win32'});
   let available=false;
   for(let i=0;i<100;i++){
    try{available=(await fetch('http://127.0.0.1:3105')).ok;}catch{}
    if(available)break;
    await new Promise(resolve=>setTimeout(resolve,100));
   }
   assert(available,'The isolated frontend test server did not start');
  }
  fs.mkdirSync('test-results',{recursive:true});
  browser=await chromium.launch({headless:true});
  const context=await browser.newContext({viewport:{width:1700,height:1000}});
  await context.addCookies([{name:'clearbook_token',value:'isolated-test',url:'http://127.0.0.1:3105'}]);
  await context.addInitScript(()=>{localStorage.setItem('clearbook_token','isolated-test');if(!localStorage.getItem('clearbook_user'))localStorage.setItem('clearbook_user',JSON.stringify({user_id:'test-ca',email:'ca@example.test',role:'ca_admin',full_name:'Test Accountant'}));});
  let approval=null,uploadCompany=null,sourceCorrection=null,termsSaved=null,stockApproval=null;
  const ready={document_id:'source-one',file_name:'Service-invoice.png',document_type:'purchase_invoice',state:'ready_for_review',fingerprint:'a'.repeat(64),source_fingerprint:'b'.repeat(64),confidence:.95,issues:[],voucher:{id:'voucher-one',type:'Purchase',status:'draft',party:'Supplier LLC',date:'2026-05-20',amount:'105.00',vat:'5.00',currency:'AED',reference:'SUP-1',narration:'Courier service invoice',entries:[{ledger_name:'Courier Charges',is_debit:true,amount:100},{ledger_name:'Input VAT 5%',is_debit:true,amount:5},{ledger_name:'Supplier LLC',is_debit:false,amount:105}],stock_items:[],delivery_notes:[],receipt_notes:[]}};
  const waiting={document_id:'source-two',file_name:'Goods-invoice.pdf',document_type:'purchase_invoice',state:'waiting_for_documents',fingerprint:null,source_fingerprint:'c'.repeat(64),issues:[{message:'Upload supporting receipt note RN-2'}],voucher:null};
  const sale={...ready,document_id:'sale',file_name:'Sale.pdf',state:'awaiting_purchase',fingerprint:'d'.repeat(64),
    issues:[{message:'Include these purchases in the batch: SUP-1',purchase_documents:['source-one']}],
    voucher:{...ready.voucher,id:'sale-voucher',type:'Sales',reference:'SALE-1'}};
  const all=[ready,waiting,sale];
  const decision={id:'1'.repeat(64),version:'2'.repeat(64),code:'ledger_missing',category:'tally_setup',
    title:'Choose the bank ledger',guidance:'Verify the account in Tally.',message:'Operating bank is missing.',
    documents:[{file:'Service-invoice.png',id:'source-one',position:0}]};
  const sourceDoc={id:'source-one',file_name:'Service-invoice.png',document_type:'purchase_invoice',status:'voucher_created',can_correct:true,client_id:'company-one',updated_at:'2026-05-20T10:00:00',confidence_score:.95,
    extracted_data:{document_type:'purchase_invoice',document_number:'SUP-1',document_date:'2026-05-20',vendor_name:'Supplier LLC',vendor_trn:'100000000000002',buyer_name:'Sample Company',buyer_trn:'100000000000001',subtotal:100,vat_amount:5,total_amount:105,line_items:[{description:'Courier service',quantity:1,unit:'Service',unit_price:100,amount:100,vat_rate:5}]}};
  await context.route('**/*',async route=>{
   const request=route.request(),url=new URL(request.url());
   if(process.env.REVIEW_TEST_DEBUG&&url.pathname.includes('clients'))console.log(request.method(),url.pathname);
   if(!url.pathname.startsWith('/api/v1/')){if(url.hostname==='127.0.0.1')return route.continue();return route.abort();}
   const headers={'access-control-allow-origin':'*','access-control-allow-headers':'*','access-control-allow-methods':'GET,POST,OPTIONS'};
   if(request.method()==='OPTIONS')return route.fulfill({status:204,headers});
   let body=[];
   if(url.pathname==='/api/v1/clients/')body=[{id:'company-one',name:'Sample Company'}];
   if(url.pathname==='/api/v1/clients/company-one')body={id:'company-one',name:'Sample Company',trn:'100000000000001'};
   if(url.pathname==='/api/v1/clients/company-one/tally-workspaces')body=[{id:'company-one',primary:true,connector_id:null,pc_name:'Test PC',tally_company:'Sample Company',online:true}];
   if(url.pathname==='/api/v1/documents/source-one')body=sourceDoc;
   if(url.pathname==='/api/v1/documents/work-order')body={...sourceDoc,id:'work-order',file_name:'Work-order.pdf',status:'reviewed',document_type:'manufacturing_work_order',extracted_data:{document_type:'manufacturing_work_order',document_number:'WO-1',document_date:'2026-05-20',manufacturing_inputs:[{name:'Component',quantity:2,unit:'Nos',value:6.6,godown:'Main Location'}],manufacturing_outputs:[{name:'Kit',quantity:1,unit:'Nos',value:6.6,godown:'Main Location'}]}};
   if(url.pathname.endsWith('/accounting-terms')){termsSaved=request.postDataJSON();body={message:'Accounting terms reviewed'};}
   if(url.pathname.endsWith('/inventory-operations'))body=[];
   if(url.pathname.endsWith('/inventory-operations/work-order')){const posted=request.postDataJSON();if(posted.review_key){stockApproval=posted;body={state:'queued'};}else body={review_key:'stock-version',message:'Preview checked'};}

   if(url.pathname==='/api/v1/tally-queue')body={count:0,stale:false,oldest_minutes:0,companies:[]};
   if(url.pathname.endsWith('/continuous-validation'))body={state:'checked',checked_at:'2026-05-20T10:00:00Z',documents:1,vouchers:1,total:1,
     setup_plan:{missing_drafts:[{id:"d1",position:0,name:"asset.pdf",reasons:["Check capitalization policy"]}],blocked:1,priorities:[{message:"Verify the shared ledger.",documents:1}],statements:{s:{file:"bank.pdf",token:"abc",count:4}},returns:[]},
     master_health:{complete:false,bound:true,fresh:["units"],stale:["stock_items"],missing:["ledger_names"],counts:{units:0},times:{}},
     connection:{discovery:{state:"done",at:"2026-01-01"},batch:{state:"pending",steps:3,verified:2,at:"2026-05-20"},assigned:true,pc:true,tally:false,company:null,preparing:3},
     checks:{extracted:1,balanced:1,bank_corroborated:2,verified_dependencies:3,bank_transactions:5,bank_matches:2,invoices_outstanding:4},counts:{conflict:1},findings:[{severity:'conflict',area:'Source',code:'line_vat',fields:['vat_amount'],message:'Review VAT variance',occurrences:4,documents:[]}]};
   if(url.pathname.endsWith('/autopilot'))body={company_id:'company-one',source_version:'v1',tasks:[decision],
       counts:{all:all.length,needs_attention:1,waiting_for_documents:1},setup:{master_discovery:'done'}};
   if(url.pathname.endsWith('/autopilot/messages')){
     const data=request.postDataJSON();
     assert.equal(data.version,decision.version);
     if(data.reply_to)decision.thread.answer=data.text;
     else decision.thread={id:'thread',question:data.text,requested_by:'staff'};
     body={saved:true};
   }
   if(url.pathname.endsWith('/autopilot/history'))body={events:[{id:'a',at:'2026-05-20T10:00:00',action:'review_requested',actor:'staff',entity:'review_question',entity_id:'source-one'}],more:false};
   if(url.pathname==='/api/v1/accounting-review/company-one/batch-analysis/refresh'){
    const invoice={id:"inv",file:"INV-20.pdf"},payment={id:"pay",file:"PAY-20.pdf"};
    body={documents:all.length,relationships:[{kind:"settlement_invoice",documents:[payment,invoice],reasons:["Reference matches"],
      status:"candidate",confidence:85,evidence:[{file:payment.file,field:"reference",value:"INV-20",text:"Original invoice INV-20"}]}],
      settlement_chains:[{invoice,currency:"AED",total:"40.00",remaining:"40.00",basis:"Open",status:"unmatched",
        legs:[{source:payment,target:invoice,amount:"40.00",locator:"",included:false,state:"suggested",reason:"Review the currency on both originals."}]}],
      bank_movements:[{statement:{id:"bank",file:"Statement.pdf"},locator:"transactions.0",source:payment,
        currency:"AED",amount:"-40.00",status:"pending",corroborated:false,checks:["transaction reference","date"]},
        {statement:{id:"bank",file:"Statement.pdf"},locator:"transactions.1",source:{id:"fee",file:"Fee.pdf"},
        currency:"AED",amount:"-15.00",status:"pending",corroborated:true}],
      findings:[],summary:{strong_candidates:0,candidates:1,conflicts:0,missing_support:0}};
   }
   if(url.pathname==='/api/v1/accounting-review/company-one'){
    const state=url.searchParams.get('state')||'all',items=all.filter(i=>state==='all'||i.state===state);
    const counts=Object.fromEntries(all.map(i=>[i.state,all.filter(j=>j.state===i.state).length]));
    body={items,total:items.length,company:'Sample Company',has_unprepared:false,counts:{...counts,all:all.length}};
   }
   if(url.pathname.endsWith('/file-url'))body={url:'data:image/svg+xml,'+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="500" height="600"><rect width="500" height="600" fill="white"/><text x="25" y="50" font-size="22">Sample supplier invoice SUP-1</text><text x="25" y="100" font-size="18">Courier service: AED 100</text><text x="25" y="140" font-size="18">VAT: AED 5. Total: AED 105</text></svg>')};
   if(url.pathname.endsWith('/approve')){approval=request.postDataJSON();ready.state='posting';ready.voucher.status='approved';body={results:[{status:'queued'}]};}
   if(url.pathname.endsWith('/withdraw/voucher-one')){ready.state='needs_attention';ready.voucher.status='draft';body={message:'Approval withdrawn'};}
   if(url.pathname.endsWith('/corrections')){sourceCorrection=request.postDataJSON();sourceDoc.status='reviewed';body={id:'source-one',changed:['line_items']};}
   if(url.pathname.endsWith('/documents/upload')){uploadCompany=url.searchParams.get('client_id');body={id:'uploaded',status:'uploaded'};}
   return route.fulfill({status:200,headers,contentType:'application/json',body:JSON.stringify(body)});
  });
  const page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));
  if(process.env.REVIEW_TEST_DEBUG){page.on('console',m=>console.log(m.type(),m.text()));page.on('requestfailed',r=>console.log('failed',r.url(),r.failure()));}
  await page.goto('http://127.0.0.1:3105/review');
  assert.equal(await page.getByRole('button',{name:'Upload a batch'}).isDisabled(),true);
  await page.getByRole('combobox',{name:'Company',exact:true}).selectOption('company-one');
  await page.getByText('1 decision needs attention').waitFor();
  await page.getByText('1 of 2 bank movements corroborated').waitFor();
  await page.screenshot({path:path.join('test-results','autopilot.png'),fullPage:true,animations:'disabled'});
  const checks=page.getByRole('region',{name:'Continuous checks'});
  await checks.getByText("Catalog incomplete").waitFor();
  await checks.getByText("Company setup and follow-up").waitFor();
  await checks.getByText(/2 of 3 steps verified/).waitFor();
  await checks.getByText(/originals without an active voucher/).click();
  await checks.getByText("Check capitalization policy").waitFor();
  await checks.getByText(/4 rows prepared/).click();
  await checks.getByText("Verify company masters first.").waitFor();
  await checks.getByText(/PC online · Tally unconfirmed/).waitFor();
  await checks.getByText("3 preparation jobs pending").waitFor();
  await checks.locator('summary').filter({hasText:/conflicts/}).click();
  await checks.getByText('Review VAT variance').waitFor();
  await checks.getByText('2 of 5 statement entries matched to verified postings').waitFor();
  await checks.getByText(/4 outstanding/).waitFor();
  await checks.getByText('4 related findings').waitFor();
  await checks.getByText(/and 2 bank movements/).waitFor();
  await checks.locator('summary').filter({hasText:/conflicts/}).click();
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
  await page.getByRole('button',{name:'Review decisions',exact:true}).click();
  await page.getByText('Ask a senior').click();
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
  await page.setViewportSize({width:1700,height:1000});
  await page.getByLabel('Review note').fill('Which bank?');
  await page.getByText('Send to review inbox').click();
  await page.getByRole('button',{name:'Review inbox (1)'}).click();
  await page.getByText('Answer question').click();
  await page.getByLabel('Review note').fill('Check the statement.');
  await page.getByText('Save answer').click();
  await page.getByText('Check the statement.',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Compare source and entry'}).click();
  await page.getByRole('region',{name:'Source and proposed entry'}).waitFor();
  await page.getByRole('button',{name:'History',exact:true}).click();
  await page.getByText('review requested',{exact:true}).waitFor();
  assert.equal(approval,null);
  await page.getByRole('button',{name:'Professional Review',exact:true}).click();
  await page.getByRole('region',{name:'Batch links and reconciliation'}).waitFor();
  await page.getByText(/1 corroborated by source records/).waitFor();
  await page.getByText(/INV-20.pdf · AED 40.00/).click();
  await page.getByText(/Excluded pending review/).waitFor();
  await page.getByText("Review the currency on both originals.").waitFor();
  await page.getByText(/transactions.0 · AED -40.00/).click();
  await page.getByText("Check transaction reference, date.").waitFor();
  await page.getByText("Compare source fields (1)").first().click();
  await page.getByText("Original invoice INV-20").first().waitFor();
  await page.getByRole('tab',{name:/Awaiting purchase posting/}).click();
  await page.getByRole('checkbox',{name:'Select reviewed Sale.pdf',exact:true}).check();
  assert.equal(await page.getByRole('checkbox',{name:/I reviewed the source documents/}).isDisabled(),true);
  await page.getByRole('tab',{name:/Ready for review/}).click();
  await page.getByRole('button',{name:/Service-invoice.png/}).waitFor();
  await page.getByRole('button',{name:'Select eligible entries on this page'}).click();
  await page.getByRole('button',{name:'Approve & queue 2 reviewed entries'}).waitFor();
  assert.equal(await page.getByRole('checkbox',{name:/I reviewed the source documents/}).isEnabled(),true);
  assert.equal(approval,null);
  await page.getByRole('button',{name:'Clear selection'}).click();
  await page.getByRole('tab',{name:/^All/}).click();
  await page.getByRole('button',{name:/Service-invoice.png/}).click();
  await page.getByRole('img',{name:'Source document'}).waitFor();
  await page.screenshot({path:path.join('test-results','review-desktop.png'),fullPage:true});
  await page.getByRole('checkbox',{name:'Select reviewed Service-invoice.png',exact:true}).check();
  const approve=page.getByRole('button',{name:'Approve & queue 1 reviewed entries'});
  assert.equal(await approve.isDisabled(),true);
  await page.getByRole('checkbox',{name:/I reviewed the source documents/}).check();await approve.click();
  await page.getByRole('status').filter({hasText:'1 approved and queued'}).waitFor();
  assert.equal(approval.reviewed,true);assert.equal(approval.items[0].fingerprint,'a'.repeat(64));
  await page.getByRole('button',{name:'Withdraw approval for correction'}).click();
  await page.getByRole('status').filter({hasText:'Approval withdrawn'}).waitFor();
  await page.getByRole('link',{name:'Review / correct source fields'}).click();
  await page.getByRole('button',{name:'Edit fields',exact:true}).click();
  await page.getByRole('textbox',{name:'Line 1 quantity',exact:true}).fill('2');
  await page.getByRole('textbox',{name:'Line 1 unit price',exact:true}).fill('50');
  await page.getByRole('button',{name:'Save corrections',exact:true}).click();
  await page.getByRole('button',{name:'Edit fields',exact:true}).waitFor();
  assert.equal(sourceCorrection.expected_updated_at,sourceDoc.updated_at);
  assert.equal(sourceCorrection.fields.invoice_number,'SUP-1');assert.equal(sourceCorrection.fields.invoice_date,'2026-05-20');
  assert.equal(sourceCorrection.fields.line_items[0].quantity,'2');
  await page.getByText('Review asset treatment, currency, tax, allocations and advances',{exact:true}).click();
  const treatment=page.getByRole('combobox',{name:'Internal-use purchase'});
  await treatment.selectOption('capitalize');
  await page.getByText(/Use the exact ledger under Fixed Assets/).waitFor();
  await treatment.selectOption('');
  const saveTerms=page.getByRole('button',{name:'Save reviewed terms and prepare draft'});
  assert.equal(await saveTerms.isDisabled(),true);
  await page.getByRole('checkbox',{name:'I checked the source, accounting choices and evidence for this company.'}).check();
  await page.getByRole('combobox',{name:'Source currency',exact:true}).selectOption('USD');
  assert.equal(await saveTerms.isDisabled(),true);
  await page.getByRole('spinbutton',{name:'AED for one US dollar'}).fill('3.6725');
  await page.getByRole('textbox',{name:'Dated exchange-rate evidence'}).fill('Reviewed dated evidence');
  await page.getByRole('checkbox',{name:'I checked the source, accounting choices and evidence for this company.'}).check();await saveTerms.click();
  await page.getByRole('status').filter({hasText:'Accounting terms reviewed'}).waitFor();
  assert.equal(termsSaved.reviewed,true);assert.equal(termsSaved.expected_updated_at,sourceDoc.updated_at);assert.equal(termsSaved.terms.aed_per_unit,'3.6725');
  await page.goto('http://127.0.0.1:3105/documents/work-order');
  await page.getByText('Review manufacturing and assemblies',{exact:true}).click();
  await page.getByRole('textbox',{name:'Work-order and valuation evidence'}).fill('Reviewed work order');
  await page.getByRole('button',{name:'Check stock-operation preview'}).click();
  const stockButton=page.getByRole('button',{name:'Approve stock operation'});await stockButton.waitFor();assert.equal(await stockButton.isDisabled(),true);
  await page.getByRole('checkbox',{name:/I reviewed this company, work order/}).check();
  await page.getByRole('textbox',{name:'inputs 1 Base quantity',exact:true}).fill('3');
  assert.equal(await stockButton.count(),0);
  await page.getByRole('textbox',{name:'inputs 1 Base quantity',exact:true}).fill('2');
  await page.getByRole('button',{name:'Check stock-operation preview'}).click();
  await page.getByRole('checkbox',{name:/I reviewed this company, work order/}).check();await stockButton.click();
  await page.getByRole('status').filter({hasText:'Inventory operation queued'}).waitFor();
  assert.equal(stockApproval.review_key,'stock-version');assert.equal(stockApproval.plan.inputs[0].quantity,'2');
  await page.goto('http://127.0.0.1:3105/review');
  await page.getByRole('combobox',{name:'Company',exact:true}).selectOption('company-one');
  await page.getByRole('button',{name:'Professional Review',exact:true}).click();
  await page.getByRole('tab',{name:/Waiting for documents or earlier entries/}).click();
  await page.getByRole('button',{name:/Goods-invoice.pdf/}).waitFor();
  await page.getByRole('button',{name:/Service-invoice.png/}).waitFor({state:'hidden'});
  assert.equal(await page.getByRole('button',{name:/Service-invoice.png/}).count(),0);
  await page.locator('input[type=file]').setInputFiles({name:'new.pdf',mimeType:'application/pdf',buffer:Buffer.from('%PDF-test')});
  await page.getByRole('status').filter({hasText:'Uploads finished'}).waitFor();assert.equal(uploadCompany,'company-one');
  await page.setViewportSize({width:390,height:844});
  await page.waitForFunction(()=>document.getElementById('app-sidebar').getBoundingClientRect().right<=0);
  await page.screenshot({path:path.join('test-results','review-mobile.png'),fullPage:true,animations:'disabled'});
  const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1);assert.equal(overflow,false);
  assert.deepEqual(errors,[]);
  await page.evaluate(()=>localStorage.setItem('clearbook_user',JSON.stringify({user_id:'test-staff',email:'staff@example.test',role:'ca_staff'})));
  await page.reload();await page.getByRole('combobox',{name:'Company',exact:true}).selectOption('company-one');
  await page.getByRole('button',{name:'Guided Review',exact:true}).click();
  await page.getByText('Check the statement.',{exact:true}).waitFor();
  assert.equal(await page.getByText('Review company masters',{exact:true}).count(),0);
  await page.getByRole('button',{name:'Professional Review',exact:true}).click();
  await page.getByRole('button',{name:/Service-invoice.png/}).waitFor();
  assert.equal(await page.getByRole('checkbox',{name:/I reviewed the source documents/}).count(),0);
  console.log(JSON.stringify({desktop:true,mobile:true,noHorizontalOverflow:true,approvalAttestation:true,versionBoundApproval:true,companyBoundUpload:true,globalCategoryFilter:true,staffApprovalHidden:true,approvalWithdrawal:true,sourceLineCorrection:true,sourceRevisionCheck:true,advancedTermsReview:true,stockPreviewInvalidation:true,stockApprovalAttestation:true,pageErrors:errors}));
 } finally {
  if(browser)await browser.close();
  if(server&&server.exitCode===null){
   if(process.platform==='win32')server.kill('SIGKILL');
   else process.kill(-server.pid,'SIGTERM');
  }
 }
})().catch(error=>{console.error(error);process.exitCode=1;});
