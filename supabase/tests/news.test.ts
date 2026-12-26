import {assert,assertEquals,assertFalse,assertMatch} from 'https://deno.land/std@0.224.0/assert/mod.ts';
import {parseFeed,decodeEntities,normalizeUrl,sha256,jaccard,relevant,isStateMedia,fetchFeed,findCluster} from '../functions/_shared/parser.ts';
import {extractJson,parseScores,reviewerResult} from '../functions/_shared/scoring.ts';
import {MemoryStore,SupabaseStore,managedBriefingTime} from '../functions/_shared/store.ts';
import {budgetState, digestDue, localDay} from '../functions/_shared/budget.ts';
import {alertThreshold,canAlert,htmlEscape,splitTelegram,telegram} from '../functions/_shared/alerts.ts';
import {fcmPayload,serviceToken} from '../functions/_shared/fcm.ts';
import {constantTime,handleApi} from '../functions/_shared/api.ts';
import {run as ingest,selectDueFeeds} from '../functions/news-ingest/index.ts';
import {run as score,attemptAlert,retryFailedAlerts} from '../functions/news-score/index.ts';
import {run as digest} from '../functions/news-digest/index.ts';

Deno.test('RSS 2.0 CDATA/entities and Atom parse',async()=>{const rss=`<rss><channel><item><title><![CDATA[Nvidia &amp; chips]]></title><link>https://x.test/a?utm_source=z</link><description>Hi &amp; bye</description><pubDate>Wed, 25 Nov 2026 10:00:00 GMT</pubDate><source url="https://publisher.test">Pub</source></item></channel></rss>`;const atom=`<feed><entry><title>Rocket &amp; launch</title><link href="https://a.test/r"/><summary><![CDATA[Summary]]></summary><updated>2026-11-25T10:00:00Z</updated></entry></feed>`;const a=parseFeed(rss),b=parseFeed(atom);assertEquals(a[0].title,'Nvidia & chips');assertEquals(a[0].publisher,'Pub');assertEquals(b[0].url,'https://a.test/r');assertEquals(decodeEntities('a&nbsp;&amp;&#39;'),"a &'");assert((await sha256('x')).length===64)});
Deno.test('normalization, fuzzy clustering, state media, relevance',()=>{assertEquals(normalizeUrl('https://x.test/a?utm_source=x&ok=1'),'https://x.test/a?ok=1');assert(jaccard('OpenAI launches new model','New OpenAI model launched')>.5);assert(isStateMedia('https://english.news.cn/business/a',false));assertFalse(relevant('Celebrity football scores','match result',{id:'x',url:'',kind:'rss',grp:'x',region:'WORLD',state_media:false,every_min:5,active:true,fail_count:0,name:'x'},[]));assert(relevant('Rocket launch succeeds','spacecraft propulsion',{id:'x',url:'',kind:'rss',grp:'x',region:'WORLD',tag_hint:'SPACE',state_media:false,every_min:5,active:true,fail_count:0,name:'x'},[]))});
Deno.test('dedupe and scoring response tolerant parsing never inherits feed geography',()=>{const a=extractJson('noise ```json [{"score":9}]``` trailing');assertEquals((a as any[])[0].score,9);const item={id:'1',title:'OpenAI model',points:[],tag:'AI',tags:['AI'],region:'US',company:'',activity:'other',score:null,breaking:false,verified:'none',n_sources:1,source:'',url:'x',published_at:null,created_at:new Date().toISOString(),read_at:null,saved:false,upvotes:0,kind:'news',status:'new',cluster_key:null,title_norm:null,feed_id:null,raw_summary:'',sources:[],why:'',alerted_at:null,state_media:false,claim_tag:'',scored_at:null,tokens:0} as any;const r=parseScores('garbage {"items":[{"id":"1","tag":"AI","score":11,"points":["a","b"]}]}', [item]);assertEquals(r[0].score,10);assertEquals(r[0].region,'WORLD');assertEquals(reviewerResult('prefix {"verified":"confirmed","why":"ok","points":["p1"]}').verified,'confirmed')});
Deno.test('budget math and one notice per day markers',async()=>{assertEquals(budgetState(10,100),'ok');assertEquals(budgetState(80,100),'warn');assertEquals(budgetState(100,100),'stopped');const s=new MemoryStore();s.bumpUsage({day:'2026-11-25',provider:'groq',model:'openai/gpt-oss-20b',stage:'scoring',tokens_out:120000,calls:1});const b=await import('../functions/_shared/budget.ts');const n=await b.markBudgetNotices(s,new Date('2026-11-25T12:00:00Z'));assert(n.warn);const n2=await b.markBudgetNotices(s,new Date('2026-11-25T12:01:00Z'));assertFalse(n2.warn)});
Deno.test('alert cap threshold, state-only never alerts',async()=>{const s=new MemoryStore(), base:any={id:'1',title:'x',points:['p'],tag:'AI',score:8,verified:'confirmed',state_media:false};assertEquals(alertThreshold(s.settings,2),8);assertEquals(alertThreshold(s.settings,3),9);assert(canAlert(base,s.settings,2));assertFalse(canAlert({...base,state_media:true},s.settings,0));assertFalse(canAlert({...base,score:8},s.settings,3))});
Deno.test('Telegram escaping and safe splitting',()=>{assertEquals(htmlEscape('<a&"'), '&lt;a&amp;&quot;');const x=splitTelegram('a'.repeat(8000));assertEquals(x.length,3);assert(x.every(y=>y.length<=3800))});
Deno.test('FCM payload shape and JWT structure',async()=>{const p=fcmPayload({id:'7',title:'T',points:['P'],tag:'AI',score:9,state_media:false},'news_alert','OPEN_DEBATE');assertEquals(p.message.android.priority,'HIGH');assertEquals(p.message.data.news_id,'7');assertEquals(p.message.data.state_media,'0');const kp=await crypto.subtle.generateKey({name:'RSASSA-PKCS1-v1_5',modulusLength:2048,publicExponent:new Uint8Array([1,0,1]),hash:'SHA-256'},true,['sign','verify']);const der=await crypto.subtle.exportKey('pkcs8',(kp as CryptoKeyPair).privateKey);const pem='-----BEGIN '+ 'PRIVATE KEY' +'-----\n'+btoa(String.fromCharCode(...new Uint8Array(der)))+'\n-----END '+ 'PRIVATE KEY' +'-----';const jwt=await serviceToken(JSON.stringify({client_email:'a@b.test',private_key:pem}),1000);assertEquals(jwt.split('.').length,3);assertMatch(jwt,/^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/)});
Deno.test('news-api auth, CORS, ping, settings clamping',async()=>{Deno.env.set('APP_SECRET','test-app-secret-123');const s=new MemoryStore();let r=await handleApi(new Request('http://x',{method:'OPTIONS'}),s);assertEquals(r.status,204);r=await handleApi(new Request('http://x',{method:'POST',headers:{'content-type':'application/json','x-app-secret':'bad'},body:'{"action":"ping"}'}),s);assertEquals(r.status,401);assert(constantTime('x','x'));r=await handleApi(new Request('http://x',{method:'POST',headers:{'content-type':'application/json','x-app-secret':'test-app-secret-123'},body:'{"action":"settings_set","alerts_per_day":99,"alert_min_score":2}'}),s);assertEquals(r.status,400);r=await handleApi(new Request('http://x',{method:'POST',headers:{'content-type':'application/json','x-app-secret':'test-app-secret-123'},body:'{"action":"settings_set","alerts_per_day":0,"alert_min_score":2}'}),s);const j=await r.json();assertEquals(j.settings.alerts_per_day,0);assertEquals(j.settings.alert_min_score,2)});
Deno.test('digest timezone due logic',()=>{const d=new Date('2026-11-25T16:05:00Z');assertEquals(localDay(d,'Asia/Kolkata'),'2026-11-25');assert(digestDue(d,'21:30','Asia/Kolkata',null));assertFalse(digestDue(d,'21:30','Asia/Kolkata','2026-11-25'))});
Deno.test('Controller briefing time is the News digest clock, with safe fallback for malformed managed state',async()=>{
  assertEquals(managedBriefingTime({briefingTime:'06:45'}),'06:45');
  assertEquals(managedBriefingTime({briefingTime:'24:00'}),undefined);
  assertEquals(managedBriefingTime({briefingTime:'6:45'}),undefined);
  assertEquals(managedBriefingTime({briefingTime:undefined}),undefined);
  assertEquals(managedBriefingTime(null),undefined);
  const db:any={from:(table:string)=>table==='settings'
    ? {select:async()=>({data:[{key:'digest_time',value:'21:30'}],error:null})}
    : {select(){return this;},eq(){return this;},maybeSingle:async()=>({data:{device_settings:{briefingTime:'06:45'}},error:null})}};
  assertEquals((await new SupabaseStore(db).getSettings()).digest_time,'06:45');
});
Deno.test('end-to-end ingest -> score -> Tavily -> review -> alert decision',async()=>{Deno.env.set('GROQ_API_KEY_1','placeholder');Deno.env.set('TAVILY_API_KEY','placeholder');const s=new MemoryStore();s.feeds=[{id:'f',url:'https://feed.test',kind:'rss',grp:'x',region:'US',tag_hint:'AI',state_media:false,every_min:5,active:true,fail_count:0,name:'x'}];const rss='<rss><channel><item><title>OpenAI launches frontier model</title><link>https://publisher.test/a</link><description>AI model release</description></item></channel></rss>';let groqCalls=0;const fake=async (u:any,init?:RequestInit)=>{if(String(u)==='https://feed.test')return new Response(rss,{status:200});if(String(u).includes('groq')){groqCalls++;const content=groqCalls===1?'[{"tag":"AI","tags":["AI"],"region":"US","company":"OpenAI","activity":"model","score":9,"points":["p1","p2"]}]':'{"verified":"confirmed","points":["p1","p2"],"why":"ok"}';return new Response(JSON.stringify({choices:[{message:{content}}],usage:{completion_tokens:20,prompt_tokens:10}}),{status:200});}if(String(u).includes('tavily'))return new Response(JSON.stringify({results:[{url:'https://one.test/a'},{url:'https://two.test/a'}]}),{status:200});return new Response('{}',{status:200})};const ir=await ingest(s,fake);assertEquals(ir.items,1);const sr=await score(s,fake,new Date('2026-11-25T12:00:00Z'));assertEquals(sr.scored,1);const item=s.items[0];assertEquals(item.verified,'confirmed');assert(item.breaking||sr.alerts===0)});

