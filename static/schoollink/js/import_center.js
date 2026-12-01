(() => {
  const root = document.getElementById('sl-import');
  if (!root) return;
  const $ = id => document.getElementById(id);
  const form = $('import-form'), kind = $('import-kind'), file = $('import-file'), sheet = $('import-sheet');
  const msg = $('import-message'), mapping = $('import-mapping'), result = $('import-results');
  const confirmArea = $('import-confirm-area'), confirm = $('import-confirm'), commit = $('import-commit');
  const mode = $('import-mode');
  const sw = root.dataset.language.startsWith('sw');
  const t = (en, kis) => sw ? kis : en;
  const states = {ready:t('Ready','Tayari'),duplicate:t('Duplicate','Imerudiwa'),invalid:t('Invalid','Batili'),update:t('Update','Sasisha')};
  let token = '', rows = [], busy = false, page = 0;
  const PAGE_SIZE = 100;
  function show(message, error=false) { msg.textContent=message; msg.className='mt-3 mb-0 '+(error?'text-danger':'text-muted'); }
  function clearPreview() { token=''; rows=[]; page=0; $('import-pagination').hidden=true; result.hidden=true; confirmArea.hidden=true; confirm.checked=false; commit.disabled=true; }
  function reset() { mapping.hidden=true; clearPreview(); document.querySelectorAll('.import-template').forEach(a=>{a.hidden=a.dataset.kind!==kind.value;}); }
  function td(tr,value) { const c=document.createElement('td'); c.textContent=value??''; tr.append(c); return c; }
  function renderPage(){
    const body=$('import-result-body');body.replaceChildren();
    const start=page*PAGE_SIZE,end=Math.min(rows.length,start+PAGE_SIZE);
    rows.slice(start,end).forEach(r=>{const tr=document.createElement('tr');td(tr,r.row);td(tr,r.label);td(tr,r.guardian);td(tr,states[r.state]);const details=td(tr,r.message);(r.changes||[]).forEach(c=>{const line=document.createElement('div');line.textContent=`${fieldName(c.field)}: ${c.before||'—'} → ${c.after}`;details.append(line);});body.append(tr);});
    $('import-pagination').hidden=rows.length<=PAGE_SIZE;
    $('import-page-count').textContent=`${start+1}–${end} / ${rows.length}`;
    $('import-prev-page').disabled=page===0;
    $('import-next-page').disabled=end>=rows.length;
  }
  $('import-prev-page').addEventListener('click',()=>{if(!busy&&page>0){page--;renderPage();}});
  $('import-next-page').addEventListener('click',()=>{if(!busy&&(page+1)*PAGE_SIZE<rows.length){page++;renderPage();}});
  function fieldName(value) { return value.replaceAll('_',' '); }
  async function send(action) {
    if(busy) return null;
    if(guide.active&&(guide.ready||!guide.stages[guide.index])){show(t('Choose Next sheet or Exit guide.','Chagua Endelea au Ondoka.'));return null;}
    if(!file.files.length){show(t('Choose a file first.','Chagua faili kwanza.'),true);return null;}
    const fd=new FormData(form);fd.set('kind',kind.value);fd.set('file',file.files[0]);fd.set('action',action);fd.set('mode',mode.value);fd.set('sheet',sheet.value);
    fd.set('mapping',JSON.stringify([...$('import-map-body').querySelectorAll('select')].map(x=>x.value)));
    fd.set('token',token);fd.set('confirmed',confirm.checked?'yes':'no');
    busy=true; const controls=[...root.querySelectorAll('button,input,select')];const disabled=controls.map(x=>x.disabled);controls.forEach(x=>x.disabled=true);
    show(t('Processing…','Inachakata…'));
    try {
      const response=await fetch(root.dataset.endpoint,{method:'POST',body:fd,credentials:'same-origin',headers:{'X-CSRFToken':fd.get('csrfmiddlewaretoken'),'Accept':'application/json'}});
      const data=await response.json().catch(()=>({error:t('Request refused or session expired. Check permissions and subscription.','Ombi limekataliwa au muda wa kuingia umeisha. Hakiki ruhusa na usajili.')}));
      if(!response.ok||data.error) throw new Error(data.error||'Request failed');
      show('');return data;
    } catch(e){show(e.message,true);return null;}
    finally{busy=false;controls.forEach((x,i)=>x.disabled=disabled[i]);commit.disabled=!token||!confirm.checked;guideControls();}
  }
  function clearSheets() {
    sheet.replaceChildren(new Option(t('Choose file','Chagua faili'),''));
    sheet.disabled=true;
  }
  async function discover() {
    reset();clearSheets();
    if(!file.files.length) return;
    const data=await send('discover');if(!data)return;
    sheet.replaceChildren(new Option(t('Select worksheet','Chagua karatasi'),''));
    data.worksheets.forEach(s=>sheet.append(new Option(s.name,String(s.index))));
    sheet.disabled=!data.worksheets.length;
    if(!data.worksheets.length){show(t('No visible worksheets found.','Hakuna karatasi zinazoonekana.'),true);return;}
    if(data.suggested!==null && (!guide.active || data.worksheets.some(s=>s.index===data.suggested && s.compatible))){sheet.value=String(data.suggested);await inspect();}
    else show(t('Choose the worksheet containing your selected data type.','Chagua karatasi yenye aina ya data uliyochagua.'));
  }
  async function inspect(){
    reset();if(sheet.value===''){show(t('Select a worksheet first.','Chagua karatasi kwanza.'),true);return;}
    const data=await send('inspect');if(!data)return;
    const body=$('import-map-body');body.replaceChildren();
    data.headers.forEach((header,i)=>{const tr=document.createElement('tr');td(tr,header);const c=td(tr,'');const select=document.createElement('select');select.className='form-select form-select-sm';select.setAttribute('aria-label',header);const skip=new Option(t('Do not import','Usiingize'),'');select.append(skip);data.fields.forEach(f=>select.append(new Option(fieldName(f)+(data.required.includes(f)?' *':''),f)));select.value=data.mapping[i]||'';select.addEventListener('change',()=>{guideInvalidate();clearPreview();});c.append(select);body.append(tr);});
    $('import-required').textContent=t('Required fields: ','Safu za lazima: ')+data.required.map(fieldName).join(', ')+ (['students','staff'].includes(kind.value)?t('. Also map full name or first and last names.','. Linganisha pia jina kamili au jina la kwanza na la mwisho.'):'');
    mapping.hidden=false;
    const description=`${data.total} ${t('rows detected','mistari imepatikana')} · ${sheet.options[sheet.selectedIndex].text}`;
    show(data.compatible?description:description+' — '+t('Some required headings were not recognized. Check the worksheet or map the fields manually.','Baadhi ya safu za lazima hazijatambuliwa. Hakiki karatasi au linganisha safu mwenyewe.'),!data.compatible);
  }
  // schoollink-guided-workbook: all writes still go through the existing signed preview.
  const guide = {active:false, index:0, stages:[], outcomes:{}, ready:false};
  // phase27-operational-guide: financial reconciliation stays individual.
  const guideOrder = ['branches','classes','streams','subjects','parents','students','staff','book categories','books','inventory categories','inventory items','vehicles','drivers','transport routes','transport assignments','hostels','hostel rooms','hostel beds','hostel allocations','fee categories','exam results'];
  const guideNames = {branches:t('Branches','Matawi'),classes:t('Classes','Madarasa'),streams:t('Streams','Mikondo'),subjects:t('Subjects','Masomo'),parents:t('Parents','Wazazi'),students:t('Students','Wanafunzi'),staff:t('Staff','Wafanyakazi'), 'book categories':t('Book categories','Aina za vitabu'), books:t('Books','Vitabu'), 'inventory categories':t('Inventory categories','Aina za vifaa'), 'inventory items':t('Inventory items','Vifaa'), vehicles:t('Vehicles','Magari'), drivers:t('Drivers','Madereva'), 'transport routes':t('Transport routes','Njia za usafiri'), 'transport assignments':t('Transport assignments','Usafiri wa wanafunzi'), hostels:t('Hostels','Mabweni'), 'hostel rooms':t('Hostel rooms','Vyumba'), 'hostel beds':t('Hostel beds','Vitanda'), 'hostel allocations':t('Hostel allocations','Wanafunzi wa bweni'), 'fee categories':t('Fee categories','Aina za ada'), 'exam results':t('Exam results','Matokeo')};
  function guideControls(){
    if(!guide.active)return;
    const current=guide.stages[guide.index];
    $('import-guide-step').textContent=current?`${t('Step','Hatua')} ${guide.index+1}/${guide.stages.length} — ${guideNames[current]}`:t('Workbook guide finished','Mwongozo umekamilika');
    $('import-guide-progress').textContent=guide.stages.map(k=>`${guideNames[k]}: ${guide.outcomes[k]||t('Pending','Inasubiri')}`).join(' · ');
    $('import-guide-next').disabled=!current||!guide.ready||busy;
    $('import-guide-skip').disabled=!current||busy||guide.ready;
  }
  function guideInvalidate(){
    if(guide.active && guide.stages[guide.index]&&!guide.ready){delete guide.outcomes[guide.stages[guide.index]];guideControls();}
  }
  function guideDone(text){
    if(!guide.active)return;
    const current=guide.stages[guide.index];if(!current)return;
    guide.outcomes[current]=text;guide.ready=true;guideControls();
  }
  async function guideSelect(){
    const current=guide.stages[guide.index];guide.ready=false;
    reset();clearSheets();
    if(!current){guideControls();kind.disabled=true;file.disabled=true;mode.disabled=true;show(t('Guide finished. Review the outcomes above. Skipped sheets were not imported.','Mwongozo umekamilika. Hakiki matokeo; karatasi zilizorukwa hazijaingizwa.'));return;}
    kind.value=current;kind.disabled=true;mode.value='create';syncMode();mode.disabled=true;
    guideControls();
    if(file.files.length)await discover();
    else show(t('Choose your Excel workbook.','Chagua faili yako ya Excel.'));
  }
  function guideExit(){
    if(busy)return;
    guide.active=false;guide.ready=false;kind.disabled=false;file.disabled=false;syncMode();
    $('import-guide').hidden=true;$('import-guide-start').hidden=false;
    reset();clearSheets();show(t('Guide closed. Previously saved records remain.','Mwongozo umefungwa. Rekodi zilizohifadhiwa zimebaki.'));
  }
  $('import-guide-start').addEventListener('click',async()=>{
    if(busy)return;
    if(file.files.length&&!file.files[0].name.toLowerCase().endsWith('.xlsx')){show(t('Choose an .xlsx workbook for the guide.','Chagua faili la .xlsx kwa mwongozo.'),true);return;}
    guide.stages=guideOrder.filter(k=>[...kind.options].some(o=>o.value===k));
    if(!guide.stages.length)return;
    guide.active=true;guide.index=0;guide.ready=false;guide.outcomes={};
    $('import-guide').hidden=false;$('import-guide-start').hidden=true;
    file.disabled=!!file.files.length;
    await guideSelect();
  });
  $('import-guide-exit').addEventListener('click',guideExit);
  $('import-guide-next').addEventListener('click',async()=>{
    if(busy||!guide.active||!guide.ready)return;
    guide.index++;await guideSelect();
  });
  $('import-guide-skip').addEventListener('click',async()=>{
    if(busy||!guide.active||guide.ready||!guide.stages[guide.index])return;
    guide.outcomes[guide.stages[guide.index]]=t('Skipped','Imerukwa');guide.index++;await guideSelect();
  });
  function syncMode() { const allowed=['students','staff'].includes(kind.value); mode.disabled=!allowed; if(!allowed) mode.value='create'; }
  kind.addEventListener('change',()=>{syncMode();discover();});
  mode.addEventListener('change',()=>{guideInvalidate();clearPreview();});
  file.addEventListener('change',()=>{
    if(guide.active&&file.files.length){
      if(!file.files[0].name.toLowerCase().endsWith('.xlsx')){file.value='';reset();clearSheets();show(t('Choose an .xlsx workbook.','Chagua faili la .xlsx.'),true);return;}
      file.disabled=true;
    }
    guideInvalidate();discover();
  });
  sheet.addEventListener('change',()=>{guideInvalidate();inspect();});
  form.addEventListener('submit',async e=>{e.preventDefault();guideInvalidate();if(sheet.disabled||sheet.value==='')await discover();else await inspect();});
  $('import-preview').addEventListener('click',async()=>{
    guideInvalidate();clearPreview();const data=await send('preview');if(!data)return;token=data.token;rows=data.rows;const body=$('import-result-body');body.replaceChildren();
    page=0; renderPage();
    $('import-counts').textContent=`${data.counts.ready} ${states.ready} · ${data.counts.update} ${states.update} · ${data.counts.duplicate} ${states.duplicate} · ${data.counts.invalid} ${states.invalid}`;
    result.hidden=false;confirmArea.hidden=!token;commit.disabled=true;
    if(guide.active&&data.counts.duplicate>0&&!data.counts.invalid&&!data.counts.ready&&!data.counts.update)guideDone(t('Already exists','Tayari ipo'));
  });
  confirm.addEventListener('change',()=>{commit.disabled=!token||!confirm.checked;});
  commit.addEventListener('click',async()=>{if(!token||!confirm.checked)return;const data=await send('commit');if(!data){clearPreview();return;}reset();if(guide.active){clearSheets();guideDone(`${data.created} ${t('created','mpya')} / ${data.updated} ${t('updated','zimesasishwa')}`);}else{file.value='';clearSheets();}show(`${data.created} ${t('created','mpya')} · ${data.updated} ${t('updated. Refresh for history.','zimesasishwa. Onyesha upya kuona historia.')}`);});
  $('import-errors').addEventListener('click',()=>{
    // Export only row numbers and validation status, not raw uploaded personal data.
    const esc=s=>'"'+String(s).replaceAll('"','""')+'"';const safe=s=>/^(?:[\t\r\n]|\s*[=+\-@])/.test(s)?"'"+s:s;
    const csv=['Row,Status,Details',...rows.filter(r=>['invalid','duplicate'].includes(r.state)).map(r=>[r.row,r.state,safe(r.message)].map(esc).join(','))].join('\r\n');
    const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download='import-errors.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  });
  syncMode();reset();
})();
