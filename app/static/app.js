const $ = id => document.getElementById(id);
const selected = new Map();
let running = false;
function conversationKey(caseId){return `lexia-conversation-${caseId}`;}
function conversationId(caseId){
  const key=conversationKey(caseId);
  let id=localStorage.getItem(key);
  if(!id){id=crypto.randomUUID();localStorage.setItem(key,id);}
  return id;
}
async function loadConversation(caseId){
  $('chatMessages').replaceChildren();show('empty');
  if(!caseId)return;
  try{
    const state=await fetch(`/api/cases/${caseId}/conversation`);
    if(!state.ok)throw new Error('Não foi possível recuperar a conversa salva.');
    const saved=await state.json();
    const active=saved.conversation_id||conversationId(caseId);
    localStorage.setItem(conversationKey(caseId),active);
    const response=await fetch(`/api/cases/${caseId}/answers?conversation_id=${encodeURIComponent(active)}`);
    if(!response.ok)throw new Error('Não foi possível carregar o histórico da conversa.');
    const {answers}=await response.json();
    const recent=answers.slice(0,200).reverse();
    for(const item of recent){
      const answer=await fetch(`/api/cases/${caseId}/answers/${item.id}`);
      if(!answer.ok)continue;
      if($('caseSelect').value!==caseId||conversationId(caseId)!==active)return;
      const result=await answer.json();appendChatExchange(result.question,result,caseId,result.kind==='comparison');
    }
  }catch(error){intelMessage(error.message||'Não foi possível recuperar a conversa salva.');}
}

function safe(s){return String(s).replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function show(id){ $(id).classList.remove('hidden'); }
function hide(id){ $(id).classList.add('hidden'); }
function fileId(file){return `${file.name}-${file.size}-${file.lastModified}`;}
function appendFiles(files){
  for (const f of files) {
    if(!/\.(pdf|docx|pptx|xlsx|csv|tsv|png|jpg|jpeg|tif|tiff|txt|md|log|yaml|yml|toml|ini|sql|json|xml|html|htm|eml|rtf|mp3|wav|m4a|ogg|flac|webm)$/i.test(f.name)) continue;
    selected.set(fileId(f), f);
  }
  renderFiles();
}
function renderFiles(){
  $('fileList').replaceChildren();
  for (const [key, file] of selected.entries()) {
    const row = document.createElement('div'); row.className='file';
    const icon=document.createElement('span');icon.className='file-icon';icon.textContent='◈';
    const name=document.createElement('span');name.className='file-name';name.textContent=`${file.name} · ${(file.size/1024/1024).toFixed(2)} MB`;
    const remove=document.createElement('button');remove.type='button';remove.textContent='×';remove.title='Remover';remove.disabled=running;
    remove.addEventListener('click',()=>{selected.delete(key);renderFiles();});
    row.append(icon,name,remove);$('fileList').append(row);
  }
  if($('intelUpload'))$('intelUpload').disabled=!$('caseSelect').value||selected.size===0;
}
const zone=$('dropzone');
zone.onclick=()=>$('fileInput').click();
if($('matterPicker'))$('matterPicker').onclick=()=>$('fileInput').click();
zone.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();$('fileInput').click();}};
zone.ondragover=e=>{e.preventDefault();zone.classList.add('drag');};
zone.ondragleave=e=>{e.preventDefault();zone.classList.remove('drag');};
zone.ondrop=e=>{e.preventDefault();zone.classList.remove('drag');appendFiles(e.dataTransfer.files);};
$('fileInput').onchange=e=>{appendFiles(e.target.files);e.target.value='';};

