import type {Store,FetchLike,NewsItem} from './types.ts';
import {json,DEFAULT_SETTINGS,REGIONS,TAGS} from './types.ts';import {budget} from './budget.ts';import {localDay} from './budget.ts';import {sendFcm,fcmPayload} from './fcm.ts';import {telegram,htmlEscape,splitTelegram,logDelivery} from './alerts.ts';
import {run as runDigest} from '../news-digest/index.ts';
import {getPatterns,peekPatterns,inBackground} from './patterns.ts';
export function constantTime(a:string,b:string):boolean{const aa=new TextEncoder().encode(a),bb=new TextEncoder().encode(b);let d=aa.length^bb.length;for(let i=0;i<Math.max(aa.length,bb.length);i++)d|=(aa[i%Math.max(1,aa.length)]||0)^(bb[i%Math.max(1,bb.length)]||0);return d===0}
const headers={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'content-type, x-app-secret','Access-Control-Allow-Methods':'POST, OPTIONS','Vary':'Origin'};
import {safeFunctionError} from './diagnostics.ts';
import {providerKeys} from './news-keys.ts';
export async function handleApi(req:Request,store:Store,fetcher:FetchLike=fetch,now=new Date()):Promise<Response>{if(req.method==='OPTIONS')return new Response(null,{status:204,headers});const secret=Deno.env.get('APP_SECRET')?.trim()||'';if(secret.length<16)return json({ok:false,error:'server not configured'},503,headers);const supplied=req.headers.get('x-app-secret')?.trim()||'';if(!supplied||!constantTime(supplied,secret))return json({ok:false,error:'Auth galat'},401,headers);if(!/^application\/(?:json|[a-z0-9.+-]+\+json)(?:\s*;|$)/i.test(req.headers.get('content-type')||''))return json({ok:false,error:'JSON galat'},400,headers);const length=req.headers.get('content-length');if(length&&/^\d+$/.test(length)&&Number(length)>262144)return json({ok:false,error:'request too large'},413,headers);let body:any;try{const raw=await req.text();if(new TextEncoder().encode(raw).byteLength>262144)return json({ok:false,error:'request too large'},413,headers);body=JSON.parse(raw)}catch{return json({ok:false,error:'JSON galat'},400,headers)};if(!body||typeof body!=='object'||Array.isArray(body))return json({ok:false,error:'JSON galat'},400,headers);const a=String(body.action||'');try{if(a==='ping'){const s=await store.getSettings(),ds=await store.getDevices(),groqKeys=await providerKeys(store,'groq'),tavilyKeys=await providerKeys(store,'tavily');return json({ok:true,version:1,now:now.toISOString(),telegram:{linked:Boolean(await store.getKV('telegram:chat_id'))},fcm:{configured:Boolean(Deno.env.get('FCM_SERVICE_ACCOUNT')),devices:ds.length},tavily:tavilyKeys.length>0,groq:{keys:groqKeys.length},digest_time:s.digest_time,tz:s.tz},200,headers)}
if(a==='list'){
  const s=await store.getSettings();
  const f=typeof body.filter==='string'&&body.filter?body.filter:'all';
  const requested=Number(body.limit);
  const limit=Number.isInteger(requested)&&requested>0?Math.min(50,requested):30;
  const query:any={status:'scored',minScore:s.list_min_score,limit:limit+1};
  if(f==='breaking')query.breaking=true;
  else if(f==='saved')query.saved=true;
  else if(f==='unread')query.unread=true;
  else if((REGIONS as readonly string[]).includes(f))query.region=f;
  else if((TAGS as readonly string[]).includes(f))query.tag=f;
  else if(f!=='all')return json({ok:false,error:'invalid filter'},400,headers);
  if(body.before!==undefined){
    if(typeof body.before!=='string'||body.before.length>40||!Number.isFinite(Date.parse(body.before)))return json({ok:false,error:'invalid cursor'},400,headers);
    query.before=body.before;
  }
  if(body.q!==undefined&&(typeof body.q!=='string'||body.q.length>120))return json({ok:false,error:'invalid query'},400,headers);
  let rows=await store.listItems(query);
  if(body.q)rows=rows.filter(x=>x.title.toLowerCase().includes(body.q.toLowerCase()));
  const [newRows,scoringRows,rawHealth]=await Promise.all([
    store.listItems({status:'new',limit:1}),store.listItems({status:'scoring',limit:1}),store.getKV('news:scoring:health'),
  ]);
  const pending=newRows[0]||scoringRows[0]||null;
  const allowedStatuses=['running','ok','idle','blocked','error'];
  const scoringHealth=rawHealth&&typeof rawHealth==='object'&&!Array.isArray(rawHealth)?{
    status:allowedStatuses.includes(String((rawHealth as any).status))?String((rawHealth as any).status):'unknown',
    updated_at:typeof (rawHealth as any).updated_at==='string'?String((rawHealth as any).updated_at).slice(0,40):'',
    claimed:Number.isSafeInteger((rawHealth as any).claimed)?(rawHealth as any).claimed:0,
    scored:Number.isSafeInteger((rawHealth as any).scored)?(rawHealth as any).scored:0,
    error:typeof (rawHealth as any).error==='string'?safeFunctionError((rawHealth as any).error).slice(0,140):'',
  }:null;
  return json({ok:true,items:rows.slice(0,limit).map(toItem),more:rows.length>limit,
    scoring_health:scoringHealth,scoring_pending:Boolean(pending),pending_since:pending?.created_at||''},200,headers);
}
if(a==='get'){if(typeof body.id!=='string'||body.id.length>80)return json({ok:false,error:'invalid id'},400,headers);const x=await store.getItem(body.id);return x?json({ok:true,item:{...toItem(x),sources:x.sources,why:x.why}},200,headers):json({ok:false,error:'News nahi mili'},404,headers)}
if(a==='top'){const h=Math.max(1,Math.min(168,Number(body.hours)||24)),lim=Math.max(1,Math.min(5,Number(body.limit)||5)),rows=(await store.listItems({status:'scored',since:new Date(now.getTime()-h*3600e3).toISOString(),limit:100})).sort((x,y)=>(y.score||0)-(x.score||0));return json({ok:true,items:rows.slice(0,lim).map(toItem)},200,headers)}
if(a==='mark'){if(typeof body.id!=='string'||body.id.length>80)return json({ok:false,error:'invalid id'},400,headers);if(body.read!==undefined&&typeof body.read!=='boolean')return json({ok:false,error:'invalid mark'},400,headers);if(body.saved!==undefined&&typeof body.saved!=='boolean')return json({ok:false,error:'invalid mark'},400,headers);await store.updateItem(body.id,{...(body.read===undefined?{}:{read_at:body.read?now.toISOString():null}),...(body.saved===undefined?{}:{saved:Boolean(body.saved)})});return json({ok:true},200,headers)}
if(a==='register'){if(typeof body.device_id!=='string'||body.device_id.length<1||body.device_id.length>100||typeof body.fcm_token!=='string'||body.fcm_token.length<1||body.fcm_token.length>4096||body.platform!=='android'||(body.app_version!==undefined&&(typeof body.app_version!=='string'||body.app_version.length>80)))return json({ok:false,error:'Device data galat'},400,headers);await store.upsertDevice({device_id:body.device_id,fcm_token:body.fcm_token,platform:'android',app_version:body.app_version||'',updated_at:now.toISOString()});return json({ok:true},200,headers)}
if(a==='unregister'){if(typeof body.device_id!=='string'||body.device_id.length>100)return json({ok:false,error:'invalid device'},400,headers);await store.removeDevice(body.device_id);return json({ok:true},200,headers)}
	if(a==='budget')return json({ok:true,...await budget(store,now)},200,headers);
	if(a==='patterns'){
		if(Object.keys(body).some(k=>k!=='action'&&k!=='refresh'))return json({ok:false,error:'unknown patterns field'},400,headers);
		if(body.refresh!==undefined&&typeof body.refresh!=='boolean')return json({ok:false,error:'invalid refresh'},400,headers);
		if(!body.refresh){
			// The phone read timeout is 10 s: answer from cache at once and regenerate a stale cache after the response.
			const peek=await peekPatterns(store,now);
			if(peek){const {stale,...cachedOut}=peek;if(!stale)return json({...cachedOut,reason:'fresh-cache'},200,headers);const bg=await inBackground(getPatterns(store,fetcher,now,false));return json({...cachedOut,reason:bg?'refreshing':'stale-cache'},200,headers)}
		}
		return json(await getPatterns(store,fetcher,now,Boolean(body.refresh)),200,headers);
	}
if(a==='settings_get')return json({ok:true,settings:await store.getSettings()},200,headers);
if(a==='settings_set'){const s=await store.getSettings(),p:any={};const allowed=['digest_time','tz','alerts_per_day','alert_min_score','list_min_score','groq_tokens_cap','groq_calls_cap','tavily_month_cap','tavily_day_cap'];if(Object.keys(body).some(k=>k!=='action'&&!allowed.includes(k)))return json({ok:false,error:'unknown setting'},400,headers);if(body.digest_time!==undefined){if(typeof body.digest_time!=='string'||!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(body.digest_time))return json({ok:false,error:'invalid setting'},400,headers);p.digest_time=body.digest_time}if(body.tz!==undefined){if(typeof body.tz!=='string'||body.tz.length>64||!/^[A-Za-z_]+\/[A-Za-z_]+$/.test(body.tz))return json({ok:false,error:'invalid setting'},400,headers);p.tz=body.tz}const bounds:any={alerts_per_day:[0,5],alert_min_score:[0,10],list_min_score:[0,10],groq_tokens_cap:[0,10000000],groq_calls_cap:[0,10000],tavily_month_cap:[0,10000000],tavily_day_cap:[0,1000000]};for(const k of Object.keys(bounds))if(body[k]!==undefined){const v=body[k],lo=bounds[k][0],hi=bounds[k][1];if(typeof v!=='number'||!Number.isSafeInteger(v)||v<lo||v>hi)return json({ok:false,error:'invalid setting'},400,headers);p[k]=v}return json({ok:true,settings:await store.setSettings(p)},200,headers)}
if(a==='telegram_test'||a==='telegram_copy'){const chat=String(await store.getKV('telegram:chat_id')||'');const day=localDay(now,(await store.getSettings()).tz);if(a==='telegram_copy'&&await store.countAlerts(day,'copy')>=6)return json({ok:false,error:'Aaj copy limit poori ho gayi'},200,headers);const text=a==='telegram_test'?'Adarsh news test: Telegram chal raha hai.':`${htmlEscape(body.title||'Adarsh copy')}\n${htmlEscape(body.text||'')}`;const r=await telegram(fetcher,Deno.env.get('TELEGRAM_BOT_TOKEN')||'',chat,text);if(a==='telegram_copy')await logDelivery(store,null,'telegram','copy',r.ok,r.error||'',day);return json({ok:r.ok,sent:r.ok?splitTelegram(text).length:0,chunks:r.ok?splitTelegram(text).length:0,...(r.error?{error:r.error}:{})},200,headers)}
if(a==='fcm_test'){const sent=await sendFcm(store,fetcher,Deno.env.get('FCM_SERVICE_ACCOUNT')||'',{title:'Adarsh news test',points:['FCM chal raha hai'],tag:'WORLD',score:0,state_media:false},'test','OPEN_NEWS');return json({ok:true,sent},200,headers)}
if(a==='digest_now'){const d=await runDigest(store,fetcher,now,true);return json({ok:true,items:d.items},200,headers)}
if(a==='telegram_link'){const token=Deno.env.get('TELEGRAM_BOT_TOKEN')||'';if(!token)return json({ok:false,error:'Telegram configured nahi hai'},200,headers);const r=await fetcher(`https://api.telegram.org/bot${token}/getUpdates`);if(!r.ok)return json({ok:false,error:'Telegram updates nahi mile'},200,headers);const j:any=await r.json();const u=(j.result||[]).slice(-1)[0],chat=u?.message?.chat;if(!chat)return json({ok:false,error:'Pehle bot ko Telegram mein /start bhejo'},200,headers);await store.setKV('telegram:chat_id',String(chat.id));return json({ok:true,chat:String(chat.first_name||chat.title||chat.id)},200,headers)}
return json({ok:false,error:'Action samajh nahi aaya'},400,headers)}catch(e){return json({ok:false,error:safeFunctionError(e)},500,headers)}}
export function toItem(x:NewsItem){return {id:String(x.id),title:x.title,points:x.points,tag:x.tag,tags:x.tags,region:x.region,company:x.company,activity:x.activity,score:x.score,breaking:x.breaking,verified:x.verified,n_sources:x.n_sources,state_media:x.state_media,claim_tag:x.claim_tag,source:x.source,url:x.url,published_at:x.published_at,created_at:x.created_at,read:Boolean(x.read_at),saved:x.saved,kind:x.kind,upvotes:x.upvotes}}
