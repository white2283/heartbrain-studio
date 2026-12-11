import {mountConnections} from "./setup.js"
import {shape,palette,stacked,stackColors,gauge,bars,horizontal,radar,wave,pipeline,axes} from "./charts.js"
const $=s=>document.querySelector(s)
const view=$("#view"),tabs={live:["实时思维流","LIVE TRACE"],analytics:["仪表与统计","ANALYTICS"],library:["记忆与书房","MEMORY LIBRARY"],persona:["灵魂与人设","PERSONA STUDIO"],policy:["规则与限流","POLICY & LIMITS"],control:["群控与保险箱","CONTROL VAULT"]}
const types={private:"私聊",direct:"群点名",ambient:"群接话",care_spark:"牵挂问候",solo_curiosity:"独处阅读",group_vent:"委屈倾诉"}
const kinds={preference:"偏好",fact:"事实",episode:"经历",contrast_case:"细节"}
let desktop=null
const store={tab:"live",rows:[],trace:null,selected:null,filter:"全部",traceLimit:20,traceQuery:"",days:7,step:null,kind:"全部",keyword:"",scope:"",inspect:"step",stageIdx:null,botName:"伙伴",ownerTitle:"主人",masked:localStorage.getItem("mask")!=="off",stealth:localStorage.getItem("stealth")!=="off"}
const bName=()=>store.botName||"伙伴",oTitle=()=>store.ownerTitle||"主人"
function syncMeta(meta){if(meta&&meta.bot_name){store.botName=meta.bot_name;store.ownerTitle=meta.owner_title||"主人";prefs()}}
let frame=0,source,requestId=0,detailId=0,timer,toastTimer,analyticsAt=0,policyAt=0,analyticsDirty=false
const el=(tag,cls="",txt)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(txt!=null)n.textContent=txt;return n}
const wrap=(cls,...items)=>{const n=el("div",cls);n.append(...items.filter(x=>x!=null));return n}
const text=(v="")=>store.masked?String(v??"").replace(/\d{5,12}/g,s=>"***"+s.slice(-3)):String(v??"")
const idLabel=v=>store.masked?"***"+String(v).slice(-3):String(v)
const ms=v=>v==null?"—":v>=1000?(v/1000).toFixed(2)+" s":Math.round(v)+" ms"
const pct=v=>v==null?"—":Math.round(v*100)+"%"
const stamp=t=>new Intl.DateTimeFormat("zh-CN",{timeZone:"Asia/Shanghai",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false}).format(t*1000)
const empty=t=>el("p","empty",t)
const sub=t=>el("h3","",t)
const kv=(name,value)=>wrap("kv",el("span","muted",name),el("b","",value??"—"))
function btn(name,fn,cls=""){const b=el("button",cls,name);b.type="button";b.onclick=()=>Promise.resolve(fn()).catch(e=>toast(e.message));return b}
function card(name,...children){return wrap("glass",wrap("cardhead",el("h2","",name)),...children)}
function toast(msg){const n=$("#toast");n.textContent=msg;n.hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>n.hidden=true,3000)}
function prefs(){
  const a=store.stealth?[desktop?.brand||"Runtime Trace Studio","Pipeline Inspector"]:[bName()+"心脑手账","实时思维透视台"]
  $("#brand").textContent=a[0];$("#subbrand").textContent=a[1];document.title=a.join(" · ")
  $("#stealth").setAttribute("aria-pressed",store.stealth);$("#mask").setAttribute("aria-pressed",store.masked)
  $("#mark path").setAttribute("d",store.stealth?"m9 16 13-7 13 7-13 7z":"M8 18q1-11 13-3 12-8 15 3 0 6-15 14-13-7-13-14z")
}
$("#stealth").onclick=()=>{store.stealth=!store.stealth;localStorage.setItem("stealth",store.stealth?"on":"off");prefs()}
$("#mask").onclick=()=>{store.masked=!store.masked;localStorage.setItem("mask",store.masked?"on":"off");prefs();if(!$("#studio").hidden)load()}
prefs()
function loginScreen(){source?.close();source=null;clearInterval(timer);requestId++;detailId++;store.trace=null;store.rows=[];store.selected=null;view.replaceChildren();$("#tabs").hidden=$("#studio").hidden=$("#logout").hidden=$("#pause").hidden=true;$("#login").hidden=false}
async function api(path,method="GET",data){
  const res=await fetch("/api/desk/"+path,{method,headers:method==="GET"?{}:{"Content-Type":"application/json","X-Studio":"1"},body:data===undefined?undefined:JSON.stringify(data)})
  if(!res.ok){if(res.status===401&&!path.includes("login"))loginScreen();const err=await res.json().catch(()=>({}));throw Error(err.error||"请求失败 · HTTP "+res.status)}
  return res.json()
}
$(".login").onsubmit=async e=>{
 e.preventDefault();const f=e.target;
 try{const r=await fetch("/login",{method:"POST",headers:{"Content-Type":"application/json","X-Studio":"1"},body:JSON.stringify({password:f.password.value})});
 if(!r.ok)throw Error("登录失败 · HTTP "+r.status);
 f.password.value="";await enter()}catch(err){$("#loginError").textContent=err.message}
}
$("#togglePw").onclick=()=>{const inp=$(".login input[name=password]"),show=inp.classList.toggle("masked-pw")===false;$("#togglePw").textContent=show?"隐藏":"显示";$("#togglePw").setAttribute("aria-pressed",String(show));inp.focus()}
$("#logout").onclick=async()=>{try{await api("logout","POST");loginScreen()}catch(err){toast(err.message)}}
function openStudio(){
  $("#login").hidden=true;$("#studio").hidden=$("#tabs").hidden=$("#logout").hidden=$("#pause").hidden=false
  api("persona").then(d=>syncMeta(d?.profile)).catch(()=>{})
  source?.close();source=new EventSource("/api/desk/stream")
  source.onopen=()=>{$("#connection").textContent="实时连接";load().catch(e=>toast(e.message))}
  source.onerror=()=>{$("#connection").textContent="正在重连";api("traces").catch(()=>{})}
  source.onmessage=e=>{
    const p=JSON.parse(e.data)
    if(store.tab==="analytics" && ["delivered","skipped","hippocampus_done","resync"].includes(p.stage))analyticsDirty=true
    if(store.tab!=="live")return
    if(p.stage==="resync"){load().catch(err=>toast(err.message));return}
    if(p.stage==="turn_start"){
      const row={uid:p.uid,track:p.track,started:p.started,chat_key:p.chat_key,outcome:"running",elapsed_ms:0,input_preview:"",inner_preview:"",reply_preview:"",model:""}
      store.rows=[row,...store.rows.filter(r=>r.uid!==p.uid)].slice(0,240)
      if(!store.selected){detailId++;store.trace={...row,events:[]}}
    }
    const row=store.rows.find(r=>r.uid===p.uid)
    if(row&&p.stage!=="hippocampus_done")row.elapsed_ms=p.offset_ms
    if(row&&p.stage==="debounce"&&p.data?.fragments?.length)row.input_preview=p.data.fragments.join(" / ").slice(0,110)
    if(row&&p.stage==="recall_and_gate"&&!row.input_preview&&p.data?.inbound_text)row.input_preview=String(p.data.inbound_text).slice(0,110)
    if(row&&p.stage==="thought_decoded"){if(p.data?.inner_sense)row.inner_preview=String(p.data.inner_sense).slice(0,90);if(p.data?.model)row.model=p.data.model}
    if(row&&p.stage==="delivered"){row.outcome=p.data.delivery_status;if(p.data?.bubbles?.length)row.reply_preview=p.data.bubbles.join(" ").slice(0,110)}
    if(row&&p.stage==="skipped"){const rm={ambient_rest:"连聊闭麦休息",yield_quiet:"礼貌退让安静",peer_cooldown:"单人连回冷却",link_shield:"网址/卡片屏蔽",quiet_hours:"免打扰安静窗",daily_quota:"日额度已满",mention_only:"仅@模式"},rr=p.data?.reason||"skip";row.outcome="skipped";row.reply_preview="静默 ("+(rm[rr]||rr)+(p.data?.remaining_s?" · 剩 "+p.data.remaining_s+"s":"")+")"}
    if(store.trace?.uid===p.uid){
      const events=store.trace.events
      if(!events.some(x=>x.stage===p.stage&&x.offset_ms===p.offset_ms))events.push(p)
      if(row)Object.assign(store.trace,row)
    }
    if(store.step===null&&!frame)frame=requestAnimationFrame(()=>{frame=0;if(store.tab==="live"&&store.step===null)live()})
  }
  select(store.tab)
}
function select(t){clearInterval(timer);store.step=null;store.tab=t;$("#heading").textContent=tabs[t][0];$("#eyebrow").textContent=tabs[t][1]
  for(const b of $("#tabs").children)b.classList.toggle("active",b.dataset.tab===t)
  view.replaceChildren(empty("正在读取…"));load().catch(e=>toast(e.message))}
for(const b of $("#tabs").children)b.onclick=()=>select(b.dataset.tab)
async function load(){
  const v=++requestId,t=store.tab
  let data
  try{
    data=await api(t==="live"?"traces":t==="analytics"?"analytics?days="+store.days:t==="library"&&store.scope?"library?scope="+encodeURIComponent(store.scope):t)
  }catch(err){
    if(t==="library"&&store.scope){store.scope="";data=await api("library")}else throw err
  }
  if(v!==requestId)return
  if(data?.persona_meta)syncMeta(data.persona_meta)
  if(data?.profile?.bot_name)syncMeta(data.profile)
  if(t==="live"){store.rows=data;const id=store.selected||data[0]?.uid;if(id&&data.some(r=>r.uid===id)){if(store.step===null||store.trace?.uid!==id)await detail(id);else live()}else{store.selected=null;store.trace=null;live()}}
  if(t==="analytics"){analyticsAt=Date.now();statistics(data)}
  if(t==="library")library(data)
  if(t==="persona")personaView(data)
  if(t==="policy"){policyAt=Date.now();policyView(data)}
  if(t==="control")control(data)
}
async function detail(id){const ticket=++detailId,t=await api("traces/"+id);if(ticket===detailId&&store.tab==="live"){
  if(store.trace?.uid===id){for(const e of store.trace.events)if(!t.events.some(x=>x.stage===e.stage&&x.offset_ms===e.offset_ms))t.events.push(e);t.events.sort((a,b)=>a.offset_ms-b.offset_ms)}
  store.trace=t;live()}}
