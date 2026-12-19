const {test,expect}=require('@playwright/test');
test.use({timezoneId:'Asia/Singapore'});
async function fixture(page,{now='2026-12-19T02:00:00Z',empty=false}={}){
 await page.clock.install({time:new Date(now)});
 const state={failEvening:false};
 const current=await page.evaluate(()=>{const d=new Date(),iso=offset=>{const x=new Date(d);x.setDate(x.getDate()+offset);return x.getFullYear()+'-'+String(x.getMonth()+1).padStart(2,'0')+'-'+String(x.getDate()).padStart(2,'0');};return {today:iso(0),tomorrow:iso(1),yesterday:iso(-1)};});
 await page.addInitScript(()=>{
  localStorage.setItem('vmms_session',JSON.stringify({access_token:'test',refresh_token:'test',expires_at:Date.now()+3600000}));
  Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>window.copiedReminder=text}});
 });
 const sites=['Alpha','Beta','Gamma','Off','HOME LEAVE'].map(site_name=>({id:site_name,site_name,status:'active',supervisors:[{name:site_name+' supervisor'}]}));
 await page.route('**/api/v1/**',async route=>{
  const u=new URL(route.request().url()),p=u.pathname,date=u.searchParams.get('date');
  if(p.endsWith('/me'))return route.fulfill({json:{role:'admin',user_id:'u1',name:'Test Admin'}});
  if(p.endsWith('/sites'))return route.fulfill({json:sites});
  if(p.endsWith('/requests'))return route.fulfill({json:empty?sites.map(s=>({site_id:s.id})):[{site_id:'Alpha'},{site_id:'Gamma'}]});
  if(p.endsWith('/site_off'))return route.fulfill({json:['Off']});
  if(p.endsWith('/dashboard')){
   if(state.failEvening&&date===current.yesterday)return route.fulfill({status:503,json:{detail:'Unavailable'}});
   return route.fulfill({json:{date,total_workers:3,total_sites:3,today_allocated:3,month_normal_hours:24,month_ot_hours:0,morning_pending:empty?[]:['Alpha'],evening_pending:empty?[]:[date===current.yesterday?'Gamma':'Beta'],site_summary:[],leave_leaders:[]}});
  }
  return route.fulfill({json:[]});
 });
 return {...current,state};
}
function dmy(iso){return iso.split('-').reverse().join('/');}
test('lists pending sites before copying and uses today, tomorrow and yesterday',async({page})=>{
 const d=await fixture(page);await page.goto('/home.html');
 const stages=[['morning','Today',d.today,'Alpha'],['request','Tomorrow',d.tomorrow,'Beta'],['evening','Yesterday',d.yesterday,'Gamma']];
 for(const [stage,label,date,site] of stages){
  const panel=page.locator('#daily-reminders [data-stage="'+stage+'"]');
  await expect(panel.locator('.reminder-date')).toHaveText(label+' · '+dmy(date));
  await expect(panel.locator('.reminder-site-list li')).toHaveText([site]);
  await panel.getByRole('button').click();await expect(panel.getByRole('button')).toHaveText('Copied');
  const text=await page.evaluate(()=>window.copiedReminder);
  expect(text).toContain('Work date: '+dmy(date));expect(text.split('\n').filter(x=>/^\d+\./.test(x))).toEqual(['1. '+site+' — '+site+' supervisor']);
 }
 await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBeTruthy();
 if(process.env.VCMS_REVIEW_OUTPUT)await page.locator('#daily-reminders').screenshot({path:process.env.VCMS_REVIEW_OUTPUT+'/'+test.info().project.name+'-reminders.png'});
});
test('reminder dates stay relative to today when viewing a historical dashboard',async({page})=>{
 const d=await fixture(page);await page.goto('/home.html?date=2026-11-01');
 await expect(page.locator('#reminder-morning-date')).toContainText(dmy(d.today));
 await expect(page.locator('#reminder-request-date')).toContainText(dmy(d.tomorrow));
 await expect(page.locator('#reminder-evening-date')).toContainText(dmy(d.yesterday));
});
test('yesterday crosses the year boundary correctly',async({page})=>{
 await fixture(page,{now:'2026-12-31T16:05:00Z'});await page.goto('/home.html');
 await expect(page.locator('#reminder-morning-date')).toHaveText('Today · 01/01/2027');
 await expect(page.locator('#reminder-request-date')).toHaveText('Tomorrow · 02/01/2027');
 await expect(page.locator('#reminder-evening-date')).toHaveText('Yesterday · 31/12/2026');
});
test('empty pending lists are explicit and cannot copy an empty reminder',async({page})=>{
 await fixture(page,{empty:true});await page.goto('/home.html');
 for(const stage of ['morning','request','evening']){
  const panel=page.locator('#daily-reminders [data-stage="'+stage+'"]');
  await expect(panel.locator('.reminder-sites')).toHaveText('No pending sites — all submitted.');await expect(panel.getByRole('button')).toBeDisabled();
 }
 expect(await page.evaluate(()=>window.copiedReminder)).toBeUndefined();
});
test('one failed list has Retry and recovers without hiding the other reminders',async({page})=>{
 const {state}=await fixture(page);state.failEvening=true;await page.goto('/home.html');
 const evening=page.locator('#daily-reminders [data-stage="evening"]');
 await expect(evening.locator('.reminder-sites')).toContainText('could not be loaded');
 await expect(evening.getByRole('button')).toHaveText('Retry');await expect(page.locator('#reminder-morning-sites li')).toHaveText(['Alpha']);
 state.failEvening=false;await evening.getByRole('button').click();await expect(evening.getByRole('button')).toHaveText('Copied');await expect(evening.locator('li')).toHaveText(['Gamma']);
});
