// Browser-only fixtures: every URL is fulfilled from this checkout or mocked.
// No Nexus server, credentials, database, or live workspace is used.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {createRequire}=require('node:module');
const root=path.join(__dirname,'..');
let chromium;
try{({chromium}=require('playwright'));}catch{
  const external=process.env.NEXUS_UI_PLAYWRIGHT_DIR||'C:\\Users\\hp\\AppData\\Local\\Temp\\opencode\\nexus-ui-tests';
  try{({chromium}=createRequire(path.join(external,'package.json'))('playwright'));}catch{}
}
let browser;
before(async()=>{
  if(!chromium)return;
  const executablePath=process.env.NEXUS_UI_BROWSER||['C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe','C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe'].find(p=>fs.existsSync(p));
  browser=await chromium.launch({headless:true,...(executablePath?{executablePath}:{})});
});
after(async()=>{await browser?.close();});
async function fixture(t,viewport={width:1280,height:900}){
  const context=await browser.newContext({viewport});t.after(()=>context.close());
  await context.route('**/*',async route=>{
    const url=new URL(route.request().url());
    if(url.origin!=='http://nexus-ui.test')return route.abort();
    if(url.pathname.startsWith('/api/'))return route.fulfill({status:401,contentType:'application/json',body:JSON.stringify({error:'Sign in'})});
    const name=url.pathname==='/'?'index.html':url.pathname.slice(1);
    if(!/^[a-z-]+\.(html|js|css|svg)$/.test(name))return route.abort();
    const mime=name.endsWith('.js')?'text/javascript':name.endsWith('.css')?'text/css':name.endsWith('.svg')?'image/svg+xml':'text/html';
    const body=process.env.NEXUS_UI_BASELINE?require('node:child_process').execFileSync('git',['show',`fa527e5:web/${name}`],{cwd:root}):fs.readFileSync(path.join(root,'web',name));
    return route.fulfill({contentType:mime,body});
  });
  const page=await context.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto('http://nexus-ui.test/');await page.locator('[data-form="auth"]').waitFor();
  await page.evaluate(()=>{
    state.me={organization:{id:'org',name:'Fixture',currency:'USD'},user:{user_id:'user',name:'Test User',role:'admin',email:'test@example.test'}};
    state.csrf='fixture';document.querySelector('#auth').hidden=true;document.querySelector('#shell').hidden=false;
    state.page='Operations';state.tab='';renderNav();
    window.calls=[];window.pending=[];
    api=(url,method='GET',data,opts={})=>{
      window.calls.push({url,method,data,opts});
      return new Promise((resolve,reject)=>window.pending.push({url,resolve,reject}));
    };
  });
  t.after(()=>assert.deepEqual(errors,[],'no uncaught browser errors'));
  return page;
}
async function chat(page){
  await page.evaluate(async()=>{
    state.page='Nexus Connect';
    api=(url,method='GET',data,opts={})=>{
      if(method==='GET'&&url==='/conversations')return Promise.resolve([{id:'channel',name:'Fixture',kind:'channel'}]);
      if(method==='GET')return Promise.resolve([]);
      if(url.endsWith('/read'))return Promise.resolve({});
      window.calls.push({url,method,data,opts});
      return new Promise((resolve,reject)=>window.pending.push({url,resolve,reject}));
    };
    await connect();
  });
  await page.locator('#messageBody').fill('same message');
}
const ui=(name,fn)=>test(name,{skip:!chromium&&'Install Playwright or set NEXUS_UI_PLAYWRIGHT_DIR'},fn);

ui('real message handlers block concurrent submits and reuse retry keys, then reset after success',async t=>{
  const page=await fixture(t);await chat(page);
  await page.locator('#messageBody').press('Enter');
  await page.locator('#messageBody').press('Enter');
  await page.evaluate(()=>document.querySelector('[data-form="message"]').requestSubmit());
  assert.equal(await page.evaluate(()=>calls.length),1);
  const first=await page.evaluate(()=>calls[0].opts.idempotencyKey);assert.ok(first);
  await page.evaluate(()=>pending.shift().reject(new Error('Network response lost')));
  await page.waitForFunction(()=>!document.querySelector('[data-form="message"]').dataset.submitting);
  await page.locator('#messageBody').press('Enter');
  assert.equal(await page.evaluate(()=>calls[1].opts.idempotencyKey),first);
  await page.evaluate(()=>pending.shift().resolve({id:'saved'}));
  await page.waitForFunction(()=>!document.querySelector('[data-form="message"]').dataset.submitting);
  assert.equal(await page.locator('#messageBody').inputValue(),'');
  await page.locator('#messageBody').fill('same message');await page.locator('#messageBody').press('Enter');
  assert.notEqual(await page.evaluate(()=>calls[2].opts.idempotencyKey),first);
});

