const $ = id => document.getElementById(id);
const labels = {confirm:"确认保存",reject:"拒绝",complete:"完成",snooze:"一小时后",cancel:"取消本次"};
let controller, device, snapshot = {}, cursor = 0, desiredConnected = false, generation = 0;
let conversationClearCursor = 0;
const seen = new Set();
let refreshTimer;
let armedPhysicalKey;
function scheduleRefresh(){
  clearTimeout(refreshTimer);
  refreshTimer=setTimeout(()=>refresh().catch(error=>message(error.message)),150);
}
const endpoint = path => new URL(path.replace(/^\//, ""), location.href);
const localWorkbench=["127.0.0.1","localhost"].includes(location.hostname);
const presentation = !!window.PAHardware && new URLSearchParams(location.search).get("presentation")==="1";
let restoredBearer = "";
let submittedRun = "";
function token(){return $("token").value || restoredBearer || (localWorkbench ? "demo-" + $("user").value + "-local" : "")}
async function api(path, body, method){
  const response=await fetch(endpoint(path),{method:method || (body ? "POST":"GET"),
    headers:{Authorization:"Bearer "+token(),"Content-Type":"application/json"},
    body:body ? JSON.stringify(body):undefined});
  const data=await response.json();
  if(!response.ok)throw Error(data.detail ? JSON.stringify(data.detail):"请求失败");
  return data;
}
function message(text){$("status").textContent=text}
function actionButton(parent,label,handler){
  const button=document.createElement("button");button.textContent=label;
  button.onclick=async()=>{button.disabled=true;try{await handler();await refresh()}catch(error){message(error.message)}finally{button.disabled=false}};
  parent.append(button);
}
function physicalKeyButton(node, kind, id, title) {
  if(!window.PAHardware?.armPhysicalKey || !id)return;
  const confirm=kind==="draft";
  actionButton(node,confirm?"眼镜单击确认":"眼镜双击稍后",async()=>{
    if(!desiredConnected || !device || armedPhysicalKey)return;
    const epoch=generation;
    await refresh();
    if(epoch!==generation || armedPhysicalKey)return;
    const row=snapshot[kind]?.find(item=>item.id===id &&
      item.body.status===(confirm?"pending":"delivered"));
    if(!row)throw Error("事项已变更，请查看最新状态");
    const nonce=crypto.randomUUID();
    armedPhysicalKey={nonce,epoch,kind,id,revision:row.revision,
      gesture:confirm?"single":"double"};
    window.PAHardware.armPhysicalKey(nonce,armedPhysicalKey.gesture,title);
    message("正在打开镜片按键操作");
  });
}
window.addEventListener("pa-physical-key",async event=>{
  const active=armedPhysicalKey;
  if(!active || active.nonce!==event.detail.nonce)return;
  const result=event.detail.result;
  if(result==="armed"){
    message(active.gesture==="single"?"请在镜片提示下单击实体键":"请在镜片提示下双击实体键");
    return;
  }
  armedPhysicalKey=null;
  if(active.epoch!==generation || !desiredConnected)return;
  if(result!==active.gesture){
    message("眼镜按键操作已结束，请在手机上操作或重试");
    return;
  }
  try {
    const confirm=active.kind==="draft";
    const data=await api("/v1/actions",{event_id:active.nonce,payload:{
      action:confirm?"confirm":"snooze",
      [confirm?"draft_id":"reminder_id"]:active.id,
      revision:active.revision
    }});
    if(active.epoch!==generation)return;
    await refresh();
    if(active.epoch===generation)message(confirm && data.status==="committed"?"已确认保存":
      !confirm && data.status==="scheduled"?"已稍后一小时":"事项已处理，请查看当前状态");
  }catch(error){
    if(active.epoch===generation)message(error.message);
  }
});
function card(parent,text){
  const node=document.createElement("div");node.className="card";
  const paragraph=document.createElement("p");paragraph.textContent=text;node.append(paragraph);parent.append(node);return node;
}
function clearConversation(through){
  if(through<=conversationClearCursor)return;
  conversationClearCursor=through;
  document.querySelectorAll("#cards [data-conversation-cursor]").forEach(node=>{
    if(Number(node.dataset.conversationCursor)<=through)node.remove();
  });
  window.PAHardware?.clearReplies?.();
}
async function refresh(){
  const owner=$("user").value;
  const epoch=generation;
  const incoming=await api("/v1/state");
  if(owner!==$("user").value || epoch!==generation || incoming.cursor<conversationClearCursor)return;
  snapshot=incoming;
  clearConversation(incoming.conversation_clear_cursor || 0);
  $("state").textContent=JSON.stringify(snapshot,null,2);
  $("schedules").replaceChildren();
  const activeSchedules=(snapshot.schedule || []).filter(row=>row.body.status==="active" &&
    snapshot.reminder?.some(r=>r.body.schedule_id===row.id && ["scheduled","delivered"].includes(r.body.status)))
    .sort((a,b)=>a.body.due_at.localeCompare(b.body.due_at)).slice(0,10);
  for(const row of activeSchedules){
    const b=row.body;card($("schedules"),b.title+"\n"+new Date(b.due_at).toLocaleString()+" · "+b.status);
  }
  if(!activeSchedules.length)card($("schedules"),"没有进行中的日程");
  for(const review of snapshot.native_reminder_reviews || []){
    const reason=review.status==="failed"?"原生推送未送出":"原生推送送达待核对";
    card($("schedules"),reason+"\n"+review.lines[0]);
  }
  $("pending").replaceChildren();
  for(const row of snapshot.draft || []){
    if(row.body.status!=="pending" || new Date(row.body.expires_at)<=new Date())continue;
    const b=row.body;
    const node=card($("pending"),[b.title || "取消日程",b.due_at || b.content || "",b.tz || "", "15分钟内确认"].join("\n"));
    for(const action of ["confirm","reject"])actionButton(node,labels[action],()=>api("/v1/actions",{
      event_id:crypto.randomUUID(),payload:{draft_id:row.id,revision:row.revision,action}}));
    physicalKeyButton(node,"draft",row.id,b.title || "待确认事项");
  }
  if(!$("pending").children.length)card($("pending"),"没有待确认的事项");
  $("runs").replaceChildren();
  for(const row of (snapshot.run || []).slice().sort((a,b)=>(b.body.created_at || "").localeCompare(a.body.created_at || "")).slice(0,3)){
    const b=row.body;
    const canRetry=["failed","limited"].includes(b.status) && !b.context_revoked && !b.media_ref;
    if(presentation && (row.id!==submittedRun || (b.status!=="running" && !canRetry)))continue;
    const label=presentation ? (canRetry ? "上一项处理未完成" : "助手正在处理") :
      row.id.slice(0,8)+" · "+b.status+" · "+(b.usage?.total_tokens || b.observed_tokens || 0)+" tokens";
    const node=card($("runs"),label);
    if(b.status==="running")actionButton(node,"停止处理",()=>api("/v1/runs/"+row.id+"/cancel",{}));
    if(canRetry)actionButton(node,"继续尝试",()=>api("/v1/runs/"+row.id+"/continue",{event_id:crypto.randomUUID(),device_id:device}));
  }
  if(presentation) $("runs").closest("section").hidden=!$("runs").children.length;
  document.querySelectorAll(".card[data-target]").forEach(node=>{
    const rows=node.dataset.kind==="draft" ? snapshot.draft : snapshot.reminder;
    const current=rows?.find(row=>row.id===node.dataset.target);
    const actionable=current && (node.dataset.kind==="draft" ?
      current.body.status==="pending" : ["scheduled","delivered"].includes(current.body.status));
    if(!actionable)node.querySelectorAll("button").forEach(button=>button.remove());
  });
  $("memories").replaceChildren();
  for(const row of snapshot.memory || []){
    if(row.body.status==="deleted")continue;
    const node=card($("memories"),row.body.text+"\n"+(row.body.status==="pending"?"待你确认":"已确认"));
    if(row.body.status==="pending")actionButton(node,"记住",()=>api("/v1/memories/"+row.id,{},"PATCH"));
    actionButton(node,"编辑",async()=>{
      const text=prompt("修改这条记忆，保存后作为你确认的信息",row.body.text);
      if(text!==null)await api("/v1/memories/"+row.id,{text},"PATCH");
    });
    if(row.body.created_at){const source=document.createElement("small");source.textContent="记于 "+new Date(row.body.created_at).toLocaleString();node.append(source)}
    if(row.body.source_text){const detail=document.createElement("details"),label=document.createElement("summary"),quote=document.createElement("p");label.textContent="记忆来源";quote.textContent=row.body.source_text;detail.append(label,quote);node.append(detail)}
    actionButton(node,"删除",()=>api("/v1/memories/"+row.id,null,"DELETE"));
  }
}
async function render(event,eventCursor=cursor){
  if(seen.has(event.message_id))return;
  const p=event.payload || {};
  if(event.type==="conversation.cleared"){seen.add(event.message_id);clearConversation(eventCursor);return}
  if(event.type==="state.changed" || event.type==="memory.candidate" || event.type==="reminder.native_review"){seen.add(event.message_id);scheduleRefresh();return}
  if(event.type==="preferences.changed"){seen.add(event.message_id);await loadPreferences();return}
  if(!event.type.startsWith("output.")){seen.add(event.message_id);return}
  if(event.type==="output.answer"){
    if(p.status==="cleared" || eventCursor<conversationClearCursor){seen.add(event.message_id);return}
    message(p.status==="completed"?"已完成":p.status==="failed"?"处理未完成，请查看回复":"已返回结果");
    loadPreferences().catch(error=>message(error.message));
  }
  const display=$("role").value==="phone" && typeof p.detail==="string" ?
    p.detail : (p.lines || []).slice(0,$("role").value==="glasses"?3:20).join("\n");
  const node=card($("cards"),display);
  if(presentation) $("cards").prepend(node);
  if($("role").value==="phone" && p.sources?.length){
    const list=document.createElement("ul");list.setAttribute("aria-label","检索来源");
    for(const source of p.sources){
      let url;
      try{url=new URL(source.url)}catch{continue}
      if(!["https:","http:"].includes(url.protocol)||url.username||url.password)continue;
      const entry=document.createElement("li"), link=document.createElement("a");
      link.href=url.href;link.textContent=source.title || url.hostname;link.rel="noopener noreferrer";
      entry.append(link);list.append(entry);
    }
    if(list.children.length)node.append(list);
  }
  if(event.type==="output.answer")node.dataset.conversationCursor=eventCursor;
  seen.add(event.message_id);
  // A temporarily unavailable hardware sink must not terminate the phone's event stream.
  if(window.PAHardware){
    try{window.PAHardware.present(JSON.stringify(event))}
    catch(error){message("镜片输出暂不可用，内容已保留在手机")}
  }
  if(p.draft_id){node.dataset.kind="draft";node.dataset.target=p.draft_id;scheduleRefresh()}
  if(p.reminder_id){node.dataset.kind="reminder";node.dataset.target=p.reminder_id}
  for(const action of p.actions || []){
    // Old confirmation cards are rendered without active controls after resolution.
    if(p.draft_id && !snapshot.draft?.some(r=>r.id===p.draft_id && r.body.status==="pending"))continue;
    if(p.reminder_id && !snapshot.reminder?.some(r=>r.id===p.reminder_id && ["scheduled","delivered"].includes(r.body.status)))continue;
    actionButton(node,labels[action] || action,()=>api("/v1/actions",{event_id:crypto.randomUUID(),
      payload:{action,draft_id:p.draft_id,reminder_id:p.reminder_id,revision:p.revision}}));
  }
  if(p.reminder_id && p.actions?.includes("snooze")){
    physicalKeyButton(node,"reminder",p.reminder_id,p.lines?.[0] || "到点提醒");
  }
  if(device)api("/v1/receipts",{device_id:device,message_id:event.message_id,
    status:$("capabilities").value==="text"?"accepted":"rendered"}).catch(error=>message(error.message));
  if($("capabilities").value==="text"){const status=document.createElement("small");status.textContent="渠道已受理 · 设备未提供可见回执";node.append(status)}
}
async function connect(epoch){
  controller?.abort();controller=new AbortController();
  device=$("user").value+"-"+$("role").value;
  document.body.classList.toggle("glasses",$("role").value==="glasses");
  const full=$("capabilities").value==="full";
  await api("/v1/devices/register",{device_id:device,capabilities:{text:true,camera:full || !!window.PAHardware?.hasCamera?.(),rendered_receipt:full,audio:!!window.PAHardware}});
  if (epoch!==generation) return;
  if(presentation) document.body.classList.add("authorized");
  $("image").disabled=!full && $("role").value==="glasses";
  if($("image").disabled){$("image").value="";message("此眼镜仅支持文字，可手输内容或在手机窗口上传图片")}
  if(epoch!==generation)return;
  await refresh();
  await loadPreferences();
  if(epoch!==generation)return;
  if(cursor===0){
    cursor=snapshot.cursor || 0;
    for(const event of snapshot.recent_events || [])if(event.type!=="conversation.cleared")await render(event);
  }
  // Native SSE survives WebView suspension. Existing/desktop bridges remain compatible.
  window.PAHardware?.configureTransport?.(token(),device,cursor);
  $("connection").textContent=presentation ? "工作台已连接" : "已连接 · "+$("role").selectedOptions[0].text;
  const health=await api("/health");$("mode").textContent=health.model_configured?((health.query_mode || health.profile)==="replay"?"模型已配置 · 查询为测试样例":"模型已配置 · 查询实联"):"模型未配置";
  const queryNames={search:"搜索",route:"路线",weather:"天气"},queryStates={fixture:"测试样例",configured:"已配置",unconfigured:"未配置"};
  $("query-status").textContent=Object.entries(health.query_configuration || {}).map(([name,state])=>(queryNames[name] || name)+"："+(queryStates[state] || state)).join(" · ");
  $("development").hidden=health.profile!=="replay";
  const response=await fetch(endpoint("/v1/events?after="+cursor),{headers:{Authorization:"Bearer "+token()},signal:controller.signal});
  if(!response.ok)throw Error("事件流连接失败");
  const reader=response.body.getReader(),decoder=new TextDecoder();let buffer="";
  while(true){
    const {value,done}=await reader.read();if(done)break;
    if(epoch!==generation)return;
    buffer+=decoder.decode(value,{stream:true});let index;
    if(buffer.includes("\ndata: "))await refresh();
    while((index=buffer.indexOf("\n\n"))>=0){
      const block=buffer.slice(0,index);buffer=buffer.slice(index+2);
      const lines=block.split("\n"),data=lines.find(line=>line.startsWith("data: "));
      const id=lines.find(line=>line.startsWith("id: "));
      if(data){
        const eventCursor=id ? Number(id.slice(4)) : cursor;
        await render(JSON.parse(data.slice(6)),eventCursor);
        cursor=eventCursor;
      }
    }
  }
}
async function connectionLoop(){
  desiredConnected=true;
  const epoch=++generation;
  while(desiredConnected && epoch===generation){
    try{await connect(epoch)}
    catch(error){if(error.name!=="AbortError")message(error.message)}
    if(desiredConnected && epoch===generation){
      $("connection").textContent="连接中断，正在重连";
      await new Promise(resolve=>setTimeout(resolve,1000));
    }
  }
}
let lastResumeAt=0;
function resumeConnection(){
  if(!desiredConnected || Date.now()-lastResumeAt<500)return;
  lastResumeAt=Date.now();
  desiredConnected=false;generation++;controller?.abort();
  // Preserve cursor and seen IDs: request all missed events without duplicating cards.
  connectionLoop();
}
document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="visible")resumeConnection()});
window.addEventListener("pa-native-resume",resumeConnection);
$("connect").onclick=()=>{if(!desiredConnected)connectionLoop()};
$("disconnect").onclick=()=>{desiredConnected=false;generation++;controller?.abort();window.PAHardware?.disconnectTransport?.();device=null;$("connection").textContent="已断开"};
$("user").onchange=()=>{restoredBearer="";submittedRun="";document.body.classList.remove("authorized");desiredConnected=false;generation++;settings=null;careSettingsDirty=false;$("care-settings").reset();$("care-settings-status").textContent="";$("save-care-settings").disabled=true;controller?.abort();window.PAHardware?.disconnectTransport?.();device=null;cursor=0;conversationClearCursor=0;seen.clear();$("cards").replaceChildren();$("schedules").replaceChildren();$("memories").replaceChildren();$("state").textContent="";$("connection").textContent="尚未连接"};
$("role").onchange=()=>{desiredConnected=false;generation++;controller?.abort();device=null;cursor=0;seen.clear();$("cards").replaceChildren()};
$("capabilities").onchange=()=>{desiredConnected=false;generation++;controller?.abort();device=null;cursor=0;seen.clear();$("cards").replaceChildren();$("connection").textContent="能力已更改，请重新连接"};
$("chat").onsubmit=async event=>{
  event.preventDefault();if(!device){message("请先连接终端");return}
  const text=$("input").value, owner=$("user").value;
  try{
    let mediaRef;
    const file=$("image").files[0];
    if(file){
      const form=new FormData();form.append("file",file);
      const response=await fetch(endpoint("/v1/media"),{method:"POST",headers:{Authorization:"Bearer "+token()},body:form});
      const data=await response.json();
      if(!response.ok)throw Error(JSON.stringify(data.detail));
      mediaRef=data.media_ref;
    }
    if(owner!==$("user").value)throw Error("账户已切换，请重新提交");
    const submitted=card($("cards"),"你 · "+text);
    submitted.dataset.conversationCursor=cursor;
    if(presentation) $("cards").prepend(submitted);
    const result=await api("/v1/inputs",{event_id:crypto.randomUUID(),device_id:device,text,media_ref:mediaRef});
    if(owner!==$("user").value)return;
    if(presentation){submittedRun=result.run_id;scheduleRefresh()}
    $("image").value="";
    message(presentation?"正在处理…":"正在处理 · "+result.run_id.slice(0,8));
    $("input").value="";
  }
  catch(error){message(error.message)}
};
$("refresh").onclick=()=>refresh().catch(e=>message(e.message));
$("draft").onclick=async()=>{
  try{await api("/v1/dev/drafts",{title:$("title").value,due_at:new Date($("due").value).toISOString()});await refresh()}
  catch(error){message(error.message)}
};
$("due").value=new Date(Date.now()+60000-new Date().getTimezoneOffset()*60000).toISOString().slice(0,16);
$("apply-faults").onclick=async()=>{
  try{await api("/v1/dev/faults",{provider_unavailable:$("fault-provider").checked,
    tool_rate_limited:$("fault-rate").checked,tool_timeout:$("fault-timeout").checked,
    withhold_outbox:$("fault-outbox").checked,drop_receipts:$("fault-receipt").checked});message("已设置当前账户的测试故障")}
  catch(error){message(error.message)}
};
$("clear-faults").onclick=async()=>{
  try{await api("/v1/dev/faults",{});for(const id of ["provider","rate","timeout","outbox","receipt"])$("fault-"+id).checked=false;message("已清除测试故障")}
  catch(error){message(error.message)}
};
$("set-clock").onclick=async()=>{
  try{if(!$("virtual-clock").value)throw Error("请选择测试时间");await api("/v1/dev/clock",{now:new Date($("virtual-clock").value).toISOString()});message("调度已使用测试时间")}
  catch(error){message(error.message)}
};
$("reset-clock").onclick=async()=>{
  try{await api("/v1/dev/clock",{now:null});message("调度已恢复系统时间")}
  catch(error){message(error.message)}
};
if(new URLSearchParams(location.search).get("role")==="glasses")$("role").value="glasses";