Deno.test('ingest rotates due feeds oldest-first and honors polling intervals',async()=>{
  const now=new Date('2026-11-25T12:00:00Z');
  const makeFeed=(id:string,last_fetch:string|null,every_min:number):any=>({id,url:`https://${id}.test/rss`,kind:'rss',grp:'test',region:'US',tag_hint:'AI',state_media:false,every_min,active:true,fail_count:0,name:id,last_fetch});
  const s=new MemoryStore();
  s.feeds=[
    makeFeed('recent','2026-11-25T11:55:00Z',15),
    makeFeed('due-newer','2026-11-25T11:30:00Z',15),
    makeFeed('long-interval','2026-11-25T11:20:00Z',60),
    makeFeed('never',null,1440),
    makeFeed('due-old','2026-11-25T11:00:00Z',30),
  ];
  const requested:string[]=[];
  const fake:typeof fetch=async(input)=>{
    requested.push(String(input));
    return new Response('<rss><channel></channel></rss>',{status:200});
  };
  const summary=await ingest(s,fake,now);
  assertEquals(summary.feeds,3);
  assertEquals(requested,['https://never.test/rss','https://due-old.test/rss','https://due-newer.test/rss']);
  assertEquals(selectDueFeeds(s.feeds,now).length,0);
});


Deno.test('digest claims the local day before sending and does not repeat after FCM failure',async()=>{
  const s=new MemoryStore();
  s.kv.set('telegram:chat_id','test-chat');
  await s.insertItem({title:'Test daily digest item',points:['Verified point'],score:9,status:'scored',created_at:'2026-11-25T15:00:00.000Z'} as any);
  const oldToken=Deno.env.get('TELEGRAM_BOT_TOKEN');
  const oldFcm=Deno.env.get('FCM_SERVICE_ACCOUNT');
  Deno.env.set('TELEGRAM_BOT_TOKEN','test-only-token');
  Deno.env.set('FCM_SERVICE_ACCOUNT','not-json');
  let telegramCalls=0;
  const fake:typeof fetch=async(input)=>{
    if(String(input).includes('api.telegram.org')) telegramCalls++;
    return new Response(JSON.stringify({ok:true,result:{message_id:1}}),{status:200,headers:{'content-type':'application/json'}});
  };
  try {
    const first=await digest(s,fake,new Date('2026-11-25T16:05:00.000Z'));
    const second=await digest(s,fake,new Date('2026-11-25T16:15:00.000Z'));
    assertEquals(first.sent,true);
    assertEquals(second.sent,false);
    assertEquals(telegramCalls,1);
    assertEquals(await s.getKV('digest:last_day'),'2026-11-25');
  } finally {
    if(oldToken===undefined) Deno.env.delete('TELEGRAM_BOT_TOKEN'); else Deno.env.set('TELEGRAM_BOT_TOKEN',oldToken);
    if(oldFcm===undefined) Deno.env.delete('FCM_SERVICE_ACCOUNT'); else Deno.env.set('FCM_SERVICE_ACCOUNT',oldFcm);
  }
});

