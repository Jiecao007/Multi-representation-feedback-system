/* Save UI drafts/events separately from authoritative submissions and Agent logs. */
(function(root){
 'use strict';
 const nativeFetch=root.fetch.bind(root);
 const signOut=document.getElementById('signOut');
 let activeSave, last='', sequence=Date.now();
 function notice(text){
  let el=document.getElementById('cloudSaveStatus');
  if(!el){el=document.createElement('p');el.id='cloudSaveStatus';el.setAttribute('role','status');document.getElementById('chatStatus').after(el);}
  el.textContent=text;
 }
 root.fetch=async function(input,options){
  const url=typeof input==='string'?input:input.url;
  let pendingKey;
  if(url==='/api/feedback'&&options?.body){
   const body=JSON.parse(options.body);
   const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(options.body));
   pendingKey='feedback-request-'+signOut.dataset.participant+'-'+Array.from(new Uint8Array(bytes),v=>v.toString(16).padStart(2,'0')).join('');
   const rid=localStorage.getItem(pendingKey)||crypto.randomUUID();
   localStorage.setItem(pendingKey,rid);
   body._request_id=rid;options={...options,body:JSON.stringify(body)};
  }
  const response=await nativeFetch(input,options);
  if(pendingKey){
   response.clone().text().then(text=>{
    // Only an explicit completed delivery clears the recovery token. A lost
    // connection can replay the same result without paying for generation again.
    if(text.split('\n').some(line=>{try{const e=JSON.parse(line);return e.event==='complete'||(e.event==='error'&&e.may_retry===true);}catch{return false;}}))localStorage.removeItem(pendingKey);
   }).catch(()=>{});
  }
  return response;
 };
 async function save(){
  if(activeSave)return activeSave;
  if(typeof cloudCaseSnapshot!=='function'||!feedbackSession||chatBusy||uploadBusy||revisionAuth)return;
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
 root.CloudPersistence={start(){
  setInterval(save,2000);
  signOut.addEventListener('submit',async event=>{
   event.preventDefault();
   const button=signOut.querySelector('button');
   button.disabled=true;
   if(activeSave)await activeSave;
   await save();
   signOut.submit();
  });
  document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='hidden')save();});
  root.addEventListener('pagehide',()=>{
   if(typeof cloudCaseSnapshot==='function'&&feedbackSession&&!chatBusy){
    const snapshot=cloudCaseSnapshot();delete snapshot.exported_at;
    // Best effort only: large drafts may exceed browser keepalive limits.
    nativeFetch('/api/browser-case',{method:'POST',keepalive:true,headers:{'Content-Type':'application/json'},body:JSON.stringify({case:snapshot,sequence:Math.max(++sequence,Date.now())})}).catch(()=>{});
   }
  });
 }};
})(window);