ui('changed message/reply intent gets a new key and failed modal submits remain retryable',async t=>{
  const page=await fixture(t);await chat(page);await page.locator('#messageBody').press('Enter');
  const first=await page.evaluate(()=>calls[0].opts.idempotencyKey);
  await page.evaluate(()=>pending.shift().reject(new Error('Offline')));
  await page.waitForFunction(()=>!document.querySelector('[data-form="message"]').dataset.submitting);
  await page.evaluate(()=>state.reply={id:'different-parent'});await page.locator('#messageBody').press('Enter');
  assert.notEqual(await page.evaluate(()=>calls[1].opts.idempotencyKey),first);
  assert.equal(await page.evaluate(()=>calls[1].data.parent_id),'different-parent');
  await page.evaluate(()=>{modal('Fixture customer',field('name','Name','text','Example'),'customer');document.querySelector('[data-form="customer"]').requestSubmit();document.querySelector('[data-form="customer"]').requestSubmit();});
  assert.equal(await page.evaluate(()=>calls.filter(c=>c.url==='/customers').length),1);
  await page.evaluate(()=>pending.find(p=>p.url==='/customers').reject(new Error('Offline')));
  await page.waitForFunction(()=>!document.querySelector('[data-form="customer"]').dataset.submitting);
  assert.equal(await page.locator('#modal button[type=submit]').isEnabled(),true);
});

ui('composition, legacy IME Enter, Shift+Enter and repeated keys do not send',async t=>{
  const page=await fixture(t);await chat(page);
  const results=await page.evaluate(()=>{
    const input=document.querySelector('#messageBody');
    return [{isComposing:true},{keyCode:229},{shiftKey:true},{repeat:true}].map(options=>{
      const event=new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true,...options});input.dispatchEvent(event);return event.defaultPrevented;
    });
  });
  assert.deepEqual(results,[false,false,false,true]);assert.equal(await page.evaluate(()=>calls.length),0);
});

ui('late Operations responses cannot overwrite rows or export identity, including second-stage order fetch',async t=>{
  const page=await fixture(t);
  await page.evaluate(()=>{
    window.product={id:'product-id',name:'Product',sku:'SKU',unit_price:100000,stock:1,unit:'each'};
    window.supplier={id:'supplier-id',name:'Supplier',email:'',notes:''};
    state.tab='Products';window.oldRender=operations();state.tab='Suppliers';window.newRender=operations();
    pending[2].resolve([product]);pending[3].resolve([supplier]);
  });
  await page.evaluate(()=>newRender);await page.locator('.managed-table').waitFor();
  await page.evaluate(()=>{pending[0].resolve([{...product,id:'stale-product'}]);pending[1].resolve([{...supplier,id:'stale-supplier'}]);return oldRender;});
  assert.equal(await page.locator('thead th').first().textContent(),'SUPPLIER');
  assert.deepEqual(await page.evaluate(()=>({tab:state.tab,id:state.suppliers[0].id,source:document.querySelector('.managed-table')._exportSource.resource,row:document.querySelector('.managed-table')._rows[0].id})),{tab:'Suppliers',id:'supplier-id',source:'suppliers',row:'supplier-id'});
  // Changing selected state before enhancement must not change the rendered source.
  await page.evaluate(()=>{const host=document.querySelector('.managed-table');host.dataset.enhanced='true';state.tab='Products';});
  assert.equal(await page.evaluate(()=>document.querySelector('.managed-table')._exportSource.resource),'suppliers');
  await page.evaluate(()=>{pending=[];state.tab='Purchase orders';window.orderRender=operations();pending[0].resolve([product]);pending[1].resolve([supplier]);});
  await page.waitForFunction(()=>pending.length===3);
  await page.evaluate(()=>{state.tab='Products';window.latest=operations();pending[3].resolve([product]);pending[4].resolve([supplier]);});
  await page.evaluate(()=>latest);
  await page.evaluate(()=>{pending[2].resolve([{id:'old-order',supplier_name:'Supplier',item:'Old order',quantity:1,total:100,status:'issued'}]);return orderRender;});
  assert.equal(await page.locator('thead th').first().textContent(),'PRODUCT');
  assert.equal(await page.evaluate(()=>state.purchaseOrders),undefined);
});