Deno.test('fetchFeed accepts Google News query URLs but rejects unsafe feed URLs',async()=>{
  const feed:any={id:'f',url:'https://news.google.com/rss/search?q=(Nvidia+OR+ISRO)+when:1h&hl=en-IN&gl=IN&ceid=IN:en',kind:'rss',grp:'x',region:'IN',tag_hint:'AI',state_media:false,every_min:5,active:true};
  const rss='<?xml version="1.0"?><rss><channel><item><title>Nvidia ships chip</title><link>https://example.com/a</link><description>AI chip</description></item></channel></rss>';
  let r=await fetchFeed(feed,async()=>new Response(rss,{status:200,headers:{'content-type':'application/rss+xml'}}));
  assertEquals(r.error,undefined);assertEquals(r.items.length,1);
  for(const bad of ['http://news.google.com/rss','https://user:pw@news.google.com/rss','https://news.google.com:8443/rss','https://127.0.0.1/rss','https://localhost/rss','https://169.254.169.254/latest']){
    r=await fetchFeed({...feed,url:bad},async()=>new Response(rss,{status:200}));assertEquals(r.error,'Feed URL rejected');
  }
});

Deno.test('fetchFeed follows validated redirects only',async()=>{
  const feed:any={id:'f',url:'https://example.com/rss',kind:'rss',grp:'x',region:'US',tag_hint:'AI',state_media:false,every_min:5,active:true};
  const rss='<?xml version="1.0"?><rss><channel><item><title>AI chip</title><link>https://example.com/a</link><description>AI</description></item></channel></rss>';
  const seen:string[]=[];
  let r=await fetchFeed(feed,async(u:any,i:any)=>{seen.push(String(u));assertEquals(i.redirect,'manual');return String(u)==='https://example.com/rss'?new Response(null,{status:301,headers:{location:'/feed.xml'}}):new Response(rss,{status:200,headers:{'content-type':'text/html'}})});
  assertEquals(r.error,undefined);assertEquals(r.items.length,1);assertEquals(seen,['https://example.com/rss','https://example.com/feed.xml']);
  for(const loc of ['http://example.com/x','https://127.0.0.1/x','https://example.com:8443/x','https://u:p@example.com/x']){
    r=await fetchFeed(feed,async()=>new Response(null,{status:302,headers:{location:loc}}));assertEquals(r.error,'Feed redirect rejected');
  }
  r=await fetchFeed(feed,async()=>new Response(null,{status:302,headers:{location:'/again'}}));assertEquals(r.error,'Too many or invalid redirects');
});


import {validatePatterns,getPatterns} from '../functions/_shared/patterns.ts';

const patternItem=(id:string,region:'IN'|'CN'|'US'|'RU'|'EU'|'WORLD',n=0):any=>({
  id,title:`News ${id} ${({IN:'India',CN:'China',US:'America',RU:'Russia',EU:'Europe',WORLD:'Global'} as any)[region]} Nvidia`,points:[`Point ${id}`],tag:'AI',tags:['AI'],region,company:`C${id}`,activity:'model',score:8,
  breaking:false,verified:'confirmed',n_sources:1,source:`Source ${id}`,url:`https://db.example/${id}`,published_at:null,
  created_at:`2026-11-27T0${n}:00:00.000Z`,read_at:null,saved:false,upvotes:0,kind:'news',status:'scored',cluster_key:null,
  title_norm:null,feed_id:null,raw_summary:'',sources:[],why:'',alerted_at:null,state_media:false,claim_tag:'',scored_at:null,tokens:0,
});

Deno.test('news-api list filters score and region before limit and paginates without dropping qualifying rows',async()=>{
  Deno.env.set('APP_SECRET','test-app-secret-123');
  const store=new MemoryStore();
  const newerLow=Array.from({length:520},(_,i)=>({...patternItem(`low${i}`,'US',0),score:1,created_at:new Date(Date.parse('2026-11-30T23:00:00Z')-i*1000).toISOString()}));
  const olderHigh={...patternItem('older-high','CN',0),score:9,created_at:'2026-11-28T10:00:00.000Z'};
  const newestHigh={...patternItem('newest-high','US',0),score:8,created_at:'2026-12-01T10:00:00.000Z'};
  store.items=[...newerLow,olderHigh,newestHigh];
  const call=async(body:any)=>{
    const req=new Request('http://news.test',{method:'POST',headers:{'content-type':'application/json','x-app-secret':'test-app-secret-123'},body:JSON.stringify(body)});
    return await (await handleApi(req,store)).json();
  };
  const all:any=await call({action:'list',filter:'all',limit:20});
  assertEquals(all.items.map((x:any)=>x.id),['newest-high','older-high']);
  const china:any=await call({action:'list',filter:'CN',limit:20});
  assertEquals(china.items.map((x:any)=>x.id),['older-high']);
  const us:any=await call({action:'list',filter:'US',limit:20});
  assertEquals(us.items.map((x:any)=>x.id),['newest-high']);
  const pageStore=new MemoryStore();
  pageStore.items=Array.from({length:21},(_,i)=>({...patternItem(`page${i}`,'IN',0),created_at:new Date(Date.parse('2026-12-01T12:00:00Z')-i*1000).toISOString()}));
  const first:any=await (async()=>{
    const req=new Request('http://news.test',{method:'POST',headers:{'content-type':'application/json','x-app-secret':'test-app-secret-123'},body:JSON.stringify({action:'list',filter:'all',limit:20})});
    return await (await handleApi(req,pageStore)).json();
  })();
  assertEquals(first.items.length,20);assertEquals(first.more,true);
  const nextReq=new Request('http://news.test',{method:'POST',headers:{'content-type':'application/json','x-app-secret':'test-app-secret-123'},body:JSON.stringify({action:'list',filter:'all',limit:20,before:first.items[19].created_at})});
  const next:any=await (await handleApi(nextReq,pageStore)).json();
  assertEquals(next.items.map((x:any)=>x.id),['page20']);assertEquals(next.more,false);
});

Deno.test('News list surfaces scoring blockage and pending rows without changing item timestamps',async()=>{
  Deno.env.set('APP_SECRET','test-app-secret-123');
  const store=new MemoryStore();
  const original='2026-12-01T10:00:00.000Z';
  await store.insertItem({id:'pending-news',title:'New story awaiting scoring',status:'new',created_at:original} as any);
  await store.setKV('news:scoring:health',{status:'blocked',updated_at:'2026-12-04T15:00:00.000Z',claimed:12,scored:0,error:'Groq keys unavailable'});
  const req=new Request('http://news.test',{method:'POST',headers:{'content-type':'application/json','x-app-secret':'test-app-secret-123'},body:JSON.stringify({action:'list',filter:'all',limit:20})});
  const result:any=await (await handleApi(req,store,fetch,new Date('2026-12-04T15:10:00.000Z'))).json();
  assertEquals(result.scoring_pending,true);
  assertEquals(result.scoring_health.status,'blocked');
  assertEquals(result.scoring_health.error,'Groq keys unavailable');
  assertEquals(result.pending_since,original);
  assertEquals((await store.getItem('pending-news'))?.created_at,original);
});

