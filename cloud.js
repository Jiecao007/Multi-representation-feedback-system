/* Save UI drafts/events separately from authoritative submissions and Agent logs. */
(function(root){
 'use strict';
 const nativeFetch=root.fetch.bind(root);
 const signOut=document.getElementById('signOut');
 let activeSave, last='', sequence=Date.now();
 function feedbackKeyPrefix(){return 'feedback-request-'+signOut.dataset.participant+'-';}
 async function feedbackKey(body){
  const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(body));
  return feedbackKeyPrefix()+Array.from(new Uint8Array(bytes),v=>v.toString(16).padStart(2,'0')).join('');
 }
 async function migrateFeedbackRetry(request,legacyRequest){
  // Previous chat keys hashed the complete body. Only recreate it if an old
  // pending request could exist for the signed-in participant.
  if(!Object.keys(localStorage).some(key=>key.startsWith(feedbackKeyPrefix())))return;
  const currentKey=await feedbackKey(JSON.stringify(request));
  if(localStorage.getItem(currentKey))return;
  const previousKey=await feedbackKey(JSON.stringify(legacyRequest()));
  const id=localStorage.getItem(previousKey);
  if(id&&!localStorage.getItem(currentKey)){
   localStorage.setItem(currentKey,id);
   localStorage.removeItem(previousKey);
  }
 }
 function notice(text){
  let el=document.getElementById('cloudSaveStatus');
  if(!el){el=document.createElement('p');el.id='cloudSaveStatus';el.setAttribute('role','status');document.getElementById('chatStatus').after(el);}
  el.textContent=text;
 }
 async function observeFeedback(response,key,rid){
  const reader=response.body.getReader(),decoder=new TextDecoder();
  let buffer='',queued=false;
  try{
   while(true){
    const {value,done}=await reader.read();
    if(done)return;
    buffer+=decoder.decode(value,{stream:true});
    let newline;
    while((newline=buffer.indexOf('\n'))>=0){
     const line=buffer.slice(0,newline);buffer=buffer.slice(newline+1);
     if(!line.trim())continue;
     const event=JSON.parse(line);
     if(localStorage.getItem(key)!==rid)return;
     if(event.event==='queued')queued=true;
     if(queued&&typeof chatBusy!=='undefined'&&chatBusy){
      if(event.event==='queued')document.getElementById('chatStatus').textContent='Your request is saved and waiting for feedback.';
      if(event.event==='processing')document.getElementById('chatStatus').textContent='Preparing your feedback…';
     }
     // Keep the token through a disconnected or incomplete stream so a retry
     // can attach to the same job or replay its committed result.
     if(event.event==='complete'||(event.event==='error'&&event.may_retry===true))localStorage.removeItem(key);
    }
   }
  }finally{reader.cancel().catch(()=>{});reader.releaseLock();}
 }
 root.fetch=async function(input,options){
  const url=typeof input==='string'?input:input.url;
  let pendingKey,rid;
  if(url==='/api/feedback'&&options?.body){
   const body=JSON.parse(options.body);
   pendingKey=await feedbackKey(options.body);
   rid=localStorage.getItem(pendingKey)||crypto.randomUUID();
   localStorage.setItem(pendingKey,rid);
   body._request_id=rid;options={...options,body:JSON.stringify(body)};
  }
  const response=await nativeFetch(input,options);
  if(pendingKey&&response.headers.get('Content-Type')?.includes('application/x-ndjson')){
   observeFeedback(response.clone(),pendingKey,rid).catch(()=>{});
  }
  return response;
 };
 async function save(){
  if(activeSave)return activeSave;
  if(screen!=='feedback'||!feedbackSession||chatBusy||uploadBusy||revisionAuth)return;
  const snapshot=cloudCaseSnapshot();
  // exported_at changes on each read; it is not an edit.
  delete snapshot.exported_at;
  const packed=JSON.stringify(snapshot);
  if(packed===last)return;
  notice('Saving your work…');
  activeSave=(async()=>{
   try{
    const response=await nativeFetch('/api/browser-case',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({case:snapshot,sequence:Math.max(++sequence,Date.now())})});
    const result=await response.json();
    if(!response.ok||!result.saved)throw Error();
    last=packed;notice('Your work is saved.');
   }catch{notice('Your latest draft has not saved yet. Keep this page open; saving will retry.');}
   finally{activeSave=undefined;}
  })();
  return activeSave;
 }
 async function flush(){
  if(activeSave)await activeSave;
  await save();
 }
 function rememberSession(id){
  const url=new URL(location.href);
  url.hash=id||'';
  if(id)url.searchParams.delete('example');
  if(url.href!==location.href)history.replaceState(history.state,'',url);
  if(id)document.getElementById('continueLastSession').hidden=false;
 }
 async function openSavedSession(id=''){
  if(!await resumeSavedCase(id))return false;
  rememberSession(feedbackSession);
  return true;
 }
 async function resumeFromLink(){
  const id=location.hash.slice(1);
  if(!/^feedback_[a-f0-9]{32}$/.test(id))return;
  if(!await openSavedSession(id)){
   rememberSession('');
   document.getElementById('uploadStatus').textContent='This saved session is unavailable. Choose an example or upload a drawing.';
  }
 }
 root.CloudPersistence={flush,rememberSession,resumeFromLink,migrateFeedbackRetry,start(){
  const resume=document.getElementById('continueLastSession');
  resume.addEventListener('click',async()=>{
   if(uploadBusy||chatBusy||figureBusy)return;
   uploadBusy=true;resume.disabled=true;buttons();
   try{
    if(!await openSavedSession()){
     resume.hidden=true;
     document.getElementById('uploadStatus').textContent='Choose an example or upload a drawing.';
    }
   }catch(error){document.getElementById('uploadStatus').textContent=error.message;}
   finally{uploadBusy=false;resume.disabled=false;buttons();}
  });
  setInterval(save,2000);
  signOut.addEventListener('submit',async event=>{
   event.preventDefault();
   const button=signOut.querySelector('button');
   button.disabled=true;
   await flush();
   signOut.submit();
  });
  const home=document.querySelector('header a.brand');
  home.addEventListener('click',async event=>{
   if(event.button||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
   event.preventDefault();
   await flush();
   location.assign(home.href);
  });
  document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='hidden')save();});
  root.addEventListener('pagehide',()=>{
   if(screen==='feedback'&&feedbackSession&&!chatBusy){
    const snapshot=cloudCaseSnapshot();delete snapshot.exported_at;
    // Best effort only: large drafts may exceed browser keepalive limits.
    nativeFetch('/api/browser-case',{method:'POST',keepalive:true,headers:{'Content-Type':'application/json'},body:JSON.stringify({case:snapshot,sequence:Math.max(++sequence,Date.now())})}).catch(()=>{});
   }
  });
 }};
})(window);