let settings;
let careSettingsDirty = false;
const timezones = ["Asia/Shanghai", "Asia/Tokyo", "Asia/Singapore", "UTC", "Europe/London", "America/New_York", "America/Los_Angeles"];
try { timezones.push(...Intl.supportedValuesOf("timeZone")); } catch {}
for (const zone of new Set(timezones)) $("care-zone").add(new Option(zone === "Asia/Shanghai" ? "北京时间（Asia/Shanghai）" : zone, zone));
const formatTime = (hour, minute) => [hour, minute ?? 0].map(n=>String(n).padStart(2,"0")).join(":");
$("care-settings").addEventListener("input",()=>{careSettingsDirty=true;$("care-settings-status").textContent="";});
$("exact-alarm-settings").hidden=typeof window.PAHardware?.openExactAlarmSettings!=="function";
$("exact-alarm-settings").onclick=()=>window.PAHardware.openExactAlarmSettings();
async function loadPreferences(){
  const owner=$("user").value;
  const incoming=await api("/v1/preferences");
  if(owner!==$("user").value)return;
  settings=incoming;
  $("care").textContent=settings.proactive_enabled?"关闭主动关心":"开启主动关心";
  $("pause").textContent=settings.all_paused?"恢复提醒":"全部暂停";
  if (!careSettingsDirty) {
    $("quiet-start").value=formatTime(settings.quiet_start, settings.quiet_start_minute);
    $("quiet-end").value=formatTime(settings.quiet_end, settings.quiet_end_minute);
    if (![...$("care-zone").options].some(option=>option.value===settings.timezone)) {
      $("care-zone").add(new Option(settings.timezone, settings.timezone));
    }
    $("care-zone").value=settings.timezone;
    $("care-limit").value=String(settings.daily_limit);
    $("wear-briefing").checked=settings.wear_briefing_enabled;
    $("offline-reminders").checked=settings.offline_reminders_enabled;
  }
  $("save-care-settings").disabled=false;
}
$("care-settings").onsubmit=async event=>{
  event.preventDefault();
  const owner=$("user").value;
  const button=$("save-care-settings");
  const result=$("care-settings-status");
  const [quiet_start, quiet_start_minute]=$("quiet-start").value.split(":").map(Number);
  const [quiet_end, quiet_end_minute]=$("quiet-end").value.split(":").map(Number);
  button.disabled=true;
  try {
    await api("/v1/preferences",{quiet_start,quiet_start_minute,quiet_end,quiet_end_minute,
      timezone:$("care-zone").value,daily_limit:Number($("care-limit").value),
      wear_briefing_enabled:$("wear-briefing").checked,
      offline_reminders_enabled:$("offline-reminders").checked},"PATCH");
    if(owner!==$("user").value)return;
    careSettingsDirty=false;
    await loadPreferences();
    if(owner===$("user").value)result.textContent="关怀设置已保存";
  } catch(error) {
    if(owner===$("user").value)result.textContent="保存未确认："+error.message;
  } finally {
    if(owner===$("user").value)button.disabled=false;
  }
};
$("care").onclick=async()=>{
  try{if(!settings)await loadPreferences();else await api("/v1/preferences",{proactive_enabled:!settings.proactive_enabled},"PATCH");await loadPreferences()}
  catch(error){message(error.message)}
};
$("pause").onclick=async()=>{
  try{if(!settings)await loadPreferences();await api("/v1/preferences",{all_paused:!settings.all_paused},"PATCH");await loadPreferences()}
  catch(error){message(error.message)}
};