ui('Finance and industry tab responses are discarded after newer renders or navigation',async t=>{
  const page=await fixture(t);
  await page.evaluate(()=>{
    state.page='Finance';state.tab='Invoices';window.old=finance();state.tab='General ledger';window.latest=finance();
    const invoice={id:'invoice-id',number:'INV',customer_name:'Customer',total:90000,status:'draft'};
    const ledger={balances:[],lines:[{id:'line-id',description:'Posting',account:'Cash',debit:90000,credit:0}]};
    pending[2].resolve([invoice]);pending[3].resolve(ledger);window.invoiceFixture=invoice;window.ledgerFixture=ledger;
  });
  await page.evaluate(()=>latest);
  await page.evaluate(()=>{pending[0].resolve([{...invoiceFixture,id:'stale-invoice'}]);pending[1].resolve({balances:[],lines:[]});return old;});
  assert.equal(await page.locator('thead th').first().textContent(),'POSTED');
  assert.equal(await page.evaluate(()=>state.invoices[0].id),'invoice-id');
  assert.equal(await page.evaluate(()=>document.querySelector('.managed-table')._rows[0].id),'line-id');
  assert.deepEqual(await page.locator('td[data-sort-number]').evaluateAll(cells=>cells.map(c=>Number(c.dataset.sortNumber))),[90000,0]);
  await page.evaluate(()=>{pending=[];state.page='Industry apps';state.tab='costs';window.old=industry();state.page='Projects';state.revision++;pending[0].resolve([{id:'costs',enabled:true}]);return old;});
  assert.equal(await page.locator('thead th').first().textContent(),'POSTED');
  assert.equal(await page.evaluate(()=>state.packages),undefined);
});

ui('numeric money sorting uses cents across locales, negatives and zero, retaining filter/pagination',async t=>{
  const page=await fixture(t);
  for(const locale of ['en-US','de-DE','fr-FR','ar-EG']){
    await page.evaluate(locale=>{
      const values=[90000,100000,2000,-1000,0];state.page='Operations';state.tab='Products';
      const rows=values.map((value,i)=>'<tr>'+cell('Item '+i)+cell(new Intl.NumberFormat(locale,{style:'currency',currency:'USD'}).format(value/100),value)+'</tr>');
      document.querySelector('#app').innerHTML=table(['NAME','AMOUNT'],rows,{resource:'products',records:values.map((v,i)=>({id:'id-'+i}))});
    },locale);
    await page.locator('.managed-table').waitFor();await page.locator('th').nth(1).click();
    assert.deepEqual(await page.evaluate(()=>document.querySelector('.managed-table')._filtered.map(r=>r.sortValues[1])),[-1000,0,2000,90000,100000],locale);
    await page.locator('th').nth(1).press('Enter');
    assert.deepEqual(await page.evaluate(()=>document.querySelector('.managed-table')._filtered.map(r=>r.sortValues[1])),[100000,90000,2000,0,-1000],locale);
    await page.locator('.table-toolbar input').fill('Item 2');assert.equal(await page.locator('tbody tr:visible').count(),1);
    assert.equal(await page.locator('.table-range').textContent(),'1–1 of 1 records');
  }
});

ui('snapshot export source survives state changes before table enhancement',async t=>{
  const page=await fixture(t);
  await page.evaluate(()=>{
    document.querySelector('#app').innerHTML=table(['NAME'],['<tr>'+cell('Supplier')+'</tr>'],{resource:'suppliers',records:[{id:'correct-id'}]});
    state.tab='Products';state.products=[{id:'wrong-id'}];
  });
  await page.locator('.managed-table').waitFor();
  assert.deepEqual(await page.evaluate(()=>{const host=document.querySelector('.managed-table');return {resource:host._exportSource.resource,id:host._rows[0].id};}),{resource:'suppliers',id:'correct-id'});
  const href=await page.evaluate(()=>{
    let href;const click=HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click=function(){href=this.href;};
    try{exportManagedTable(document.querySelector('.managed-table'));}finally{HTMLAnchorElement.prototype.click=click;}
    return href;
  });
  assert.equal(href,'http://nexus-ui.test/api/exports/suppliers.csv?ids=correct-id');
});

