/* Stream previews without committing any public turn or canvas control. */
(function(root){
 'use strict';
 async function read(response,onPreview){
  if(!response.ok||!response.headers.get('Content-Type')?.includes('application/x-ndjson')){
   const data=await response.json();if(!response.ok)throw Error(data.error||'Feedback could not finish.');return data;
  }
  const reader=response.body.getReader(),decoder=new TextDecoder();let buffer='',result,completed=false;
  function frame(line){
   if(!line.trim())return;
   const value=JSON.parse(line);
   if(value.event==='error')throw Error(value.error||'Feedback could not finish.');
   if(value.event==='preview'&&!completed&&typeof value.text==='string')onPreview?.(value.text);
   if(value.event==='complete'){
    if(completed||!value.response)throw Error('Invalid feedback completion.');
    completed=true;result=value.response;
   }
  }
  try{
   while(true){
    const {value,done}=await reader.read();buffer+=decoder.decode(value,{stream:!done});
    let newline;while((newline=buffer.indexOf('\n'))>=0){const line=buffer.slice(0,newline);buffer=buffer.slice(newline+1);frame(line);}
    if(done)break;
   }
   if(buffer.trim())frame(buffer);
   if(!completed)throw Error('Feedback connection ended before completion. Please retry.');
   return result;
  }finally{await reader.cancel().catch(()=>{});reader.releaseLock();}
 }
 async function request(body,onPreview){
  return read(await fetch('/api/feedback',{method:'POST',headers:{'Content-Type':'application/json','Accept':'application/x-ndjson'},body:JSON.stringify(body)}),onPreview);
 }
 const api={read,request};
 if(typeof module!=='undefined')module.exports=api;
 else root.FeedbackStream=api;
})(typeof globalThis!=='undefined'?globalThis:this);