$("export-memory").onclick=async()=>{
  try{
    const data=await api("/v1/memories/export");
    if(window.PAHardware?.exportMemories){
      window.PAHardware.exportMemories(JSON.stringify(data,null,2));
      message("请在手机系统窗口选择导出位置");return;
    }
    const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
    const link=document.createElement("a");link.href=url;link.download="personal-memories.json";link.click();
    URL.revokeObjectURL(url);
  }catch(error){message(error.message)}
};

$("transcribe").onclick=async()=>{
  const file=$("audio").files[0];
  if(!file){message("请先选择一段 WAV 语音");return}
  const account=$("user").value;
  $("transcribe").disabled=true;message("本机正在转写语音，请稍候");
  try{
    const form=new FormData();form.append("file",file);
    const response=await fetch(endpoint("/v1/transcribe"),{method:"POST",headers:{Authorization:"Bearer "+token()},body:form});
    const result=await response.json();
    if(!response.ok)throw Error(JSON.stringify(result.detail));
    if($("user").value!==account)throw Error("账户已切换，转写结果未填入");
    $("input").value=[$("input").value,result.text].filter(Boolean).join("\n");
    message("已转成文字，请核对后交给助手");
  }catch(error){message(error.message)}
  finally{$("transcribe").disabled=false}
};

