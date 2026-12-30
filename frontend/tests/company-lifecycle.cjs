// Archive, restore, mark as test and erase, with isolated responses. No live company is touched.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const fs=require('node:fs');
(async()=>{
 let browser,server;
 const base='http://127.0.0.1:3109';
 try{
  server=spawn(process.execPath,[require.resolve('next/dist/bin/next'),'start','--hostname','127.0.0.1','--port','3109'],{stdio:'ignore',windowsHide:true,detached:process.platform!=='win32'});
  for(let i=0;i<150;i++){try{if((await fetch(base)).ok)break;}catch{}await new Promise(r=>setTimeout(r,100));}
  fs.mkdirSync('test-results',{recursive:true});
  browser=await chromium.launch({headless:true});
  const row=(id,name,extra={})=>({id,name,trn:'100000000000001',is_test:null,archived:true,counts:{documents:58,vouchers:40,parties:10},in_tally:0,blocked:[],keep_until:null,...extra});
  let active,archived,erased,calls,refuse;
  const reset=()=>{calls=[];refuse='';erased=[];active=[{id:'one',name:'Cedar Test LLC',trn:'1',type:'LLC',status:'active',is_test:true},{id:'two',name:'Real Client LLC',trn:'2',type:'LLC',status:'active'}];
   archived=[row('old','Juniper Test LLC',{blocked:['Its records must be kept until 30 December 2034.']}),row('done','Harbor Test LLC',{is_test:true,in_tally:14})];};
  const open=async(role,width)=>{
   const context=await browser.newContext({viewport:{width,height:1100}});
   await context.addCookies([{name:'clearbook_token',value:'isolated-test',url:base}]);
   await context.addInitScript(r=>{localStorage.setItem('clearbook_token','isolated-test');localStorage.setItem('clearbook_user',JSON.stringify({user_id:'u',email:'ca@example.test',role:r,full_name:'Test',tenant_id:'t'}));},role);
   await context.route('**/*',async route=>{
    const request=route.request(),url=new URL(request.url());
    if(!url.pathname.startsWith('/api/v1/'))return url.hostname==='127.0.0.1'?route.continue():route.abort();
    const headers={'access-control-allow-origin':'*','access-control-allow-headers':'*','access-control-allow-methods':'GET,POST,OPTIONS'};
    if(request.method()==='OPTIONS')return route.fulfill({status:204,headers});
    let body=[],status=200;const post=request.method()==='POST',action=url.pathname.match(/clients\/([^/]+)\/(archive|restore|mark-test|erase)$/);
    if(url.pathname==='/api/v1/tally-queue')body={count:0,stale:false,oldest_minutes:0,companies:[]};
    if(url.pathname==='/api/v1/clients/'){body=active;if(post){const sent=request.postDataJSON();calls.push(['create',sent]);body={id:'new',status:'active',type:'LLC',...sent};active=[body,...active];}}
    if(url.pathname==='/api/v1/clients/archived')body={companies:archived,erased};
    if(url.pathname.endsWith('/erasures/e1/files')){calls.push(['files']);erased[0]={...erased[0],files_state:'removed',files_left:0,files_message:'Its files are gone for good.'};body=erased[0];}
    if(action&&post){const [,id,what]=action;calls.push([what,id,request.postDataJSON()]);
     if(refuse){status=409;body={detail:refuse};}
     else if(what==='archive'){archived=[row(id,active.find(c=>c.id===id).name),...archived];active=active.filter(c=>c.id!==id);body={message:'ok'};}
     else if(what==='restore'){const c=archived.find(c=>c.id===id);active=[{...c,status:'active',type:'LLC'},...active];archived=archived.filter(x=>x.id!==id);body={message:c.name+' is back in your client list.'};}
     else if(what==='mark-test'){archived=archived.map(c=>c.id===id?{...c,is_test:true,blocked:[]}:c);body={message:'Marked.'};}
     else{const c=archived.find(c=>c.id===id);archived=archived.filter(x=>x.id!==id);body={id:'e1',name:c.name,was_test:true,by:'ca@example.test',at:'2026-12-30T04:00:00',counts:{},files_state:'recoverable',files_left:58,files_message:'Its files are gone from Jaxfor, but AWS still keeps an earlier copy of 58 files.'};erased=[body];}}
    return route.fulfill({status,headers:{...headers,'content-type':'application/json'},body:JSON.stringify(body)});
   });
   const page=await context.newPage();page.errors=[];page.on('pageerror',e=>page.errors.push(e.message));
   await page.goto(base+'/clients');await page.getByRole('link',{name:'Real Client LLC',exact:true}).waitFor();
   return page;
  };
  for(const width of [1280,390]){
   reset();const page=await open('ca_admin',width),button=name=>page.getByRole('button',{name,exact:true});
   // Real or test must be chosen when the company is added. Nothing is assumed.
   await button('Add Client').click();
   const real=page.getByRole('radio',{name:/Real client/}),mark=page.getByRole('radio',{name:/Made-up test company/});assert.deepEqual([await real.isChecked(),await mark.isChecked()],[false,false]);
   await page.getByPlaceholder('Al Faris Trading LLC').fill('New Test LLC');await page.getByPlaceholder('100234567890003').fill('9');await page.getByPlaceholder('Office 402, Business Bay, Dubai').fill('Unit 1, Dubai');
   await button('Add Client').last().click();await page.getByText('Choose whether this is a real client or a test company.').waitFor();assert.equal(calls.length,0);
   await mark.check();
   await button('Add Client').last().click();await page.getByRole('link',{name:'New Test LLC',exact:true}).waitFor();
   assert.deepEqual([calls.at(-1)[1].is_test,calls.at(-1)[1].address],[true,'Unit 1, Dubai']);
   // Archive says what it does, and a refusal keeps the company in the list.
   await button('Archive Real Client LLC').click();
   const dialog=page.getByRole('dialog');await dialog.getByText('Nothing is deleted').waitFor();assert.equal(await page.getByText('permanently delete').count(),0);
   refuse='This company is posting to Tally. Wait until it finishes.';await dialog.getByRole('button',{name:'Archive company'}).click();await dialog.getByText(refuse).waitFor();
   refuse='';await dialog.getByRole('button',{name:'Archive company'}).click();await dialog.waitFor({state:'detached'});
   await button('Restore Real Client LLC').click();await page.getByText('Real Client LLC is back in your client list.').waitFor();
   // A company whose records must be kept offers no erase until it is marked as a test.
   await page.getByText('Its records must be kept until 30 December 2034.').waitFor();assert.equal(await button('Erase Juniper Test LLC').count(),0);
   assert.equal(await button('Mark Harbor Test LLC as a test company').count(),0);
   await button('Mark Juniper Test LLC as a test company').click();
   assert.equal(await dialog.getByRole('button',{name:'Mark as test'}).isDisabled(),true);
   await dialog.getByRole('textbox').fill('Juniper Test LLC');await dialog.getByRole('button',{name:'Mark as test'}).click();
   await button('Erase Juniper Test LLC').click();
   await dialog.getByText('58 documents and their files').waitFor();await dialog.getByText('Jaxfor does not change Tally').waitFor();
   const go=dialog.getByRole('button',{name:'Erase for good'});assert.equal(await go.isDisabled(),true);
   await dialog.getByRole('textbox').fill('juniper test llc');assert.equal(await go.isDisabled(),true);
   await dialog.getByRole('textbox').fill('Juniper Test LLC');await page.screenshot({path:`test-results/erase-${width}.png`});await go.click();
   await page.getByText('Juniper Test LLC is erased.').waitFor();assert.deepEqual(calls.at(-1),['erase','old',{name:'Juniper Test LLC'}]);
   await page.getByText('Erased companies (1)').click();await button('Remove files of Juniper Test LLC again').click();
   await page.getByText('Juniper Test LLC: Its files are gone for good.').waitFor();
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true,'no sideways scrolling');
   await page.screenshot({path:`test-results/archived-${width}.png`,fullPage:true});
   assert.deepEqual(page.errors,[]);await page.context().close();
  }
  reset();const staff=await open('ca_staff',1280);
  assert.equal(await staff.getByRole('button',{name:/^Archive /}).count(),0);assert.equal(await staff.getByText('Archived companies').count(),0);
  console.log('Company archive and erase browser checks passed');
 }finally{await browser?.close();if(server){try{process.platform==='win32'?server.kill():process.kill(-server.pid);}catch{}}}
})().catch(e=>{console.error(e);process.exit(1);});