Deno.test('patterns validation drops unknown ids and single-region claims, caps six, and takes URLs from DB',()=>{
  const items=[patternItem('in','IN',1),patternItem('cn','CN',2),patternItem('us','US',3),patternItem('eu','EU',4)];
  const valid=(i:number)=>({title:`Pattern ${i}`,pattern:'Events point to one move.',type:'ai-race',signal:'strong',regions:[{region:'IN',what:'India move',item_ids:['in']},{region:'CN',what:'China move',item_ids:['cn']}],why_it_matters:'AI signal',watch_next:'Next launch',assumption:'May be correlation.'});
  const raw=[{...valid(0),regions:[{region:'IN',what:'bad',item_ids:['in','ghost']},{region:'CN',what:'good',item_ids:['cn']}]},{...valid(1),regions:[{region:'IN',what:'only',item_ids:['in']}]},...Array.from({length:8},(_,i)=>valid(i+2))];
  const out=validatePatterns(raw,items);
  assertEquals(out.length,6);assertEquals(out[0].items[0].url,'https://db.example/in');assertEquals(out[0].items.some(x=>x.id==='ghost'),false);assertEquals(out.some(x=>x.title==='Pattern 1'),false);
});

Deno.test('patterns: a state-media-only or single-publisher link is dropped; mixed ones keep flags and cap strong at medium',()=>{
  const tass=(id:string,region:any)=>({...patternItem(id,region,1),source:'tass.com',state_media:true,claim_tag:'sarkari daava',verified:'none'});
  const row=(ids:[string,string],regions:[string,string])=>({title:'Arctic',pattern:'Strategy claims line up.',type:'policy wave',signal:'strong',regions:[{region:regions[0],what:'a',item_ids:[ids[0]]},{region:regions[1],what:'b',item_ids:[ids[1]]}],why_it_matters:'w',watch_next:'n',assumption:'a'});
  // Arctic case from production: every linked item is TASS (Russian state media) -> not a cross-country pattern.
  const only=[tass('ru','RU'),tass('wd','WORLD')];
  assertEquals(validatePatterns({patterns:[row(['ru','wd'],['RU','WORLD'])]},only).length,0);
  // one publisher under two region labels (not state media) is also dropped
  const same=[{...patternItem('a','IN',1),source:'Same'},{...patternItem('b','CN',2),source:'Same'}];
  assertEquals(validatePatterns({patterns:[row(['a','b'],['IN','CN'])]},same).length,0);
  // state + independent: kept, flags re-attached from DB, strong capped to medium because >= half is state media
  const mixed=[tass('ru','RU'),patternItem('us','US',2)];
  const out=validatePatterns({patterns:[row(['ru','us'],['RU','US'])]},mixed);
  assertEquals(out.length,1);assertEquals(out[0].signal,'medium');
  assertEquals(out[0].items.find(i=>i.id==='ru')?.state_media,true);assertEquals(out[0].items.find(i=>i.id==='us')?.state_media,false);
  assertEquals(out[0].items.find(i=>i.id==='ru')?.verified,'none');
});
Deno.test('patterns: loose extras and foreign state-media items are pruned from a pattern, the real pair stays',()=>{
  const mk=(id:string,region:any,tag:string,activity:string,extra:any={})=>({...patternItem(id,region,1),tag,tags:[tag],activity,source:`Pub ${id}`,...extra});
  const items=[mk('in1','IN','ENERGY','funding',{title:'Waaree solar module order'}),mk('cn1','CN','ENERGY','funding',{title:'Longi solar module expansion'}),
    mk('ph','IN','HEALTH','guidance',{title:'Piramal pharma guidance raised'}),                                   // pharma stock inside a renewable-energy pattern
    mk('eu','EU','POLICY','budget',{title:'Brussels budget talks solar',source:'tass.com',state_media:true,claim_tag:'sarkari daava'})]; // TASS about the EU budget
  const row={title:'Energy funding',pattern:'Dono jagah funding.',type:'capital flow',signal:'medium',regions:[{region:'IN',what:'a',item_ids:['in1','ph']},{region:'CN',what:'b',item_ids:['cn1']},{region:'EU',what:'c',item_ids:['eu']}],why_it_matters:'w',watch_next:'n',assumption:'a'};
  const out=validatePatterns({patterns:[row]},items);
  assertEquals(out.length,1);
  assertEquals(out[0].items.map(i=>i.id).sort(),['cn1','in1']);
  assertEquals(out[0].regions.some(r=>r.region==='EU'),false);
  // with only the loose extra on the other side there is no pattern at all
  assertEquals(validatePatterns({patterns:[{...row,regions:[{region:'IN',what:'a',item_ids:['in1']},{region:'EU',what:'c',item_ids:['eu']}]}]},items).length,0);
});
Deno.test('patterns prompt marks state-media lines with SM and tells the model not to invent actors',()=>{
  const items=[{...patternItem('ru','RU',1),source:'tass.com',state_media:true,claim_tag:'sarkari daava'},patternItem('us','US',2)];
  const prompt=patternPrompt(items);
  assertEquals(/\|SM\n|\|SM$/m.test(prompt),true);assertEquals(prompt.includes('state-media daava'),true);assertEquals(prompt.includes('actor mat jodo'),true);
});
Deno.test('patterns API rejects unknown fields and invalid refresh without calling Groq',async()=>{
  Deno.env.set('APP_SECRET','test-app-secret-123');const s=new MemoryStore();
  const mk=(body:any)=>new Request('http://x',{method:'POST',headers:{'content-type':'application/json','x-app-secret':'test-app-secret-123'},body:JSON.stringify(body)});
  let r=await handleApi(mk({action:'patterns',oops:true}),s);assertEquals(r.status,400);
  r=await handleApi(mk({action:'patterns',refresh:'yes'}),s);assertEquals(r.status,400);
});

Deno.test('patterns throttle and failed regeneration preserve a good cache',async()=>{
  const oldKey=Deno.env.get('GROQ_API_KEY_1'),oldKey2=Deno.env.get('GROQ_API_KEY_2'),oldKey3=Deno.env.get('GROQ_API_KEY_3');Deno.env.set('GROQ_API_KEY_1','test-pattern-key');Deno.env.delete('GROQ_API_KEY_2');Deno.env.delete('GROQ_API_KEY_3');
  const now=new Date('2026-11-27T12:00:00.000Z'),s=new MemoryStore();
  s.items=[patternItem('in','IN',1),patternItem('cn','CN',2)];let calls=0;
  const good=JSON.stringify({choices:[{message:{content:JSON.stringify({patterns:[{title:'AI race',pattern:'Dono taraf model build kar rahe hain.',type:'ai-race',regions:[{region:'IN',what:'India model',item_ids:['in']},{region:'CN',what:'China model',item_ids:['cn']}],signal:'strong',why_it_matters:'Compute aur AGI race',watch_next:'Next releases',assumption:'Coverage complete nahi ho sakti.'}]})}}],usage:{prompt_tokens:100,completion_tokens:50}});
  const fetcher=async()=>{calls++;return calls===1?new Response(good,{status:200}):new Response('upstream',{status:503});};
  try {
    const first=await getPatterns(s,fetcher,now,true);assertEquals(first.ok,true);if(!first.ok)throw new Error('expected generated patterns');assertEquals(first.patterns.length,1);assertEquals(calls,1);
    const throttled=await getPatterns(s,fetcher,new Date(now.getTime()+5*60e3),true);assertEquals(throttled.ok,true);assertEquals(throttled.reason,'throttled');assertEquals(calls,1);
    const failed=await getPatterns(s,fetcher,new Date(now.getTime()+31*60e3),true);assertEquals(failed.ok,true);if(!failed.ok)throw new Error('expected cached patterns');assertEquals(failed.reason,'generation-failed');assertEquals(failed.patterns[0].items[0].url,'https://db.example/in');assertEquals(calls,3);
  } finally { if(oldKey===undefined)Deno.env.delete('GROQ_API_KEY_1');else Deno.env.set('GROQ_API_KEY_1',oldKey); if(oldKey2===undefined)Deno.env.delete('GROQ_API_KEY_2');else Deno.env.set('GROQ_API_KEY_2',oldKey2); if(oldKey3===undefined)Deno.env.delete('GROQ_API_KEY_3');else Deno.env.set('GROQ_API_KEY_3',oldKey3); }
});

