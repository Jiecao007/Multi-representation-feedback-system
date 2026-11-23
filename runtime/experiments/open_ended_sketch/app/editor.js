/* Task-independent editor operations over the existing scene schema. */
(function(root){
const G=typeof module!=='undefined'&&module.exports?require('./geometry.js'):root.DrawingGeometry;
function isText(o){return !!o?.glyph?.length&&o.glyph.every(g=>g.kind==='text');}
function textSize(o,ratio=1){
 const lines=(o.verbatim_text||o.glyph.map(g=>g.text).join('\n')).split('\n');
 return Math.min(o.bbox.height*ratio/(lines.length*1.2),o.bbox.width/(Math.max(1,...lines.map(line=>Array.from(line).length))*.55));
}
function fitText(o,value,{ratio=1,fontSize=textSize(o,ratio),measure}={}){
 const lines=value.split('\n'),b=o.bbox,cy=b.y+b.height/2;
 const widthFor=line=>Math.max(Array.from(line).length*.55,measure?measure(line,1):0);
 // Keep enough width for the shared live/export font-fitting rule as well as
 // actual wide glyphs. The selection halo already supplies drag padding.
 const units=Math.max(1,...lines.map(widthFor)),font=Math.max(.01,Math.min(fontSize,1000/(units+.1),1000*ratio/(lines.length*1.2)));
 b.width=Math.max(8,(units+.1)*font);b.height=Math.max(.01,font*lines.length*1.2/ratio);
 b.x=Math.max(0,Math.min(1000-b.width,b.x));b.y=Math.max(0,Math.min(1000-b.height,cy-b.height/2));
}
function createText(value,id,options={}){
 const ratio=options.ratio||1;
 const o={id,label:value,verbatim_text:value,kind:'student_note',bbox:{x:400,y:450,width:1000,height:45},glyph:[{kind:'text',points:[{x:0,y:500}],text:value,filled:false,color:'#7652b9'}],members:[],origin:'student',confidence:1,evidence:'Student added a note in the workspace.',ambiguity:''};
 fitText(o,value,{...options,fontSize:options.fontSize||37.5*ratio});return o;
}
function editText(o,value,parts={},options={}){
 const pure=isText(o);if(pure)fitText(o,value,options);
 o.label=value;
 if(pure){
  o.verbatim_text=value;o.glyph=[{kind:'text',points:[{x:0,y:500}],text:value,filled:false,color:o.glyph[0]?.color||null}];
 }else{
  for(const[index,text]of Object.entries(parts)){const g=o.glyph[Number(index)];if(g?.kind==='text')g.text=text;}
  if(Object.keys(parts).length)o.verbatim_text=o.glyph.filter(g=>g.kind==='text').map(g=>g.text).join('\n');
 }
}
function remove(scene,id){
 const removed=new Set([id]);
 scene.objects=scene.objects.filter(o=>o.id!==id);
 let changed=true;
 while(changed){changed=false;for(const o of scene.objects){if(!o.members.length)continue;o.members=o.members.filter(child=>!removed.has(child));if(!o.members.length){removed.add(o.id);changed=true;}}
  scene.objects=scene.objects.filter(o=>!removed.has(o.id));
 }
 for(const r of scene.relations)if(removed.has(r.source)||removed.has(r.target))removed.add(r.id);
 scene.relations=scene.relations.filter(r=>!removed.has(r.id));
 // Retain unrelated drawn paths, including unresolved endpoints.
 G.regroup?.(scene);return [...removed];
}
function instantiate(asset,id,center={x:500,y:500}){
 const width=asset.width||160,height=asset.height||160;
 return {id,label:asset.label,verbatim_text:asset.glyph.filter(g=>g.kind==='text').map(g=>g.text).join('\n'),kind:asset.kind||'library_object',bbox:{x:Math.max(0,Math.min(1000-width,center.x-width/2)),y:Math.max(0,Math.min(1000-height,center.y-height/2)),width,height},glyph:G.copy(asset.glyph),members:[],origin:'student',confidence:1,evidence:'Student inserted preloaded asset '+asset.id+'. Its preset marks are library content, not independently authored student evidence.',ambiguity:''};
}
// A paint bucket uses the diagram's strokes as boundaries. Trace the resulting
// region back into an ordinary scene polygon so it travels with the submission.
const shadeScale=.5, shadePadding=2, shadeSize=1000*shadeScale+2*shadePadding;
const shadeKind='student_shading';
function independentShade(o){return [shadeKind,'shading'].includes(o.kind);}
function glyphPath(ctx,g,b){
 if(g.kind==='text'||g.points.length<2)return false;
 const points=g.points.map(p=>({x:b.x+p.x*b.width/1000,y:b.y+p.y*b.height/1000}));
 const [a,z]=points;
 ctx.beginPath();
 if(g.kind==='rect')ctx.rect(a.x,a.y,z.x-a.x,z.y-a.y);
 else if(g.kind==='ellipse')ctx.ellipse((a.x+z.x)/2,(a.y+z.y)/2,Math.abs(z.x-a.x)/2,Math.abs(z.y-a.y)/2,0,0,Math.PI*2);
 else{
  ctx.moveTo(a.x,a.y);for(const p of points.slice(1))ctx.lineTo(p.x,p.y);
  if(g.kind==='polygon')ctx.closePath();
 }
 return true;
}

function enclosedPixels(mask,x,y){
 const n=shadeSize, pixels=new Int32Array(n*n), visited=new Uint8Array(n*n);
 const first=y*n+x;
 if(mask[first*4+3])return null;
 let length=1;pixels[0]=first;visited[first]=1;
 for(let i=0;i<length;i++){
  const p=pixels[i], column=p%n;
  if(p<n||p>=n*(n-1)||column===0||column===n-1)return null;
  for(const q of [p-1,p+1,p-n,p+n]){
   if(visited[q]||mask[q*4+3])continue;
   visited[q]=1;pixels[length++]=q;
  }
 }
 return {pixels:pixels.subarray(0,length),visited};
}

function simplified(points){
 const first=points[0],last=points.at(-1),dx=last.x-first.x,dy=last.y-first.y,length=dx*dx+dy*dy;
 let split=0,max=.75;
 for(let i=1;i<points.length-1;i++){
  const x=points[i].x-first.x,y=points[i].y-first.y;
  const t=length?Math.max(0,Math.min(1,(x*dx+y*dy)/length)):0;
  const error=(x-t*dx)**2+(y-t*dy)**2;
  if(error>max){max=error;split=i;}
 }
 return split?[...simplified(points.slice(0,split)),...simplified(points.slice(split)).slice(1)]:[first,last];
}

function regionOutline(region){
 const n=shadeSize,stride=n+1, edges=new Uint8Array(stride*stride), offsets=[1,stride,-1,-stride];
 for(const p of region.pixels){
  const v=Math.floor(p/n)*stride+p%n;
  if(!region.visited[p-n])edges[v]|=1;
  if(!region.visited[p+1])edges[v+1]|=2;
  if(!region.visited[p+n])edges[v+stride+1]|=4;
  if(!region.visited[p-1])edges[v+stride]|=8;
 }
 const loops=[];
 for(let start=0;start<edges.length;start++)while(edges[start]){
  let position=start,direction=[0,1,2,3].find(d=>edges[start]&(1<<d));
  const loop=[];
  do{
   loop.push({x:position%stride,y:Math.floor(position/stride)});
   edges[position]&=~(1<<direction);
   position+=offsets[direction];
   direction=[1,0,3,2].map(turn=>(direction+turn)%4).find(d=>edges[position]&(1<<d));
  }while(position!==start);
  const outline=simplified([...loop,loop[0]]);
  if(outline.length>=4)loops.push(outline);
 }
 // Grid edges wind in opposite directions around holes. Returning along the
 // same bridge keeps the polygon's nonzero filling rule equivalent to the mask.
 const outline=loops.shift();
 if(!outline)return null;
 for(const hole of loops)outline.push(...hole,outline[0]);
 return outline.map(p=>({x:(p.x-shadePadding)/shadeScale,y:(p.y-shadePadding)/shadeScale}));
}

function shadeAt(scene,anchors,point,color,id,maskCanvas){
 if(point.x<0||point.y<0||point.x>=1000||point.y>=1000)return {status:'open'};
 maskCanvas.width=maskCanvas.height=shadeSize;
 const ctx=maskCanvas.getContext('2d',{willReadFrequently:true});
 for(const o of [...scene.objects].reverse()){
  if(o.members.length)continue;
  const part=o.glyph.find(g=>g.filled&&glyphPath(ctx,g,o.bbox)&&ctx.isPointInPath(point.x,point.y));
  if(!part)continue;
  if(color===part.color)return {status:'unchanged'};
  if(color)part.color=color;
  else if(independentShade(o))remove(scene,o.id);
  else part.filled=false;
  return {status:'changed',id:o.id};
 }
 if(!color)return {status:'empty'};

 ctx.setTransform(shadeScale,0,0,shadeScale,shadePadding,shadePadding);
 ctx.lineWidth=7;ctx.lineCap='round';ctx.lineJoin='round';
 for(const o of scene.objects){
  if(o.members.length||independentShade(o))continue;
  for(const g of o.glyph)if(glyphPath(ctx,g,o.bbox))ctx.stroke();
 }
 for(const relation of scene.relations){
  const [start,...rest]=G.points(scene,relation,anchors);
  if(!start)continue;
  ctx.beginPath();ctx.moveTo(start.x,start.y);
  for(const p of rest)ctx.lineTo(p.x,p.y);
  ctx.stroke();
 }
 const x=Math.floor(point.x*shadeScale)+shadePadding,y=Math.floor(point.y*shadeScale)+shadePadding;
 const region=enclosedPixels(ctx.getImageData(0,0,shadeSize,shadeSize).data,x,y);
 if(!region||region.pixels.length<4)return {status:'open'};
 const points=regionOutline(region);
 if(!points)return {status:'open'};
 const xs=points.map(p=>p.x),ys=points.map(p=>p.y);
 const left=Math.min(...xs),top=Math.min(...ys),width=Math.max(...xs)-left,height=Math.max(...ys)-top;
 scene.objects.unshift({id,label:'Shaded region',verbatim_text:'',kind:shadeKind,
  bbox:{x:left,y:top,width,height},
  glyph:[{kind:'polygon',points:points.map(p=>({x:(p.x-left)*1000/width,y:(p.y-top)*1000/height})),text:'',filled:true,color}],
  members:[],origin:'student',confidence:1,evidence:'Student shaded an enclosed region on the drawing canvas.',ambiguity:''});
 return {status:'changed',id};
}

function focus(scene,ids){
 const objects=new Map(scene.objects.map(o=>[o.id,o])),relations=new Map(scene.relations.map(r=>[r.id,r]));
 const expanded=new Set(),missing=[];
 function visit(id){if(expanded.has(id))return;if(objects.has(id)){expanded.add(id);objects.get(id).members.forEach(visit);}else if(relations.has(id))expanded.add(id);else missing.push(id);}
 ids.forEach(visit);
 const boxes=[];for(const id of expanded){if(objects.has(id))boxes.push(objects.get(id));else{const ps=relations.get(id).points;const x=Math.min(...ps.map(p=>p.x)),y=Math.min(...ps.map(p=>p.y));boxes.push({bbox:{x,y,width:Math.max(5,Math.max(...ps.map(p=>p.x))-x),height:Math.max(5,Math.max(...ps.map(p=>p.y))-y)}});}}
 return {ids:[...expanded],missing,bounds:boxes.length?G.bounds(boxes):null};
}
function relationName(scene,r){
 if(r.verbatim_text)return r.verbatim_text;
 const name=id=>scene.objects.find(o=>o.id===id)?.label;
 const a=name(r.source),b=name(r.target);
 if(a&&b)return `Line between ${a} and ${b}`;
 if(a||b)return `Line near ${a||b}`;
 const x=r.points.reduce((a,p)=>a+p.x,0)/r.points.length,y=r.points.reduce((a,p)=>a+p.y,0)/r.points.length;
 return `Unlabeled line (${y<333?'upper':y>667?'lower':'middle'} ${x<333?'left':x>667?'right':'center'})`;
}
function endpointTarget(scene,point,tolerance=6){return scene.objects.filter(o=>{const b=o.bbox;return point.x>=b.x-tolerance&&point.x<=b.x+b.width+tolerance&&point.y>=b.y-tolerance&&point.y<=b.y+b.height+tolerance;}).sort((a,b)=>a.bbox.width*a.bbox.height-b.bbox.width*b.bbox.height)[0]?.id||null;}
function reattach(scene,id,end,original=G.anchors(scene)){const r=scene.relations.find(r=>r.id===id);if(!r||!['source','target'].includes(end))return null;const ps=G.points(scene,r,original),point=end==='source'?ps[0]:ps.at(-1),target=endpointTarget(scene,point);G.attachRelation(scene,id,end,target,original);return target;}
const api={isText,textSize,fitText,createText,editText,remove,instantiate,shadeAt,focus,relationName,endpointTarget,reattach};root.DrawingEditor=api;if(typeof module!=='undefined')module.exports=api;
})(typeof globalThis!=='undefined'?globalThis:this);
