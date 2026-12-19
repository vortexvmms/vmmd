const {test,expect}=require('@playwright/test');
async function fixture(page){
 const state={fail:false,previousFail:false,blockedClipboard:false};
 await page.addInitScript(()=>{
  localStorage.setItem('vmms_session',JSON.stringify({access_token:'test',refresh_token:'test',expires_at:Date.now()+3600000}));
  Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>{if(window.clipboardBlocked)throw new Error('Denied');window.copiedReminder=text;}}});
 });
 await page.route('**/api/v1/**',async route=>{
  const u=new URL(route.request().url()),p=u.pathname;
  if(p.endsWith('/me'))return route.fulfill({json:{role:'admin',name:'Test Admin',user_id:'u1'}});
  if(p.endsWith('/dashboard')){
   const today=new Date();today.setDate(today.getDate()-1);
   const previous=today.getFullYear()+'-'+String(today.getMonth()+1).padStart(2,'0')+'-'+String(today.getDate()).padStart(2,'0');
   if(state.fail||(state.previousFail&&u.searchParams.get('date')===previous))return route.fulfill({status:503,json:{detail:'Dashboard unavailable'}});
   return route.fulfill({json:{date:u.searchParams.get('date'),total_workers:2,total_sites:2,today_allocated:2,month_normal_hours:16,month_ot_hours:0,morning_pending:['North'],morning_completed:[],evening_pending:['South'],evening_completed:[],site_summary:[{site_name:'North',today:1,month_nh:8,month_ot:0},{site_name:'South',today:1,month_nh:8,month_ot:0}],leave_leaders:[]}});
  }
  if(p.endsWith('/sites'))return route.fulfill({json:[{id:'n',site_name:'North',status:'active',supervisors:[{name:'Ana'}]},{id:'s',site_name:'South',status:'active',supervisors:[{name:'Sam'}]}]});
  if(p.endsWith('/requests'))return route.fulfill({json:[{site_id:'n'}]});
  return route.fulfill({json:[]});
 });return state;
}
for(const file of ['home.html','dashboard.html']){
 test(file+' shows request failures and recovers with Retry',async({page})=>{
  const state=await fixture(page);state.fail=true;await page.goto('/'+file);
  await expect(page.getByRole('alert')).toContainText(/unavailable|could not/i);
  if(file==='home.html'){
   await expect(page.locator('#daily-status-pill')).toHaveText('DATA UNAVAILABLE');
   await expect(page.locator('#desk-mc')).toHaveText('—');
   await expect(page.locator('#desk-morning')).toHaveText('Unavailable');
  }else await expect(page.locator('#asof')).toHaveText('Dashboard unavailable');
  state.fail=false;await page.locator(file==='home.html'?'#kpis':'#cards').getByRole('button',{name:'Retry',exact:true}).click();
  await expect(page.locator(file==='home.html'?'#kpis .kpi':'#cards .stat')).toHaveCount(10);
  await expect(page.getByRole('alert')).toHaveCount(0);
 });
}
test('all daily reminder buttons copy pending sites, dates and supervisors',async({page})=>{
 await fixture(page);await page.goto('/home.html');await expect(page.locator('#kpis .kpi')).toHaveCount(10);
 const rows=page.locator('#daily-reminders .mini-row');
 for(const [n,needle] of [[0,'1. North — Ana'],[1,'1. South — Sam'],[2,'1. South — Sam']]){
  const button=rows.nth(n).getByRole('button');await button.click();await expect(button).toHaveText('Copied');
  expect(await page.evaluate(()=>window.copiedReminder)).toContain(needle);
  expect(await page.evaluate(()=>window.copiedReminder)).toContain('Work date:');
 }
});
test('failed reminder lookup restores the button and can retry',async({page})=>{
 const state=await fixture(page);await page.goto('/home.html');await expect(page.locator('#kpis .kpi')).toHaveCount(10);
 state.fail=true;const b=page.locator('#daily-reminders button').first();
 const dialog=page.waitForEvent('dialog').then(async d=>{const message=d.message();await d.accept();return message;});await b.click();expect(await dialog).toContain('Could not check pending sites');
 await expect(b).toBeEnabled();await expect(b).toHaveText('Retry');expect(await page.evaluate(()=>window.copiedReminder)).toBeUndefined();
 state.fail=false;await b.click();await expect(b).toHaveText('Copied');
});
test('clipboard denial provides selectable reminder text',async({page})=>{
 await fixture(page);await page.goto('/home.html');await expect(page.locator('#kpis .kpi')).toHaveCount(10);
 await page.evaluate(()=>window.clipboardBlocked=true);
 const dialog=page.waitForEvent('dialog').then(async d=>{const result={type:d.type(),text:d.defaultValue()};await d.dismiss();return result;});await page.locator('#daily-reminders button').first().click();const d=await dialog;
 expect(d.type).toBe('prompt');expect(d.text).toContain('1. North — Ana');await expect(page.locator('#daily-reminders button').first()).toBeEnabled();
});
test('unavailable previous-day data never claims all sites submitted',async({page},info)=>{
 test.skip(info.project.name!=='desktop-chromium','Desktop previous-day panel');const state=await fixture(page);state.previousFail=true;
 await page.goto('/home.html');await expect(page.locator('#daily-status-pill')).toHaveText('DATA UNAVAILABLE');
 await expect(page.locator('#desk-morning')).toHaveText('Unavailable');await expect(page.locator('#exceptions')).toContainText('unavailable');await expect(page.locator('#sites')).toContainText('North');
});
test('a stalled reminder request times out once and restores Copy',async({page})=>{
 await fixture(page);await page.goto('/home.html');await expect(page.locator('#kpis .kpi')).toHaveCount(10);
 await page.clock.install();
 await page.evaluate(()=>{
  const fetch=window.fetch;window.stalledCalls=0;
  window.fetch=(url,options)=>String(url).includes('/api/v1/dashboard?')?new Promise((resolve,reject)=>{
   window.stalledCalls++;options.signal.addEventListener('abort',()=>reject(new DOMException('Aborted','AbortError')),{once:true});
  }):fetch(url,options);
 });
 const b=page.locator('#daily-reminders button').first();await b.click();await expect(b).toHaveText('Checking…');
 const dialog=page.waitForEvent('dialog').then(async d=>{const message=d.message();await d.accept();return message;});await page.clock.fastForward(26000);expect(await dialog).toContain('Could not check pending sites');
 await expect(b).toBeEnabled();await expect(b).toHaveText('Retry');expect(await page.evaluate(()=>window.stalledCalls)).toBe(1);
});