Deno.test('patterns obey the existing stopped budget and do not call Groq',async()=>{
  const oldKey=Deno.env.get('GROQ_API_KEY_1');Deno.env.set('GROQ_API_KEY_1','test-pattern-key');
  const s=new MemoryStore();s.settings.groq_tokens_cap=1;s.items=[patternItem('in','IN',1),patternItem('cn','CN',2)];await s.bumpUsage({day:'2026-11-27',provider:'groq',model:'openai/gpt-oss-20b',stage:'scoring',tokens_out:1,calls:1});let calls=0;
  try { const r=await getPatterns(s,async()=>{calls++;return new Response('{}');},new Date('2026-11-27T12:00:00.000Z'),true);assertEquals(r.ok,false);assertEquals(r.reason,'budget-stopped');assertEquals(calls,0); }
  finally { if(oldKey===undefined)Deno.env.delete('GROQ_API_KEY_1');else Deno.env.set('GROQ_API_KEY_1',oldKey); }
});
import {PATTERN_CACHE_KEY} from '../functions/_shared/patterns.ts';
import {warmPatterns} from '../functions/news-score/warm.ts';
Deno.test('patterns API answers from cache at once and regenerates a stale cache (phone 10 s timeout)',async()=>{
  Deno.env.set('APP_SECRET','test-app-secret-123');
  const oldKey=Deno.env.get('GROQ_API_KEY_1');Deno.env.set('GROQ_API_KEY_1','test-pattern-key');
  const now=new Date('2026-11-27T12:00:00.000Z'),s=new MemoryStore();
  s.items=[patternItem('in','IN',1),patternItem('cn','CN',2)];let calls=0;
  const good=JSON.stringify({choices:[{message:{content:JSON.stringify({patterns:[{title:'New race',pattern:'Naya link.',type:'ai-race',regions:[{region:'IN',what:'India',item_ids:['in']},{region:'CN',what:'China',item_ids:['cn']}],signal:'medium',why_it_matters:'x',watch_next:'y',assumption:'z'}]})}}],usage:{prompt_tokens:10,completion_tokens:5}});
  const fetcher=async()=>{calls++;return new Response(good,{status:200});};
  const mk=(body:any)=>new Request('http://x',{method:'POST',headers:{'content-type':'application/json','x-app-secret':'test-app-secret-123'},body:JSON.stringify(body)});
  try {
    await s.setKV(PATTERN_CACHE_KEY,{generated_at:new Date(now.getTime()-3600e3).toISOString(),window_h:72,n_items:2,model:'m',patterns:[{title:'Old'}]});
    let j=await (await handleApi(mk({action:'patterns'}),s,fetcher,now)).json();
    assertEquals(j.reason,'fresh-cache');assertEquals(j.patterns[0].title,'Old');assertEquals(calls,0);assertEquals('stale' in j,false);
    await s.setKV(PATTERN_CACHE_KEY,{generated_at:new Date(now.getTime()-7*3600e3).toISOString(),window_h:72,n_items:2,model:'m',patterns:[{title:'Old'}]});
    j=await (await handleApi(mk({action:'patterns'}),s,fetcher,now)).json();
    assertEquals(j.ok,true);assertEquals(j.patterns[0].title,'Old');assertEquals(j.reason,'stale-cache');assertEquals(calls,1);
    const after:any=await s.getKV(PATTERN_CACHE_KEY);assertEquals(after.patterns[0].title,'New race');
  } finally { if(oldKey===undefined)Deno.env.delete('GROQ_API_KEY_1');else Deno.env.set('GROQ_API_KEY_1',oldKey); }
});
Deno.test('news-score pattern pre-warm runs only with ?patterns=1',async()=>{
  const s=new MemoryStore();let calls=0;const fetcher=async()=>{calls++;return new Response('{}',{status:503});};
  assertEquals(await warmPatterns(new Request('http://x/news-score'),s,fetcher),null);assertEquals(calls,0);
  assertEquals(await warmPatterns(new Request('http://x/news-score?patterns=1'),s,fetcher),'done');
});
import {resolvePatternAliases,patternPrompt} from '../functions/_shared/patterns.ts';
Deno.test('patterns prompt uses short aliases and maps them back to real ids',()=>{
  const items=[patternItem('uuid-in','IN',1),patternItem('uuid-cn','CN',2)];
  const p=patternPrompt(items);assert(p.includes('n1|IN'));assert(p.includes('n2|CN'));assertEquals(p.includes('uuid-in|IN'),false);
  const raw={patterns:[{title:'T',pattern:'P',type:'ai-race',signal:'strong',regions:[{region:'IN',what:'a',item_ids:['n1']},{region:'CN',what:'b',item_ids:['N2']}]}]};
  const out=validatePatterns(resolvePatternAliases(raw,items),items);
  assertEquals(out.length,1);assertEquals(out[0].items.map(x=>x.id).sort(),['uuid-cn','uuid-in']);
});
Deno.test('patterns: truncated (finish_reason=length) output is a failure and keeps the good cache',async()=>{
  const oldKey=Deno.env.get('GROQ_API_KEY_1');Deno.env.set('GROQ_API_KEY_1','test-pattern-key');
  const now=new Date('2026-11-27T12:00:00.000Z'),s=new MemoryStore();s.items=[patternItem('in','IN',1),patternItem('cn','CN',2)];
  await s.setKV(PATTERN_CACHE_KEY,{generated_at:new Date(now.getTime()-7*3600e3).toISOString(),window_h:72,n_items:2,model:'m',patterns:[{title:'Good old'}]});
  const cut=JSON.stringify({choices:[{finish_reason:'length',message:{content:'{"patterns":[{"title":"half'}}],usage:{prompt_tokens:10,completion_tokens:3200}});
  try { const r=await getPatterns(s,async()=>new Response(cut,{status:200}),now,true);assertEquals(r.ok,true);assertEquals(r.reason,'generation-failed');
    const kept:any=await s.getKV(PATTERN_CACHE_KEY);assertEquals(kept.patterns[0].title,'Good old'); }
  finally { if(oldKey===undefined)Deno.env.delete('GROQ_API_KEY_1');else Deno.env.set('GROQ_API_KEY_1',oldKey); }
});
import {stripAliases} from '../functions/_shared/patterns.ts';
Deno.test('patterns: alias leaks are stripped and weak links are dropped, strong first',()=>{
  assertEquals(stripAliases('US: Nvidia pause (n2) | RU: Putin plan (n36, n40)'),'US: Nvidia pause | RU: Putin plan');
  assertEquals(stripAliases('n12: Chip curbs [n3]'),'Chip curbs');
  assertEquals(stripAliases('N95 masks stay'),'N95 masks stay');
  const items=[patternItem('in','IN',1),patternItem('cn','CN',2),patternItem('us','US',3),patternItem('eu','EU',4)];
  const row=(t:string,signal:string,a:string,b:string)=>({title:t,pattern:'Same move (n1)',type:'ai-race',signal,regions:[{region:a==='in'?'IN':'US',what:'x',item_ids:[a]},{region:b==='cn'?'CN':'EU',what:'y',item_ids:[b]}]});
  const out=validatePatterns({patterns:[row('M','medium','in','cn'),row('W','weak','us','eu'),row('S','strong','us','eu')]},items);
  assertEquals(out.map(p=>p.title),['S','M']);assertEquals(out[1].pattern,'Same move');
});
import {selectPatternItems} from '../functions/_shared/patterns.ts';
Deno.test('patterns: item selection is region-balanced so busy regions cannot crowd out others',()=>{
  const now=new Date('2026-11-27T12:00:00.000Z');
  const mk=(id:string,region:any,score:number)=>({...patternItem(id,region,5),score,cluster_key:id});
  const items=[...Array.from({length:10},(_,i)=>mk('us'+i,'US',9)),mk('in0','IN',2),mk('cn0','CN',1),mk('ru0','RU',1)];
  const out=selectPatternItems(items as any,now,6);
  assertEquals(out.map(x=>x.region).sort(),['CN','IN','RU','US','US','US']);
  assertEquals(out[0].id,'us0');
});
import {peekPatterns} from '../functions/_shared/patterns.ts';
Deno.test('patterns: an empty model result keeps a recent good cache; an empty cache goes stale after 1 h',async()=>{
  const oldKey=Deno.env.get('GROQ_API_KEY_1');Deno.env.set('GROQ_API_KEY_1','test-pattern-key');
  const now=new Date('2026-11-27T12:00:00.000Z'),s=new MemoryStore();s.items=[patternItem('in','IN',1),patternItem('cn','CN',2)];
  await s.setKV(PATTERN_CACHE_KEY,{generated_at:new Date(now.getTime()-7*3600e3).toISOString(),window_h:72,n_items:2,model:'m',patterns:[{title:'Good old'}]});
  const empty=JSON.stringify({choices:[{finish_reason:'stop',message:{content:'{"patterns":[]}'}}],usage:{prompt_tokens:10,completion_tokens:5}});
  try {
    const r:any=await getPatterns(s,async()=>new Response(empty,{status:200}),now,true);
    assertEquals(r.reason,'no-new-patterns');assertEquals(r.patterns[0].title,'Good old');
    const e=new MemoryStore();await e.setKV(PATTERN_CACHE_KEY,{generated_at:new Date(now.getTime()-61*60e3).toISOString(),window_h:72,n_items:2,model:'m',patterns:[]});
    assertEquals((await peekPatterns(e,now))!.stale,true);
    await e.setKV(PATTERN_CACHE_KEY,{generated_at:new Date(now.getTime()-30*60e3).toISOString(),window_h:72,n_items:2,model:'m',patterns:[]});
    assertEquals((await peekPatterns(e,now))!.stale,false);
  } finally { if(oldKey===undefined)Deno.env.delete('GROQ_API_KEY_1');else Deno.env.set('GROQ_API_KEY_1',oldKey); }
});
import {themeHints} from '../functions/_shared/patterns.ts';
Deno.test('patterns: theme hints list tag/activity seen in 2+ named regions only',()=>{
  const mk=(id:string,region:any,tag:string,activity:string)=>({...patternItem(id,region,1),tag,activity});
  const items=[mk('a','US','AI','policy'),mk('b','RU','AI','policy'),mk('c','WORLD','AI','policy'),mk('d','IN','SPACE','launch'),mk('e','CN','ECON','ipo')];
  const h=themeHints(items as any);
  assertEquals(h,'AI/policy: US(n1) RU(n2)');
  assert(patternPrompt(items as any).includes('Candidate themes:\nAI/policy: US(n1) RU(n2)'));
});
import {coherent} from '../functions/_shared/patterns.ts';
Deno.test('patterns: DB region wins over model label, and forced (incoherent) links are dropped',()=>{
  const mk=(id:string,region:any,tag:string,activity:string)=>({...patternItem(id,region,1),tag,tags:[tag],activity});
  const items=[mk('ru','RU','AI','policy'),mk('eu','US','AI','policy'),mk('us','US','PHYSICS','funding'),mk('in','IN','ECON','other'),mk('cn','CN','ECON','funding')].map((x,i)=>({...x,title:['Gazprom Arctic policy shift','Gazprom Arctic policy talks','Quantum lattice funding','Textile orders slump','Lithium refinery stake'][i]}));
  // Model files the US item under EU: kept, but moved to US (DB region wins); RU+US share a name.
  const ok=validatePatterns({patterns:[{title:'Arctic',pattern:'p',type:'policy wave',signal:'medium',regions:[{region:'RU',what:'r',item_ids:['ru']},{region:'EU',what:'e',item_ids:['eu']}]}]},items as any);
  assertEquals(ok.length,1);assertEquals(ok[0].regions.map(r=>r.region),['RU','US']);
  // one named country + WORLD re-reporting is a single event, not a cross-country pattern
  assertEquals(validatePatterns({patterns:[{title:'One event',pattern:'p',type:'other',signal:'medium',regions:[{region:'RU',what:'Gazprom Arctic policy shift',item_ids:['ru']},{region:'WORLD',what:'Gazprom talks',item_ids:['wd']}]}]},[...items,{...items[1],id:'wd',region:'WORLD',source:'Other pub'}] as any).length,0);
  // US physics funding vs IN econ "other": no shared tag/activity -> dropped.
  const bad=validatePatterns({patterns:[{title:'Forced',pattern:'p',type:'other',signal:'medium',regions:[{region:'US',what:'u',item_ids:['us']},{region:'IN',what:'i',item_ids:['in']}]}]},items as any);
  assertEquals(bad.length,0);
  assertEquals(coherent([items[0],items[1]] as any),true);
  // ECON is a generic tag and "funding"/"policy" a generic activity: two ECON stories from different countries are NOT a link by themselves.
  assertEquals(coherent([items[3],items[4]] as any),false);
  assertEquals(coherent([{...items[3],title:'Alibaba cloud capex'},{...items[4],title:'Alibaba cloud capex plan'}] as any),true); // shared concrete word
});

