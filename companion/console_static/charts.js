const ns="http://www.w3.org/2000/svg"
export const palette=["#2563eb","#0d9488","#4f46e5","#9caec2","#d97706"]
export function shape(tag,attrs={},value){
  const node=document.createElementNS(ns,tag)
  for(const [k,v] of Object.entries(attrs))node.setAttribute(k,v)
  if(value!=null)node.textContent=value
  return node
}
function chart(w,h,label){return shape("svg",{viewBox:`0 0 ${w} ${h}`,class:"chart",role:"img","aria-label":label})}
function add(s,tag,attrs,value){const n=shape(tag,attrs,value);s.append(n);return n}
function label(s,x,y,value,extra={}){return add(s,"text",{x,y,...extra},value)}
function line(s,x1,y1,x2,y2,color="#dde5ef"){return add(s,"line",{x1,y1,x2,y2,stroke:color})}
function hint(n,value){n.dataset.tip=value;n.append(shape("title",{},value))}
function polar(x,y,r,a){const rad=a*Math.PI/180;return [x+r*Math.cos(rad),y+r*Math.sin(rad)]}
const pct=v=>Math.round(100*v)+"%"
function arc(s,r,p,color,width){
  if(!p)return
  const deg=240*Math.min(1,Math.max(0,p)),a=polar(120,98,r,150),b=polar(120,98,r,150+deg)
  add(s,"path",{d:`M${a} A${r},${r} 0 ${deg>180?1:0} 1 ${b}`,fill:"none",stroke:color,"stroke-width":width,"stroke-linecap":"round"})
}
export function gauge(name,value,display,secondary,caption=""){
  const s=chart(240,145,name)
  for(let i=0;i<=40;i++){const a=150+i*6,[x,y]=polar(120,98,i%5?83:80,a),[u,v]=polar(120,98,87,a);line(s,x,y,u,v,i%5?"#d6dfe9":"#8495a9")}
  arc(s,71,1,"#e5edf5",8);arc(s,71,value,palette[0],8)
  if(secondary!=null){arc(s,59,1,"#e8eff4",5);arc(s,59,secondary,palette[1],5)}
  label(s,120,96,display,{"text-anchor":"middle",class:"metric"})
  label(s,120,117,caption,{"text-anchor":"middle"});hint(s,name+" · "+display+" "+caption)
  return s
}
export function bars(rows,keys,names,options={}){
  const s=chart(540,180,names.join("、")),left=35,top=12,floor=151,w=494,group=w/Math.max(1,rows.length)
  const peak=Math.max(1,...rows.flatMap(r=>keys.map(k=>r[k]||0)))
  if(options.quiet)add(s,"rect",{x:left+group*.5,y:top,width:group*7.5,height:floor-top,fill:"#e9eff7"})
  const divisions=Math.min(3,peak)
  for(let i=0;i<=divisions;i++){
    const tick=Math.round(peak*i/divisions),y=floor-(floor-top)*tick/peak
    line(s,left,y,530,y);label(s,left-5,y+4,tick,{"text-anchor":"end"})
  }
  rows.forEach((r,i)=>{
    keys.forEach((k,j)=>{const n=r[k]||0,h=(floor-top)*n/peak,bw=group*.82/keys.length
      const bar=add(s,"rect",{x:left+group*(i+.09)+j*bw,y:floor-h,width:Math.max(1,bw-1),height:h,rx:Math.min(2,bw/4),fill:options.quiet&&n===peak?palette[1]:palette[j%5]})
      hint(bar,`${r.label} · ${names[j]} ${n}`)})
    if(i%Math.ceil(rows.length/8)===0||i===rows.length-1)label(s,left+group*(i+.5),171,r.label,{"text-anchor":"middle"})
  })
  return s
}
export function horizontal(rows,unit="",limit=null){
  const h=rows.reduce((a,r)=>a+24+r.values.length*9,0),s=chart(350,Math.max(h,16),"指标对比")
  const max=limit??Math.max(1,...rows.flatMap(r=>r.values.filter(Number.isFinite)))
  let y=4
  rows.forEach(r=>{label(s,1,y+10,r.label);label(s,348,y+10,r.values.map(v=>v==null?"—":(unit==="%"?pct(v):Number(v.toFixed(2))+unit)).join(" / "),{"text-anchor":"end"})
    y+=16;r.values.forEach((v,j)=>{add(s,"rect",{x:0,y,width:348,height:5,rx:2,fill:"#eaf0f5"})
      if(v!=null){const n=add(s,"rect",{x:0,y,width:Math.max(0,Math.min(348,348*v/max)),height:5,rx:2,fill:palette[j]});hint(n,r.label+" · "+(r.names?.[j]||"")+" "+v+unit)}
      y+=9});y+=8})
  return s
}
export const axes=[["joy","愉悦"],["warmth","亲近"],["curiosity","好奇"],["relief","释然"],["worry","牵挂"]]
export function radar(mood){
  const s=chart(300,200,"五维心绪雷达"),pts=r=>axes.map((_,i)=>polar(150,100,r,-90+72*i))
  for(const r of [20,40,60,80])add(s,"polygon",{points:pts(r).join(" "),fill:"none",stroke:"#dde6ef"})
  pts(80).forEach(([x,y])=>line(s,150,100,x,y))
  add(s,"polygon",{points:axes.map(([key],i)=>polar(150,100,80*(mood[key]||0),-90+72*i)).join(" "),fill:"#2563eb33",stroke:palette[0],"stroke-width":2})
  axes.forEach(([k,name],i)=>{const [x,y]=pts(99)[i];const t=label(s,x,y+9,name,{"text-anchor":"middle"});hint(t,name+" "+pct(mood[k]||0))})
  return s
}
export function wave(samples,labels=[]){
  const canvas=document.createElement("canvas")
  canvas.className="wave";canvas.setAttribute("role","img");canvas.setAttribute("aria-label","五维情绪事件波形")
  const peak=Math.max(.1,...samples.flatMap(m=>axes.map(([k])=>Math.abs(m[k]||0))))
  function draw(){
    if(!canvas.isConnected)return
    const w=Math.max(120,canvas.clientWidth),h=104,dpr=window.devicePixelRatio||1
    canvas.width=Math.ceil(w*dpr);canvas.height=Math.ceil(h*dpr)
    const ctx=canvas.getContext("2d");ctx.scale(dpr,dpr)
    ctx.strokeStyle="#dce5ef";ctx.lineWidth=1
    for(let i=0;i<4;i++){const y=8+29*i;ctx.beginPath();ctx.moveTo(4,y);ctx.lineTo(w-4,y);ctx.stroke()}
    axes.forEach(([k],i)=>{
      ctx.strokeStyle=ctx.fillStyle=palette[i];ctx.lineWidth=1.7;ctx.beginPath()
      let x=0,y=0
      samples.forEach((m,j)=>{x=6+(w-12)*j/Math.max(1,samples.length-1);y=95-82*(m[k]||0)/peak;if(j)ctx.lineTo(x,y);else ctx.moveTo(x,y)})
      if(samples.length){ctx.stroke();ctx.beginPath();ctx.arc(x,y,2.8,0,2*Math.PI);ctx.fill()}
    })
  }
  const resize=new ResizeObserver(()=>{if(canvas.isConnected)draw();else resize.disconnect()})
  resize.observe(canvas);requestAnimationFrame(draw)
  canvas.onpointermove=e=>{const i=Math.max(0,Math.min(samples.length-1,Math.round(e.offsetX/canvas.clientWidth*(samples.length-1))))
    if(samples[i])canvas.dataset.tip=[labels[i],...axes.map(([k,n])=>n+" "+pct(samples[i][k]||0))].filter(Boolean).join(" · ")}
  return canvas
}
export function pipeline(states){
  const s=shape("svg",{class:"pipe",viewBox:"0 0 1000 32",preserveAspectRatio:"none","aria-hidden":"true"})
  for(let i=0;i<4;i++){const x=100+200*i;line(s,x,16,x+200,16);if(states[i]!=="waiting")add(s,"path",{d:`M${x} 16h200`,stroke:states[i]==="skipped"?palette[4]:palette[0],class:states[i]==="running"?"wire":""})}
  states.forEach((v,i)=>{add(s,"circle",{cx:100+i*200,cy:16,r:6,fill:v==="waiting"?"#c8d4e3":v==="skipped"?palette[4]:palette[0],stroke:"white","stroke-width":2})})
  return s
}