ui('same-tab revisits and organization switches invalidate older tab requests',async t=>{
  const page=await fixture(t);
  await page.evaluate(()=>{
    state.tab='Products';window.old=operations();window.latest=operations();
    pending[2].resolve([{id:'latest',name:'Latest',sku:'L',unit_price:2000,stock:1,unit:'each'}]);pending[3].resolve([]);
  });
  await page.evaluate(()=>latest);
  await page.evaluate(()=>{pending[0].resolve([{id:'stale',name:'Stale',sku:'S',unit_price:90000,stock:1,unit:'each'}]);pending[1].resolve([]);return old;});
  assert.equal(await page.evaluate(()=>state.products[0].id),'latest');
  await page.evaluate(()=>{pending=[];window.old=operations();state.me.organization.id='another-org';pending[0].resolve([]);pending[1].resolve([]);return old;});
  assert.equal(await page.locator('tbody td').first().textContent(),'Latest');
});

ui('actual monetary renderers emit cents metadata, including industry records',async t=>{
  const page=await fixture(t);
  for(const name of ['Projects','Procurement','Assets','Contracts','Industry apps']){
    await page.evaluate(async name=>{
      state.page=name;state.tab='';
      const fixtures={
        '/projects':[{id:'project',name:'Project',budget:100000,status:'active'}],'/tasks':[],
        '/requisitions':[{id:'req',item:'Item',requester_name:'User',quantity:2,unit_price:50000,status:'draft'}],
        '/assets':[{id:'asset',name:'Asset',tag:'A',category:'Equipment',purchase_value:100000,status:'available'}],
        '/contracts':[{id:'contract',title:'Contract',counterparty:'Other',kind:'customer',value:100000,status:'draft'}],
        '/packages':[{id:'costs',enabled:true,name:'Costs',record_name:'Cost',description:'',fields:[{key:'amount',label:'Amount',type:'money'}]}],
        '/packages/costs/records':[{id:'cost',project_name:'Project',payload:{amount:100000},author_name:'User'}]
      };
      api=async url=>fixtures[url];if(name==='Industry apps')state.tab='costs';
      await ({Projects:projects,Procurement:procurement,Assets:assets,Contracts:contracts,'Industry apps':industry})[name]();
    },name);
    await page.locator('.managed-table').waitFor();
    assert.equal(await page.locator('td[data-sort-number]').getAttribute('data-sort-number'),'100000',name);
    assert.match(await page.locator('td[data-sort-number]').textContent(),/1,000/);
  }
});

ui('mobile drawer focus trap, Escape and navigation still work; audit reference remains collapsed',async t=>{
  const page=await fixture(t,{width:390,height:844});
  await page.locator('.section-menu-toggle').click();
  assert.equal(await page.locator('main').evaluate(el=>el.inert),true);
  // Initial automatic focus fails on the untouched fa527e5 baseline too.
  // Explicitly enter the drawer to test its existing keyboard trap separately.
  await page.locator('.section-drawer-close').focus();
  await page.keyboard.press('Shift+Tab');assert.equal(await page.locator('.profile').evaluate(el=>el===document.activeElement),true);
  await page.keyboard.press('Escape');assert.equal(await page.locator('main').evaluate(el=>el.inert),false);
  assert.equal(await page.locator('.section-menu-toggle').evaluate(el=>el===document.activeElement),true);
  await page.locator('.section-menu-toggle').click();await page.locator('#nav [data-id="Customers"]').click();
  assert.equal(await page.locator('.section-menu-toggle').getAttribute('aria-expanded'),'false');
  assert.equal(await page.evaluate(()=>state.page),'Customers');
  await page.evaluate(()=>{document.querySelector('#app').innerHTML=auditDetails({request_id:'fixture-trace',active:false});});
  assert.equal(await page.locator('.audit-trace').evaluate(el=>el.open),false);
  assert.match(await page.locator('.audit-detail-list').textContent(),/No/);
  await page.locator('.audit-trace summary').click();assert.equal(await page.locator('.audit-trace').evaluate(el=>el.open),true);
});