Deno.test('patterns: the production forced links (Waaree solar vs Moutai liquor; Shenzhou text under a Huawei trial story) are dropped',()=>{
  const mk=(id:string,region:any,title:string,tag:string,activity:string,company='')=>({...patternItem(id,region,1),title,tag,tags:[tag],activity,company,source:`Pub ${id}`});
  const items=[
    mk('w1','IN','Waaree Renewable Technologies shares surge up to 14% after winning 120 MWp EPC order','ECON','funding','Waaree'),
    mk('w2','IN','Small-cap, big jump! Waaree Renewable shares rise 14% on this order win','ECON','funding','Waaree'),
    mk('m1','CN','Spirit of recovery: JPMorgan sees fresh upside in liquor giant Kweichow Moutai','ECON','funding','Kweichow Moutai'),
    mk('v1','US','NASA Reports Voyager 1 Probe Reaching One Light-Day from Earth','SPACE','research','NASA'),
    mk('x1','US','Elon Musk will give every American kid a SpaceX share every year','SPACE','other','SpaceX'),
    mk('h1','CN','Huawei guilty on 10 counts in US trial; Nvidia Jensen Huang returns: SCMP 7 highlights','SPACE','launch','China National Space Administration'),
  ];
  const base={type:'capital flow',signal:'strong',why_it_matters:'w',watch_next:'n',assumption:'a'};
  assertEquals(validatePatterns({patterns:[{...base,title:'Funding booms',pattern:'p',regions:[{region:'IN',what:'Waaree Renewable EPC orders',item_ids:['w1','w2']},{region:'CN',what:'Kweichow Moutai stock uplift',item_ids:['m1']}]}]},items).length,0);
  assertEquals(validatePatterns({patterns:[{...base,title:'Space missions',pattern:'p',regions:[{region:'US',what:'Voyager 1 milestone and SpaceX share pledge',item_ids:['v1','x1']},{region:'CN',what:'Shenzhou-24 launch',item_ids:['h1']}]}]},items).length,0);
});