export const stackColors=["#255dba","#169a95","#6554c3","#dc9445","#528464","#8599b0","#ad5279"]
export function stacked(rows,keys,names){
  const s=chart(600,210,"每日 Token 堆叠柱状图")
  const left=50,right=590,top=18,floor=175,step=(right-left)/rows.length
  const peak=Math.max(1,...rows.map(r=>keys.reduce((a,k)=>a+r[k],0)))
  const unit=new Intl.NumberFormat("zh-CN",{notation:"compact",maximumFractionDigits:1})
  for(let j=0;j<=4;j++){
    const y=top+(floor-top)*j/4
    line(s,left,y,right,y);label(s,left-6,y+4,unit.format(Math.round(peak*(1-j/4))),{"text-anchor":"end"})
  }
  rows.forEach((r,i)=>{
    let bottom=floor
    keys.forEach((k,j)=>{
      const h=(floor-top)*r[k]/peak
      if(!h)return
      bottom-=h
      const b=add(s,"rect",{x:left+(i+.18)*step,y:bottom,width:step*.64,height:h,fill:stackColors[j],rx:1})
      hint(b,r.day+" · "+names[j]+" "+r[k].toLocaleString()+" Token")
    })
    if(i%Math.ceil(rows.length/7)===0||i===rows.length-1)label(s,left+step*(i+.5),196,r.day.slice(5),{"text-anchor":"middle"})
  })
  return s
}