const stages=["感官入站与拆帧","记忆向量与门控","推理 · 视觉 · 工具","气泡整形与回执","海马体冷环结晶"]
const order={turn_start:0,debounce:0,media_storyboard:0,recall_and_gate:1,tool_step:2,thought_decoded:2,delivered:3,skipped:3,hippocampus_done:4}
const stageLabels={turn_start:"回合启动",debounce:"防抖聚拢",media_storyboard:"多模态拆帧",recall_and_gate:"记忆与门控",tool_step:"工具调用",thought_decoded:"推理解码",delivered:"气泡回执",skipped:"静默拦截",hippocampus_done:"海马体结晶"}
const skipReasons={"<skip/>":"相关性意图识别判定本条群消息与自己无关，主动输出 <skip/> 安静旁听，0 气泡出站",rate_limit_or_recall:"发送前复核发现原消息已撤回或触发频率保护，取消出站",recalled_or_filtered:"评估途中消息被撤回或被前置规则过滤，取消出站",empty_or_recalled:"防抖窗口内消息被撤回或内容为空，取消出站",ambient_rest:"本群连续自主插话已达上限，当前处于闭麦休息期（被 @、引用、戳一戳或直呼唤醒昵称可穿透唤醒）",yield_quiet:"群友刚才发话要求安静，当前处于礼貌退让期（被 @ 或直呼唤醒昵称可立即唤醒）",peer_cooldown:"该群友在滚窗时间内高频连回达上限，已触发防刷屏/防双 AI 静默冷却",link_shield:"未点名的群网址链接或分享卡片，按过滤规则默认静默跳过",quiet_hours:"当前处于免打扰安静窗时段，不主动旁听插话（被 @ 或点名仍正常回复）",daily_quota:"本群今日自主接话次数已达每日总额度上限，今日仅响应 @ 或点名",mention_only:"本群当前设为「仅 @ 回复」模式，未点名的群聊自动静默"}
function fold(title,body,open=false){if(!body)return null;const d=el("details","fold");d.open=open;const s=el("summary","",title),p=el("pre","codebox",text(body));d.append(s,p);return d}
function cleanPayload(obj){return JSON.stringify(obj,(k,v)=>k==="preview"&&typeof v==="string"?"[缩略图 base64 · "+v.length+" chars]":typeof v==="string"?text(v):v,2)}
function live(){
 const t=store.trace,all=t?.events||[],events=store.step===null?all:all.slice(0,store.step)
 const get=s=>events.find(e=>e.stage===s)?.data||{},deb=get("debounce"),gate=get("recall_and_gate"),thought=get("thought_decoded"),cold=get("hippocampus_done"),receipt=get("delivered"),media=get("media_storyboard")
 const latest=events.at(-1)?.stage,finished=events.some(e=>["delivered","skipped"].includes(e.stage)),skipped=events.some(e=>e.stage==="skipped")
 const isVent=t?.track==="group_vent"
 const isGroup=t?.track==="direct"||t?.track==="ambient",hits=gate.hits||[],tools=events.filter(e=>e.stage==="tool_step")
 const usage=cold.token_usage||thought.token_usage||(store.step===null?t?.token_usage:null)
 const states=stages.map((_,i)=>{const seen=events.some(e=>order[e.stage]===i);return seen?(i===3&&skipped?"skipped":!finished&&i===order[latest]?"running":"done"):finished?"skipped":"waiting"})
 if(t?.track==="private"&&receipt.delivery_status==="sent"&&!thought.model?.startsWith("local:")&&!cold.status)states[4]="running"
 const stageTimes=[deb.ms,gate.embed_ms,thought.elapsed_ms,receipt.ms,cold.ms]
 const voices=media.voices||[]
 const stageSubs=[
   isVent?(deb.count??"—")+" 条群情绪事件":t?(deb.count||1)+" 条消息"+(voices.length?" · "+voices.length+" 段语音":"")+(media.count?" · "+media.count+" 张图":!voices.length?" · 纯文本":""):"等待入站",
   isGroup?"滑窗 "+(gate.window??"—")+" 条 · "+(gate.hot?"热聊":"常态"):t?.track==="private"?"命中 "+hits.length+"/"+(gate.memory_total??hits.length)+" 记忆 · "+(gate.anchors||[]).length+" 锚点":gate.topic||gate.working_topic?.topic||"主动脉搏",
   thought.model?(thought.model.split("/").pop())+(tools.length?" · "+tools.length+" 工具":""):"等待推理",
   skipped?"静默拦截":receipt.bubbles?receipt.bubbles.length+" 气泡 · "+receipt.bubbles.join("").length+" 字":"等待投递",
   isVent?(cold.status==="working_updated"?"主人工作话题已更新":finished?"未写入工作话题":"等待投递回执"):states[4]==="done"?"结晶完成 · "+(cold.memory_ops||[]).length+" 记忆变更":states[4]==="running"?"后台整理中…":isGroup?"群隔离 · 印象 "+(gate.notes_pending??"—")+"/"+(gate.notes_threshold||24):"本轮跳过"
 ]
 const autoIdx=store.step!==null||!finished?Math.max(0,order[latest]??0):(store.stageIdx??0)
 const activeIdx=store.stageIdx!==null&&store.step===null?store.stageIdx:autoIdx
 const stageBtns=stages.map((s,i)=>{
   const b=el("button","stage "+states[i]+(store.inspect==="step"&&activeIdx===i?" selected":""))
   b.type="button"
   b.onclick=()=>{if(store.inspect==="step"&&activeIdx===i){store.inspect="off"}else{store.inspect="step";store.stageIdx=i};live()}
   b.append(wrap("stage-top",el("small","",String(i+1).padStart(2,"0")+" · "+states[i].toUpperCase()),el("small","",stageTimes[i]!=null?ms(stageTimes[i]):states[i]==="skipped"&&i===4?"隔离":"")),el("b","",isVent&&i===4?"小窗话题衔接":s),el("span","stage-sub",text(stageSubs[i])))
   return b
 })
 const renderStep=(i)=>{
   const head=(num,title,badgeText)=>wrap("micro-head",sub("STAGE "+String(num).padStart(2,"0")+" · "+title),el("span","badge",badgeText))
   if(i===0){
     if(isVent)return wrap("micro-block",head(1,"群聊情绪事件",states[0].toUpperCase()),
       kv("待倾诉事件",(deb.count??gate.pending_count??"—")+" 条"),
       ...(deb.fragments||[]).map(summary=>el("p","note",text(summary))))
     const frags=deb.fragments?.length?deb.fragments:gate.inbound_text?[gate.inbound_text]:[]
     const specs=(media.specs||[]).map((sp,idx)=>"#"+(idx+1)+" "+sp.mime+(sp.width?" · "+sp.width+"×"+sp.height+" px":"")+" · "+(sp.bytes/1024).toFixed(1)+" KB · "+(sp.animated?"动图关键帧故事板":"静态原图"))
     return wrap("micro-block",head(1,"感官入站与拆帧",states[0].toUpperCase()+" · "+(deb.ms!=null?ms(deb.ms):"即时")),
       wrap("micro-kvs",kv("对话轨道",t?types[t.track]:"—"),kv("会话对象",t?.chat_key?(isGroup?"群 ":"私聊 ")+idLabel(t.chat_key.split(":")[1]):"—"),
         kv("防抖聚拢窗口",deb.window_ms?deb.window_ms+" ms":"默认"),kv("实际防抖等待",ms(deb.ms)),kv("合并消息碎片",(deb.count??1)+" 条"),
         kv("多模态附图 / 语音",(media.count?media.count+" 张图":"0 图")+" · "+(voices.length?voices.length+" 段语音":"0 语音"))),
       sub("入站原话碎片"),...(frags.length?frags.map((f,idx)=>el("p","note",frags.length>1?"#"+(idx+1)+"  "+text(f):text(f))):[el("small","","（旧历史回合未存档入站碎片，新产生回合将完整记录每条原话）")]),
       ...(voices.length?[sub("SenseVoiceSmall 免费语音听写（"+voices.length+" 段）"),...voices.map((v,idx)=>el("p","note","#"+(idx+1)+" "+(v.mime||"audio")+" · "+((v.bytes||0)/1024).toFixed(1)+" KB"+(v.seconds!=null?" · 时长 "+v.seconds+"s":"")+" · 识别耗时 "+ms(v.ms)+"\n「"+text(v.text||"未听清具体话语")+"」"))]:[]),
       ...(specs.length?[sub("图像拆帧规格"),...specs.map(s=>el("small","",s))]:[]))
   }
   if(i===1){
     if(isVent)return wrap("micro-block",head(2,"倾诉动机与门控",states[1].toUpperCase()),
       kv("事件批次",(gate.pending_count??"—")+" 条"),kv("最新事件时间",gate.latest_event_at?stamp(gate.latest_event_at):"—"),
       gate.topic?el("p","note",text(gate.topic)):null)
     if(isGroup){
       const imps=gate.impressions||[],tail=gate.transcript_tail||[]
       return wrap("micro-block",head(2,"群聊滑窗与相关性门控",states[1].toUpperCase()),
         wrap("micro-kvs",kv("触发通道",t.track==="direct"?"被 @ / 引用 / 点名直答":"未点名 · 3s 防抖相关性意图识别"),
           kv("本群公开滑窗",(gate.window??"—")+" 条"),kv("热聊斗图窗口",(gate.hot?"热聊中（识图斗图已激活）":"常态")+(gate.since_bot_s!=null?" · 距上次发言 "+gate.since_bot_s+"s":"")),
           kv("自主连聊余量",gate.chain_max===0?"不限连聊":(gate.chain??0)+" / "+(gate.chain_max??4)),kv("群印象提炼进度",(gate.notes_pending??"—")+" / "+(gate.notes_threshold||24)+" 条")),
         sub("本轮注入的本群公开熟人印象"),...(imps.length?imps.map(x=>el("p","note",text(x.topic+"："+x.note))):[el("small","","当前暂无已提炼的群印象（群内满 24 条消息自动异步提炼）")]),
         tail.length?fold("展开查看送入模型的最近群聊上下文（"+tail.length+" 条）",tail.map(m=>(m.role==="assistant"?"["+bName()+"] ":"")+m.text).join("\n")):null)
     }
     if(t?.track&&t.track!=="private"){
       return wrap("micro-block",head(2,"主动心跳动机门控",states[1].toUpperCase()),
         wrap("micro-kvs",kv("脉搏类型",types[t.track]),kv("探索课题 / 挂念",text(gate.topic||gate.working_topic?.topic)||"—"),kv("公开检索词",text(gate.query)||"—")),
         gate.working_topic?.unfinished?.length?el("p","note","挂念未完事项："+text(gate.working_topic.unfinished.join("、"))):null)
     }
     const anchors=gate.anchor_details||((gate.anchors||[]).map(n=>({name:n})))
     const whispers=gate.whispers||(gate.felt_sense?[gate.felt_sense]:[])
     const htail=gate.history_tail||[]
     return wrap("micro-block",head(2,"记忆向量检索 · 人格锚点 · 耳语注入",states[1].toUpperCase()+(gate.embed_ms!=null?" · 向量 "+ms(gate.embed_ms):"")),
       wrap("micro-kvs",kv("长期记忆库规模",(gate.memory_total??hits.length)+" 条生效记忆"),kv("BGE 向量嵌入耗时",ms(gate.embed_ms)),
         kv("混合检索命中",hits.length+" 条"),kv("近期私聊滑窗",(gate.history_turns??"—")+" 条"),kv("选定推理档位",gate.effort||"low"),
         kv("上轮颜文字避重",gate.previous_faces?.length?gate.previous_faces.join(" "):"无")),
       sub("人格场景锚点 Top 3 命中打分"),
       ...(anchors.length?anchors.map((a,idx)=>wrap("item",wrap("between",el("b","","#"+(idx+1)+" "+a.name),el("span","badge",a.score!=null?"得分 "+a.score:"已激活")),
         a.matched?.length?el("small","","触发词："+text(a.matched.join("、"))):null,a.sample?el("small","","语气示范："+text(a.sample)):null)):[el("small","","本轮无锚点记录")]),
       sub("长期记忆召回打分明细"),
       ...(hits.length?hits.map(h=>wrap("item",wrap("between",el("b","","#"+h.id+" "+text(h.topic)),el("span","badge","综合 "+pct(h.score)+" · 余弦 "+(h.cos!=null?pct(h.cos):"—")+" · 词法 "+pct(h.lex))),el("p","compact",text(h.content)))):[el("small","","本轮未命中相关长期记忆")]),
       sub("本轮注入脑海的完整「内心耳语」清单（共 "+whispers.length+" 条）"),
       ...(whispers.length?whispers.map((w,idx)=>el("p","note",(idx+1)+". "+text(w))):[el("small","","本轮无额外耳语注入（旧回合仅记录心绪体感）")]),
       htail.length?fold("展开查看近期历史对话滑窗（最近 "+htail.length+" 条）",htail.map(m=>"["+(m.role==="user"?oTitle():bName())+"] "+m.text).join("\n")):null)
   }
   if(i===2){
     const vrelay=thought.vision_relay||[],calls=(usage?.calls||[]).filter(c=>c.purpose!=="hippocampus")
     return wrap("micro-block",head(3,"主脑推理 · 视觉副脑 · 工具链",states[2].toUpperCase()+(thought.elapsed_ms!=null?" · "+ms(thought.elapsed_ms):"")),
       wrap("micro-kvs",kv("请求模型 ID",thought.requested_model||thought.model||"—"),kv("上游实际回包模型",thought.model||"—"),
         kv("推理档位",thought.effort||"默认"),kv("组装消息块数",thought.message_blocks!=null?thought.message_blocks+" 块":"—"),
         kv("本轮开放工具",thought.tools_enabled?.length?thought.tools_enabled.join(", "):"无（纯对话）"),
         kv("网关首包等待 (TTFB)",ms(thought.gateway_wait_ms)),kv("模型推理总耗时",ms(thought.elapsed_ms)),kv("输出 Token",thought.output_tokens??"—")),
       ...(vrelay.length?[sub("Qwen3-VL 视觉副脑转述原文"),...vrelay.map(v=>el("p","note","【画面速记】"+text(v.summary)+"\n【细节与文字】"+text(v.detail||"无补充")))]:[]),
       ...(tools.length?[sub("工具调用步骤（"+tools.length+" 步）"),...tools.map(e=>wrap("item",wrap("between",el("b","","Step #"+(e.data.step||1)+" · "+e.data.tool),el("span","badge",(e.data.ok?"成功":"失败")+" · "+ms(e.data.ms))),el("small","",text([JSON.stringify(e.data.args||{}),e.data.source,e.data.items!=null?e.data.items+" 条结果":"",e.data.signed?"带思维签名":""].filter(Boolean).join(" · ")))))]:[]),
       sub("角色心绪与输出"),
       thought.image_summary?kv("识图摘要 <image_summary>",text(thought.image_summary)):null,
       el("p","note","<inner_sense> "+text(thought.inner_sense||"（本轮无内心速记）")),
       ...(calls.length?[sub("前台逐笔 API 调用与 Token 对账"),...calls.map(c=>wrap("between compact",el("span","",c.provider+" · "+c.requested_model+(c.model&&c.model!==c.requested_model?" → "+c.model:"")+" ("+(purposeNames[c.purpose]||c.purpose)+")"),el("b","","输入 "+number(c.prompt_tokens)+" (命中 "+number(c.cached_tokens)+") · 输出 "+number(c.completion_tokens)+" · "+ms(c.elapsed_ms))))]:[]),
       thought.system_prompt?fold("📄 展开查看本轮组装的完整 System Prompt 与用户指令原文","【SYSTEM PROMPT】\n"+thought.system_prompt+(thought.user_prompt?"\n\n【USER PROMPT】\n"+thought.user_prompt:"")):null,
       thought.visible_output?fold("展开查看本轮模型对外输出",thought.visible_output):null)
   }
   if(i===3){
     if(skipped){
       const sk=get("skipped"),r=sk.reason||"skipped"
       return wrap("micro-block",head(4,"静默拦截（未发送出站气泡）","SKIPPED"),
         el("p","note",sk.detail||skipReasons[r]||("本轮未发送回复，原因标识："+text(r))),
         sk.rule_gate?wrap("row",btn("前往【规则与限流】调整阈值或一键解除冷却 →",()=>select("policy"))):null,
         thought.visible_output?fold("查看本轮模型对外输出",thought.visible_output):null)
     }
     const sh=receipt.shaping
     return wrap("micro-block",head(4,"气泡清洗整形与 OneBot 投递回执",states[3].toUpperCase()+(receipt.ms!=null?" · "+ms(receipt.ms):"")),
       wrap("micro-kvs",kv("OneBot 投递状态",receipt.delivery_status||"—"),kv("QQ 回执消息数",(receipt.receipts??0)+" 条"),
         kv("投递往返耗时",ms(receipt.ms)),kv("气泡分段与字数",sh?sh.bubble_count+" 段 · 共 "+sh.total_chars+" 字":(receipt.bubbles?.length||0)+" 段"),
         kv("舞台括号动作清洗",sh?(sh.stripped_actions?"已拦截并剥离括号动作":"无括号动作（自然口语）"):"标准清洗"),
         kv("颜文字防复读校验",sh?("保留 "+(sh.faces_kept?.join(" ")||"无")+(sh.faces_avoided?.length?" · 避开上轮 "+sh.faces_avoided.join(" "):"")):"自动去重")),
       sub("最终出站气泡（逐条投递）"),
       ...((receipt.bubbles||[]).map((b,idx)=>el("p","bubble","#"+(idx+1)+"  "+text(b)))),
       sh?.raw_body?fold("对比气泡切分与清洗前的正文",sh.raw_body):null)
   }
   if(isVent){
     const updated=cold.status==="working_updated"
     return wrap("micro-block",head(5,"小窗话题衔接",states[4].toUpperCase()),
       updated?kv("已倾诉事件",String(cold.vented_count??"—")):null,
       updated?kv("主人工作话题",text(cold.working_topic?.topic||"")):el("p","note",finished?"本轮没有成功的倾诉回执，工作话题未更新。":"等待本轮投递回执。"),
       updated?el("small","","下一条主人私聊会沿用这个话题，经海马体整理本轮互动。"):null)
   }
   if(states[4]==="skipped"){
     const why=isGroup?"🛡️ 群聊与私聊隔离生效：群聊回合严禁进入私聊海马体（保护"+oTitle()+"的长期记忆与私聊话题，群社交脉冲通过独立账本进入主人心境）。\n📒 本群采用独立异步「群公开印象薄」：每累计满 "+(gate.notes_threshold||24)+" 条有效群消息自动提炼一次群友公开喜好（本轮时点累计："+(gate.notes_pending??"—")+" / "+(gate.notes_threshold||24)+" 条）。":
       (t?.track==="care_spark"||t?.track==="solo_curiosity")?"💌 主动心跳回合（"+types[t.track]+"）："+bName()+"单向发出的问候或读书分享不立即改写记忆，等"+oTitle()+"回复后在下一轮私聊进入海马体结晶。":
       "⚡ 本轮为本地规则响应或未产生可结晶上下文，无需后台海马体冷环整理。"
     return wrap("micro-block",head(5,"海马体冷环结晶 · 跳过原因说明","SKIPPED"),el("p","note",why))
   }
   if(states[4]==="running"){
     return wrap("micro-block",head(5,"海马体冷环结晶","RUNNING"),el("p","note","⏳ 前台气泡已送达！后台海马体正在异步提炼工作话题、OCC 情绪评价与长期记忆，完成后将自动推送到此面板…"))
   }
   const memOps=cold.memory_details||cold.memory_ops||[],hCalls=(usage?.calls||[]).filter(c=>c.purpose==="hippocampus")
   return wrap("micro-block",head(5,"海马体冷环结晶 · 记忆与心绪演化",states[4].toUpperCase()+(cold.ms!=null?" · "+ms(cold.ms):"")),
     wrap("micro-kvs",kv("冷环整理状态",cold.status||"—"),kv("后台整理耗时",ms(cold.ms)),
       kv("提炼工作话题",text(cold.working_topic?.topic)||"（日常闲聊 / 无特定挂念）"),
       kv("话题延续判定",cold.working_topic?(cold.working_topic.continues?"延续上一轮话题":"新话题 / 单轮互动"):"—"),
       kv("关系互动信号",cold.signal||"日常平稳"),kv("误读修复单",cold.repair_op?(cold.repair_op.action+" #"+cold.repair_op.target_id):"无")),
     cold.working_topic?.suggestion?el("p","note","已记录"+bName()+"给出的建议/承诺："+text(cold.working_topic.suggestion)):null,
     cold.working_topic?.unfinished?.length?el("p","note","已登记未完挂念（后续可触发主动关怀）："+text(cold.working_topic.unfinished.join("、"))):null,
     sub("五维心绪前后精确演化（Before → After · Δ）"),
     ...(cold.mood_after?axes.map(([k,n])=>{const b=cold.mood_before?.[k],a=cold.mood_after?.[k],d=cold.mood_delta?.[k];return kv(n,(b!=null?(b*100).toFixed(1)+"% → ":"")+(a!=null?(a*100).toFixed(1)+"%":"—")+(d!=null?"  ("+(d>=0?"+":"")+(d*100).toFixed(2)+"%)":""))}):[el("small","","暂无五维变化数据")]),
     sub("OCC 13 维情绪认知评价 (Appraisal)"),
     cold.appraisal?wrap("micro-kvs",...Object.entries(cold.appraisal).map(([k,v])=>kv(k,String(v)))):el("small","","本轮为平静日常互动（appraisal = null），心绪按半衰期自然舒缓回归稳态"),
     sub("长期记忆写入与更替（"+memOps.length+" 项）"),
     ...(memOps.length?memOps.map(op=>wrap("item",el("b","","#"+op.id+" "+(kinds[op.kind]||"记忆")+" · "+text(op.topic)+(op.supersedes?.length?"（更替旧记忆 #"+op.supersedes.join("、#")+"）":"")),op.content?el("p","compact",text(op.content)):null,op.quote?el("small","","原话依据：「"+text(op.quote)+"」"):null)):[el("small","","本轮无新增或改写的永久记忆（寒暄/临时状态不入永久库）")]),
     ...(hCalls.length?hCalls.map(c=>el("small","","海马体调用耗用："+c.provider+" · "+c.requested_model+" · 输入 "+number(c.prompt_tokens)+" (命中 "+number(c.cached_tokens)+") · 输出 "+number(c.completion_tokens)+" Token")):[]),
     cold.status?fold("展开查看海马体结构化结果 JSON",cleanPayload({working_topic:cold.working_topic,memory_ops:memOps,repair_op:cold.repair_op,appraisal:cold.appraisal,status:cold.status})):null)
 }
 const renderWaterfall=()=>{
   if(!events.length)return wrap("micro-block",empty("暂无事件脉冲"))
   const totalMs=Math.max(1,...events.map(e=>e.offset_ms||0))
   return wrap("micro-block",wrap("micro-head",sub("毫秒级底层神经脉冲瀑布流（共 "+events.length+" 帧）"),el("small","","点击任意帧展开原始载荷 JSON")),
     ...events.map((ev,idx)=>{
       const prev=idx?events[idx-1].offset_ms:0,cur=ev.offset_ms||0,span=Math.max(0,cur-prev)
       const left=Math.min(96,(prev/totalMs)*100),width=Math.max(2,Math.min(100-left,((cur-prev)/totalMs)*100))
       const bar=wrap("wf-track"),fill=el("div","wf-bar");fill.style.left=left+"%";fill.style.width=width+"%";bar.append(fill)
       return wrap("stack",wrap("wf-row",el("small","","+"+Math.round(cur)+" ms"),el("b","",(stageLabels[ev.stage]||ev.stage)),bar,el("small","",idx?"Δ "+ms(span):"起点")),
         Object.keys(ev.data||{}).length?fold("查看 "+ev.stage+" 原始载荷",cleanPayload(ev.data)):null)
     }))
 }
 const modeBar=wrap("chips",
   ...[ ["step","单步显微镜"],["all","五步全展开"],["waterfall","毫秒瀑布流"],["off","收起详情"] ].map(([k,label])=>btn(label,()=>{store.inspect=k;live()},store.inspect===k?"active":"")))
 const route=card("神经链路",wrap("stagegrid",...stageBtns),pipeline(states))
 route.querySelector(".cardhead").append(modeBar)
 if(t&&store.inspect!=="off"){
   const drawer=wrap("microscope")
   if(store.inspect==="step")drawer.append(renderStep(activeIdx))
   else if(store.inspect==="all")for(let i=0;i<5;i++)drawer.append(renderStep(i))
   else if(store.inspect==="waterfall")drawer.append(renderWaterfall())
   route.append(drawer)
 }
 const play=btn(store.step===null?"▷ 慢放重演":"结束回放",()=>{clearInterval(timer);if(store.step!==null){store.step=null;live();return}store.selected=t.uid;if(store.inspect==="off")store.inspect="step";store.step=1;live();timer=setInterval(()=>{if(store.step>=all.length){clearInterval(timer);store.step=null}else store.step++;live()},650)})
 play.disabled=!all.length
 route.append(wrap("between",el("small","",t?stamp(t.started)+" · "+types[t.track]+" · "+idLabel(t.chat_key.split(":")[1])+" · 点击上方 01～05 节点可切换分步解剖":"等待首个回合"),play))
 const times=[["防抖",deb.ms],["向量",gate.embed_ms],...tools.map(e=>[e.data.tool,e.data.ms]),["推理请求",thought.elapsed_ms],["送达",receipt.ms],["海马体",cold.ms]].filter(x=>x[1]!=null)
 const recall=card("记忆召回",el("small","","综合分 / 余弦 / 词法"),hits.length?horizontal(hits.map(h=>({label:"#"+h.id+" "+text(h.topic),values:[h.score,h.cos,h.lex],names:["综合","余弦","词法"]})),"%",1):empty("本轮暂无召回命中"),...hits.map(h=>el("small","",text(h.content))))
 const middle=card("潜台词与画面",sub("内心速记"),el("p","note",text(thought.inner_sense)||"暂无速记"),wrap("chips",...(gate.anchors||[]).map(x=>el("span","tag",x))),el("p","muted",text(gate.felt_sense)),
   gate.previous_faces?.length?kv("上轮颜文字",gate.previous_faces.join(" ")):null,gate.window!=null?kv("公开滑窗 / 热聊 / 连聊",gate.window+" 条 · "+(gate.hot?"热聊":"常态")+" · "+(gate.chain_max===0?"不限":gate.chain+"/"+(gate.chain_max??4))):null,
   thought.image_summary?el("p","note",text(thought.image_summary)):null)
 if(media.preview?.startsWith("data:image/jpeg;base64,")){const img=el("img","thumb");img.alt="本轮图像缩略分镜";img.src=media.preview;middle.append(img)}
 for(const e of tools)middle.append(wrap("item",sub(e.data.tool+" · "+ms(e.data.ms)),el("small","",text([Object.values(e.data.args||{}).join(" "),e.data.source,e.data.items!=null?e.data.items+" 条":"",e.data.signed?"带签名":"无签名"].filter(Boolean).join(" · ")))))
 if(gate.working_topic?.topic)middle.append(kv("牵挂话题",text(gate.working_topic.topic)))
 if(thought.reading)for(const k of ["topic","query","source","quote","self_note"])if(thought.reading[k])middle.append(el("p","note",text(thought.reading[k])))
 middle.append(sub("出站气泡"),...(skipped?[el("p","note",text(get("skipped").reason))]:receipt.bubbles?.map(b=>el("p","bubble",text(b)))||[empty("暂无回执")]))
 const measured=stages.filter((_,i)=>events.some(e=>order[e.stage]===i)).length
 const response=card("回应状态",gauge("采集阶段",measured/5,skipped?"静默":receipt.delivery_status|| (t?"进行中":"—"),null,measured+" / 5 阶段"),
   kv("网关首包",ms(thought.gateway_wait_ms)),kv("输出 token",thought.output_tokens),kv("已收回执",receipt.receipts))
 if(usage?.calls?.length){
   response.append(sub("本轮 Token"),kv("输入 / 缓存命中",number(usage.prompt_tokens)+" / "+number(usage.cached_tokens)),
      kv("输出 / 其中思考",number(usage.completion_tokens)+" / "+number(usage.reasoning_tokens)),kv("合计",number(usage.total_tokens)))
   for(const call of usage.calls.filter(x=>x.purpose==="vision_relay"))middle.append(el("span","badge","Qwen 视觉副脑 · "+ms(call.elapsed_ms)+" · "+number(call.total_tokens)+" Token"))
 }
 const coldCard=card("心绪与冷环",gate.psyche?wave([gate.psyche.mood,...(cold.mood_after?[cold.mood_after]:[])]):empty("本轮暂无私聊心绪采样"),
   kv("工作话题",text(cold.working_topic?.topic)||"—"),kv("修复",cold.status?cold.repair_op?.action||"无":"—"),
   ...((cold.memory_ops||[]).map(op=>el("p","note","#"+op.id+" "+text(op.topic)+(op.supersedes?.length?" · 更替 #"+op.supersedes.join("、#"):"")))))
 if(cold.status)coldCard.append(kv("结晶状态",cold.status),el("small","",axes.map(([k,n])=>n+" "+pct(cold.mood_delta?.[k])).join(" · ")),el("p","compact",cold.appraisal?Object.entries(cold.appraisal).map(([k,v])=>k+" "+v).join(" · "):"本轮无 OCC 评价"))
 const filters=$("#trace-filters").content.firstElementChild.cloneNode(true)
 for(const button of filters.querySelectorAll("[data-filter]")){
   const key=button.dataset.filter
   button.classList.toggle("active",store.filter===key)
   button.setAttribute("aria-pressed",String(store.filter===key))
   button.onclick=()=>{store.filter=key;live()}
 }
 const byCat=store.rows.filter(r=>store.filter==="全部"||store.filter===r.track||store.filter===(r.track==="private"?"私聊":["direct","ambient"].includes(r.track)?r.outcome==="skipped"?"群静默":"群开口":"主动心跳"))
 const searchInput=input("搜索发言人 / 对话内容 / 内心速记…");searchInput.value=store.traceQuery
 const listBox=wrap("trace-list"),countNote=el("small","")
 const renderHistoryRows=()=>{
   const q=store.traceQuery.trim()
   const matched=q?byCat.filter(r=>(text(r.input_preview||"")+" "+text(r.reply_preview||"")+" "+text(r.inner_preview||"")+" "+idLabel(r.chat_key.split(":")[1]||"")).includes(q)):byCat
   const shown=matched.slice(0,store.traceLimit)
   countNote.textContent="展示最近 "+shown.length+" 条（筛选命中 "+matched.length+" 条 · 库内共保留 "+store.rows.length+" / 240 条） · 点击任意一条即可在下方展开五步显微镜"
   if(!shown.length){listBox.replaceChildren(empty("暂无匹配的对话思考记录"));return}
   listBox.replaceChildren(...shown.map(r=>{
     const isGroupRow=r.chat_key.startsWith("group:"),target=(isGroupRow?"群 ":"私聊 ")+idLabel(r.chat_key.split(":")[1]||"")
     const rowBtn=el("button","trace-row"+(r.uid===t?.uid?" active":""));rowBtn.type="button"
     rowBtn.onclick=()=>{clearInterval(timer);store.step=null;store.selected=r.uid;detail(r.uid)}
     const statusTxt=r.outcome==="skipped"?"静默":r.outcome==="sent"?"已回复":r.outcome==="running"?"思考中…":r.outcome
     const inpTxt=text(r.input_preview||"（无文本摘要）"),repTxt=text(r.reply_preview||(r.outcome==="running"?"正在生成…":"—"))
     rowBtn.append(
       wrap("trace-meta",el("span","",stamp(r.started)+" · 【"+(types[r.track]||r.track)+"】 · "+target),el("span","",statusTxt+" · "+ms(r.elapsed_ms))),
       el("div","trace-line",inpTxt+"  →  "+repTxt),
       r.inner_preview?el("div","trace-inner","内心速记："+text(r.inner_preview)):null)
     return rowBtn
   }))
 }
 searchInput.oninput=()=>{store.traceQuery=searchInput.value;renderHistoryRows()}
 renderHistoryRows()
 const limitBtn=btn(store.traceLimit===20?"展开更多 (最多 240 条)":"收起为最近 20 条",()=>{store.traceLimit=store.traceLimit===20?240:20;live()})
 const followBtn=btn(store.selected?"回到自动跟随最新":"● 自动跟随最新",()=>{clearInterval(timer);store.step=null;store.selected=null;return load()},!store.selected?"active":"")
 const historyCard=card("最近对话思考记录",
   wrap("trace-bar",filters,searchInput,limitBtn,followBtn),
   listBox,countNote)
 const strip=wrap("timeline"),max=Math.max(1,...byCat.map(r=>r.elapsed_ms))
 for(const r of [...byCat].reverse()){
  const b=btn("",()=>{clearInterval(timer);store.step=null;store.selected=r.uid;return detail(r.uid)},r.uid===t?.uid?"active":"")
  b.dataset.tip=stamp(r.started)+" · "+types[r.track]+" · "+r.outcome+" · "+ms(r.elapsed_ms)+(r.input_preview?" · "+text(r.input_preview).slice(0,36):"");b.setAttribute("aria-label",b.dataset.tip)
  const s=shape("svg",{viewBox:"0 0 10 60"}),h=3+55*r.elapsed_ms/max
  s.append(shape("rect",{x:1,y:60-h,width:8,height:h,rx:2,fill:r.track==="private"?palette[0]:r.track==="direct"||r.track==="ambient"?(r.outcome==="skipped"?palette[3]:palette[1]):palette[2]}));b.append(s);strip.append(b)
 }
 const timeline=card("回合耗时脉冲轴（240 轮全景）",byCat.length?wrap("scroll",strip):empty("暂无匹配的回合"),el("small","",byCat.length+" / 240 轮 · 柱高代表该轮总耗时"))
 view.replaceChildren(wrap("stack",historyCard,route,wrap("columns",wrap("stack",recall,card("阶段耗时",times.length?horizontal(times.map(([label,v])=>({label,values:[v]}))," ms"):empty("暂无计时"))),middle,wrap("stack",response,coldCard)),timeline))
}