Deno.test('patterns: a generic word ("upside") or the company field alone does not link or justify a region',()=>{
  const mk=(id:string,region:any,title:string,tag:string,company:string)=>({...patternItem(id,region,1),title,tag,tags:[tag],activity:'funding',company,source:`Pub ${id}`});
  const items=[
    mk('p1','IN','Piramal Pharma raises FY27 growth guidance; analysts see 15-23% upside','ECON','Piramal Pharma'),
    mk('m1','CN','Spirit of recovery: JPMorgan sees fresh upside in liquor giant Kweichow Moutai','ECON','Kweichow Moutai'),
    mk('a1','US','Voyager 1 reaches one light-day from Earth','SPACE','NASA'),
    mk('h1','CN','Huawei guilty on 10 counts in US trial; Nvidia Jensen Huang returns','SPACE','China National Space Administration'),
  ];
  const base={type:'capital flow',signal:'medium',why_it_matters:'w',watch_next:'n',assumption:'a'};
  assertEquals(validatePatterns({patterns:[{...base,title:'Capital flow',pattern:'p',regions:[{region:'IN',what:'Piramal Pharma guidance',item_ids:['p1']},{region:'CN',what:'Moutai uplift',item_ids:['m1']}]}]},items).length,0);
  // "what" names China's space programme only through the company field, not the headline -> region rejected
  assertEquals(validatePatterns({patterns:[{...base,title:'Space',pattern:'p',regions:[{region:'US',what:'Voyager 1 milestone',item_ids:['a1']},{region:'CN',what:'China space programme Shenzhou',item_ids:['h1']}]}]},items).length,0);
});

import {sharedNameHints} from '../functions/_shared/patterns.ts';
Deno.test('patterns: shared-name hints list headline words that appear in 2+ named regions, not generic ones or same-region repeats',()=>{
  const mk=(id:string,region:any,title:string)=>({...patternItem(id,region,1),title,company:''});
  const items=[mk('a','US','Nvidia hits pause on chip shipments'),mk('b','CN','DeepSeek investors promised Nvidia chips'),mk('c','IN','Sarvam hosts Chinese models'),
    mk('d','CN','Sarvam Chinese model row: what next'),mk('e','IN','Waaree order win'),mk('f','IN','Waaree EPC order'),mk('g','WORLD','Nvidia global halt')];
  const h=sharedNameHints(items as any);
  assert(/nvidia: US\(n1\) CN\(n2\)/i.test(h),h);
  assert(/sarvam: IN\(n3\) CN\(n4\)/i.test(h),h);
  assert(!/waaree/.test(h),h);            // same region only
  assert(!/news|with/.test(h),h);
  assert(patternPrompt(items as any).includes('Shared names'));
});


Deno.test('ingest dedupes normalized article URLs, not shared RSS publisher source URLs', async () => {
  const store = new MemoryStore();
  const first = {
    id: 'a-feed', url: 'https://feed-a.test/rss', kind: 'rss', grp: 'test', region: 'US', tag_hint: 'AI',
    state_media: false, every_min: 5, active: true, fail_count: 0, name: 'Feed A',
  } as any;
  const second = { ...first, id: 'b-feed', url: 'https://feed-b.test/rss', name: 'Feed B' };
  store.feeds = [first, second];
  const articleOne = `<item><title>OpenAI launches a new model</title><link>https://publisher.test/story-one?utm_source=feed-a</link><description>AI model release</description><source url="https://publisher.test">Publisher</source></item>`;
  const articleTwo = `<item><title>Nvidia announces a new AI chip</title><link>https://publisher.test/story-two</link><description>AI chip launch</description><source url="https://publisher.test">Publisher</source></item>`;
  const fake: typeof fetch = async (input) => {
    const url = String(input);
    if (url === first.url) return new Response(`<rss><channel>${articleOne}${articleTwo}</channel></rss>`, { status: 200 });
    if (url === second.url) return new Response(`<rss><channel>${articleOne.replace('utm_source=feed-a', 'utm_campaign=feed-b')}</channel></rss>`, { status: 200 });
    throw new Error(`Unexpected feed ${url}`);
  };

  const summary = await ingest(store, fake, new Date('2026-11-29T12:00:00.000Z'));
  assertEquals(summary.items, 2);
  assertEquals(store.items.length, 2);
  assertEquals(store.items.map((item) => item.url).sort(), [
    'https://publisher.test/story-one',
    'https://publisher.test/story-two',
  ]);
  assert(store.items.every((item) => item.n_sources === 1 && item.sources.length === 1));
});

