"use strict";
const $ = id => document.getElementById(id);
let projects = [], selected = new Set(), current = null, showTokens = false;
let multiuser=false;
let printShares={incoming:[],outgoing:[]}, selectedShared=new Set(), printJob=null;
let activeStyle=null, tokenBank=[], deckFiles=[], customUploadOpen=false;
let preferences={sync_art_across_projects:true,auto_download_pdf:true};
const preferenceFields={sync_art_across_projects:"pref-sync-art",auto_download_pdf:"pref-auto-pdf"};
function displayPreferences(saved){
  preferences=saved;
  for(const [key,id] of Object.entries(preferenceFields))$(id).checked=saved[key]===true;
  $("independent-art-preferences").hidden=!multiuser;
  $("import-art-help").textContent=saved.sync_art_across_projects?"Se reutilizan primero las imágenes guardadas. Si falta una, se busca según esta opción.":"Cada mazo sigue la edición o el estilo elegido, sin imponer el arte de otro proyecto. Los archivos idénticos siguen compartiéndose.";
}

let artIndex = null, artFace = "front", artOffset = 0, busy = false, missingOnly = false, stopScan = false, bestOption = null;

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
async function responseJSON(response) {
  if(response.status===401){window.location.replace("/");throw new Error("Sesión caducada.");}
  if(!(response.headers.get("content-type")||"").toLowerCase().includes("application/json")){
    if(response.status===413)throw new Error("El proxy rechazó el tamaño de la subida (HTTP 413).");
    if(response.status===524||response.status===504)throw new Error("El proxy agotó el tiempo de espera. La operación podría seguir ejecutándose; revisa tus proyectos antes de repetirla.");
    if(response.redirected||response.status===403)throw new Error("Comprueba la sesión y el acceso al servidor.");
    throw new Error("Respuesta inesperada del servidor (HTTP "+response.status+").");
  }
  const result=await response.json();
  if(!response.ok)throw new Error(result.error||"Error de conexión (HTTP "+response.status+").");
  return result;
}
async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)
  });
  return responseJSON(response);
}
function status(text, error=false) {
  $("status").textContent = text; $("status").className = text ? "notice "+(error ? "notice-error" : "notice-info") : "";
  $("status").hidden=!text;
}
async function run(fn, message="Procesando…", blocking=false) {
  if (busy) return;
  busy = true;
  const buttons = [...document.querySelectorAll("button:not(:disabled)")].filter(b=>b.id!=="scan-stop" && b.id!=="close-art");
  buttons.forEach(b => b.disabled = true);
  status(message);
  const dialog=$("operation-dialog");
  if(blocking){$("operation-title").textContent=message;setOperationProgress("Preparando operación");dialog.showModal();document.body.classList.add("operation-active");}
  try { const result=await fn(); status(""); return result===undefined?true:result; }
  catch(e) { status(e.message, true); if ($("art-dialog").open) $("art-status").textContent=e.message; return false; }
  finally { if(blocking){dialog.close();document.body.classList.remove("operation-active");} busy = false; buttons.forEach(b => b.disabled = false); }
}
function setOperationProgress(stage,done=0,total=0){
  $("operation-stage").textContent=stage;
  const bar=$("operation-progress");
  if(total>0){
    bar.max=total;bar.value=Math.min(total,Math.max(0,done));
    $("operation-count").textContent=done+" de "+total+" · "+Math.round(100*done/total)+" % de esta fase";
  }else{
    bar.removeAttribute("value");bar.max=1;
    $("operation-count").textContent="Procesando esta fase…";
  }
}
$("operation-dialog").addEventListener("cancel",e=>e.preventDefault());
window.addEventListener("beforeunload",e=>{if($("operation-dialog").open){e.preventDefault();e.returnValue="";}});
async function trackedRequest(path,body,file=null){
  const operation=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,"0")).join("");
  const progressURL="/api/progress/"+operation;
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  let uploading=true,timer;
  const uploadPoll=async()=>{
    if(!uploading)return;
    try{
      const response=await fetch(progressURL,{cache:"no-store"});
      if(response.ok){
        const p=await response.json();
        if(uploading)setOperationProgress(p.stage,p.done,p.total);
      }
    }catch(e){if(uploading)$("operation-count").textContent="Reconectando con el servidor…";}
    finally{if(uploading)timer=setTimeout(uploadPoll,1500);}
  };
  if(file)timer=setTimeout(uploadPoll,200);
  let response,accepted;
  try{
    const headers={"Content-Type":file?"application/zip":"application/json","X-ProxyForge-Async":"1"};
    if(file)headers["X-ProxyForge-Operation"]=operation;
    response=await fetch(path,{method:"POST",headers,body:file||JSON.stringify({...body,operation})});
    accepted=await responseJSON(response);
  }finally{uploading=false;clearTimeout(timer);}
  // Older direct API clients can still use the synchronous response.
  if(response.status!==202)return accepted;
  if(accepted.operation!==operation)throw new Error("Identificador de operación inesperado.");
  let failures=0;
  while(true){
    let snapshot;
    try{
      const progress=await fetch(progressURL,{cache:"no-store"});
      if(progress.status===401){window.location.replace("/");throw new Error("Sesión caducada.");}
      if(progress.status===404)throw new Error("La operación ya no está disponible. Comprueba tus proyectos antes de repetirla.");
      if(progress.status>=500||progress.status===429)throw new TypeError("Conexión temporalmente no disponible.");
      snapshot=await responseJSON(progress);
      failures=0;
    }catch(e){
      if(!(e instanceof TypeError))throw e;
      if(++failures>=15)throw new Error("No se pudo recuperar el progreso. La operación podría seguir ejecutándose; comprueba tus proyectos antes de repetirla.");
      $("operation-count").textContent="Reconectando con el servidor…";
      await delay(2000);
      continue;
    }
    setOperationProgress(snapshot.stage,snapshot.done,snapshot.total);
    if(snapshot.finished){
      if(snapshot.error)throw new Error(snapshot.error);
      if(!snapshot.result)throw new Error("La operación terminó sin resultado. Comprueba tus proyectos.");
      return snapshot.result;
    }
    await delay(1500);
  }
}
function invalidate() {
  // A prepared download stays accessible even if selection changes; it is a
  // snapshot. Do not silently discard a large completed download.
  if(!printJob){$("download-files").hidden=true;$("download").hidden=true;}
}
function shareKey(p){return p.owner+":"+p.id;}
function sheetsPerPDF(){
  return Number($("sheets-per-pdf").value==="custom"?$("custom-sheets").value:$("sheets-per-pdf").value);
}
async function refreshPrintShares(){
  if(!multiuser)return;
  printShares=await api("/api/print-shares");
  selectedShared=new Set([...selectedShared].filter(k=>printShares.incoming.some(p=>shareKey(p)===k)));
  const incoming=$("shared-order"),outgoing=$("outgoing-print-shares");
  incoming.replaceChildren();outgoing.replaceChildren();
  if(!printShares.incoming.length)incoming.append(el("small","No tienes proyectos compartidos."));
  for(const p of printShares.incoming){
    const label=el("label",undefined,"check"),box=el("input");
    box.type="checkbox";box.checked=selectedShared.has(shareKey(p));
    box.onchange=()=>{if(box.checked)selectedShared.add(shareKey(p));else selectedShared.delete(shareKey(p));counts();};
    label.append(box,el("span",p.owner+" · "+p.name+" · "+(p.cards+p.tokens)+" cartas y fichas"));
    incoming.append(label);
  }
  for(const p of printShares.outgoing){
    const row=el("div"),button=el("button","Retirar permiso","secondary");
    row.append(el("small",p.name+" → "+p.recipient),button);
    button.onclick=()=>run(async()=>{
      await api("/api/print-shares",{recipient:p.recipient,ids:[p.id],grant:false});
      await refreshPrintShares();
    },"Retirando permiso…");
    outgoing.append(row);
  }
  counts();
}
$("refresh-print-shares").onclick=()=>run(refreshPrintShares,"Cargando compartidos…");
$("share-print").onclick=()=>run(async()=>{
  const recipient=$("share-recipient").value.trim();
  if(!recipient||!selected.size)throw new Error("Selecciona tus proyectos y el usuario destinatario.");
  await api("/api/print-shares",{recipient,ids:[...selected],grant:true});
  $("share-recipient").value="";
  await refreshPrintShares();
},"Compartiendo permiso de impresión…");
$("sheets-per-pdf").onchange=()=>{
  $("custom-sheets-label").hidden=$("sheets-per-pdf").value!=="custom";
  counts();
};
$("custom-sheets").oninput=counts;
$("delete-print-files").onclick=()=>run(async()=>{
  if(!printJob)return;
  await api("/api/print-files/delete",{job:printJob});
  printJob=null;
  $("download-list").replaceChildren();
  $("download").removeAttribute("href");
  invalidate();
},"Eliminando PDFs temporales…");
function drawProjects() {
  $("projects").replaceChildren();
  $("order").replaceChildren();
  for (const p of projects) {
    const b = el("button", (p.kind==="custom_tokens"?"◆ ":"")+p.name, "project" + (current?.id===p.id ? " active" : ""));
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
  const chosen=[...projects.filter(p=>selected.has(p.id)),...printShares.incoming.filter(p=>selectedShared.has(shareKey(p)))];
  const n=chosen.reduce((a,p)=>a+p.cards+p.tokens,0),sheets=Math.ceil(n/9),limit=sheetsPerPDF();
  $("count").textContent=chosen.length+" proyectos · "+n+" cartas y fichas · "+sheets+" hojas A4"+(n&&limit>0?" · "+Math.ceil(sheets/limit)+" PDFs":"");
}
function styleLabel(style){return (style.source?style.source+" · ":"")+(style.frame==="full-art"?"Full art":style.frame==="standard"?"Marco clásico":"Cualquier marco")+(style.keywords?" · "+style.keywords:"");}
async function refresh() {
  const style=activeStyle=await api("/api/art-style");
  $("preferred-style").textContent=styleLabel(style);
  $("style-current-frame").textContent=style.frame==="full-art"?"Full art":style.frame==="standard"?"Clásico":"Cualquiera";
  $("style-current-source").textContent=style.source||"Cualquier autor";
  $("style-current-keywords").textContent=style.keywords||"Sin etiquetas";
  projects = await api("/api/projects");
  selected = new Set([...selected].filter(id=>projects.some(p=>p.id===id)));
  drawProjects();
}
async function openProject(id) {
  current=await api("/api/projects/"+id); customUploadOpen=current.kind==="custom_tokens";showTokens=current.kind==="custom_tokens"; missingOnly=false; $("card-filter").value=""; $("quality-filter").value="all";
  await drawDetail(); drawProjects();
}
async function drawDetail() {
  if(!current) return;
  $("empty").hidden=true; $("detail").hidden=false;
  $("title").textContent=current.name; $("project-name").value=current.name;
  const custom=current.kind==="custom_tokens";
  $("stats").textContent=custom?current.tokens+" tokens personalizados":current.cards+" cartas · "+current.tokens+" fichas";
  $("deck-art-toolbar").hidden=custom;$("deck-tab").hidden=custom;$("retry").hidden=custom;
  $("metric-cards").textContent=current.cards;$("metric-tokens").textContent=current.tokens;
  $("metric-missing").textContent=current.entries.filter(c=>!c.excluded&&isMissing(c)).length;
  $("project-style").textContent=custom?"Fichas personalizadas · imágenes propias":"Estilo preferido: "+(activeStyle?styleLabel(activeStyle):"");
  $("current-back-name").textContent=current.common_back;
  $("common-back-preview").src="/api/projects/"+current.id+"/common-back?v="+imageRevision;
  $("common-back-preview").onclick=null;
  const backs=await api("/api/backs");
  $("back").replaceChildren();
  for(const name of backs){const o=el("option",name);o.value=name;$("back").append(o);}
  if(!backs.includes(current.common_back)){
    const o=el("option",current.common_back+" (no disponible)");o.value=current.common_back;$("back").append(o);
  }
  $("back").value=current.common_back;
  $("back-padding").textContent=paddingLabel(current.common_back_padding)||"Sin corrección automática de borde";
  drawCards();
}
function drawCards() {
  $("deck-tab").classList.toggle("active",!showTokens&&!missingOnly);
  $("token-tab").classList.toggle("active",showTokens&&!missingOnly);
  $("missing-tab").classList.toggle("active",missingOnly);
  const custom=current.kind==="custom_tokens";
  $("manual").hidden=custom||!showTokens||missingOnly;
  $("token-bank-toolbar").hidden=!showTokens||missingOnly;
  $("open-token-bank").hidden=!multiuser;
  $("custom-panel").hidden=!showTokens||missingOnly||!customUploadOpen;
  $("quality-filter").options[2].disabled=custom;
  const active=current.entries.filter(c=>!c.excluded);
  const missing=active.filter(isMissing).length;
  $("missing-tab").textContent="Faltantes ("+missing+")";
  $("art-summary").textContent=active.filter(c=>c.versions!==null).length+"/"+active.length+" referencias analizadas · "+missing+" pendientes";
  $("cards").replaceChildren();
  const id=current.id;
  const query=$("card-filter").value.toLocaleLowerCase(), quality=$("quality-filter").value;
  const flagged=x=>[x.language_status,x.back_language_status].some(s=>s==="foreign"||s==="textless");
  const unknown=x=>x.language_status==="unknown"||x.back_language_status==="unknown";
  const visible=current.entries.filter(x=>(missingOnly ? (!x.excluded && isMissing(x)) : x.token===showTokens) && [x.name,x.search_name,x.back_name,x.back_search_name].some(n=>(n||"").toLocaleLowerCase().includes(query)) && (quality==="all" || (quality==="low" && (x.dpi||0)<600) || (quality==="unscanned" && x.versions===null) || (quality==="language" && flagged(x)) || (quality==="language-unknown" && !flagged(x) && unknown(x))));
  if(!visible.length) $("cards").append(el("p",missingOnly?"No hay imágenes pendientes con estos filtros.":"No hay cartas con estos filtros.","empty-state"));
  for(const c of visible){
    const box=el("div",undefined,"card"+(isMissing(c)?" missing":"")), faces=el("div",undefined,"faces");
    for(const face of ["front","back"]){
      if(face==="back"&&!c.back&&!c.requires_back&&!c.back_name) continue;
      if(c[face]) {const img=el("img");img.loading="lazy";img.alt=c.name+" "+face;img.src="/api/projects/"+id+"/image/"+c.index+"/"+face+"?trim=1&v="+encodeURIComponent((face==="back"?c.back_art:c.art)||"")+"-"+imageRevision;faces.append(img);}
      else {const placeholder=el("button",face==="front"?"Subir anverso":"Subir reverso","missing-face");placeholder.onclick=()=>run(()=>openArts(c.index,face,false),"Abriendo carta…");faces.append(placeholder);}
    }
    box.append(faces,el("span",c.name,"name"));
    if(c.search_name) box.append(el("small","Búsqueda: "+c.search_name));
    if(c.back_search_name) box.append(el("small","Búsqueda del reverso: "+c.back_search_name));
    if(!c.front) box.append(el("small","Falta anverso","error"));
    if((c.requires_back||c.back_name)&&!c.back) box.append(el("small","Falta reverso","error"));
    if(!custom){
      for(const [label,language] of [["Anverso",c.language_status],["Reverso",c.back_language_status]]){
        if(language==="foreign"||language==="textless")box.append(el("small",label+": "+(language==="foreign"?"Idioma no inglés":"Sin texto de reglas"),"error"));
      }
    }
    if(c.dpi) box.append(el("span",c.dpi+" DPI de origen","dpi "+(c.dpi>=600?"good":"low")));
    for(const [label,padding] of [["Anverso",c.padding],["Reverso",c.back_padding]]){
      const note=paddingLabel(padding);if(note)box.append(el("small",label+": "+note,"padding-note"));
    }
    if(!custom)box.append(el("small",c.versions===null?"Versiones sin consultar":c.versions+" versiones encontradas"));
    if(c.back_name) box.append(el("small","Reverso: "+c.back_name));
    if(c.token&&!custom){const remove=el("button","Quitar de la lista","secondary");remove.onclick=()=>openTokenList(c.bank_key);box.append(remove);}
    const label=el("label","Copias");const input=el("input");input.type="number";input.min=c.token?"0":"1";input.max="999";input.value=c.excluded?0:c.quantity;
    input.onchange=()=>run(()=>changeCard(c.index,{quantity:Number(input.value)}),"Guardando cantidad…");
    label.append(input);box.append(label);
    const ownToken=custom||(c.token&&c.name.toLowerCase().startsWith("custom:")&&!c.requires_back);
    if(ownToken&&multiuser&&c.front&&!c.excluded){const share=el("button","Compartir en banco","secondary");share.onclick=()=>run(async()=>{if(!confirm("¿Compartir las imágenes de esta ficha con todos los usuarios de ProxyForge? No se comparte el proyecto ni su cantidad."))return;await api("/api/projects/"+current.id+"/share-token",{index:c.index,confirm:true});},"Compartiendo ficha…");box.append(share);}
    const b=el("button",ownToken?"Cambiar anverso":c.requires_back?"Revisar caras oficiales":"Elegir arte","secondary");b.onclick=()=>run(()=>openArts(c.index,"front"),"Buscando artes…");box.append(b);
    if(ownToken||c.requires_back||c.back_name){const back=el("button",ownToken?"Cambiar reverso":"Revisar reverso","secondary");back.onclick=()=>run(()=>openArts(c.index,"back"),"Buscando reverso…");box.append(back);}
    if(!custom&&isMissing(c)){const edit=el("button","Editar nombre de búsqueda","secondary");edit.onclick=()=>run(()=>openArts(c.index,(!c.front||c.requires_back)?"front":"back",false),"Abriendo búsqueda…");box.append(edit);const manual=el("button","Subir imagen faltante");manual.onclick=()=>run(()=>openArts(c.index,c.front?"back":"front",false),"Abriendo carta…");box.append(manual);}
    $("cards").append(box);
  }
}
function languageLabel(s){return s==="english"?"Inglés (metadatos)":s==="foreign"?"No inglés":s==="textless"?"Sin texto":"Idioma sin verificar";}
function paddingLabel(p){if(!p)return "";if(p.zoom>1)return "Borde ajustado en PDF (+"+Math.round((p.zoom-1)*100)+"% de escala)";if(Math.min(...p.borders_mm)>=3.8)return "Borde ancho: revisar manualmente";return "";}
let imageRevision=0;
function isMissing(c){return !c.front||((c.requires_back||c.back_name)&&!c.back);}
async function update(path, data) {
  current=await api("/api/projects/"+current.id+path,data);
  imageRevision++; invalidate(); await refresh(); await drawDetail();
}
async function changeCard(i,data){await update("/cards/"+i,data);}
function encodeFile(file){
  return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(",")[1]);reader.onerror=reject;reader.readAsDataURL(file);});
}
async function openArts(i,face="front",search=true){
  artIndex=i; artFace=face; artOffset=0; bestOption=null;
  $("query").value="";$("art-upload").value="";$("official-confirm").checked=false;
  const c=current.entries.find(x=>x.index===i);
  $("art-title").textContent=(face==="back"?(c.back_name||c.name)+" · Reverso":c.name+" · Anverso");
  $("official-confirm-wrap").hidden=!c.requires_back;
  const canDeclareCustom=c.token&&!c.requires_back&&current.kind!=="custom_tokens"&&(face==="front"||Boolean(c.back_name))&&!(face==="front"?c.name:c.back_name||"").toLowerCase().startsWith("custom:");
  $("custom-token-face").checked=false;
  $("custom-token-face-wrap").hidden=!canDeclareCustom;
  $("custom-token-face-help").hidden=!canDeclareCustom;
  $("original-reference").textContent="Referencia original: "+(face==="back"?(c.back_name||c.name):c.name);
  $("lookup-name").value=face==="back"?(c.back_search_name||c.back_name||c.name):(c.search_name||c.name);
  const custom=current.kind==="custom_tokens";
  const localToken=c.token&&(face==="front"?c.name:c.back_name||"").toLowerCase().startsWith("custom:");
  const locked=custom||localToken||(c.requires_back&&face==="back");
  $("custom-edit-back").hidden=!((custom||(c.token&&c.name.toLowerCase().startsWith("custom:")&&!c.requires_back))&&face==="back");
  $("lookup-editor").hidden=locked;
  $("art-refresh").hidden=locked;
  $("art-best").hidden=locked;
  $("art-search").hidden=locked;
  $("arts").replaceChildren();$("more").hidden=true;
  $("art-status").textContent=c.requires_back?"Conserva las dos caras oficiales de la misma edición. Si falta una, puedes subirla manualmente.": "Puedes buscar versiones o subir una imagen propia.";
  if(custom||localToken)$("art-status").textContent="Sube una imagen propia. No se consultarán servicios externos.";
  $("art-dialog").showModal();
  await showSharedArts();
  if(search&&!locked)await arts(false);
}
async function showSharedArts(){
  $("shared-art-section").hidden=true;$("shared-arts").replaceChildren();
  if(!multiuser||current.kind==="custom_tokens")return;
  const records=await api("/api/projects/"+current.id+"/shared-arts/"+artIndex+"?face="+artFace);
  if(!records.length)return;
  $("shared-art-section").hidden=false;
  for(const a of records){
    const box=el("div",undefined,"card"),img=el("img");
    img.loading="lazy";img.alt=a.label;img.src=a.image_url;
    const label=el("small",(a.source?a.source+" · ":"")+a.label+" · "+a.dpi+" DPI · "+languageLabel(a.language_status)+(a.pair?" · dos caras oficiales":""));
    const button=el("button","Usar arte compartido");
    button.onclick=()=>run(async()=>{await changeCard(artIndex,{shared_art:a.id,face:artFace});$("art-dialog").close();},"Seleccionando arte guardado…");
    box.append(img,label,button);$("shared-arts").append(box);
  }
}
async function arts(append,fresh=false){
  if(!append){artOffset=0;bestOption=null;$("arts").replaceChildren();}
  $("art-status").textContent="Consultando MPC Autofill y Scryfall…";
  const r=await api("/api/projects/"+current.id+"/arts/"+artIndex+"?q="+encodeURIComponent($("query").value)+"&offset="+artOffset+"&face="+artFace+"&fresh="+(fresh?"1":"0"));
  if(!append)bestOption=r.options[0]||null;
  $("art-status").textContent=r.total?r.total+" versiones · sin idiomas no ingleses conocidos · estilo preferido primero":"Sin resultados. Prueba otro nombre de búsqueda, usa el nombre sin edición o sube la imagen manualmente.";
  for(const a of r.options){
    const box=el("div",undefined,"card"),img=el("img");img.loading="lazy";img.alt=a.label;img.referrerPolicy="no-referrer";
    if(/^https:\/\//.test(a.image_url))img.src=a.image_url;
    const b=el("button","Usar arte");b.onclick=()=>run(async()=>{await changeCard(artIndex,{art:a.value,face:artFace});$("art-dialog").close();},"Descargando arte…");
    box.append(img,el("small",a.label),el("small",languageLabel(a.language_status)),b);
    const c=current.entries.find(x=>x.index===artIndex);
    if(artFace==="front"&&!c.token&&!c.requires_back){const style=el("button","Preferir este estilo","secondary");style.onclick=()=>run(async()=>{await api("/api/projects/"+current.id+"/art-style/"+artIndex,{art:a.value,face:artFace});await refresh();await arts(false);},"Guardando estilo para nuevas cartas…");box.append(style);}
    $("arts").append(box);
  }
  artOffset+=r.options.length;$("more").hidden=artOffset>=r.total;
}
async function scanProjects(ids,fresh,best,scope=null){
  stopScan=false;
  $("scan-stop").hidden=false;$("scan-progress").hidden=false;
  const groups=[];
  for(const id of ids){const p=await api("/api/projects/"+id);const allowed=scope===null?null:new Set(scope[id]||[]);if(p.kind!=="custom_tokens")groups.push([id,p.name,p.entries.filter(c=>!c.excluded&&(allowed===null||allowed.has(c.index)))]);}
  const total=groups.reduce((sum,g)=>sum+g[2].length,0);
  const bar=$("scan-progress");bar.max=Math.max(1,total);bar.value=0;
  let done=0,errors=0,reset=fresh;
  try{
    outer: for(const [id,name,entries] of groups){
      for(let i=0;i<entries.length;i+=24){
        if(stopScan)break outer;
        const batch=entries.slice(i,i+24);
        $("scan-status").textContent=done+"/"+total+" · "+name+" · buscando "+batch.length+" referencias en paralelo";
        if($("operation-dialog").open)setOperationProgress("Consultando catálogo · "+name,done,total);
        try{
          const r=await api("/api/projects/"+id+"/scan-batch",{indexes:batch.map(c=>c.index),fresh,best,reset});
          reset=false;
          errors+=r.errors.length;
          for(const error of r.errors)console.warn(error);
        }catch(e){errors+=batch.length;console.warn(name,e);}
        done+=batch.length;bar.value=done;
        if($("operation-dialog").open)setOperationProgress("Consultando catálogo · "+name,done,total);
      }
    }
  }finally{
    $("scan-stop").hidden=true;
    $("scan-status").textContent=(stopScan?"Búsqueda detenida":"Búsqueda terminada")+" · "+done+"/"+total+" referencias"+(errors?" · "+errors+" errores":"");
    imageRevision++;invalidate();await refresh();
    if(current){current=await api("/api/projects/"+current.id);await drawDetail();}
  }
}

$("review-languages").onclick=()=>run(async()=>{
  if(!current||current.kind!=="deck")return;
  const id=current.id, entries=current.entries.filter(c=>!c.excluded);
  let done=0, errors=0;
  stopScan=false;$("scan-stop").hidden=false;
  const bar=$("scan-progress");bar.hidden=false;bar.max=Math.max(1,entries.length);bar.value=0;
  try{
    for(let i=0;i<entries.length;i+=24){
      if(stopScan)break;
      const batch=entries.slice(i,i+24);
      $("scan-status").textContent=done+"/"+entries.length+" · revisando metadatos de idioma";
      try{await api("/api/projects/"+id+"/review-languages",{indexes:batch.map(c=>c.index)});}catch(e){errors++;console.warn(e);}
      done+=batch.length;bar.value=done;
    }
  }finally{
    $("scan-stop").hidden=true;
    current=await api("/api/projects/"+id);
    const flagged=current.entries.filter(c=>!c.excluded&&[c.language_status,c.back_language_status].some(s=>s==="foreign"||s==="textless")).length;
    $("scan-status").textContent=(stopScan?"Revisión detenida":"Revisión terminada")+" · "+done+"/"+entries.length+" · "+flagged+" referencias señaladas"+(errors?" · "+errors+" lotes con error":"")+". No se cambiaron imágenes.";
    $("quality-filter").value="language";await drawDetail();
  }
},"Revisando idiomas sin cambiar imágenes…");

let removeId=null;
$("remove-project").onclick=()=>{
  if(!current||busy)return;
  removeId=current.id;
  $("remove-message").textContent="¿Eliminar «"+current.name+"»?";
  $("remove-dialog").showModal();
};
$("cancel-remove").onclick=()=>$("remove-dialog").close();
$("confirm-remove").onclick=()=>run(async()=>{
  const id=removeId;
  await api("/api/projects/"+id+"/remove",{confirm:true});
  selected.delete(id);current=null;invalidate();
  $("remove-dialog").close();$("detail").hidden=true;$("empty").hidden=false;
  await refresh();
  if(projects.length)await openProject(projects[0].id);
},"Eliminando proyecto…");
$("view-common-back").onclick=()=>{$("large-common-back").src=$("common-back-preview").src;$("back-preview-dialog").showModal();};
$("close-back-preview").onclick=()=>$("back-preview-dialog").close();
$("edit-common-back").onclick=()=>{$("project-settings").open=true;$("back").focus();};
async function loadTokenBank(){tokenBank=await api("/api/custom-token-bank");drawTokenBank();}
function drawTokenBank(){
  const q=$("token-bank-search").value.trim().toLocaleLowerCase(),filter=$("token-bank-filter").value;
  $("token-bank-items").replaceChildren();
  const items=tokenBank.filter(t=>t.name.toLocaleLowerCase().includes(q)&&(filter==="all"||t.scope===filter));
  $("token-bank-status").textContent=items.length+" fichas disponibles";
  for(const t of items){
    const card=el("div",undefined,"card"), faces=el("div",undefined,"faces");
    for(const [url,label] of [[t.front_url,"Anverso"],[t.back_url,"Reverso"]])if(url){const img=el("img");img.src=url;img.alt=t.name+" · "+label;img.loading="lazy";faces.append(img);}
    card.append(faces,el("span",t.name,"name"),el("small",(t.scope==="private"?"Personal":"Compartida")+" · "+(t.back_mode==="same"?"Mismo reverso":t.back_mode==="custom"?"Dos imágenes":"Reverso común del destino")));
    const add=el("button","Añadir al proyecto");add.onclick=()=>run(async()=>{
      if(current.kind!=="custom_tokens"&&t.scope==="private"&&!confirm("Al añadirla a un mazo normal, sus imágenes se compartirán. ¿Continuar?"))return;
      await update("/bank-token",{id:t.id,scope:t.scope,quantity:Number($("token-bank-qty").value),confirm:true});
      $("token-bank-dialog").close();
    },"Añadiendo ficha del banco…");card.append(add);
    if(t.scope==="private"){const share=el("button","Compartir","secondary");share.onclick=()=>run(async()=>{
      if(!confirm("¿Compartir esta ficha con todos los usuarios?"))return;
      await api("/api/custom-token-bank/share",{id:t.id,confirm:true});await loadTokenBank();
    },"Compartiendo ficha…");card.append(share);}
    $("token-bank-items").append(card);
  }
  if(!items.length)$("token-bank-items").append(el("p","No hay fichas con estos filtros.","empty-state"));
}
$("open-token-bank").onclick=()=>run(async()=>{$("token-bank-search").value="";$("token-bank-filter").value="all";$("token-bank-qty").value=1;await loadTokenBank();$("token-bank-dialog").showModal();},"Cargando banco…");
$("close-token-bank").onclick=()=>$("token-bank-dialog").close();
$("token-bank-search").oninput=drawTokenBank;
$("token-bank-filter").onchange=drawTokenBank;
function collectionDialog(importing){
  $("collection-title").textContent=importing?"Importar colección":"Exportar colección";
  $("collection-export-panel").hidden=importing;$("collection-import-panel").hidden=!importing;
  $("collection-file").value="";$("collection-dialog").showModal();
}
$("export-collection").onclick=()=>collectionDialog(false);
$("import-collection").onclick=()=>collectionDialog(true);
$("close-collection").onclick=()=>$("collection-dialog").close();
$("confirm-export").onclick=()=>{
  const link=el("a");link.href="/api/collection/export?full="+($("collection-full").checked?"1":"0");
  link.download="proxyforge-collection.zip";document.body.append(link);link.click();link.remove();$("collection-dialog").close();
};
$("confirm-import").onclick=async()=>{
  const file=$("collection-file").files[0];if(!file){$("collection-file").focus();return;}
  const settings=$("collection-settings").checked;
  $("collection-dialog").close();
  const result=await run(async()=>{
    const r=await trackedRequest("/api/collection/import?settings="+(settings?"1":"0"),{},file);
    displayPreferences(await api("/api/preferences"));await refresh();
    for(const project of r.imported)selected.add(project.id);
    if(r.imported.length)await openProject(r.imported[0].id);
    invalidate();drawProjects();
    return r;
  },"Importando colección",true);
  if(result){$("collection-result").textContent=result.imported.length+" proyectos importados · "+result.skipped.length+" ya existentes · "+result.missing+" referencias faltantes"+(result.errors.length?" · "+result.errors.length+" incidencias: "+result.errors.slice(0,3).join("; "):"");}
};
$("show-custom-upload").onclick=()=>{
  customUploadOpen=!customUploadOpen;$("custom-panel").hidden=!customUploadOpen;
  if(customUploadOpen)$("custom-name").focus();
};
function previewCustom(input,id){
  const img=$(id);if(img.dataset.url)URL.revokeObjectURL(img.dataset.url);
  const f=input.files[0];img.hidden=!f;
  if(f){img.dataset.url=URL.createObjectURL(f);img.src=img.dataset.url;}
  else{img.removeAttribute("src");delete img.dataset.url;}
}
$("custom-front").onchange=()=>{previewCustom($("custom-front"),"custom-front-preview");if(!$("custom-name").value&&$("custom-front").files[0])$("custom-name").value=$("custom-front").files[0].name.replace(/\.[^.]+$/,"");};
$("custom-back").onchange=()=>previewCustom($("custom-back"),"custom-back-preview");
function backMode(){const custom=$("custom-back-mode").value==="custom";$("custom-back-fields").hidden=!custom;$("custom-back").required=custom;}
$("custom-back-mode").onchange=backMode;
$("custom-token-form").onsubmit=e=>{e.preventDefault();run(async()=>{
  const front=$("custom-front").files[0],mode=$("custom-back-mode").value,back=$("custom-back").files[0];
  if(!front||mode==="custom"&&!back)throw new Error("Selecciona las imágenes necesarias.");
  if(multiuser&&current.kind!=="custom_tokens"&&!confirm("Las imágenes de esta ficha se añadirán al banco común. ¿Continuar?"))return;
  await update("/custom-tokens",{name:$("custom-name").value,quantity:Number($("custom-qty").value),back_mode:mode,front:await encodeFile(front),back:mode==="custom"?await encodeFile(back):null});
  $("custom-token-form").reset();backMode();previewCustom($("custom-front"),"custom-front-preview");previewCustom($("custom-back"),"custom-back-preview");
},"Guardando token personalizado…");};
$("custom-same-back").onclick=()=>run(async()=>{await changeCard(artIndex,{back_mode:"same"});$("art-dialog").close();},"Guardando reverso…");
$("custom-common-back").onclick=()=>run(async()=>{await changeCard(artIndex,{back_mode:"common"});$("art-dialog").close();},"Guardando reverso…");
function setDeckFiles(files){
  deckFiles=Array.from(files).filter(f=>/\.txt$/i.test(f.name));
  $("deck-file-list").textContent=deckFiles.map(f=>f.name).join(" · ");
  if(deckFiles.length!==files.length)status("Selecciona archivos TXT.",true);
}
$("deck-files").onchange=()=>setDeckFiles($("deck-files").files);
$("deck-drop").ondragover=e=>{e.preventDefault();$("deck-drop").classList.add("dragging");};
$("deck-drop").ondragleave=()=>$("deck-drop").classList.remove("dragging");
$("deck-drop").ondrop=e=>{e.preventDefault();$("deck-drop").classList.remove("dragging");setDeckFiles(e.dataTransfer.files);};
async function readDeckFile(file){
  if(file.size>2_000_000)throw new Error(file.name+": archivo demasiado grande.");
  const bytes=new Uint8Array(await file.arrayBuffer());
  let encoding="utf-8";
  if(bytes[0]===255&&bytes[1]===254)encoding="utf-16le";
  if(bytes[0]===254&&bytes[1]===255)encoding="utf-16be";
  try{return new TextDecoder(encoding,{fatal:true}).decode(bytes);}
  catch(e){if(encoding!=="utf-8")throw e;return new TextDecoder("windows-1252").decode(bytes);}
}
$("import").onclick=()=>run(async()=>{
  const urls=$("urls").value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  if(!urls.length&&!$("decktext").value.trim()&&!deckFiles.length)throw new Error("Introduce un enlace, una lista o un TXT.");
  if(deckFiles.length>50)throw new Error("Máximo 50 archivos por importación.");
  if(deckFiles.reduce((n,f)=>n+f.size,0)>10_000_000)throw new Error("Máximo 10 MB de listas por importación.");
  const lists=await Promise.all(deckFiles.map(async f=>({name:f.name.replace(/\.txt$/i,""),text:await readDeckFile(f)})));
  const r=await trackedRequest("/api/import",{urls,text:$("decktext").value,name:$("name").value||"mazo",lists,include_sideboard:$("include-sideboard").checked,tokens:$("tokens").checked,respect_printing:$("import-art-mode").value==="printing"});
  setOperationProgress("Actualizando biblioteca y vistas previas");
  for(const p of r.projects)selected.add(p.id);
  invalidate();await refresh();
  const reused=r.projects.reduce((n,p)=>n+p.reused_entries,0), missing=r.projects.reduce((n,p)=>n+p.unique_missing_faces,0), pending=r.projects.reduce((n,p)=>n+(p.missing_entries||0),0);
  $("import-report").textContent=r.projects.length?`Banco de imágenes: ${reused} referencias reutilizadas · ${missing} imágenes buscadas · ${pending?pending+" referencias pendientes de revisión":"Sin referencias faltantes"}.`:"";
  if(r.projects.length)await openProject(r.projects.at(-1).id);
  if(r.errors.length)throw new Error(r.errors.join("\n"));
  $("urls").value="";$("decktext").value="";$("deck-files").value="";deckFiles=[];$("deck-file-list").textContent="";
},"Importando mazos",true);
$("generate").onclick=async()=>{
let fileCount=0;
const ready=await run(async()=>{
  if(!selected.size&&!selectedShared.size)throw new Error("Selecciona al menos un mazo.");
  const sheets=sheetsPerPDF();
  if(!Number.isInteger(sheets)||sheets<0||sheets>100||($("sheets-per-pdf").value==="custom"&&sheets===0))
    throw new Error("Introduce entre 1 y 100 hojas por PDF.");
  const r=await trackedRequest("/api/order",{
    ids:projects.filter(p=>selected.has(p.id)).map(p=>p.id),
    shared:printShares.incoming.filter(p=>selectedShared.has(shareKey(p))).map(p=>({owner:p.owner,id:p.id})),
    temporary:true,sheets_per_pdf:sheets
  });
  const list=$("download-list");list.replaceChildren();printJob=r.job;fileCount=r.files.length;
  for(const file of r.files){
    const link=el("a",file.name+" · "+file.cards+" cartas · "+(file.bytes/1048576).toFixed(1)+" MiB");
    link.href=file.url;link.download=file.name;list.append(link);
  }
  $("download-files").hidden=false;
  // Browser native streaming: no large JavaScript Blob. Multiple downloads
  // require explicit clicks to avoid browser pop-up/download restrictions.
  return true;
},"Generando PDF para Soriano",true);
if(ready){
  if(fileCount===1&&preferences.auto_download_pdf)$("download-list").firstElementChild.click();
  status(fileCount===1?"PDF listo. Guárdalo antes de que caduque.":fileCount+" PDFs listos. Descarga cada archivo y confirma cuando estén guardados.");
}
};
$("rename").onclick=()=>run(()=>update("",{name:$("project-name").value}),"Guardando…");
$("back").onchange=()=>run(()=>update("",{common_back:$("back").value}),"Guardando reverso…");
$("upload").onchange=()=>run(async()=>{const f=$("upload").files[0];if(f)await update("",{image:await encodeFile(f)});$("upload").value="";},"Guardando reverso…");
$("retry").onclick=()=>run(()=>update("/retry",{}),"Reintentando imágenes…");
$("deck-tab").onclick=()=>{showTokens=false;missingOnly=false;drawCards();};
$("token-tab").onclick=()=>{showTokens=true;missingOnly=false;drawCards();};
$("missing-tab").onclick=()=>{missingOnly=true;drawCards();};
$("card-filter").oninput=()=>{if(current)drawCards();};
$("quality-filter").onchange=()=>{if(current)drawCards();};
$("scan-all").onclick=()=>run(()=>scanProjects([current.id],true,false),"Buscando todas las versiones…");
$("best-all").onclick=()=>run(()=>scanProjects([current.id],false,true,{[current.id]:current.entries.filter(c=>!c.front).map(c=>c.index)}),"Buscando artes faltantes…");
$("scan-stop").onclick=()=>{stopScan=true;};
let styleScope=[];
async function openStyleReplacement(all){
  styleScope=all?projects.filter(p=>p.kind!=="custom_tokens").map(p=>p.id):(current&&current.kind!=="custom_tokens"?[current.id]:[]);
  if(!styleScope.length)throw new Error("No hay mazos para actualizar.");
  const style=await api("/api/art-style");
  $("replace-style-scope").textContent=all?"Toda la colección · "+styleScope.length+" mazos":current.name;
  $("replace-style-description").textContent="Estilo: "+styleLabel(style);
  $("allow-similar").checked=false;
  $("replace-style-dialog").showModal();
}
$("replace-library").onclick=()=>run(()=>openStyleReplacement(true),"Preparando sustitución…");
$("replace-project").onclick=()=>run(()=>openStyleReplacement(false),"Preparando sustitución…");
$("cancel-style").onclick=()=>$("replace-style-dialog").close();
$("confirm-style").onclick=()=>run(async()=>{
  const similar=$("allow-similar").checked, ids=[...styleScope];
  $("replace-style-dialog").close();
  if(!current||current.kind==="custom_tokens")await openProject(ids[0]);
  const groups=[],seen=new Set();
  for(const id of ids){
    const p=await api("/api/projects/"+id);
    const entries=p.entries.filter(c=>{
      if(c.token||c.excluded||c.requires_back||c.back_name||!c.front||(c.art||"").startsWith("file:"))return false;
      const key=c.bank_key;
      if(!multiuser&&seen.has(key))return false;
      seen.add(key);return true;
    });
    groups.push([id,p.name,entries]);
  }
  const total=groups.reduce((n,g)=>n+g[2].length,0), counts={replaced:0,unchanged:0,no_match:0,failed:0,skipped:0};
  const bar=$("scan-progress");bar.hidden=false;bar.max=Math.max(1,total);bar.value=0;
  stopScan=false;$("scan-stop").hidden=false;
  let done=0;
  try{
    outer:for(const [id,name,entries] of groups){
      for(let i=0;i<entries.length;i+=24){
        if(stopScan)break outer;
        const batch=entries.slice(i,i+24);
        $("scan-status").textContent=done+"/"+total+" · "+name+" · aplicando estilo preferido";
        try{
          const r=await api("/api/projects/"+id+"/replace-style",{indexes:batch.map(c=>c.index),confirm:true,allow_similar:similar});
          for(const k of Object.keys(counts))counts[k]+=r[k]||0;
          for(const error of r.errors)console.warn(error);
        }catch(e){counts.failed+=batch.length;console.warn(e);}
        done+=batch.length;bar.value=done;
      }
    }
  }finally{
    $("scan-stop").hidden=true;
    $("scan-status").textContent=(stopScan?"Sustitución detenida":"Sustitución terminada")+" · "+done+"/"+total+" · "+counts.replaced+" sustituidas · "+counts.unchanged+" ya coinciden · "+counts.no_match+" sin coincidencia · "+counts.failed+" fallidas · "+counts.skipped+" omitidas";
    imageRevision++;invalidate();await refresh();
    if(current){current=await api("/api/projects/"+current.id);await drawDetail();}
  }
},"Aplicando estilo a imágenes existentes…");

function openTokenList(removeKey=null){
  if(busy||!current||current.kind!=="deck")return;
  $("token-list-text").value=current.token_list.filter(t=>t.key!==removeKey).map(t=>t.quantity+" "+t.name).join("\n");
  $("token-list-status").textContent=removeKey?"Ficha quitada de la lista. Guarda para volver a combinar todas las caras.":"";
  $("token-list-dialog").showModal();
}
$("edit-token-list").onclick=()=>openTokenList();
$("cancel-token-list").onclick=()=>$("token-list-dialog").close();
$("save-token-list").onclick=()=>{
  const text=$("token-list-text").value;
  if(!text.trim()&&!confirm("¿Quitar todas las fichas de este mazo? Las imágenes se conservan."))return;
  run(async()=>{
    $("token-list-status").textContent="Resolviendo fichas y combinando caras…";
    try{
      await update("/token-list",{text,confirm:true});
      $("token-list-dialog").close();
      $("scan-status").textContent="Lista de fichas actualizada · "+current.tokens+" cartas de doble cara";
    }catch(e){$("token-list-status").textContent=e.message;throw e;}
  },"Guardando lista de fichas…");
};
$("reduce-tokens").onclick=()=>{if(confirm("¿Reducir las cantidades de fichas reconocidas según los generadores del mazo? Se conservan las imágenes, los reversos y las fichas excluidas."))run(()=>update("/reduce-tokens",{confirm:true}),"Calculando cantidades de fichas…");};
$("token-form").onsubmit=e=>{e.preventDefault();run(async()=>{await update("/tokens",{name:$("token-name").value,back:$("token-back").value,quantity:Number($("token-qty").value)});$("token-form").reset();},"Añadiendo ficha…");};
$("close-art").onclick=()=>$("art-dialog").close();
async function saveLookup(value){
  const c=current.entries.find(x=>x.index===artIndex);
  if(!c)throw new Error("Carta no encontrada.");
  if(artFace==="back"&&c.requires_back)throw new Error("Busca las dos caras oficiales desde el anverso.");
  const field=artFace==="back"?"back_search_name":"search_name";
  await changeCard(artIndex,{[field]:value});
  const updated=current.entries.find(x=>x.index===artIndex);
  $("lookup-name").value=artFace==="back"?(updated.back_search_name||updated.back_name):(updated.search_name||updated.name);
  $("query").value="";
  await arts(false,true);
}
$("lookup-form").onsubmit=e=>{e.preventDefault();run(()=>saveLookup($("lookup-name").value),"Buscando por nombre alternativo…");};
$("lookup-clean").onclick=()=>run(()=>{const c=current.entries.find(x=>x.index===artIndex);return saveLookup(artFace==="back"?c.back_clean_name:c.clean_name);},"Buscando nombre sin edición…");
$("lookup-reset").onclick=()=>run(()=>saveLookup(null),"Restaurando búsqueda original…");
$("art-search").onsubmit=e=>{e.preventDefault();run(()=>arts(false),"Buscando artes…");};
$("more").onclick=()=>run(()=>arts(true),"Buscando más artes…");
$("art-refresh").onclick=()=>run(()=>arts(false,true),"Buscando desde cero…");
$("art-best").onclick=()=>run(async()=>{$("query").value="";await arts(false);},"Mostrando estilo preferido…");
$("save-art-upload").onclick=()=>run(async()=>{const f=$("art-upload").files[0];if(!f)throw new Error("Selecciona una imagen.");if(f){await changeCard(artIndex,{image:await encodeFile(f),face:artFace,confirm_official:$("official-confirm").checked,custom_token_face:$("custom-token-face").checked});$("art-dialog").close();}},"Guardando imagen…");
$("edit-preference").onclick=()=>run(async()=>{
  const style=await api("/api/art-style");$("style-frame").value=style.frame;$("style-source").value=style.source;$("style-keywords").value=style.keywords||"";
  $("style-preference-dialog").showModal();
},"Cargando estilo…");
$("cancel-preference").onclick=()=>$("style-preference-dialog").close();
$("style-preference-form").onsubmit=e=>{e.preventDefault();run(async()=>{
  await api("/api/art-style",{source:$("style-source").value,frame:$("style-frame").value,keywords:$("style-keywords").value});
  await refresh();$("style-preference-dialog").close();
},"Guardando estilo…");};
$("user-preferences-form").onsubmit=e=>{e.preventDefault();run(async()=>{
  const data=Object.fromEntries(Object.entries(preferenceFields).map(([key,id])=>[key,$(id).checked]));
  displayPreferences(await api("/api/preferences",data));
},"Guardando preferencias…");};
$("logout").onclick=()=>run(async()=>{await api("/api/logout",{});window.location.replace("/");},"Cerrando sesión…");
run(async()=>{
  const me=await api("/api/me");multiuser=me.multiuser;
  $("import-collection").hidden=!multiuser;$("print-share-panel").hidden=!multiuser;
  displayPreferences(await api("/api/preferences"));
  $("account-name").hidden=!multiuser;$("account-name").textContent="Usuario: "+me.username;$("logout").hidden=!multiuser;
  await refresh();await refreshPrintShares();if(projects.length){selected.add(projects[0].id);await openProject(projects[0].id);}
},"Cargando proyectos…");
