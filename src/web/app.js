"use strict";
const $ = id => document.getElementById(id);
let projects = [], selected = new Set(), current = null, showTokens = false;
let artIndex = null, artOffset = 0, busy = false;

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Error de conexión");
  return result;
}
function status(text, error=false) {
  $("status").textContent = text; $("status").className = error ? "error" : "";
}
async function run(fn, message="Procesando…") {
  if (busy) return;
  busy = true;
  const buttons = [...document.querySelectorAll("button:not(:disabled)")];
  buttons.forEach(b => b.disabled = true);
  status(message);
  try { await fn(); status(""); }
  catch(e) { status(e.message, true); }
  finally { busy = false; buttons.forEach(b => b.disabled = false); }
}
function invalidate() { $("download").hidden = true; $("download").removeAttribute("href"); }
function drawProjects() {
  $("projects").replaceChildren();
  $("order").replaceChildren();
  for (const p of projects) {
    const b = el("button", p.name, "project" + (current?.id===p.id ? " active" : ""));
    b.onclick = () => run(() => openProject(p.id), "Abriendo proyecto…");
    $("projects").append(b);
    const label = el("label", undefined, "check");
    const box = el("input"); box.type = "checkbox"; box.checked = selected.has(p.id);
    box.onchange = () => { if(box.checked) selected.add(p.id); else selected.delete(p.id); invalidate(); counts(); };
    label.append(box, el("span", p.name+" · "+p.cards+" + "+p.tokens));
    $("order").append(label);
  }
  counts();
}
function counts() {
  const chosen=projects.filter(p=>selected.has(p.id));
  const n=chosen.reduce((a,p)=>a+p.cards+p.tokens,0);
  $("count").textContent=chosen.length+" mazos · "+n+" cartas y fichas · "+Math.ceil(n/9)+" hojas A4";
}
async function refresh() {
  projects = await api("/api/projects");
  selected = new Set([...selected].filter(id=>projects.some(p=>p.id===id)));
  drawProjects();
}
async function openProject(id) {
  current=await api("/api/projects/"+id); showTokens=false;
  await drawDetail(); drawProjects();
}
async function drawDetail() {
  if(!current) return;
  $("empty").hidden=true; $("detail").hidden=false;
  $("title").textContent=current.name; $("project-name").value=current.name;
  $("stats").textContent=current.cards+" cartas · "+current.tokens+" fichas";
  $("warnings").replaceChildren(...current.warnings.map(x=>el("p",x,"warning")));
  const backs=await api("/api/backs");
  $("back").replaceChildren();
  for(const name of backs){const o=el("option",name);o.value=name;$("back").append(o);}
  if(!backs.includes(current.common_back)){
    const o=el("option",current.common_back+" (no disponible)");o.value=current.common_back;$("back").append(o);
  }
  $("back").value=current.common_back;
  drawCards();
}
function drawCards() {
  $("deck-tab").classList.toggle("active",!showTokens);
  $("token-tab").classList.toggle("active",showTokens);
  $("manual").hidden=!showTokens;
  $("cards").replaceChildren();
  const id=current.id;
  for(const c of current.entries.filter(x=>x.token===showTokens)){
    const box=el("div",undefined,"card"), faces=el("div",undefined,"faces");
    for(const face of ["front","back"]){
      if(c[face]) {const img=el("img");img.loading="lazy";img.alt=c.name+" "+face;img.src="/api/projects/"+id+"/image/"+c.index+"/"+face+"?v="+encodeURIComponent(c.art||"");faces.append(img);}
    }
    box.append(faces,el("span",c.name,"name"));
    if(!c.front) box.append(el("small","Falta anverso","error"));
    if((c.requires_back||c.back_name)&&!c.back) box.append(el("small","Falta reverso","error"));
    if(c.dpi) box.append(el("small",c.dpi+" DPI"));
    if(c.back_name) box.append(el("small","Reverso: "+c.back_name));
    const label=el("label","Copias");const input=el("input");input.type="number";input.min=c.token?"0":"1";input.max="999";input.value=c.excluded?0:c.quantity;
    input.onchange=()=>run(()=>changeCard(c.index,{quantity:Number(input.value)}),"Guardando cantidad…");
    label.append(input);box.append(label);
    if(c.requires_back) box.append(el("small","Dos caras oficiales"));
    else {const b=el("button","Elegir arte","secondary");b.onclick=()=>run(()=>openArts(c.index),"Buscando artes…");box.append(b);}
    $("cards").append(box);
  }
}
async function update(path, data) {
  current=await api("/api/projects/"+current.id+path,data);
  invalidate(); await refresh(); await drawDetail();
}
async function changeCard(i,data){await update("/cards/"+i,data);}
function encodeFile(file){
  return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(",")[1]);reader.onerror=reject;reader.readAsDataURL(file);});
}
async function openArts(i){
  artIndex=i; artOffset=0;$("query").value="";$("art-upload").value="";
  $("art-dialog").showModal();await arts(false);
}
async function arts(append){
  if(!append){artOffset=0;$("arts").replaceChildren();}
  const r=await api("/api/projects/"+current.id+"/arts/"+artIndex+"?q="+encodeURIComponent($("query").value)+"&offset="+artOffset);
  for(const a of r.options){
    const box=el("div",undefined,"card"),img=el("img");img.loading="lazy";img.alt=a.label;img.referrerPolicy="no-referrer";
    if(/^https:\/\//.test(a.image_url))img.src=a.image_url;
    const b=el("button","Usar arte");b.onclick=()=>run(async()=>{await changeCard(artIndex,{art:a.value});$("art-dialog").close();},"Descargando arte…");
    box.append(img,el("small",a.label),b);$("arts").append(box);
  }
  artOffset+=r.options.length;$("more").hidden=artOffset>=r.total;
}
$("import").onclick=()=>run(async()=>{
  const urls=$("urls").value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  const r=await api("/api/import",{urls,text:$("decktext").value,name:$("name").value,tokens:$("tokens").checked});
  for(const p of r.projects)selected.add(p.id);
  invalidate();await refresh();
  if(r.projects.length)await openProject(r.projects.at(-1).id);
  if(r.errors.length)throw new Error(r.errors.join("\n"));
  $("urls").value="";$("decktext").value="";
},"Importando mazos, fichas e imágenes…");
$("generate").onclick=()=>run(async()=>{
  if(!selected.size)throw new Error("Selecciona al menos un mazo.");
  const r=await api("/api/order",{ids:projects.filter(p=>selected.has(p.id)).map(p=>p.id)});
  $("download").href=r.url;$("download").hidden=false;
},"Generando PDF para Soriano…");
$("rename").onclick=()=>run(()=>update("",{name:$("project-name").value}),"Guardando…");
$("back").onchange=()=>run(()=>update("",{common_back:$("back").value}),"Guardando reverso…");
$("upload").onchange=()=>run(async()=>{const f=$("upload").files[0];if(f)await update("",{image:await encodeFile(f)});$("upload").value="";},"Guardando reverso…");
$("retry").onclick=()=>run(()=>update("/retry",{}),"Reintentando imágenes…");
$("deck-tab").onclick=()=>{showTokens=false;drawCards();};
$("token-tab").onclick=()=>{showTokens=true;drawCards();};
$("token-form").onsubmit=e=>{e.preventDefault();run(async()=>{await update("/tokens",{name:$("token-name").value,back:$("token-back").value,quantity:Number($("token-qty").value)});$("token-form").reset();},"Añadiendo ficha…");};
$("close-art").onclick=()=>$("art-dialog").close();
$("art-search").onsubmit=e=>{e.preventDefault();run(()=>arts(false),"Buscando artes…");};
$("more").onclick=()=>run(()=>arts(true),"Buscando más artes…");
$("art-upload").onchange=()=>run(async()=>{const f=$("art-upload").files[0];if(f){await changeCard(artIndex,{image:await encodeFile(f)});$("art-dialog").close();}},"Guardando imagen…");
run(async()=>{await refresh();if(projects.length){selected.add(projects[0].id);await openProject(projects[0].id);}},"Cargando proyectos…");