Deno.test('ingest snapshots bounded cluster candidates once and clusters later articles in the same run', async () => {
  const store = new MemoryStore();
  store.feeds = [{
    id: 'cluster-feed', url: 'https://cluster-feed.test/rss', kind: 'rss', grp: 'test', region: 'US', tag_hint: 'AI',
    state_media: false, every_min: 5, active: true, fail_count: 0, name: 'Cluster feed',
  } as any];
  let candidateReads = 0;
  const originalCandidates = store.listClusterCandidates!.bind(store);
  store.listClusterCandidates = async (since, limit = 500) => {
    candidateReads++;
    assertEquals(limit, 500);
    const rows = await originalCandidates(since, limit);
    assert(rows.length <= 500);
    return rows;
  };
  const rss = '<rss><channel>' +
    '<item><title>OpenAI launches a frontier model</title><link>https://publisher.test/one</link><description>AI model release</description></item>' +
    '<item><title>OpenAI launches a new frontier model</title><link>https://publisher.test/two</link><description>AI model follow-up</description></item>' +
    '</channel></rss>';
  const summary = await ingest(store, async (input) => {
    assertEquals(String(input), 'https://cluster-feed.test/rss');
    return new Response(rss, { status: 200 });
  }, new Date('2026-11-29T12:00:00.000Z'));
  assertEquals(candidateReads, 1);
  assertEquals(summary.items, 1);
  assertEquals(store.items.length, 1);
  assertEquals(store.items[0].n_sources, 2);
  assertEquals(store.items[0].sources.length, 2);
});

Deno.test('ingest does not scan cluster candidates when all articles were already seen', async () => {
  const store = new MemoryStore();
  store.feeds = [{
    id: 'idle-feed', url: 'https://idle-feed.test/rss', kind: 'rss', grp: 'test', region: 'US', tag_hint: 'AI',
    state_media: false, every_min: 5, active: true, fail_count: 0, name: 'Idle feed',
  } as any];
  await store.claimSeen(await sha256(normalizeUrl('https://publisher.test/already-seen')));
  store.listClusterCandidates = async () => { throw new Error('repeated articles must not scan candidates'); };
  const rss = '<rss><channel><item><title>OpenAI launches a frontier model</title>' +
    '<link>https://publisher.test/already-seen</link><description>AI model release</description></item></channel></rss>';
  const summary = await ingest(store, async () => new Response(rss, { status: 200 }), new Date('2026-11-29T12:00:00.000Z'));
  assertEquals(summary.items, 0);
  assertEquals(store.items.length, 0);
});

Deno.test('findCluster uses the narrow candidate projection instead of a broad news row scan', async () => {
  let narrowReads = 0;
  let broadReads = 0;
  const store: any = {
    listClusterCandidates: async (since: string, limit: number) => {
      narrowReads++;
      assert(since.length > 0);
      assertEquals(limit, 500);
      return [{ id: 'existing', title: 'Nvidia launches a new AI chip', cluster_key: null }];
    },
    listItems: async () => { broadReads++; throw new Error('broad scan should not run'); },
  };
  assertEquals(await findCluster('Nvidia launches a new AI chip today', store, Date.parse('2026-11-29T12:00:00.000Z')), 'existing');
  assertEquals(narrowReads, 1);
  assertEquals(broadReads, 0);
});

Deno.test('Telegram requires HTTP success and the JSON ok acknowledgement', async () => {
  const rejected = await telegram(async () => new Response(JSON.stringify({ ok: false, error_code: 400, description: 'chat not found' }), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  }), 'test-token', 'test-chat', 'hello');
  assertEquals(rejected.ok, false);
  assertEquals(rejected.error, 'Telegram API error 400: chat not found');

  const accepted = await telegram(async () => new Response(JSON.stringify({ ok: true, result: { message_id: 1 } }), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  }), 'test-token', 'test-chat', 'hello');
  assertEquals(accepted.ok, true);
});

Deno.test('failed alert dispatch stays unbroken and retries transient channel failures at most three times', async () => {
  const store = new MemoryStore();
  const firstAt = new Date('2026-11-29T12:00:00.000Z');
  await store.setKV('telegram:chat_id', 'test-chat');
  await store.setKV('fcm:access', { token: 'test-access-token', exp: Math.floor(Date.now() / 1000) + 3600 });
  await store.upsertDevice({ device_id: 'test-device', fcm_token: 'test-fcm-token', platform: 'android', app_version: '', updated_at: firstAt.toISOString() });
  const item = await store.insertItem({
    title: 'Confirmed AI launch', points: ['Independent report confirms the launch'], score: 9,
    verified: 'confirmed', state_media: false, status: 'scored', breaking: false,
    created_at: firstAt.toISOString(), url: 'https://publisher.test/confirmed-ai-launch',
  });
  const oldTelegram = Deno.env.get('TELEGRAM_BOT_TOKEN');
  const oldFcm = Deno.env.get('FCM_SERVICE_ACCOUNT');
  Deno.env.set('TELEGRAM_BOT_TOKEN', 'test-telegram-token');
  Deno.env.set('FCM_SERVICE_ACCOUNT', JSON.stringify({ project_id: 'test-project' }));
  let telegramCalls = 0;
  let fcmCalls = 0;
  const fake: typeof fetch = async (input) => {
    const url = String(input);
    if (url.includes('api.telegram.org')) {
      telegramCalls++;
      return new Response(JSON.stringify({ ok: false, error_code: 400, description: 'chat not found' }), { status: 200 });
    }
    if (url.includes('fcm.googleapis.com')) {
      fcmCalls++;
      return new Response(JSON.stringify({ error: { status: 'UNAVAILABLE', message: 'private-response-detail-token-should-not-leak' } }), { status: 503 });
    }
    throw new Error(`Unexpected request ${url}`);
  };

  try {
    assertEquals(await attemptAlert(store, fake, item, store.settings, firstAt, 0), false);
    assertEquals(item.alerted_at, null);
    assertEquals(item.breaking, false);
    assertEquals(store.alerts.length, 2);
    const fcmFailure = store.alerts.find((row) => row.channel === 'fcm')!;
    assertEquals(fcmFailure.ok, false);
    assertEquals(fcmFailure.error, 'FCM HTTP 503 (UNAVAILABLE)');
    assertEquals(fcmFailure.error.includes('private-response-detail-token'), false);

    assertEquals(await retryFailedAlerts(store, fake, new Date(firstAt.getTime() + 5 * 60_000)), 0);
    assertEquals(fcmCalls, 2);
    assertEquals(await retryFailedAlerts(store, fake, new Date(firstAt.getTime() + 20 * 60_000)), 0);
    assertEquals(fcmCalls, 3);
    assertEquals(await retryFailedAlerts(store, fake, new Date(firstAt.getTime() + 21 * 60_000)), 0);
    assertEquals(fcmCalls, 3);
    assertEquals(telegramCalls, 3);
    assertEquals(store.alerts.length, 6);
    assertEquals(item.alerted_at, null);
    assertEquals(item.breaking, false);
  } finally {
    if (oldTelegram === undefined) Deno.env.delete('TELEGRAM_BOT_TOKEN'); else Deno.env.set('TELEGRAM_BOT_TOKEN', oldTelegram);
    if (oldFcm === undefined) Deno.env.delete('FCM_SERVICE_ACCOUNT'); else Deno.env.set('FCM_SERVICE_ACCOUNT', oldFcm);
  }
});
