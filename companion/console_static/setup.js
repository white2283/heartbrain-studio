"use strict";
const $ = selector => document.querySelector(selector);
const APP = $("#app");
const tabs = ["实时思维流", "仪表与统计", "记忆与书房", "灵魂与人设", "规则与限流", "群控与保险箱"];
const symbols = ["pulse", "chart", "book", "person", "rules", "vault"];
const steps = ["连接 NapCat", "主人与群聊", "模型连接", "初始人设"];
const presetTitles = {sunny_otter:"元气小水獭", gamer_pal:"联机损友", gentle_cat:"温软猫系", blank_custom:"现代伙伴"};
const S = {state:null, tab:0, step:0, ticket:0, stream:null, turns:[], current:"", replay:null,
  period:7, groups:null, network:"等待连接", notes:[], library:[], stats:[]};
const node = (name, cls="", text="") => {
  const item=document.createElement(name);
  if (cls) item.className=cls;
  if (text!=="") item.textContent=String(text);
  return item;
};
function box(cls,...kids){const e=node("div",cls); for(const kid of kids.flat())if(kid)e.append(kid);return e}
function icon(id) {
  const ns=document.querySelector("svg").namespaceURI, svg=document.createElementNS(ns,"svg"),use=document.createElementNS(ns,"use");
  svg.setAttribute("class","icon");svg.setAttribute("aria-hidden","true");use.setAttribute("href","#i-"+id);svg.append(use);return svg;
}
function fireError(e){notify(e.message || "操作未完成",true)}
function button(label,fn,cls="soft") {
  const b=node("button",cls,label);b.type="button";
  b.addEventListener("click",async()=>{
    if(b.disabled)return;
    b.disabled=true;
    try{await fn(b)}catch(e){fireError(e)}finally{b.disabled=false}
  });
  return b;
}
function notify(message,bad=false) {
  const n=$("#notice")||$("#toast"); n.textContent=message; n.classList.toggle("bad",bad);n.hidden=false;
  clearTimeout(notify.timer);notify.timer=setTimeout(()=>{n.hidden=true},5000);
}
async function request(path,data,signal) {
  const opt={method:data===undefined?"GET":"POST",credentials:"same-origin",cache:"no-store",signal};
  if(data!==undefined){opt.headers={"Content-Type":"application/json","X-Studio":"1"};opt.body=JSON.stringify(data)}
  let res;
  try {res=await fetch(path,opt)} catch{throw new Error("无法连接工作台，请检查本机进程。")}
  if(!res.ok){
    let info;try{info=await res.json()}catch{}
    const message=info?.error || ({401:"会话未授权或暗号错误",403:"此操作需要本机访问",429:"尝试次数过多，请稍后再试"}[res.status]) || "请求失败（HTTP "+res.status+"）";
    const e=new Error(message);e.status=res.status;throw e;
  }return res.json();
}
const api=(name,data)=>request("/api/"+name,data);
const cfg=()=>S.state.config;
const copy=value=>JSON.parse(JSON.stringify(value));
const sep=()=>box("sep");
const hint=text=>node("p","hint",text);
const empty=text=>node("p","empty",text);
const fmt=n=>Number(n||0).toLocaleString("zh-CN");
function split(value){return [...new Set(value.split(/[\s,，、;；]+/).map(v=>v.trim()).filter(Boolean))]}
function status(text,cls=""){return node("span","status "+cls,text)}
function field(label,value="",opts={}) {
  const shell=node("label","field"+(opts.wide?" wide":"")), title=node("span","",label); shell.append(title);
  const input=node(opts.options?"select":opts.multiline?"textarea":"input");
  if(opts.options){for(const item of opts.options){const [key,caption]=Array.isArray(item)?item:[item,item];const o=node("option","",caption);o.value=key;input.append(o)}}
  else if(!opts.multiline){input.type=opts.type||"text";input.autocomplete=opts.secret?"new-password":"off"}
  if(opts.multiline)input.rows=opts.rows||3;
  input.value=value??"";if(opts.placeholder)input.placeholder=opts.placeholder;
  if(opts.min!==undefined)input.min=String(opts.min);
  if(opts.max!==undefined)input.max=String(opts.max);
  if(opts.secret)input.spellcheck=false;
  if(opts.mode)input.inputMode=opts.mode;
  shell.append(input);if(opts.help)shell.append(node("small","hint",opts.help));
  return {el:shell,input,get:()=>input.value.trim(),set:v=>{input.value=v}};
}
function check(label,on=false){
  const el=node("label","check"),input=node("input");input.type="checkbox";input.checked=on;el.append(input,document.createTextNode(label));
  return {el,input,get:()=>input.checked};
}
function secret(label,key) {
  const present=cfg().configured[key];
  const f=field(label,"",{type:"password",secret:true,placeholder:present?"已保存，留空保留":"输入后保存到本机保险箱"});
  const clear=check("清除已保存的"+label);
  const area=box("stack",f.el,present?clear.el:null);
  clear.input.addEventListener("change",()=>{f.input.disabled=clear.get();if(clear.get())f.input.value=""});
  return {el:area,patch:()=>clear.get()?{[key]:""}:f.input.value?{[key]:f.input.value}:{}};
}
function card(title,...children){
  const e=node("section","card"),head=box("cardhead",node("h2","",title));e.append(head,...children);return e;
}
function statusAction(label,work){
  const out=node("span","action-state");out.setAttribute("role","status");
  return box("actions",button(label,async()=>{out.classList.remove("error");out.textContent="正在连接…";
    try{out.textContent=await work()}catch(e){out.classList.add("error");out.textContent=e.message}}),out);
}
function requireValue(val,msg){if(!val)throw new Error(msg);return val}
function ids(value) {
  const parts=split(value);
  if(parts.some(v=>!/^[1-9]\d{0,19}$/.test(v)))throw new Error("账号或群号应为数字，请检查分隔符。");
  return parts;
}
function linkForm() {
  const c=cfg(),http=field("HTTP 服务端",c.http_url),ws=field("正向 WebSocket 服务端",c.ws_url);
  const token=secret("OneBot Token","bot_token"),dir=field("媒体缓存目录（可选）",c.media_dir||"",{wide:true,
    placeholder:"选择性填写 NapCat 在本机保存媒体的目录",help:"当 NapCat 只返回本机路径时使用。"});
  const patch=()=>({http_url:requireValue(http.get(),"请填写 HTTP 地址"),ws_url:requireValue(ws.get(),"请填写正向 WebSocket 地址"), ...token.patch(),media_dir:dir.get()});
  const probe=statusAction("一键测试 OneBot 连接",async()=>{
    const d=await api("probe_bot",patch());return "已连接 · "+(d.nickname||"机器人")+" · 正向 WS 可用";
  });
  return {el:box("stack",box("fields",http.el,ws.el),token.el,dir.el,probe),patch};
}
function groupForm() {
  const c=cfg(),owner=field("主人 QQ",c.owner,{mode:"numeric",help:"使用你自己的账号，与机器人小号区分。"}),
    manual=field("白名单群号",c.groups.join("\n"),{wide:true,multiline:true,rows:2,placeholder:"每行一个群号，或用逗号分隔"});
  const list=box("group-list");
  function drawList(){
    list.replaceChildren();
    for(const g of S.groups||[]){const item=check(g.name+" · "+g.id,split(manual.get()).includes(g.id));list.append(item.el);
      item.input.addEventListener("change",()=>{const a=new Set(split(manual.get()));if(item.get())a.add(g.id);else a.delete(g.id);manual.set([...a].join("\n"))})}
  }
  drawList();manual.input.addEventListener("change",drawList);
  const load=statusAction("读取小号已加入的群",async()=>{S.groups=await api("groups",{});drawList();return "已取得 "+S.groups.length+" 个群"});
  function patch(){const v=owner.get();if(!/^[1-9]\d{0,19}$/.test(v))throw new Error("请填写有效的主人 QQ");return {owner:v,groups:ids(manual.get())}}
  return {el:box("stack",owner.el,manual.el,load,list),patch};
}
function modelForm() {
  const c=cfg(),providers=S.state.providers,
    provider=field("聊天渠道",c.provider,{options:Object.keys(providers)}),model=field("聊天模型",c.chat_model),
    url=field("OpenAI 兼容 Base URL",c.base_url,{wide:true}),
    key=secret("聊天 API Key","chat_key"),media=secret("硅基流动多模态 Key","media_key");
  provider.input.addEventListener("change",()=>{const [base,name]=providers[provider.get()];url.set(base);model.set(name)});
  const vision=field("视觉路由",c.vision_mode||"auto",{options:[["auto","按模型自动识别"],["native","使用聊天模型原生识图"],["relay","使用视觉副脑识图"]]});
  const patch=()=>({provider:provider.get(),vision_mode:vision.get(),base_url:requireValue(url.get(),"请填写模型 Base URL"),
    chat_model:requireValue(model.get(),"请填写模型名"),...key.patch(),...media.patch()});
  const probe=statusAction("发送测试对话",async()=>{const r=await api("probe_model",patch());return "已收到回复 · "+r.reply});
  return {el:box("stack",box("fields",provider.el,model.el,url.el,vision.el),key.el,media.el,
    hint("可选多模态 Key 用于向量、识图与语音。留空时使用本地词法记忆。更换服务地址后请重新填写该渠道的密钥。"),probe),patch};
}
function brand(){
  const mark=box("emblem",icon("emblem")),text=box("",node("strong","",S.state.brand),node("small","",S.state.chinese));
  return box("brand",mark,text);
}
function rail(wizard) {
  const el=node("aside","rail"),nav=node("nav","nav");nav.setAttribute("aria-label",wizard?"初始化进度":"工作台");
  el.append(brand(),nav);
  if(wizard){steps.forEach((s,i)=>{const it=box("rail-step "+(i===S.step?"current":i<S.step?"done":""),node("span","",i<S.step?"✓":String(i+1)),node("span","",s));
    if(i===S.step)it.setAttribute("aria-current","step");nav.append(it)})}
  el.append(box("rail-bottom",status(S.state.local?"本机工作台":"局域网会话","on"),node("span","mono","v"+S.state.version)));
  return el;
}
function layout(wiz) {
  S.ticket++;stopReplay();const stage=node("main","stage");APP.replaceChildren(box("shell",rail(wiz),stage));
  APP.setAttribute("aria-busy","false");return stage;
}
function stopReplay(){if(S.replay)clearInterval(S.replay);S.replay=null}
function login() {
  if(S.stream){S.stream.close();S.stream=null}
  const pass=field("动态暗号","",{type:"password",secret:true,help:"局域网访问请输入固定暗号，末尾接上北京时间的四位时分。"});
  const form=node("form","login"),submit=node("button","primary","进入工作台");submit.type="submit";
  form.append(box("wizard-graphic",icon("key")),node("h1","","工作台登录"),pass.el,submit,
    hint("本机桌面用户可通过托盘「打开工作台」取得新的免密会话。"));
  form.onsubmit=async e=>{e.preventDefault();submit.disabled=true;try{await request("/login",{password:pass.input.value});await boot()}catch(err){fireError(err)}finally{submit.disabled=false}};
  APP.replaceChildren(form);APP.setAttribute("aria-busy","false");
}
async function sync(){S.state=await api("state");document.title=S.state.chinese+" · "+S.state.brand}
async function boot(){
  try{await sync();if(cfg().finished){location.replace("/")}else{wizard()}}
  catch(e){if(e.status===401)login();else{APP.replaceChildren(box("login",node("h1","","连接中断"),hint(e.message),button("重试",boot)));APP.setAttribute("aria-busy","false")}}
}
function personaEditor(compact=false){
  const root=box("stack"),picker=box("picker"),editor=box("stack");
  let read,activeName="";
  const current=cfg().persona;
  activeName=Object.keys(S.state.presets).find(k=>JSON.stringify(S.state.presets[k])===JSON.stringify(current))||"";
  function edit(cardData,preset=""){
    if(!cardData||typeof cardData!=="object"||!cardData.boundaries||!Array.isArray(cardData.anchors))throw new Error("人设卡缺少关系边界或场景锚点。");
    if(!cardData.anchors.length||cardData.anchors.length>64)throw new Error("人设卡需要 1 至 64 个场景锚点。");
    const data=copy(cardData);activeName=preset;picker.replaceChildren();
    for(const [k,v] of Object.entries(S.state.presets)){
      const btn=button("",()=>edit(v,k),k===activeName?"selected":"");
      btn.append(document.createTextNode(v.nickname),node("small","",presetTitles[k]||k));picker.append(btn);
    }
    const nick=field("昵称",data.nickname),owner=field("对主人的称呼",data.owner_title),
      soul=field("SOUL · 角色核心",data.soul,{wide:true,multiline:true});
    const boundaries=Object.fromEntries([["owner","与主人私聊"],["friend","与独立好友"],["group","在公开群聊"]].map(([k,v])=>[k,field(v,data.boundaries[k],{wide:true})]));
    const anchorList=box("stack");
    let items=[];
    function addAnchor(value){
      if(items.length>=64)throw new Error("最多添加 64 组场景锚点。");
      const scene=field("匹配场景",value.scene),avoid=field("生硬反例",value.avoid),say=field("角色自然正例",value.say);
      const row={original:value,scene,avoid,say};items.push(row);
      const rm=button("删除这组",()=>{if(items.length<=1)throw new Error("至少保留一组场景锚点。");items=items.filter(v=>v!==row);entry.remove()},"quiet");
      const entry=box("stack anchor",scene.el,box("fields",avoid.el,say.el),box("actions",rm));anchorList.append(entry);
    }
    for(const a of data.anchors)addAnchor(a);
    const details=node("details","fold");details.open=!compact;
    details.append(node("summary","","关系边界与场景锚点"),box("stack",
      ...Object.values(boundaries).map(v=>v.el),anchorList,box("actions",button("添加场景锚点",()=>addAnchor({scene:"",avoid:"",say:""})))));
    editor.replaceChildren(box("fields",nick.el,owner.el,soul.el),details);
    read=()=>({...data,nickname:nick.get(),owner_title:owner.get(),soul:soul.get(),
      boundaries:Object.fromEntries(Object.entries(boundaries).map(([k,v])=>[k,v.get()])),
      anchors:items.map(r=>({...r.original,scene:r.scene.get(),avoid:r.avoid.get(),say:r.say.get()}))});
  }
  edit(current,activeName);
  const file=node("input");file.type="file";file.accept=".persona.json,application/json";file.hidden=true;
  file.onchange=async()=>{try{
    const selected=file.files[0];if(!selected)return;
    if(selected.size>128*1024)throw new Error("人设文件超过大小限制");
    edit(JSON.parse(await selected.text()));notify("已导入人设草稿，保存后生效。");
  }catch(e){fireError(e)}finally{file.value=""}};
  function exportCard(){
    const draft=read(), url=URL.createObjectURL(new Blob([JSON.stringify(draft,null,2)],{type:"application/json"}));
    const a=node("a");a.href=url;a.download=(draft.nickname.replace(/[^\p{L}\p{N}_-]/gu,"").slice(0,40)||"character")+".persona.json";
    a.hidden=true;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
  }
  root.append(picker,editor,file,box("actions",button("导入人设卡",()=>file.click()),button("导出 .persona.json",exportCard)));
  return {el:root,read:()=>read()};
}
function wizard(){
  const host=layout(true),panel=node("section","wizard"),head=node("header");
  const titles=["连接本地 NapCat","绑定主人与群聊","接入聊天模型","塑造你的伙伴"];
  const desc=["填写 NapCat 中已启用的 OneBot v11 服务端地址。","选择允许参与的群，其他群保持静默。","选择兼容渠道，发送一句问候即可检查连通性。","从公开模板起步，称呼、边界和说话习惯都可随时调整。"];
  head.append(box("wizard-graphic",icon(["plug","person","key","person"][S.step])),node("div","eyeline","首次设置 · "+(S.step+1)+" / 4"),
    node("h1","",titles[S.step]),hint(desc[S.step]));
  const maker=[linkForm,groupForm,modelForm,()=>personaEditor(true)][S.step],form=maker();
  const nav=box("wizard-footer");
  if(S.step>0)nav.append(button("上一步",()=>{S.step--;wizard()}));
  const next=button(S.step===3?"启动工作台":"保存并继续",async()=>{
    if(S.step===3){await api("finish",{persona:form.read()});await boot();return}
    const patch=form.patch();
    if(S.step===2 && patch.provider!=="Ollama" && !(patch.chat_key || (cfg().configured.chat_key && patch.base_url===cfg().base_url && patch.chat_key!=='')))throw new Error("请填写主聊天 Key 后继续。");
    await api("settings",patch);await sync();S.step++;wizard();
  },"primary");
  nav.append(next);panel.append(head,form.el,nav);host.append(panel);
}
function settingsCard(title,form){
  return card(title,form.el,box("actions",button("保存并生效",async()=>{
    const p=form.patch();await api("settings",p);
    if(p.http_url!==undefined)S.groups=null;
    await sync();await mountConnections(settingsHost);notify("配置已保存。");
  },"primary")));
}
function vaultPane(){
  const c=cfg();
  const localCard=S.state.local;
  const ff=status(S.state.ffmpeg?"FFmpeg 可用":"FFmpeg 未发现",S.state.ffmpeg?"on":"warn");
  const port=S.state.lan_port?hint("局域网端口 "+S.state.lan_port+"，请在受信任网络通过此电脑的局域网 IP 访问。"):null;
  const overview=card("运行状态",box("stack",status(S.state.online?"OneBot 已连接":"OneBot 等待连接",S.state.online?"on":"warn"),
    status(c.paused?"自动回复已暂停":"自动回复已开启",c.paused?"warn":"on"),ff,
    hint("FFmpeg 可放入软件同级 tools 目录，或加入系统 PATH。"),port));
  if(!localCard)return box("stack",overview,card("OneBot 与模型连接配置",hint("请在本机桌面窗口修改连接、主人账号及凭据。")));
  const lan=check("允许局域网访问",c.lan),pass=secret("固定暗号","passphrase");
  const draw=check("启用绘图工具",c.drawing_enabled),drawKey=secret("绘图服务凭据","drawing_token");
  const painting={el:box("stack",draw.el,drawKey.el),patch:()=>({drawing_enabled:draw.get(),...drawKey.patch()})};
  const net={el:box("stack",lan.el,pass.el,hint("启用时至少设置八位固定暗号。登录时在暗号末尾接上北京时间的四位时分。")),patch:()=>({lan:lan.get(),...pass.patch()})};
  return box("stack",overview,settingsCard("OneBot 连接配置",linkForm()),settingsCard("主人与白名单群",groupForm()),
    settingsCard("模型连接与凭据",modelForm()),settingsCard("绘图工具",painting),settingsCard("局域网访问",net));
}

let settingsHost=null;
export async function mountConnections(host){
  settingsHost=host;
  await sync();
  if(!host.isConnected)return;
  const pane=vaultPane();
  host.replaceChildren(pane);
}
if (APP)boot();