async function health(){
  try {
    const r=await fetch('/api/health'); const body=await r.json();
    const options=body.models?.length ? body.models : [body.default_model||'qwen3.5:9b'];
    $('model').replaceChildren();
    for (const m of options) {
      const opt=document.createElement('option');opt.value=m;opt.textContent=m;
      if(m===body.default_model) opt.selected=true;
      $('model').append(opt);
    }
    $('ollamaStatus').textContent=body.provider!=='ollama'
      ? (!body.configured ? `⚠ Chave de ${body.provider} ausente no servidor`
        : body.fallback_provider==='ollama' && !body.fallback_available
          ? `⚠ ${body.provider} principal configurado · Ollama de fallback indisponível`
          : `${body.provider} · ${body.default_model}${body.fallback_provider==='ollama'?' · Ollama de apoio':''}`)
      : (body.ollama ? `Ollama · ${body.models.length} modelo(s)` : 'Serviço local indisponível');
  }catch(e){ $('ollamaStatus').textContent='Provedor indisponível'; }
}
$('refreshModels').onclick=health;
async function loadCases(){
  const r=await fetch('/api/cases');if(!r.ok)return;
  const current=$('caseSelect').value;
  $('caseSelect').replaceChildren(new Option('Análise avulsa',''));
  for(const item of await r.json())$('caseSelect').add(new Option(item.name,item.id));
  $('caseSelect').value=current;
  updateCaseActions();
}
function updateCaseActions(){
  const id=$('caseSelect').value;
  $('deleteCase').disabled=!id;
  $('exportCase').href=id?`/api/cases/${id}/export`:'#';
  $('exportCase').setAttribute('aria-disabled',String(!id));
}
$('exportCase').addEventListener('click',event=>{if(!$('caseSelect').value)event.preventDefault();});
$('deleteCase').onclick=async()=>{
  const id=$('caseSelect').value, name=$('caseSelect').selectedOptions[0]?.textContent;
  if(!id||!confirm(`Excluir permanentemente o caso “${name}”, seus documentos, respostas e análises? Baixe o arquivo completo antes se quiser guardar uma cópia.`))return;
  $('deleteCase').disabled=true;
  try{
    const response=await fetch(`/api/cases/${id}`,{method:'DELETE'});
    if(!response.ok){const body=await response.json();throw new Error(body.detail||'Não foi possível excluir o caso.');}
    sessionStorage.removeItem('lexia-case-id');localStorage.removeItem(conversationKey(id));history.replaceState(null,'',location.pathname);
    $('caseSelect').value='';await loadCases();await loadIntelDocuments();
    $('chatMessages').replaceChildren();show('empty');
    $('caseActionMessage').textContent='Caso e dados associados excluídos.';
  }catch(error){$('caseActionMessage').textContent=error.message;updateCaseActions();}
};
$('createCase').onclick=async()=>{
  const name=$('caseName').value.trim();if(!name){$('caseName').focus();return;}
  const body=new FormData();body.append('name',name);
  const r=await fetch('/api/cases',{method:'POST',body});
  if(!r.ok){intelMessage('Não foi possível criar o caso. Verifique o nome e tente novamente.');return;}
  const item=await r.json();await loadCases();$('caseSelect').value=item.id;updateCaseActions();location.hash=`caso=${item.id}`;$('caseName').value='';await loadIntelDocuments();syncSelectedContext();await loadConversation(item.id);
};
if($('saveCase'))$('saveCase').onclick=()=>$('createCase').click();
if($('caseName'))$('caseName').addEventListener('keydown',event=>{if(event.key==='Enter')$('createCase').click();});
function progress(message, value){
  show('progressPanel');hide('empty');hide('error');hide('result');
  $('progressText').textContent=message;
  $('progressFill').style.width=`${Math.max(0, Math.min(value,100))}%`;
  $('progressPercent').textContent=`${value}%`;
}
function done(data,id){
  hide('progressPanel');show('result');hide('empty');
  $('numFiles').textContent=data.documentos;
  $('numChunks').textContent=`${data.trechos_analisados}/${data.trechos_totais}`;
  $('numEvidence').textContent=data.evidencias_verificadas;
  $('wordLink').href=`/api/jobs/${id}/download/docx`;
  $('jsonLink').href=`/api/jobs/${id}/download/json`;
  $('warnings').replaceChildren();
  for (const warning of [...data.avisos, ...data.falhas.slice(0,5)]) {
    const div=document.createElement('div');div.className='warning';div.textContent=warning;$('warnings').append(div);
  }
  $('sections').replaceChildren();
  for (const section of data.secoes) {
    const details=document.createElement('details');details.className='section-preview';
    const summary=document.createElement('summary');summary.textContent=`${section.nome} · ${section.pontos.length} ponto(s)`;
    const list=document.createElement('ul');
    for (const point of section.pontos.slice(0,12)) {
      const li=document.createElement('li');li.textContent=point.texto;
      const ref=document.createElement('small');ref.textContent=`Fontes: ${point.fontes.join(', ')} · ${point.natureza}`;
      li.append(ref);list.append(li);
    }
    if(!section.pontos.length){
      const li=document.createElement('li');
      li.textContent='Nenhuma evidência verificada foi classificada para esta seção. Consulte o inventário completo abaixo.';
      list.append(li);
    }
    details.append(summary,list);$('sections').append(details);
  }
  const evidenceList=$('evidenceInventoryList');
  evidenceList.replaceChildren();
  const evidence=data.evidencias||[];
  $('evidenceInventorySummary').textContent=`Inventário completo · ${evidence.length} evidência(s) com citação verificada`;
  for(const item of evidence){
    const li=document.createElement('li');
    li.textContent=`${item.evidencia_id} · ${item.titulo} — ${item.descricao}`;
    const quote=document.createElement('blockquote');
    quote.textContent=`“${item.citacao_literal}”`;
    const source=document.createElement('small');
    source.textContent=`Fonte: ${item.arquivo}, ${item.localizacao} · ${item.natureza} · ${item.importancia}`;
    li.append(quote,source);evidenceList.append(li);
  }
  $('evidenceInventory').classList.toggle('hidden',evidence.length===0);
  const notice=document.createElement('article');notice.className='chat-message assistant';notice.textContent='Análise jurídica concluída. O relatório completo está disponível abaixo.';const reportLink=document.createElement('a');reportLink.className='chat-report-link';reportLink.href=`/api/jobs/${id}/download/docx`;reportLink.textContent='Baixar relatório Word';notice.append(reportLink);$('chatMessages').append(notice);
}
function liveEvent(event){
  if(event.type==='evidence' && event.evidence?.length){
    $('sections').replaceChildren();
    const details=document.createElement('details');details.className='section-preview';details.open=true;
    const summary=document.createElement('summary');summary.textContent=`Evidências verificadas · ${event.total}`;
    const list=document.createElement('ul');
    for(const item of event.evidence){const li=document.createElement('li');li.textContent=`${item.titulo}: ${item.descricao}`;const ref=document.createElement('small');ref.textContent=`Fonte: ${item.arquivo}, ${item.localizacao} · citação literal verificada`;li.append(ref);list.append(li);}
    details.append(summary,list);$('sections').append(details);show('result');
    $('numEvidence').textContent=event.total;
  }else if(event.type==='section' && event.section){
    let details=[...$('sections').querySelectorAll('.section-preview')].find(node=>node.dataset.section===event.section.nome);
    if(!details){details=document.createElement('details');details.className='section-preview';details.dataset.section=event.section.nome;details.open=true;const summary=document.createElement('summary');details.append(summary,document.createElement('ul'));$('sections').append(details);show('result');}
    details.querySelector('summary').textContent=`${event.section.nome} · ${event.section.pontos.length} ponto(s)`;
    const list=details.querySelector('ul');list.replaceChildren();for(const point of event.section.pontos){const li=document.createElement('li');li.textContent=point.texto;const ref=document.createElement('small');ref.textContent=`Fontes: ${point.fontes.join(', ')} · ${point.natureza}`;li.append(ref);list.append(li);}
  }
}
async function run(){
  if(running || selected.size===0) return;
  const arr=[...selected.values()];
  if(arr.length>100||arr.some(f=>f.size>30*1024*1024)||arr.reduce((a,f)=>a+f.size,0)>120*1024*1024){
    show('error');$('error').textContent='Limite: 100 arquivos, 30 MB cada e 120 MB no total.';return;
  }
  running=true;renderFiles();if($('startBtn'))$('startBtn').textContent='Análise em andamento…';progress('Carregando documentos',2);
  try{
    const body=new FormData();arr.forEach(f=>body.append('files',f));body.append('model',$('model').value);body.append('enable_ocr',$('intelOcr').checked?'true':'false');body.append('case_id',$('caseSelect').value);
    const res=await fetch('/api/jobs',{method:'POST',body});
    if(!res.ok)throw new Error((await res.text()).slice(0,250));
    const job=await res.json();
    const source=new EventSource(`/api/jobs/${job.id}/events`);
    source.onmessage=event=>{try{liveEvent(JSON.parse(event.data));}catch{}};
    while(true){
      await new Promise(resolve=>setTimeout(resolve,800));
      const resp=await fetch(`/api/jobs/${job.id}`);if(!resp.ok)throw new Error('A análise expirou ou não foi encontrada.');
      const d=await resp.json();if(d.events?.length)liveEvent(d.events[d.events.length-1]);
      if(d.status==='done'){source.close();done(d.result,job.id);break;}
      if(d.status==='error'){source.close();throw new Error(`${d.error||'Não foi possível concluir a análise.'}${d.error_id?` (código ${d.error_id})`:''}`);}
      progress(d.message,d.progress);if(d.events?.length)show('result');
    }
  }catch(e){hide('progressPanel');hide('result');const error=document.createElement('div');error.className='chat-message assistant chat-error';error.textContent=e.message;$('chatMessages').append(error);hide('empty');}
  finally{running=false;if($('startBtn'))$('startBtn').textContent='Iniciar análise jurídica';renderFiles();}
}
if($('startBtn'))$('startBtn').onclick=run;
health();
loadLibrary();
loadCases().then(async()=>{const match=location.hash.match(/^#caso=([a-f0-9]{32})$/i);const savedCase=sessionStorage.getItem('lexia-case-id');if(match)$('caseSelect').value=match[1];else if(savedCase&&[...$('caseSelect').options].some(option=>option.value===savedCase))$('caseSelect').value=savedCase;updateCaseActions();await loadIntelDocuments();syncSelectedContext();await loadConversation($('caseSelect').value);});

const libraryMessage = message => { $('libraryMessage').textContent = message; };
const intelMessage = message => { $('intelMessage').textContent=message; };
$('caseSelect').addEventListener('change',()=>{const value=$('caseSelect').value;if(value)location.hash=`caso=${value}`;else history.replaceState(null,'',location.pathname);updateCaseActions();loadIntelDocuments();loadConversation(value);});

async function loadIntelDocuments(){
  const caseId=$('caseSelect').value;
  $('intelDocuments').replaceChildren();
  $('intelCaseHint').textContent=caseId?'A cada pedido, consulto os documentos do caso e as referências pertinentes da biblioteca.':'Selecione um caso para habilitar a conversa.';
  for(const id of ['intelUpload','intelAsk'])$(id).disabled=!caseId;
  if(!caseId){$('matterCount').textContent='0';syncSelectedContext();return;}
  await loadReview(caseId);
  try{
    const response=await fetch(`/api/cases/${caseId}/documents`);
    if(!response.ok)throw new Error();
    const {documents}=await response.json();
    if($('caseSelect').value!==caseId)return;
    $('matterCount').textContent=documents.length;
    if(!documents.length){$('intelDocuments').innerHTML='<p class="list-empty">Os arquivos adicionados aparecerão aqui.</p>';syncSelectedContext();return;}
    $('intelDocuments').replaceChildren();
    for(const item of documents){
      const row=document.createElement('div');row.className='matter-row';
      row.dataset.documentId=item.id;
      const icon=document.createElement('span');icon.className='matter-document-icon';icon.innerHTML='<svg viewBox="0 0 18 20"><path d="M3 1.5h8l4 4V18H3zM11 1.5V6h4M6 10h6M6 13h6"/></svg>';
      const info=document.createElement('div');info.className='matter-info';
      const title=document.createElement('strong');title.textContent=item.name;
      const detail=document.createElement('small');detail.textContent=`${item.pages||0} página(s) · ${item.chunks||0} trechos · ${(item.entities||[]).length} entidades`;
      info.append(title,detail);
      if(item.warnings.length){const warning=document.createElement('small');warning.textContent=item.warnings.join(' ');warning.title=warning.textContent;info.append(warning);}
      const actions=document.createElement('div');actions.className='matter-actions';const link=document.createElement('a');link.href=`/api/cases/${caseId}/documents/${item.id}/download`;link.target='_blank';link.rel='noopener';link.textContent='Abrir';
      const remove=document.createElement('button');remove.type='button';remove.textContent='Excluir';remove.setAttribute('aria-label',`Excluir ${item.name}`);
      remove.onclick=async()=>{if(!confirm(`Excluir "${item.name}" deste caso?`))return;const r=await fetch(`/api/cases/${caseId}/documents/${item.id}`,{method:'DELETE'});intelMessage(r.ok?'Documento excluído.':'Não foi possível excluir.');await loadIntelDocuments();};
      actions.append(link,remove);row.append(icon,info,actions);$('intelDocuments').append(row);
    }
    syncSelectedContext();
  }catch{intelMessage('Não foi possível carregar os documentos. Verifique se o banco de dados está disponível.');}
}

async function loadReview(caseId){
  const target=$('reviewTimeline');target.replaceChildren();$('reviewStatus').textContent='';
  if(!caseId)return;
  try{
    const response=await fetch(`/api/cases/${caseId}/review`);
    if(!response.ok)throw new Error('Linha do tempo indisponível.');
    const data=await response.json();if($('caseSelect').value!==caseId)return;
    $('reviewStatus').textContent=data.approved?'Documentos confirmados para análise.':'Confira as datas nos originais antes de confirmar.';
    for(const event of data.timeline){
      const row=document.createElement('p');row.className='matter-row';
      row.textContent=`${event.date} · ${event.excerpt} — ${event.name}, ${event.location}`;
      target.append(row);
    }
    if(!data.timeline.length)target.textContent='Nenhuma data reconhecida; confira os documentos originais.';
  }catch(error){$('reviewStatus').textContent=error.message;}
}
$('approveCase').onclick=async()=>{
  const id=$('caseSelect').value;if(!id){intelMessage('Selecione um caso.');return;}
  const response=await fetch(`/api/cases/${id}/review/approve`,{method:'POST'});
  const data=await response.json();$('reviewStatus').textContent=response.ok?'Informações confirmadas. A análise está disponível.':data.detail;
};

$('calcRun').onclick=async()=>{
  const caseId=$('caseSelect').value;
  if(!caseId){$('calcResult').textContent='Selecione um caso.';return;}
  const values=$('calcValues').value.split(/[;\n]+/).map(value=>value.trim()).filter(Boolean);
  const payload={operation:$('calcOperation').value,values,rate:$('calcRate').value.trim()||null,periods:Number($('calcPeriods').value)};
  try{
    const response=await fetch(`/api/cases/${caseId}/calculate`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    const data=await response.json();if(!response.ok)throw new Error(data.detail||'Não foi possível calcular.');
    $('calcResult').textContent=`Resultado: ${data.result} · ${data.rounding}. Valores informados manualmente.`;
    const chart=$('calcChart');chart.replaceChildren();
    const numbers=values.map(value=>Number(value.replace(/\./g,'').replace(',','.')));
    const maximum=Math.max(...numbers.map(Math.abs),1);
    numbers.forEach((number,index)=>{const row=document.createElement('div');row.style.margin='4px 0';row.textContent=`${index+1}: ${values[index]}`;const bar=document.createElement('div');bar.style.cssText='height:8px;background:#527ca7;border-radius:3px';bar.style.width=`${Math.max(1,Math.abs(number)/maximum*100)}%`;row.append(bar);chart.append(row);});
  }catch(error){$('calcResult').textContent=error.message;}
};

$('intelUpload').onclick=async()=>{
  const caseId=$('caseSelect').value, files=[...selected.values()];
  if(!caseId){intelMessage('Selecione um caso.');return;}
  if(!files.length){$('fileInput').click();return;}
  if(files.length>100||files.some(f=>f.size>30*1024*1024)||files.reduce((n,f)=>n+f.size,0)>120*1024*1024){intelMessage('Limite: 100 arquivos, 30 MB cada e 120 MB por envio.');return;}
  const body=new FormData();files.forEach(file=>body.append('files',file));body.append('enable_ocr',$('intelOcr').checked?'true':'false');
  $('intelUpload').disabled=true;intelMessage('Lendo e indexando documentos. Isso pode levar alguns minutos…');
  try{
    const response=await fetch(`/api/cases/${caseId}/documents`,{method:'POST',body});
    const result=await response.json();if(!response.ok)throw new Error(result.detail||'Falha no envio.');
    intelMessage(`${result.documents.length} documento(s) adicionado(s).${result.failures.length?` ${result.failures.length} não pôde(puderam) ser lido(s).`:''}`);
    selected.clear();renderFiles();await loadIntelDocuments();
  }catch(error){intelMessage(error.message||'Não foi possível adicionar os documentos.');}
  finally{$('intelUpload').disabled=false;}
};

async function askIntel(compare){
  const caseId=$('caseSelect').value, question=$('intelQuestion').value.trim();
  const ids=[...$('intelDocuments').querySelectorAll('[data-document-id]')].map(row=>row.dataset.documentId);
  if(!caseId){$('caseSelect').focus();return;}
  if(!question){$('intelQuestion').focus();return;}
  if(compare&&ids.length<2){intelMessage('Selecione pelo menos dois documentos na lista para comparar.');return;}
  if(!ids.length){intelMessage('Selecione ao menos um documento na lista.');return;}
  $('intelAsk').disabled=true;$('intelQuestion').disabled=true;
  show('progressPanel');$('progressText').textContent='Consultando os documentos…';$('progressFill').style.width='35%';$('progressPercent').textContent='…';
  try{
    const shouldCompare=compare||(/\b(compare|comparar|diferenças|diferença)\b/i.test(question)&&ids.length>1);
    const active=conversationId(caseId);
    const response=await fetch(`/api/cases/${caseId}/${shouldCompare?'compare':'analyze'}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question,document_ids:ids,model:$('model').value,conversation_id:active})});
    const payload=await response.json();if(!response.ok)throw new Error(payload.detail||'Não foi possível concluir a consulta.');
    const result=payload.analysis||payload;
    const saved=await fetch(`/api/cases/${caseId}/conversation`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({conversation_id:active})});
    if(!saved.ok)throw new Error('A resposta foi gerada, mas a conversa não pôde ser salva como ativa.');
    appendChatExchange(question,result,caseId,shouldCompare);$('intelQuestion').value='';$('intelQuestion').style.height='auto';
    if(payload.advice){const note=document.createElement('div');note.className='chat-message assistant';note.textContent=`Apoio à decisão: ${payload.advice.summary}\n${payload.advice.options.map(option=>`• ${option.action}: ${option.reason}`).join('\n')}`;$('chatMessages').append(note);}
  }catch(error){const node=document.createElement('div');node.className='chat-message assistant chat-error';node.textContent=error.message||'Não foi possível concluir a consulta.';$('chatMessages').append(node);hide('empty');}
  finally{hide('progressPanel');syncSelectedContext();}
}

function syncSelectedContext(){
  const count=$('intelDocuments').querySelectorAll('[data-document-id]').length;
  $('selectedContextLabel').textContent=count?`${count} documento(s) do caso + biblioteca de referências`:'Adicione documentos ao caso';
  $('clearSelection').classList.add('hidden');
  $('intelAsk').disabled=!$('caseSelect').value||!count;
  $('intelQuestion').disabled=!$('caseSelect').value||!count;
}
document.addEventListener('change',event=>{if(event.target.closest('#intelDocuments'))syncSelectedContext();});
$('clearSelection').onclick=syncSelectedContext;
document.querySelectorAll('.suggestion').forEach(button=>button.onclick=()=>{$('intelQuestion').value=button.dataset.question;$('intelQuestion').focus();$('intelQuestion').dispatchEvent(new Event('input'));});
$('intelQuestion').addEventListener('input',()=>{const field=$('intelQuestion');field.style.height='auto';field.style.height=`${Math.min(field.scrollHeight,140)}px`;});
$('chatForm').addEventListener('submit',event=>{event.preventDefault();askIntel(false);});
$('intelQuestion').addEventListener('keydown',event=>{if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();$('chatForm').requestSubmit();}});
$('newConversation').onclick=async()=>{const caseId=$('caseSelect').value;if(!caseId)return;const id=crypto.randomUUID();$('newConversation').disabled=true;try{const response=await fetch(`/api/cases/${caseId}/conversation`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({conversation_id:id})});if(!response.ok)throw new Error('Não foi possível iniciar a nova conversa.');localStorage.setItem(conversationKey(caseId),id);$('chatMessages').replaceChildren();show('empty');$('intelQuestion').value='';}catch(error){intelMessage(error.message);}finally{$('newConversation').disabled=false;}};

function appendChatExchange(question,result,caseId,compare,labelOverride=''){
  hide('empty');
  const user=document.createElement('div');user.className='chat-message user';user.textContent=question;$('chatMessages').append(user);
  const reply=document.createElement('article');reply.className='chat-message assistant';const label=document.createElement('div');label.className='assistant-message-label';label.textContent=labelOverride||(compare?'Comparação de documentos':'LexIA');reply.append(label);
  if(result.mode==='excerpts'){const note=document.createElement('p');note.className='chat-system-note';note.textContent='O assistente não produziu uma síntese. A seguir estão trechos encontrados para sua conferência.';reply.append(note);}
  if(result.mode==='literal'){const note=document.createElement('p');note.className='chat-system-note';note.textContent='Nome identificado diretamente em um campo do material da biblioteca.';reply.append(note);}
  if(result.mode==='partial'){const note=document.createElement('p');note.className='chat-gap';note.textContent='A leitura integral não foi concluída. Confira a cobertura por documento e os lotes que falharam; documentos sem citação não são automaticamente considerados não analisados.';reply.append(note);}
  if(result.rejected_findings){const note=document.createElement('p');note.className='chat-system-note';note.textContent=`${result.rejected_findings} referência(s) inválida(s) foram descartadas; citações válidas dos mesmos achados foram preservadas.`;reply.append(note);}
  if(result.coverage){const coverage=result.coverage;const note=document.createElement('p');note.className='chat-system-note';if(result.scope==='library'){note.textContent=`Resposta baseada em ${coverage.library_documents} material(is) da biblioteca. O vínculo com os documentos do caso não foi confirmado.`;}else if(coverage.analysis_scope==='all_documents'){note.textContent=`Leitura integral: ${coverage.analyzed_documents} de ${coverage.total_documents} documento(s) concluídos; ${coverage.analyzed_chunks} de ${coverage.total_chunks} trechos processados; ${coverage.cited_documents} documento(s) aparecem nas citações.`;}else{note.textContent=`Busca direcionada: ${coverage.retrieved_documents} de ${coverage.total_documents} documento(s) forneceram trechos ao modelo; ${coverage.cited_documents} aparecem nas citações. Arquivos sem citação não são necessariamente irrelevantes.`;}reply.append(note);if(coverage.without_retrieved_text?.length){const gap=document.createElement('p');gap.className='chat-system-note';gap.textContent=`Sem trechos recuperados: ${coverage.without_retrieved_text.join(', ')}.`;reply.append(gap);}if(coverage.analysis_scope==='all_documents'&&coverage.without_analysis?.length){const gap=document.createElement('p');gap.className='chat-gap';gap.textContent=`Leitura não concluída: ${coverage.without_analysis.join(', ')}.`;reply.append(gap);}if(coverage.without_citation?.length){const details=document.createElement('details');details.className='chat-system-note';const summary=document.createElement('summary');summary.textContent=`Documentos sem citação nesta resposta (${coverage.without_citation.length})`;const names=document.createElement('p');names.textContent=coverage.without_citation.join(', ')+' — isso não significa que o documento não foi lido ou que não contenha informação relevante.';details.append(summary,names);reply.append(details);}}
  if(result.document_coverage?.length){const details=document.createElement('details');details.className='chat-system-note';const summary=document.createElement('summary');summary.textContent='Detalhamento da leitura por documento';details.append(summary);for(const doc of result.document_coverage){const row=document.createElement('p');row.textContent=`${doc.name}: ${doc.status} · ${doc.processed_chunks}/${doc.total_chunks} trechos processados${doc.warnings?.length?' · '+doc.warnings.join(' '):''}`;details.append(row);}reply.append(details);}
  const findings=result.findings||[], gaps=result.gaps||[];if(!findings.length&&!gaps.length){const note=document.createElement('p');note.textContent='Não encontrei trechos suficientes para responder. Reformule a pergunta ou escolha outros documentos.';reply.append(note);}
  for(const finding of findings){const item=document.createElement('div');item.className='chat-finding';if(finding.title){const title=document.createElement('strong');title.className='chat-finding-title';title.textContent=finding.title;item.append(title);}if(finding.category||finding.nature){const meta=document.createElement('small');meta.className='chat-finding-meta';meta.textContent=[finding.category,finding.nature].filter(Boolean).join(' · ');item.append(meta);}const text=document.createElement('p');text.textContent=finding.text;item.append(text);for(const source of finding.sources||[]){const cite=document.createElement('div');cite.className='chat-citation';const link=document.createElement('a');link.href=source.source_type==='library'?`/api/library/${source.category}/${source.document_id}/download`:`/api/cases/${caseId}/documents/${source.document_id}/download`;link.target='_blank';link.rel='noopener';link.textContent=`${source.source_type==='library'?'Biblioteca · ':''}${source.document} · ${source.location}`;const quote=document.createElement('blockquote');quote.textContent=`“${source.quote}”`;cite.append(link,quote);item.append(cite);}reply.append(item);}
  for(const gap of gaps){const node=document.createElement('div');node.className='chat-gap';node.textContent=gap;reply.append(node);}
  const note=document.createElement('p');note.className='chat-system-note';note.textContent='Confira o trecho no original. A citação confirma a presença do texto, não a interpretação.';reply.append(note);
  const report=document.createElement('a');report.className='chat-report-link';report.href=`/api/cases/${caseId}/answers/${result.id}/report`;report.textContent='Baixar relatório desta resposta';reply.append(report);$('chatMessages').append(reply);$('chatStream').scrollTop=$('chatStream').scrollHeight;
}

async function loadLibrary(){
  const response=await fetch('/api/library');if(!response.ok){libraryMessage('Não foi possível carregar os materiais salvos.');return;}
  const data=await response.json();$('libraryList').replaceChildren();$('libraryCount').textContent=data.documents.length;
  if(!data.documents.length){$('libraryList').innerHTML='<p class="list-empty">Nenhum material adicionado.</p>';return;}
  for(const item of data.documents){const row=document.createElement('div');row.className='library-item';const info=document.createElement('div');const name=document.createElement('strong');name.textContent=item.name;const meta=document.createElement('small');meta.textContent=`${data.categories[item.category]} · ${item.chunks} trechos`;info.append(name,meta);const actions=document.createElement('div');actions.className='library-actions';const link=document.createElement('a');link.href=`/api/library/${item.category}/${item.id}/download`;link.target='_blank';link.rel='noopener';link.textContent='Abrir';const remove=document.createElement('button');remove.type='button';remove.textContent='Excluir';remove.onclick=async()=>{if(!confirm(`Excluir “${item.name}” da biblioteca?`))return;const result=await fetch(`/api/library/${item.category}/${item.id}`,{method:'DELETE'});libraryMessage(result.ok?'Material excluído.':'Não foi possível excluir o material.');await loadLibrary();};actions.append(link,remove);row.append(info,actions);$('libraryList').append(row);}
}
async function uploadLibrary(){
  const files=[...$('libraryFiles').files];if(!files.length){libraryMessage('Escolha materiais para salvar na biblioteca.');$('libraryFiles').focus();return;}
  if(files.length>100||files.some(file=>file.size>30*1024*1024)||files.reduce((sum,file)=>sum+file.size,0)>120*1024*1024){libraryMessage('Limite: 100 arquivos, 30 MB cada e 120 MB por envio.');return;}
  const body=new FormData();files.forEach(file=>body.append('files',file));body.append('category',$('libraryCategory').value);body.append('source_url',$('librarySource').value);body.append('territory',$('libraryTerritory').value);body.append('effective_date',$('libraryEffective').value);body.append('enable_ocr','true');$('libraryUpload').disabled=true;libraryMessage('Lendo e salvando os materiais…');
  try{const response=await fetch('/api/library',{method:'POST',body});const result=await response.json();if(!response.ok)throw new Error(result.detail||'Não foi possível salvar os materiais.');libraryMessage(`${result.documents.length} material(is) salvo(s).${result.failures.length?` ${result.failures.length} arquivo(s) não pôde(puderam) ser lido(s).`:''}`);$('libraryFiles').value='';await loadLibrary();}
  catch(error){libraryMessage(error.message||'Não foi possível salvar os materiais.');}finally{$('libraryUpload').disabled=false;}
}
$('libraryToggle').onclick=()=>{const expanded=$('libraryToggle').getAttribute('aria-expanded')!=='true';$('libraryToggle').setAttribute('aria-expanded',String(expanded));$('libraryToggle').textContent=expanded?'Fechar detalhes':'Adicionar documentos';$('libraryBody').classList.toggle('hidden',!expanded);};
$('libraryUpload').onclick=uploadLibrary;
$('librarySearch').onclick=async()=>{const query=$('libraryQuery').value.trim();if(!query){$('libraryQuery').focus();return;}const response=await fetch('/api/library/search?q='+encodeURIComponent(query));$('libraryResults').replaceChildren();if(!response.ok){libraryMessage('Não foi possível pesquisar na biblioteca.');return;}const {results}=await response.json();if(!results.length){const empty=document.createElement('p');empty.className='list-empty';empty.textContent='Nenhum trecho encontrado.';$('libraryResults').append(empty);return;}for(const item of results){const hit=document.createElement('div');hit.className='library-hit';const title=document.createElement('strong');title.textContent=`${item.name} · ${item.location}`;const quote=document.createElement('p');quote.textContent=item.excerpt.slice(0,320);hit.append(title,quote);$('libraryResults').append(hit);}};
$('libraryQuery').addEventListener('keydown',event=>{if(event.key==='Enter')$('librarySearch').click();});

// As rotas compartilham o mesmo espaço de trabalho e levam à área indicada.
const currentArea=({ '/':'documentos','/documentos':'documentos','/assistente':'assistente','/biblioteca':'biblioteca' })[location.pathname];
document.querySelectorAll('.topnav a').forEach(link=>{
  if(link.dataset.route===currentArea)link.setAttribute('aria-current','page');
  link.addEventListener('click',()=>{if($('caseSelect').value)sessionStorage.setItem('lexia-case-id',$('caseSelect').value);});
});
if(currentArea){
  if(currentArea!=='documentos')window.addEventListener('load',()=>setTimeout(()=>document.getElementById(currentArea)?.scrollIntoView({block:'start'}),80));
}