const number=n=>Number(n||0).toLocaleString("zh-CN")
const purposeNames={private_chat:"私聊",hippocampus:"海马体",group_direct:"群点名",group_ambient:"群相关性评估",group_notes:"群印象",proactive:"主动心跳",vision_relay:"视觉副脑",embedding:"向量嵌入",connection_test:"连接测试",asr:"语音转写"}
let stackMode="billing",compareMode="model"
function balancePanel(engine){
 const data=engine.balance
 const status=data?(data.is_available?"官方账户可用":"官方账户暂不可用"):engine.deepseek_configured?"已配置 · 待查询":"当前渠道未启用官方余额查询"
 const panel=wrap("stack",kv("官方余额",status))
 if(data)for(const info of data.balance_infos){
   const amounts=wrap("stack",kv(info.currency+" 可用余额",info.total_balance),el("small","","赠送 "+info.granted_balance+" · 充值 "+info.topped_up_balance))
   amounts.hidden=true
   const eye=btn("显示 "+info.currency+" 金额",()=>{amounts.hidden=!amounts.hidden;eye.textContent=amounts.hidden?"显示 "+info.currency+" 金额":"收起金额"})
   panel.append(eye,amounts)
 }
 if(engine.deepseek_configured)panel.append(btn("测试连通性并刷新余额",async()=>{await api("deepseek/balance","POST");await load()}))
 return panel
}
function tokenSection(t,engine){
 const zone=wrap("stack");zone.id="token-section"
 const gaugeCard=card("上下文缓存命中率",gauge("输入缓存命中率",t.cache_rate||0,pct(t.cache_rate),null,"命中 / 输入"),
   kv("周期 Token",number(t.total_tokens)),kv("今日 Token",number(t.today)),balancePanel(engine))
 if(t.unreported)gaugeCard.append(el("small","",number(t.unreported)+" 次调用未返回用量"))
 const graph=card("每日 Token 消耗")
 const billing=stackMode==="billing"
 const keys=billing?["uncached","cached","output"]:["private","cold","direct","ambient","proactive","media","other"]
 const names=billing?["输入未命中","输入缓存命中","输出含思考"]:["私聊","海马体","群接话与印象","群静默评估","主动心跳","多模态与向量","运维与其他"]
 const change=(k)=>{stackMode=k;zone.replaceWith(tokenSection(t,engine))}
 graph.querySelector(".cardhead").append(wrap("chips",btn("按计费结构",()=>change("billing"),billing?"active":""),btn("按业务模块",()=>change("modules"),billing?"":"active")))
 const legend=wrap("row");names.forEach((n,i)=>{const swatch=shape("svg",{width:10,height:10});swatch.append(shape("rect",{width:10,height:10,rx:2,fill:stackColors[i]}));legend.append(wrap("row compact",swatch,el("small","",n)))})
 graph.append(stacked(t.daily.map(r=>({day:r.day,...r[stackMode]})),keys,names),legend)
 const totals=new Map()
 for(const r of t.breakdown){
   const key=compareMode==="model"?r.requested_model:r.purpose
   const item=totals.get(key)||{calls:0,total:0,models:new Set()}
   item.calls+=r.calls;item.total+=r.total_tokens;item.models.add(r.model);totals.set(key,item)
 }
 const comp=card("Token 用量对比")
 const switchCmp=k=>{compareMode=k;zone.replaceWith(tokenSection(t,engine))}
 comp.querySelector(".cardhead").append(wrap("chips",btn("按模型",()=>switchCmp("model"),compareMode==="model"?"active":""),btn("按用途",()=>switchCmp("purpose"),compareMode==="purpose"?"active":"")))
 for(const [key,v] of [...totals].sort((a,b)=>b[1].total-a[1].total)){
   const ratio=t.total_tokens?v.total/t.total_tokens:0
   const svg=shape("svg",{viewBox:"0 0 500 7",preserveAspectRatio:"none",class:"tokenbar",role:"img","aria-label":key+" Token 占比"})
   svg.append(shape("rect",{width:500,height:7,rx:3,fill:"#e5edf5"}),shape("rect",{width:500*ratio,height:7,rx:3,fill:stackColors[0]}))
   svg.dataset.tip=[...v.models].join("、")+" · "+number(v.total)+" Token"
   comp.append(wrap("item",wrap("between",sub(purposeNames[key]||key),el("small","",v.calls+" 次 · "+number(v.total)+" · "+pct(ratio))),svg))
 }
 if(!totals.size)comp.append(empty("所选周期暂无调用记录"))
 zone.append(wrap("token-grid",gaugeCard,wrap("stack",graph,comp)))
 return zone
}
function statistics(d){
 const g=d.gauges,room=g.group,q=g.quotas,hr=d.hourly,cMax=room?.chain_max??4
 const groupGauge=card("群聊自主余量"),countdown=el("small")
 const drawQuota=()=>{const sec=Math.max(0,(room?.rest_seconds||0)-Math.floor((Date.now()-analyticsAt)/1000));const value=groupGauge.querySelector(".metric");if(value)value.textContent=sec?String(Math.floor(sec/60)).padStart(2,"0")+":"+String(sec%60).padStart(2,"0"):room?(cMax>0?Math.max(0,cMax-room.chain)+" / "+cMax:"不限"):"—";countdown.textContent=sec?"休息剩余 "+Math.floor(sec/60)+" 分 "+sec%60+" 秒":room?"最近 10 分钟已接话 "+room.last10+" 次":"尚无活跃群"}
 groupGauge.append(gauge("连聊余量",cMax>0?(room?.remaining||0)/cMax:(room?1:0),room?(cMax>0?room.remaining+" / "+cMax:"不限"):"—",null,"自主连聊"),countdown);drawQuota()
 const hRatio=q.heart_max>0?q.heart/q.heart_max:0,aRatio=q.ambient_max>0?q.ambient/q.ambient_max:0
 const gauges=wrap("gauges",card("亲密与信任",gauge("亲密度",g.relationship.closeness,pct(g.relationship.closeness),g.relationship.trust,"信任 "+pct(g.relationship.trust))),
 card("心绪稳态活力",gauge("稳态活力",g.vitality,pct(g.vitality),null,"愉悦 · 释然 · 牵挂")),groupGauge,card("今日主动配额",gauge("主动心跳",hRatio,q.heart+" / "+q.heart_max,aRatio,"群自主 "+q.ambient+" / "+q.ambient_max)))
 const four=["私聊","群点名","群自主","群静默"],days=wrap("chips",...[7,14,30].map(n=>btn("近 "+n+" 天",()=>{store.days=n;return load()},store.days===n?"active":"")))
 const qTxt=d.quiet?.enabled===false?"免打扰安静窗已关闭":"安静窗 "+(d.quiet?.start||"00:30")+"–"+(d.quiet?.end||"08:00")
 const charts=wrap("grid",card("每日对话与拦截",el("p","legend","钴蓝 私聊　松石 群点名　靛紫 群自主　浅灰 静默"),bars(d.daily.map(v=>({...v,label:v.day.slice(5)})),["private","direct","ambient","skipped"],four)),
 card("24 小时活跃度",el("p","legend","北京时间 · "+qTxt+" · 绿色标出峰值"),bars(hr.map((n,i)=>({label:String(i).padStart(2,"0"),n})),["n"],["来信"],{quiet:d.quiet?.enabled!==false})),
 card("响应耗时分布",wrap("row",el("span","badge","P50  "+ms(d.latency.p50)),el("span","badge","P90  "+ms(d.latency.p90))),bars(d.latency.bins.map((n,i)=>({n,label:["<2s","2–3.5s","3.5–5s",">5s"][i]})),["n"],["回合"])),
 card("能力调用",horizontal(Object.entries(d.capabilities).map(([k,n])=>({label:{vision:"多模态识图",voice:"免费语音听写",web:"联网检索",memory:"长期记忆命中",cold:"海马体结晶"}[k]||k,values:[n]}))," 次")),
 card("五维心理状态",Object.keys(d.psyche).length?radar(d.psyche):empty("尚无心理状态")),card("近期情感波动",d.trend.length?wave(d.trend.map(e=>e.levels),d.trend.map(e=>(e.source==="group"?"群聊":"私聊")+" · "+stamp(e.at))):empty("所选周期暂无情感事件"),el("small","","愉悦 / 亲近 / 好奇 / 释然 / 牵挂")))
 view.replaceChildren(wrap("stack",days,gauges,tokenSection(d.tokens,d.engine),charts))
 clearInterval(timer)
 let refreshing=false
 timer=setInterval(async()=>{
   drawQuota()
   const age=Date.now()-analyticsAt
   if(refreshing||age<(analyticsDirty?2000:10000))return
   refreshing=true;analyticsDirty=false
   try{await load()}catch(e){toast(e.message)}finally{refreshing=false}
 },1000)
}
function input(ph,type="text"){const n=el("input");n.placeholder=ph;n.setAttribute("aria-label",ph);n.type=type;return n}
async function act(path,method,data){await api(path,method,data);toast("已保存");await load()}
function form(fields,submit,fn){const f=el("form","row");const b=el("button","primary",submit);f.append(...fields,b);f.onsubmit=async e=>{e.preventDefault();b.disabled=true;try{await fn()}catch(err){toast(err.message)}finally{b.disabled=false}};return f}
function library(d){
 const curScope=d.scope||"",isOwner=d.is_owner!==false,scopes=d.scopes||[]
 const drawerBar=card("私聊记忆抽屉（按会话隔离）",
   wrap("between",
     wrap("chips",...scopes.map(s=>btn((s.owner?oTitle()+"专属":"好友 "+idLabel(s.id)+(!s.whitelisted?" · 已移出":""))+" ("+s.memories+")",()=>{store.scope=s.owner?"":s.key;return load()},(s.key===curScope||(s.owner&&!curScope))?"active":""))),
     btn("管理私聊好友白名单 →",()=>select("control"))),
   el("small","",scopes.length>1?"点击上方抽屉可随时切换查看或增删对应好友的独立私聊记忆；各抽屉仅显示本会话的长期记忆。":"当前仅开启"+oTitle()+"专属抽屉（其他人的私聊均静默拦截）；如需放行熟人私聊，点右侧『管理私聊好友白名单』即可添加。"))
 const search=input("搜索当前抽屉记忆"),add=input(isOwner?"记录一句"+oTitle()+"的偏好或事实":"为该好友手动登记一条记忆"),list=wrap("stack"),filters=wrap("chips"),counts=Object.keys(kinds).map(k=>({label:kinds[k],values:[d.memories.filter(m=>m.kind===k).length]}))
 search.value=store.keyword;add.required=true
 function refresh(){
  const rows=d.memories.filter(r=>(store.kind==="全部"||r.kind===store.kind)&&(r.topic+r.content).includes(store.keyword))
  filters.replaceChildren(...["全部",...Object.keys(kinds)].map(k=>btn(kinds[k]||k,()=>{store.kind=k;refresh()},k===store.kind?"active":"")))
  list.replaceChildren(...rows.map(r=>{const body=el("p","",text(r.content)),item=wrap("item",el("small","","#"+r.id+"　"+kinds[r.kind]),body)
    const edit=()=>{const field=el("textarea");field.value=store.masked?text(r.content):r.content
      if(field.value!==r.content){toast("请先关闭号码脱敏，再编辑含号码的记忆");return}
      item.replaceChildren(form([field],"保存",()=>act("memories/"+r.id,"PUT",{content:field.value,scope:curScope})),btn("取消",refresh));field.focus()}
    body.onclick=edit;item.append(wrap("row",btn("编辑",edit),btn("撤回",()=>act("memories/"+r.id+(curScope?"?scope="+encodeURIComponent(curScope):""),"DELETE"),"danger")));return item}))
  if(!rows.length)list.append(empty("当前抽屉暂无匹配记忆"))
 }
 search.oninput=()=>{store.keyword=search.value;refresh()};refresh()
 let rightCol
 if(isOwner){
   const bookTitle=input("读书卡标题"),bookBody=el("textarea");bookTitle.required=bookBody.required=true
   bookBody.placeholder="笔记正文";bookBody.setAttribute("aria-label","笔记正文")
   const bookForm=form([bookTitle,bookBody],"保存读书卡",()=>act("books","POST",{title:bookTitle.value,body:bookBody.value}))
   const logs=d.inquiries.map(r=>{const item=wrap("item",sub(text(r.topic)),el("small","",text(r.query)),el("p","",text(r.findings)),el("p","note",text(r.evidence)||"尚无原文摘录"))
    try{const u=new URL(r.source);if(["http:","https:"].includes(u.protocol)){const a=el("a","",text(u.hostname)+" ↗");a.href=u.href;a.target="_blank";a.rel="noopener noreferrer";item.append(a)}}catch{}return item})
   rightCol=wrap("stack",card("独处读书手账",bookForm,...(logs.length?logs:[empty("暂无阅读课题")])),card("伙伴手记",...(d.notes.length?d.notes.map(n=>wrap("item",sub(text(n.trait)),el("p","",text(n.content)),btn("删除",()=>act("self-notes/"+n.id,"DELETE")))):[empty("暂无记录")])))
 }else{
   const p=d.profile||{},rel=p.relationship||{},mood=p.mood||{},recent=p.recent||[]
   rightCol=wrap("stack",
     card("好友独立心绪与隔离档案",
       el("p","note","🛡️ 独立会话："+bName()+"对该好友仅以普通朋友身份互动（称呼“你”），不会读取"+oTitle()+"的记忆与小细节，也不开放管理指令与主动问候。"),
       kv("好友账号",idLabel(p.id||"")),kv("私聊白名单状态",p.whitelisted?"已放行（允许私聊）":"已移出白名单（后续私聊静默）"),
       kv("亲密度 / 信任度",pct(rel.closeness)+" / "+pct(rel.trust)),
       kv("最近聊到的话题",text(p.working_topic?.topic)||"暂无"),
       Object.keys(mood).length?radar(mood):empty("尚未产生五维情绪采样")),
     card("与该好友的近期私聊片段",
       ...(recent.length?recent.map(m=>el("p",m.role==="assistant"?"bubble":"note",(m.role==="assistant"?"["+bName()+"] ":"[好友] ")+text(m.text))):[empty("尚无私聊记录")])))
 }
 view.replaceChildren(wrap("stack",drawerBar,wrap("grid",card(isOwner?"长期记忆（"+oTitle()+"专属）":"长期记忆（好友 "+idLabel(d.profile?.id||"")+" 独立抽屉）",horizontal(counts," 条"),form([add],"新增记忆",()=>act("memories","POST",{content:add.value,scope:curScope})),wrap("item",search),filters,list),rightCol)))
}
function publicCard(p){
 return {nickname:p.bot_name,group_nickname:p.group_nickname,owner_title:p.owner_title,soul:p.soul,forbidden_self_pronoun:p.forbidden_self_pronoun,reading_interests:p.reading_interests,
         boundaries:{owner:p.owner_relation,friend:p.guest_relation,group:p.group_relation},anchors:p.anchors.map(a=>({name:a.name,scene:a.cues,user:a.user,avoid:a.stiff,say:a.good}))}
}
function studioCard(c){
 if(!c.boundaries||!Array.isArray(c.anchors)||!c.anchors.length||c.anchors.length>64)throw Error("人设卡字段不完整")
 return {bot_name:c.nickname,group_nickname:c.group_nickname||c.nickname,owner_title:c.owner_title,soul:c.soul,forbidden_self_pronoun:c.forbidden_self_pronoun||"",reading_interests:c.reading_interests||"",
         owner_relation:c.boundaries.owner,guest_relation:c.boundaries.friend,group_relation:c.boundaries.group,anchors:c.anchors.map(a=>({name:a.name||a.scene,cues:a.scene,user:a.user||a.scene,stiff:a.avoid,good:a.say}))}
}
function personaView(d){
 const prof=structuredClone(d.profile||{}),presets=d.presets||[]
 let anchors=Array.isArray(prof.anchors)?prof.anchors.map(a=>({...a})):[]
 let anchorSearch=""
 const mkText=(val,ph,max=20)=>{const n=input(ph);n.value=val||"";n.maxLength=max;return n}
 const mkArea=(val,ph,tall=false)=>{const n=el("textarea",tall?"tall-area":"");n.value=val||"";n.placeholder=ph;n.setAttribute("aria-label",ph);return n}
 const fName=mkText(prof.bot_name,"例如：伙伴 / 阿鱼 / 团子",40)
 const fNick=mkText(prof.group_nickname,"群内小名（可留空，如：小名）",40)
 const fOwner=mkText(prof.owner_title,"私聊对主人的称呼（如：主人 / 搭档 / 老大）",40)
 const fAvoid=mkText(prof.forbidden_self_pronoun,"群聊提醒少端架子的自称（可留空，如：本人）",16)
 const fRead=mkText(prof.reading_interests,"例如：海洋小动物、手工或美食",80)
 const syncBox=el("input");syncBox.type="checkbox";syncBox.checked=false
 const fSoul=mkArea(prof.soul,"核心性格与说话习惯，可用 {bot_name}、{owner_title}、{relation} 占位符",true)
 const fRelOwner=mkArea(prof.owner_relation,"与主人的私聊关系设定")
 const fRelGroup=mkArea(prof.group_relation,"在群聊中的身份与称呼设定")
 const fRelGuest=mkArea(prof.guest_relation,"与白名单好友的私聊关系设定")
 const previewPre=el("pre","codebox","")
 let previewMode="owner"
 const updatePreview=()=>{
  const bn=fName.value.trim()||"助手",gn=fNick.value.trim()||bn,ot=fOwner.value.trim()||"主人"
  const relRaw=previewMode==="owner"?fRelOwner.value:previewMode==="group"?fRelGroup.value:fRelGuest.value
  const rel=relRaw.replaceAll("{bot_name}",bn).replaceAll("{group_nickname}",gn).replaceAll("{owner_title}",ot)
  const base=fSoul.value.replaceAll("{bot_name}",bn).replaceAll("{group_nickname}",gn).replaceAll("{owner_title}",ot)
  const body=base.includes("{relation}")?base.replaceAll("{relation}",rel):(base.trim()+"\n"+rel.trim()).trim()
  const top3=anchors.slice(0,3).map(a=>"对方："+a.user+"\n生硬："+a.stiff+"\n自然："+(previewMode==="owner"?a.good:a.good.replaceAll(ot,"你"))).join("\n\n")
  previewPre.textContent="【"+(previewMode==="owner"?"主人私聊视角":previewMode==="group"?"群聊群友视角":"好友私聊视角")+"】\n"+body+(previewMode!=="group"&&top3?"\n\n【前3条示例锚点预览】\n"+top3:"")
 }
 for(const ctrl of [fName,fNick,fOwner,fAvoid,fRead,fSoul,fRelOwner,fRelGroup,fRelGuest])ctrl.addEventListener("input",()=>{if(ctrl===fName&&fName.value.trim()!==prof.bot_name)syncBox.checked=true;updatePreview()})
 const collect=()=>({
  bot_name:fName.value.trim(),
  group_nickname:fNick.value.trim(),
  owner_title:fOwner.value.trim(),
  forbidden_self_pronoun:fAvoid.value.trim(),
  reading_interests:fRead.value.trim(),
  soul:fSoul.value.trim(),
  owner_relation:fRelOwner.value.trim(),
  group_relation:fRelGroup.value.trim(),
  guest_relation:fRelGuest.value.trim(),
  anchors:anchors.map(a=>({name:a.name.trim(),cues:a.cues.trim(),user:a.user.trim(),stiff:a.stiff.trim(),good:a.good.trim()})),
  sync_wake_words:syncBox.checked,
 })
 const savePersona=async()=>{
  const payload=collect()
  const res=await api("persona","PUT",payload)
  syncMeta(res.profile)
  toast("灵魂人设已热更新并持久化生效")
  await load()
 }
 const loadIntoEditor=(pObj,autoSyncWake=true)=>{
  fName.value=pObj.bot_name||"";fNick.value=pObj.group_nickname||"";fOwner.value=pObj.owner_title||""
  fAvoid.value=pObj.forbidden_self_pronoun||"";fRead.value=pObj.reading_interests||""
  fSoul.value=pObj.soul||"";fRelOwner.value=pObj.owner_relation||"";fRelGroup.value=pObj.group_relation||"";fRelGuest.value=pObj.guest_relation||""
  if(Array.isArray(pObj.anchors)&&pObj.anchors.length)anchors=pObj.anchors.map(a=>({...a}))
  syncBox.checked=autoSyncWake
  renderAnchors();updatePreview()
 }
 const exportCard=()=>{
  const raw=collect();const data=publicCard(raw)
  const blob=new Blob([JSON.stringify(data,null,2)],{type:"application/json"})
  const url=URL.createObjectURL(blob),a=el("a");a.href=url;a.download=(data.nickname||"persona").replace(/[\\/:*?"<>|]/g,"_")+".persona.json";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
  toast("人设卡已导出下载")
 }
 const fileInp=el("input");fileInp.type="file";fileInp.accept=".json,application/json";fileInp.hidden=true
 fileInp.onchange=async()=>{
  const file=fileInp.files?.[0];if(!file)return
  try{
   if(file.size>131072)throw Error("人设卡超过大小限制");const obj=JSON.parse(await file.text())
   const src=obj.nickname?studioCard(obj):(obj.profile||obj)
   if(!src.bot_name||!src.soul)throw Error("不是有效的人设卡 JSON 文件")
   loadIntoEditor(src,true)
   toast("已导入「"+src.bot_name+"」到编辑器，确认无误后点击保存即可生效")
  }catch(err){toast(err.message||"人设卡解析失败")}
  fileInp.value=""
 }
 const anchorBox=wrap("anchor-scroll"),anchorCount=el("span","badge","")
 const searchAnchors=input("搜索场景名 / 触发词 / 示范台词…")
 const renderAnchors=()=>{
  const q=anchorSearch.trim()
  anchorCount.textContent="共 "+anchors.length+" / 64 条场景锚点"
  const rows=[]
  anchors.forEach((a,idx)=>{
   if(q&&!(a.name+" "+a.cues+" "+a.user+" "+a.good).includes(q))return
   const det=el("details","fold"),sumEl=el("summary","")
   const syncTitle=()=>{sumEl.textContent="#"+(idx+1)+" "+(a.name||"未命名")+"  ·  触发词："+(a.cues||"").slice(0,34)}
   syncTitle()
   const iN=mkText(a.name,"场景名称（如：招呼）",24),iC=mkText(a.cues,"空格分隔的触发词",300)
   const iU=mkText(a.user,"对方原话示例",240),iS=mkText(a.stiff,"生硬客服腔反例",240),iG=mkText(a.good,"自然角色正例",240)
   iN.oninput=()=>{a.name=iN.value;syncTitle();updatePreview()}
   iC.oninput=()=>{a.cues=iC.value;syncTitle()}
   iU.oninput=()=>{a.user=iU.value;updatePreview()}
   iS.oninput=()=>{a.stiff=iS.value;updatePreview()}
   iG.oninput=()=>{a.good=iG.value;updatePreview()}
   const delBtn=btn("删除此条锚点",()=>{if(anchors.length<=1){toast("至少需保留 1 条场景锚点");return}anchors.splice(idx,1);renderAnchors();updatePreview()},"danger")
   const mkLbl=(txt,node)=>{const l=el("label","",txt);l.append(node);return l}
   det.append(sumEl,wrap("anchor-edit",
     wrap("grid",mkLbl("场景名称",iN),mkLbl("触发关键词（空格分隔）",iC)),
     mkLbl("对方原话示例",iU),mkLbl("生硬反例（教模型避开客服腔）",iS),mkLbl("自然示范（教模型模仿口吻）",iG),
     wrap("row",delBtn)))
   rows.push(det)
  })
  if(!rows.length)rows.push(empty("没有匹配的场景锚点"))
  anchorBox.replaceChildren(...rows)
 }
 searchAnchors.oninput=()=>{anchorSearch=searchAnchors.value;renderAnchors()}
 const addAnchorBtn=btn("➕ 新增场景锚点",()=>{
  if(anchors.length>=64){toast("最多支持 64 条锚点");return}
  const ot=fOwner.value.trim()||"主人"
  anchors.unshift({name:"新场景",cues:"关键词1 关键词2",user:"对方说的一句话",stiff:"作为人工智能，我很乐意帮助你。",good:"好呀"+ot+"，交给我吧~ (｡･ω･｡)"})
  renderAnchors();updatePreview()
 })
 const batchReplaceBtn=btn("批量同步锚点中的名字与称呼",()=>{
  const bn=fName.value.trim()||"助手",ot=fOwner.value.trim()||"主人"
  anchors.forEach(a=>{
   a.user=a.user.replaceAll(prof.bot_name||"伙伴",bn)
   a.good=a.good.replaceAll(prof.owner_title||"主人",ot)
  })
  renderAnchors();updatePreview();toast("已将全部锚点示范中的称呼同步为「"+bn+" / "+ot+"」")
 })
 renderAnchors();updatePreview()
 const topCard=card("灵魂预设库与人设卡工坊",
   wrap("between",
     wrap("row",el("span","badge ok","当前生效灵魂："+prof.bot_name+"（私聊称呼："+prof.owner_title+"）"),el("small","","支持一键换魂、自定义人设提示词，或导出 .persona.json 人设卡发给朋友直接导入")),
     wrap("row",btn("📤 导出人设卡 JSON",exportCard),btn("📥 导入人设卡 JSON",()=>fileInp.click()),fileInp,btn("💾 保存并热更人设",savePersona,"primary"))),
   wrap("preset-grid",...presets.map(pr=>wrap("preset-card",
     wrap("between",el("b","",pr.label),el("span","badge",pr.profile.bot_name+" / "+pr.profile.owner_title)),
     el("small","",pr.summary),
     wrap("row",
       btn("载入编辑器微调",()=>{loadIntoEditor(pr.profile,true);toast("已载入「"+pr.label+"」，可继续微调后点保存")}),
       btn("一键切换生效",async()=>{const r=await api("persona/preset","POST",{preset:pr.id,sync_wake_words:true});syncMeta(r.profile);toast("已切换为「"+pr.label+"」并同步唤醒词");await load()}))))))
 const mkPField=(title,ctrl,desc)=>wrap("p-field",wrap("p-head",el("b","",title)),ctrl,desc?el("small","",desc):null)
 const wakeLabel=el("label","p-check");wakeLabel.append(syncBox,wrap("",el("b","","保存时同步更新群强唤醒词"),el("small","","自动把上方机器人主名称与群昵称写入【规则与限流】的免 @ 强唤醒词表")))
 const previewFold=el("details","fold");previewFold.append(el("summary","","👁️ 展开实时预览组装后的 System Prompt"),
   wrap("chips",...[["owner","主人私聊视角"],["group","群聊视角"],["guest","好友私聊视角"]].map(([m,lbl])=>btn(lbl,()=>{previewMode=m;updatePreview()}))),previewPre)
 const leftCard=card("一、身份标识与核心灵魂提示词",
   wrap("grid",
     mkPField("机器人主名称",fName,"在私聊与群聊中的正式名字（如：伙伴、阿鱼、团子）"),
     mkPField("群内小名 / 昵称",fNick,"群名片小名（可留空）"),
     mkPField("对主人的私聊专属称呼",fOwner,"仅在主人私聊中使用；群聊与好友私聊会自动拦截替换为“你”防串味"),
     mkPField("群聊防端架子提示自称",fAvoid,"提示模型在群里别句句重复端着的自称（如：本人、本喵；没有可留空）")),
   mkPField("独处主动阅读兴趣方向",fRead,"决定她独处查资料给你发读书手账时优先挑哪些领域的题材"),
   wakeLabel,
   mkPField("核心灵魂设定 (SOUL)",fSoul,"支持 {bot_name}、{owner_title}、{relation} 动态占位符；不写占位符也会自动拼接关系设定"),
   mkPField("主人私聊关系 (OWNER)",fRelOwner,"决定面对唯一主人时的亲昵度与相处模式"),
   mkPField("群聊群友关系 (GROUP)",fRelGroup,"决定在活跃群里的社交边界与说话分寸"),
   mkPField("白名单好友私聊关系 (GUEST)",fRelGuest,"决定面对私聊白名单好友时的普通朋友语气"),
   previewFold,
   wrap("row",btn("💾 保存身份与灵魂设定",savePersona,"primary")))
 const rightCard=card("二、场景语气锚点工坊（Top 3 按需注入 · 0 额外负担）",
   el("p","note","💡 每轮对话仅按语义检索挑出最贴合的 3 条锚点注入上下文，教模型对比「生硬客服反例 vs 角色自然正例」；扩充或修改锚点不会增加日常 Token 开销。"),
   wrap("between",wrap("row",addAnchorBtn,batchReplaceBtn),anchorCount),
   wrap("p-input",searchAnchors),
   anchorBox,
   wrap("row",btn("💾 保存全部锚点与人设",savePersona,"primary")))
 view.replaceChildren(wrap("stack",topCard,wrap("grid",leftCard,rightCard)))
}
function fmtSec(n){
 const v=Number(n||0);if(v<=0)return "已关闭 (0)"
 if(v>=3600){const h=Math.floor(v/3600),m=Math.floor((v%3600)/60);return h+" 小时"+(m?" "+m+" 分":"")}
 if(v>=60){const m=Math.floor(v/60),s=v%60;return m+" 分"+(s?" "+s+" 秒":"")}
 return v+" 秒"
}
function fmtClock(sec){const s=Math.max(0,sec);return String(Math.floor(s/60)).padStart(2,"0")+":"+String(s%60).padStart(2,"0")}
function policyView(d){
 const vals=d.values||{},defs=d.defaults||{},cds=d.cooldowns||{groups:[],actors:[]}
 const getters={}
 const sameVal=(a,b)=>Array.isArray(a)&&Array.isArray(b)?a.join("|")===b.join("|"):a===b
 function numField(key,title,unit,min,max,desc,formatter=null,presets=null){
  const cur=vals[key]??defs[key],def=defs[key]
  const inp=el("input");inp.type="number";inp.min=String(min);inp.max=String(max);inp.step="1";inp.value=String(cur);inp.setAttribute("aria-label",title)
  const hintEl=el("small","muted",""),tagEl=el("span","badge"+(sameVal(cur,def)?"":" warn"),sameVal(cur,def)?"默认 "+def:"已自定义 · 默认 "+def)
  const sync=()=>{const v=Number(inp.value);hintEl.textContent=(formatter?formatter(v)+" · ":"")+"范围 "+min+"～"+max+" "+unit;const mod=!sameVal(v,def);tagEl.className="badge"+(mod?" warn":"");tagEl.textContent=mod?"已自定义 · 默认 "+def:"默认 "+def}
  inp.oninput=sync;sync()
  getters[key]=()=>Number(inp.value)
  const row=wrap("p-input",inp,el("span","muted",unit))
  if(presets)row.append(wrap("chips",...presets.map(([lbl,pv])=>btn(lbl,()=>{inp.value=String(pv);sync()}))))
  return wrap("p-field",wrap("p-head",el("b","",title),tagEl),row,hintEl,desc?el("small","",desc):null)
 }
 function boolField(key,title,desc){
  const cur=Boolean(vals[key]??defs[key]),def=Boolean(defs[key])
  const box=el("input");box.type="checkbox";box.checked=cur
  getters[key]=()=>box.checked
  const lb=el("label","p-check");lb.append(box,wrap("",el("b","",title+(cur!==def?"（已修改）":"")),el("small","",desc)))
  return lb
 }
 function wordsField(key,title,desc){
  const cur=(vals[key]||defs[key]||[]).join("，"),def=(defs[key]||[]).join("，")
  const inp=input("使用逗号分隔多个唤醒昵称");inp.value=cur;inp.setAttribute("aria-label",title)
  getters[key]=()=>inp.value
  return wrap("p-field",wrap("p-head",el("b","",title),el("span","badge","默认："+def)),wrap("p-input",inp),el("small","",desc))
 }
 function timeRangeField(){
  const sInp=el("input"),eInp=el("input");sInp.type=eInp.type="time"
  sInp.value=vals.quiet_start||defs.quiet_start||"00:30";eInp.value=vals.quiet_end||defs.quiet_end||"08:00"
  sInp.setAttribute("aria-label","免打扰开始时间");eInp.setAttribute("aria-label","免打扰结束时间")
  getters.quiet_start=()=>sInp.value;getters.quiet_end=()=>eInp.value
  return wrap("p-field",wrap("p-head",el("b","","免打扰起止时段（北京时间 · 支持跨零点）"),el("span","badge","默认 00:30 – 08:00")),
    wrap("p-input",sInp,el("span","muted","至"),eInp),el("small","","例如 00:30 至 08:00，或跨午夜 23:30 至 07:30；期间被 @ 或私聊找她仍会正常回复。"))
 }
 const saveKeys=async(keys)=>{
  const payload={}
  for(const k of keys)payload[k]=getters[k]()
  await api("policy","PUT",payload)
  toast("规则已热更新并持久化生效")
  await load()
 }
 const saveAll=()=>saveKeys(Object.keys(getters))
 const cdList=wrap("stack")
 const modeNames={active:"正常活跃",mention_only:"仅 @ 回复",paused:"已暂停回复"}
 const renderCooldowns=()=>{
  const elapsedS=Math.floor((Date.now()-policyAt)/1000)
  const items=[]
  for(const g of (cds.groups||[])){
   const amb=Math.max(0,(g.ambient_rest_s||0)-elapsedS),yld=Math.max(0,(g.yield_s||0)-elapsedS),hot=amb>0||yld>0
   const stat=amb>0?"🟠 连聊闭麦休息中 · 剩余 "+fmtClock(amb):yld>0?"🟠 礼貌退让安静中 · 剩余 "+fmtClock(yld):"🟢 旁听畅通"
   const meta="连聊进度 "+(g.chain_max>0?g.chain+" / "+g.chain_max:g.chain+"（不限）")+" · 今日自主 "+g.today_ambient+" / "+g.daily_limit
   items.push(wrap("cd-item"+(hot?" hot":""),
     wrap("stack",wrap("row",el("b","","群 "+idLabel(g.id)),el("span","badge",modeNames[g.mode]||g.mode),el("span","badge "+(hot?"warn":"ok"),stat)),el("small","",meta)),
     (hot||g.chain>0)?btn(hot?"立即解除本群冷却":"清零连聊计数",async()=>{await api("policy/cooldown","POST",{scope:"group",group_id:g.id});toast("已解除群冷却");await load()}):null))
  }
  for(const a of (cds.actors||[])){
   const rem=Math.max(0,(a.mute_remaining_s||0)-elapsedS)
   if(rem<=0&&(a.recent_replies||0)<=0)continue
   const label=text(a.speaker||"群友")+"（"+idLabel(a.actor_id)+" · 群 "+idLabel(a.group_id)+"）"
   const stat=rem>0?"🟠 高频静默保护中 · 剩余 "+fmtClock(rem):"滚窗已连回 "+a.recent_replies+" / "+(a.streak_max||"∞")+" 次"
   items.push(wrap("cd-item"+(rem>0?" hot":""),
     wrap("stack",wrap("row",el("b","",label),el("span","badge "+(rem>0?"warn":""),stat))),
     btn(rem>0?"立即解封该群友":"清零连回计数",async()=>{await api("policy/cooldown","POST",{scope:"actor",group_id:a.group_id,actor_id:a.actor_id});toast("已解除该群友冷却");await load()})))
  }
  if(!items.length)items.push(el("p","note","✅ 当前没有任何群或群友处于限流冷却状态，全链路畅通。"))
  cdList.replaceChildren(...items)
 }
 renderCooldowns()
 let resetArmed=false
 const resetBtn=btn("恢复全部默认",async()=>{
  if(!resetArmed){resetArmed=true;resetBtn.textContent="再次点击确认恢复默认";setTimeout(()=>{if(resetArmed){resetArmed=false;resetBtn.textContent="恢复全部默认"}},4000);return}
  await api("policy/reset","POST");toast("已恢复全部默认策略");await load()
 })
 const monitorCard=card("实时熔断与冷却监控台",
   wrap("between",
     wrap("row",el("span","badge "+(d.quiet_active?"warn":"ok"),d.quiet_active?"🌙 免打扰安静窗当前生效中":"☀️ 当前处于正常活跃时段"),el("small","","所有参数修改免重启即时生效，自动写入数据库快照")),
     wrap("row",btn("⚡ 一键解除全部冷却",async()=>{await api("policy/cooldown","POST",{scope:"all"});toast("已清空全部群与群友冷却计时");await load()}),resetBtn,btn("💾 保存全部修改",saveAll,"primary"))),
   cdList)
 const k1=["max_ambient_chain","ambient_rest_s","ambient_daily_limit","ambient_cooldown_s","ambient_wait_ms","group_notes_every"]
 const c1Card=card("一、群旁听与连聊休息限制",
   numField("max_ambient_chain","连续自主接话上限","句",0,50,"5 分钟内连续旁听插话满该句数即进入闭麦休息；设为 0 则不开启连聊休息。",v=>v===0?"不触发连聊休息":"满 "+v+" 句后休息",[["不限(0)",0],["4句(默认)",4],["8句",8],["15句",15]]),
   numField("ambient_rest_s","连聊满额后闭麦休息时长","秒",0,7200,"闭麦休息期间仅暂停主动插嘴，被 @、引用、戳一戳或直呼唤醒昵称仍会立即回复。",fmtSec,[["不休息",0],["3分钟",180],["5分钟",300],["10分钟(默认)",600]]),
   numField("ambient_daily_limit","单群每日自主接话总额度","句",0,2000,"每个白名单群每天最多主动旁听插话多少句（不影响被 @ 和点名回复）。",null,[["50句",50],["100句(默认)",100],["300句",300]]),
   numField("ambient_cooldown_s","两次自主接话最短间隔","秒",0,600,"防止群里刷屏或别的机器人连发语音时秒连插话。",fmtSec,[["8秒",8],["20秒(默认)",20],["45秒",45]]),
   numField("ambient_wait_ms","群旁听防抖观察窗口","毫秒",300,30000,"群友发言后等待多长时间无人继续打断，才开始评估是否接话。",v=>(v/1000).toFixed(1)+" 秒"),
   numField("group_notes_every","群公开印象自动提炼间隔","条",0,200,"每累计多少条群消息后台自动提炼一次群友公开喜好；设为 0 暂停自动提炼。"),
   wrap("row",btn("保存群旁听规则",()=>saveKeys(k1),"primary")))
 const k2=["max_peer_streak","peer_window_s","peer_cooldown_s","direct_per_min_room","direct_per_min_actor"]
 const c2Card=card("二、单群友与防双 AI 刷屏熔断",
   el("p","note","🛡️ "+oTitle()+"本人账号永远豁免以下所有单人频率限制；此组规则专防群内其他 AI 机器人或群友拉着"+bName()+"无限刷屏。"),
   numField("max_peer_streak","滚窗内连回同一群友上限","次",0,50,"在下方统计时间窗内累计回复同一非主人群友达该次数即临时静默对方；设为 0 关闭此熔断。",v=>v===0?"已关闭单人连回限制":"满 "+v+" 次触发静默",[["不限(0)",0],["5次(默认)",5],["10次",10]]),
   numField("peer_window_s","单群友连回统计时间窗","秒",30,3600,"滚动统计时长，不受旁人中途插话影响。",fmtSec,[["3分钟",180],["5分钟(默认)",300],["10分钟",600]]),
   numField("peer_cooldown_s","触发后对该群友静默时长","秒",0,7200,"静默期间不响应此人的群消息（不影响群内其他人）。",fmtSec,[["3分钟",180],["10分钟(默认)",600],["30分钟",1800]]),
   numField("direct_per_min_room","单群每分钟点名洪峰上限","次",1,120,"整群 60 秒内最多处理多少次被 @ / 点名请求。"),
   numField("direct_per_min_actor","单群友每分钟点名上限","次",1,60,"同一非主人群友 60 秒内最多点名唤醒几次。"),
   wrap("row",btn("保存防刷屏熔断规则",()=>saveKeys(k2),"primary")))
 const k3=["wake_words","ambiguous_wake_words","rival_speaker_keywords","smart_rival_wake_guard","skip_group_links","link_caption_skip_s","sticker_banter_s","yield_seconds"]
 const c3Card=card("三、唤醒词与群聊过滤规则",
   wordsField("wake_words","强唤醒昵称词表（免 @ 直呼即应）","群聊消息或语音包含任意一词即视为直接点名"+bName()+"，可直接穿透闭麦休息期。"),
   wordsField("ambiguous_wake_words","易重名唤醒词","配置群内可能与其他对象重名的词，默认留空。"),
   wordsField("rival_speaker_keywords","重名对象昵称关键词","近期群消息中出现对应昵称时，按重名规则判断是否回应。"),
   boolField("smart_rival_wake_guard","启用重名唤醒保护","同时命中配置的易重名唤醒词和近期发言者昵称时，忽略含糊点名。"),
   boolField("skip_group_links","默认屏蔽未点名的群网址链接与分享卡片","开启后，群友随手转发的外部链接与小程序卡片在未 @ "+bName()+"时自动零消耗跳过。"),
   numField("link_caption_skip_s","发链接后同人附言连带静默时长","秒",0,120,"群友先甩链接、紧接着补一句“快看这个”时一并静默的窗口秒数。",fmtSec),
   numField("sticker_banter_s","发言后热聊斗图识图持续时间","秒",0,1800,bName()+"在群里发言后多少秒内，群友发纯表情包也会自动看图接梗。",fmtSec),
   numField("yield_seconds","被喊“先安静/别插嘴”礼貌退让时长","秒",0,3600,"群友嫌吵时自动退让安静的时长（期间 @ 或点名可随时重新叫醒）。",fmtSec),
   wrap("row",btn("保存唤醒与过滤规则",()=>saveKeys(k3),"primary")))
 const k4=["quiet_hours_enabled","quiet_start","quiet_end","heart_daily_limit","heart_cooldown_s","heart_quiet_after_chat_s","debounce_ms"]
 const c4Card=card("四、深夜免打扰与私聊主动关怀",
   boolField("quiet_hours_enabled","启用深夜免打扰安静窗","开启后，群内主动接话和向"+oTitle()+"发出的主动问候、读书分享、委屈倾诉都遵守这个时段。"),
   timeRangeField(),
   numField("heart_daily_limit","每日私聊主动问候/读书分享上限","次",0,10,"每天最多主动私聊找"+oTitle()+"几次。设为 0 时关闭主动问候和读书分享。",null,[["关闭(0)",0],["2次(默认)",2],["4次",4]]),
   numField("heart_cooldown_s","两次私聊主动分享最短间隔","秒",300,86400,"两次主动关怀或独处读书分享之间至少相隔多久。",fmtSec,[["2小时",7200],["4小时(默认)",14400],["6小时",21600]]),
   numField("heart_quiet_after_chat_s","私聊结束后留白安静时长","秒",60,43200,"刚和"+oTitle()+"聊完天后的留白期，避免刚聊完又发主动消息。",fmtSec,[["30分钟",1800],["1小时(默认)",3600],["2小时",7200]]),
   numField("debounce_ms","连发消息合并防抖等待","毫秒",5,15000,oTitle()+"分多行连续打字时，等待多少毫秒聚拢成同一轮再回复（同时作用于私聊与群点名）。",v=>(v/1000).toFixed(2)+" 秒",[["1.0秒",1000],["1.8秒(默认)",1800],["3.0秒",3000]]),
   wrap("row",btn("保存作息与关怀规则",()=>saveKeys(k4),"primary")))
 const ventKeys=["group_vent_enabled","group_vent_daily_limit","group_vent_cooldown_s","vent_ignore_threshold","ignore_msg_window"]
 const ventCard=card("群聊情绪与小窗倾诉",
   boolField("group_vent_enabled","群聊委屈私聊倾诉开关","群里受了委屈时，允许向"+oTitle()+"发一条简短私聊。"),
   numField("group_vent_daily_limit","每日委屈倾诉上限（次）","次",0,10,"设为 0 可暂停主动倾诉。"),
   numField("group_vent_cooldown_s","委屈倾诉最小间隔（秒）","秒",600,86400,"上一条倾诉须先收到"+oTitle()+"回复。",fmtSec),
   numField("vent_ignore_threshold","触发倾诉的连续冷场次数","次",1,10,"在最近 12 小时内累计待处理的冷场事件。"),
   numField("ignore_msg_window","判定插话冷场的群消息条数","条",3,30,"主动插话后按未回应的群消息数记录冷场。"),
   wrap("row",btn("保存倾诉规则",()=>saveKeys(ventKeys),"primary")))
 view.replaceChildren(wrap("stack",monitorCard,wrap("grid",c1Card,c2Card,c3Card,c4Card,ventCard)))
 clearInterval(timer);timer=setInterval(()=>{renderCooldowns();if(Date.now()-policyAt>30000)load().catch(()=>{})},1000)
}
function control(d){
 function addId(name,title){const field=input(title);field.inputMode="numeric";field.pattern="[1-9][0-9]{0,19}";field.required=true;return form([field],"添加",()=>act(name,"POST",{id:field.value}))}
 const modeLabels={active:"正常活跃",mention_only:"仅 @ 回复",paused:"已暂停回复"}
 const groups=d.groups.map(g=>{const mode=g.mode||"active",progress=el("progress");progress.value=g.today+g.direct;progress.max=Math.max(1,g.inbound,g.today+g.direct)
   const switcher=wrap("chips",...[["active","正常活跃"],["mention_only","仅 @ 回复"],["paused","暂停回复"]].map(([m,label])=>btn(label,()=>act("groups/"+encodeURIComponent(g.id),"PUT",{mode:m}),mode===m?"active":"")))
   return wrap("item",wrap("between",wrap("row",sub("群 "+idLabel(g.id)),el("span","badge",modeLabels[mode]||mode)),btn("移出",()=>act("groups/"+encodeURIComponent(g.id),"DELETE"))),switcher,kv("今日点名 / 自主 / 收到",g.direct+" / "+g.today+" / "+g.inbound),progress,
 ...g.notes.map(n=>wrap("item",el("p","",text(n.topic)+" · "+text(n.note)),btn("删除印象",()=>act("group-notes/"+n.id,"DELETE")))))})
 const friends=(d.friends||[]).map(f=>wrap("item",wrap("between",sub("好友 "+idLabel(f.id)),wrap("row",btn("查看记忆",()=>{store.scope=f.key;select("library")}),btn("移出",()=>act("friends/"+encodeURIComponent(f.id),"DELETE")))),kv("独立记忆 / 累计来信",f.memories+" 条 / "+f.messages+" 句")))
 const friendCard=card("私聊好友白名单（独立记忆抽屉）",addId("friends","好友 QQ 号"),...(friends.length?friends:[el("small","","当前为空（仅响应"+oTitle()+"一人私聊）；添加好友后将自动建立对应的独立记忆抽屉，也可在 QQ 发 /friend add <QQ号>")]))
 const engine=d.engine
 const desktopBody=wrap("desktop-connections")
 const engineCard=card("OneBot 与模型连接配置",kv("活跃渠道",engine.provider),kv("当前模型",d.model),kv("识图路径",({native:"主模型原生识图",relay:"视觉副脑接力",text:"纯文本"})[engine.vision]||"—"),balancePanel(engine),desktopBody)
 engineCard.id="engine-vault"
 queueMicrotask(()=>{if(desktopBody.isConnected)mountConnections(desktopBody).catch(err=>toast(err.message))})
 const what=input("提醒内容"),when=input("北京时间","datetime-local"),repeat=el("select");repeat.ariaLabel="重复周期";what.required=when.required=true
 for(const [v,l] of [["once","单次"],["daily","每日"]]){const o=el("option","",l);o.value=v;repeat.append(o)}
 const vault=card("在线热备保险箱",btn("立即创建在线热备份",async()=>{await act("backup","POST")}),...d.backups.map(f=>wrap("item",sub(f.name),el("small","",stamp(f.at)+" · "+(f.size/1024).toFixed(1)+" KB"))))
 if(!d.backups.length)vault.append(empty("尚无数据库快照"))
 view.replaceChildren(wrap("grid",wrap("stack",card("群白名单与公开印象",addId("groups","新群号"),...groups),friendCard,card("机器人屏蔽名单",addId("bots","机器人账号"),...d.bots.map(id=>wrap("item between",el("span","",idLabel(id)),btn("移除",()=>act("bots/"+id,"DELETE")))))),
 wrap("stack",card("提醒闹钟",form([what,when,repeat],"创建",()=>act("reminders","POST",{text:what.value,when:when.value+":00+08:00",repeat:repeat.value})),...d.reminders.map(r=>wrap("item",sub(text(r.text)),el("small","",r.when+" · "+r.repeat),btn("取消提醒",()=>act("reminders/"+r.id,"DELETE"))))),engineCard,vault)))
}
const tip=$("#tip")
document.addEventListener("pointermove",e=>{const v=e.target.closest("[data-tip]");if(!v){tip.hidden=true;return}tip.textContent=v.dataset.tip;tip.hidden=false;tip.style.left=Math.max(2,Math.min(innerWidth-tip.offsetWidth-8,e.clientX+12))+"px";tip.style.top=Math.max(4,Math.min(innerHeight-tip.offsetHeight-8,e.clientY+12))+"px"})
document.addEventListener("pointerleave",()=>tip.hidden=true)
async function enter(){
 const r=await fetch("/api/state",{cache:"no-store"})
 if(!r.ok){loginScreen();return}
 desktop=await r.json()
 if(!desktop.config.finished){location.replace("/static/setup.html");return}
 const pause=$("#pause")
 const drawPause=()=>{pause.textContent=desktop.config.paused?"恢复自动回复":"暂停自动回复"}
 drawPause();pause.onclick=async()=>{try{const r=await fetch("/api/pause",{method:"POST",headers:{"Content-Type":"application/json","X-Studio":"1"},body:"{}"})
 if(!r.ok)throw Error("暂停状态更新失败");const current=await fetch("/api/state");if(!current.ok)throw Error("请重新登录");desktop=await current.json();drawPause()}catch(e){toast(e.message)}}
 prefs();openStudio()
}
enter().catch(e=>toast(e.message))
