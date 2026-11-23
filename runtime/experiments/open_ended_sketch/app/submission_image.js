/* Capture the submitted drawing, without editor handles or Teacher overlays. */
window.SubmissionImage = {
 async capture(canvas, ratio) {
  await document.fonts.ready;
  const source = canvas.querySelector('#sceneRoot');
  if (!source) throw Error('The drawing could not be captured. Please retry.');
  const copy = canvas.cloneNode(true);
  copy.querySelectorAll('.halo,.relation-control,.relation-endpoint,.feedback-frame,.mechanism-overlay,.flow-dot,.cue-line,title').forEach(node=>node.remove());
  copy.querySelectorAll('[class]').forEach(node=>node.removeAttribute('class'));
  const b = source.getBBox(), x = Math.min(0,b.x), y = Math.min(0,b.y*ratio);
  const right = Math.max(1000,b.x+b.width), bottom = Math.max(1000*ratio,(b.y+b.height)*ratio);
  const w = right-x+48, h = bottom-y+48;
  const width = Math.min(2000,Math.max(1000,Math.round(canvas.clientWidth))), height = Math.max(1,Math.round(width*h/w));
  if (width*height>20000000) throw Error('The drawing is too large to capture. Please reduce its extent.');
  copy.setAttribute('xmlns','http://www.w3.org/2000/svg');
  copy.setAttribute('viewBox',`${x-24} ${y-24} ${w} ${h}`);
  copy.setAttribute('width',width); copy.setAttribute('height',height);
  copy.removeAttribute('style');
  copy.setAttribute('font-family',getComputedStyle(canvas).fontFamily);
  const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(copy)],{type:'image/svg+xml'}));
  try {
   const image = new Image(); image.src = url; await image.decode();
   const output = document.createElement('canvas'); output.width=width; output.height=height;
   const context=output.getContext('2d'); context.fillStyle='#fff';context.fillRect(0,0,width,height);context.drawImage(image,0,0);
   return output.toDataURL('image/png');
  } finally { URL.revokeObjectURL(url); }
 }
};