// Available only inside the restricted, local Android hardware workbench.
if(window.PAHardware){
  document.body.classList.add("hardware");
  $("input").placeholder="输入问题，例如：这是什么？";
  const option=document.createElement("option");option.value="hardware";option.textContent="硬件联调账户";
  $("user").append(option);$("user").value="hardware";$("user").disabled=true;
  $("role").value="phone";$("role").disabled=true;
  $("capabilities").value="text";$("capabilities").disabled=true;
  if(localWorkbench){
    $("token").value="demo-hardware-local";$("token").disabled=true;
  }else{
    $("token").value="";$("token").placeholder="输入此部署的访问令牌";
  }
  function glassesPhoto(encoded,mime){
    const bytes=Uint8Array.from(atob(encoded),c=>c.charCodeAt(0));
    return new File([bytes],"glasses-photo."+(mime==="image/png"?"png":"jpg"),{type:mime});
  }
  const review=document.createElement("section");
  review.className="photo-review";
  review.setAttribute("aria-label","眼镜照片预览");
  review.hidden=true;
  $("image").after(review);
  const previewUrls=[];
  window.paClearGlassesPhotoReview=()=>{
    for(const url of previewUrls.splice(0))URL.revokeObjectURL(url);
    review.replaceChildren();review.hidden=true;
  };
  window.paStartGlassesPhoto=()=>{
    window.paClearGlassesPhotoReview();
    if($("image").files[0]?.name.startsWith("glasses-photo."))$("image").value="";
  };
  async function attachGlassesPhoto(file){
    window.paClearGlassesPhotoReview();
    const transfer=new DataTransfer();transfer.items.add(file);$("image").files=transfer.files;
    message("眼镜照片已附加，请输入问题并手动提交");
    $("input").scrollIntoView({block:"center",behavior:"smooth"});
    $("input").focus();
    await api("/v1/devices/register",{device_id:device,capabilities:{text:true,audio:true,camera:true,rendered_receipt:false}});
  }
  window.paAcceptGlassesPhoto=(encoded,mime)=>attachGlassesPhoto(glassesPhoto(encoded,mime));
  window.paReviewGlassesPhoto=(encoded,mime)=>{
    if(previewUrls.length>=4 || !desiredConnected || !device)return;
    if(review.hidden){
      const explanation=document.createElement("p");
      explanation.textContent="相机恢复后可能收到上一张照片，请只选择刚拍的那张。";
      review.append(explanation);review.hidden=false;
    }
    const file=glassesPhoto(encoded,mime);
    const preview=document.createElement("img");
    const url=URL.createObjectURL(file);
    previewUrls.push(url);preview.src=url;preview.alt="待核对的眼镜照片";
    const card=document.createElement("div");
    const choose=document.createElement("button");
    choose.type="button";choose.textContent="附加这张";
    choose.onclick=()=>attachGlassesPhoto(file).catch(error=>message(error.message));
    card.append(preview,choose);review.append(card);
    review.scrollIntoView({block:"nearest"});
  };
  window.paAcceptGlassesAudio=async encoded=>{
    message("正在转写眼镜录音，请稍候");
    try{
      const bytes=Uint8Array.from(atob(encoded),c=>c.charCodeAt(0));
      const form=new FormData();form.append("file",new Blob([bytes],{type:"audio/wav"}),"glasses.wav");
      const response=await fetch(endpoint("/v1/transcribe"),{method:"POST",headers:{Authorization:"Bearer "+token()},body:form});
      const data=await response.json();if(!response.ok)throw Error(JSON.stringify(data.detail));
      if(!data.text?.trim())throw Error("没有识别到清晰文字，请重录或直接输入");
      $("input").value=data.text;message("已转成文字，请核对后点“交给助手”");
    }catch(error){message("转写未完成："+error.message)}
  };
  if(presentation){
    document.body.classList.add("presentation");
    document.title="乐奇 PA";
    document.querySelector("header small").textContent="随身助手";
    document.querySelector("header h1").textContent="乐奇 PA";
    document.querySelector("header p").remove();
    const conversation=$("cards").closest("section");
    conversation.querySelector("h2").textContent="对话与提醒";
    const work=$("runs").closest("section");
    work.hidden=true;
    work.querySelector("h2").textContent="正在处理";
    conversation.before($("pending").closest("section"),work);
    $("access-title").textContent="演示访问码";
    $("token").placeholder="输入访问码";
    $("input").placeholder="例如：两分钟后提醒我喝水";
    const preferences=$("care-panel");
    const settings=document.createElement("details");
    const summary=document.createElement("summary");
    summary.textContent="提醒与主动关心设置";
    settings.append(summary, ...Array.from(preferences.children).slice(1));
    preferences.replaceChildren(settings);
    window.paRestoreDemo=({bearer,owner})=>{
      if(desiredConnected || !bearer || !owner)return;
      if(![...$("user").options].some(option=>option.value===owner))$("user").add(new Option(owner,owner));
      $("user").value=owner;
      restoredBearer=bearer;
      connectionLoop();
    };
  }
  if(localWorkbench && !presentation)$("connect").click();
}
