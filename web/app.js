const root=document.querySelector('#root')
const fmt=n=>Number(n).toLocaleString('pl-PL')
const e=s=>String(s??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]))
const url=(name,params={})=>Lex.build(name,params) // web/route.js, scheme in WEB.md
const link=(name,params,label,css='')=>`<a class="${css}" href="${e(url(name,params))}">${label}</a>`
const source=eli=>`<a class="text" href="https://eli.gov.pl/eli/${e(eli)}/ogl" target="_blank" rel="noopener noreferrer">Otwórz ELI ↗</a>`
const dz=eli=>e(eli).replace(/^DU\/(\d+)\/(\d+)$/,'Dz.U. $1 poz. $2')
const uid=u=>u.unit_id||u.id
const pages=u=>u.page_start===u.page_end?u.page_start:u.page_start+'–'+u.page_end
const icon='<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M5 3h10l4 4v14H5zM14 3v6h5M8 12h8M8 16h6"/></svg>'
const searchIcon='<svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>'
let info,version=0
async function api(action,params={}){
 const r=await fetch('/api/'+action+'?'+new URLSearchParams(params))
 if(!r.ok)throw Error('Brak danych dla tego zapytania. Sprawdź identyfikator lub zakres indeksu.')
 return r.json()
}
function form(scope='find',q='',mode='hybrid'){
 const placeholders={find:'Szukaj przepisu lub wpisz pytanie',acts:'Tytuł aktu lub DU/1997/483',judgments:'Sygnatura lub słowa z uzasadnienia',notices:'Słowa z obwieszczenia'}
 return `<form class="searchbar" data-scope="${scope}" data-mode="${e(mode)}">${searchIcon}<input type="search" aria-label="Zapytanie" value="${e(q)}" placeholder="${placeholders[scope]}" maxlength="500" required><button class="primary">Szukaj</button></form>`
}
const popular=[['DU/1997/483','Konstytucja RP'],['DU/1974/141','Kodeks pracy'],['DU/1964/93','Kodeks cywilny'],['DU/1997/553','Kodeks karny'],['DU/1960/168','Kodeks postępowania administracyjnego']]
// Version state of the act behind a result (Explorer.badges): short, informative, never a validity claim.
const vcats={no_notice:'tekst pierwotny · brak tekstu jednolitego w ELI',later_amendments:'tekst pierwotny · są późniejsze zmiany',notice_matches_eli:'tekst pierwotny · wykaz zmian zgodny z ELI, bez gwarancji',notice_unverified:'tekst pierwotny · tekst jednolity niezweryfikowany'}
function vlabel(v){
 if(!v)return ''
 if(v.category)return vcats[v.category]||v.category
 if(v.text==='consolidated')return 'tekst jednolity'+(v.changes_after_notice?' · są późniejsze zmiany':'')
 return v.amended?'tekst pierwotny · są zmiany':''
}
// As a link to the act's version explanation, or as plain text inside another link.
function vbadge(v,eli,plain=false){
 const t=vlabel(v),k=e(v?.category||v?.text||'')
 if(!t)return ''
 return plain?`<span class="vbadge" data-v="${k}">${e(t)}</span>`:`<a class="vbadge" data-v="${k}" href="${e(url('act',{eli}))}" title="Co wiadomo o wersji tekstu – wyjaśnienie na stronie aktu">${e(t)}</a>`
}
const kindLabels={statute:'ustawa',regulation:'rozporządzenie',constitution:'konstytucja'}
function actRow(a){
 const [eli,title]=Array.isArray(a)?a:[a.eli,a.title],meta=Array.isArray(a)?'':[a.year,kindLabels[a.kind]].filter(Boolean).map(e).join(' · ')
 return link('act',{eli},`<span class="icon">${icon}</span><span><b>${e(title)}</b><small>${dz(eli)}${meta?' · '+meta:''}${a.derived?' · akt zmieniający lub wprowadzający':''}</small>${Array.isArray(a)?'':vbadge(a.version,eli,true)}</span><span class="arrow">→</span>`,'item')
}
// "Kopiuj link": the address of the current view, which uses stable IDs (WEB.md).
const share=()=>`<div class="share"><button type="button" class="outline" data-copy>Kopiuj link</button><output class="minor" aria-live="polite"></output></div>`
async function copyLink(button){
 const out=button.parentElement.querySelector('output'),href=location.href
 try{
  await navigator.clipboard.writeText(href)
  out.textContent='Skopiowano: '+href
 }catch{
  out.replaceChildren('Zaznacz i skopiuj adres: ')
  const field=Object.assign(document.createElement('input'),{value:href,readOnly:true,className:'copyfield'})
  field.setAttribute('aria-label','Adres tego widoku')
  out.append(field);field.focus();field.select()
 }
}
function stats(){
 const jm=info.judgments_module,jp=jm?.installed===true?[jm.sources.length,jm.sources.length===1?'źródło orzeczeń':'źródła orzeczeń, liczone osobno']:[info.judgments?.indexed??0,'tekstów orzeczeń']
 const pairs=[[info.selected,'aktów prawnych'],jp,[info.edges,'powiązań ELI'],[info.pages,'stron z tekstem']]
 return '<div class="counts">'+pairs.map(([v,k])=>`<div class="count"><strong>${fmt(v)}</strong><small>${k}</small></div>`).join('')+'</div>'
}
function home(){
 return `<section class="hero"><div><div class="eyebrow">Biblioteka prawa · ${e(info.as_of.split('-').reverse().join('.'))}</div><h1>Przeszukaj polskie prawo</h1>${form()}<div class="hints"><span>Wypróbuj</span>${['art. 52 kp','wolność słowa','urlop rodzicielski'].map(q=>link('find',{q},q)).join('')}</div></div></section>
 ${stats()}
 <div class="homegrid"><section><div class="row between heading"><h2>Popularne akty</h2><a class="text" href="#acts">Wszystkie →</a></div>${popular.map(actRow).join('')}</section>
 <section><h2 class="heading">Zajrzyj do przepisów</h2>${link('act',{eli:'DU/2010/857',label:'Art. 38a'},`<div class="eyebrow">Ustawa o sporcie · Art. 38a</div><h2>Jeden numer, dwa artykuły</h2><p>Co łączy pumptracki i ochronę prawną sędziów sportowych? Oba przepisy mają ten sam numer.</p><span class="text">Porównaj oba fragmenty →</span>`,'lead')}
 ${link('graph',{eli:'DU/2010/857'},`<div class="eyebrow">Graf powiązań ELI</div><h2>Ustawa o sporcie i jej sąsiedzi</h2><p>Akty zmieniające, obwieszczenia i podstawy prawne z metadanych ELI, z kierunkiem i typem relacji.</p><span class="text">Otwórz graf →</span>`,'lead')}
 <p class="minor">Teksty pochodzą z różnych dat. Zanim powołasz się na przepis, sprawdź jego wersję i późniejsze zmiany w ELI. <a class="text" href="#coverage">O danych</a></p></section></div>`
}
function pagehead(k,title){
 return `<div class="pagehead"><div class="eyebrow">${k}</div><h1${String(title??'').length>110?' class="long"':''}>${e(title)}</h1></div>`
}
function pagers(route,p,offset,total,step){
 return '<div class="row pagers">'+(offset?link(route,{...p,offset:Math.max(0,offset-step)},'← Wstecz','outline'):'')+(offset+step<total?link(route,{...p,offset:offset+step},'Dalej →','outline'):'')+'</div>'
}
const empty='<p class="empty muted">Brak wyników. Spróbuj krótszej frazy lub innej odmiany słowa.</p>'
const num=v=>v==null?'brak':fmt(v)
// N10: judgments are optional. Without the module the reader shows how to add it
// (the same commands as JUDGMENTS.md; CLI and MCP give the same instruction).
const userMode=()=>info.judgments_mode==='user'
const hasJudgments=()=>userMode()?info.user_judgments:Boolean(info.judgments)
const JCMDS=[['Rejestr źródeł, warunki i pokrycie','python lexscope.py sources'],['Plan bez pobierania','python lexscope.py sync judgments --source saos --target KATALOG --years 2024-2025 --plan'],['Pobranie (powtórz, by wznowić) albo lokalny plik: --source juddges-pl-nsa --parquet PLIK.parquet','python lexscope.py sync judgments --source saos --target KATALOG --years 2024-2025 --limit 200 --accept-unverified-terms saos'],['Indeks z powiązaniami z przepisami tego wydania','python lexscope.py judgments index --target KATALOG --release WYDANIE'],['Przeglądarka z modułem (tak samo mcp)','python lexscope.py --release WYDANIE web --judgments-root KATALOG']]
function installHint(){
 const m=info.judgments_module
 return `<section class="panel content details install" aria-labelledby="install-h"><h2 id="install-h">Moduł orzeczeń nie jest zainstalowany</h2><p>Orzeczenia są opcjonalne. Wyszukiwanie przepisów, historia, porównanie, graf ELI i znaleziska działają bez nich. Źródło wybierasz sam, a dane zostają na tym komputerze.</p><ol class="cmds">${JCMDS.map(([t,c])=>`<li><span class="minor">${e(t)}</span><code>${e(c)}</code></li>`).join('')}</ol><p class="minor">KATALOG to Twój katalog orzeczeń, WYDANIE to katalog wydania aktów. Opis: JUDGMENTS.md.${m?.hint?' '+e(m.hint):''}</p></section>`
}
async function results(scope,p){
 const q=p.q||'',mode=p.mode||'hybrid',offset=Number(p.offset||0)
 const labels={find:'Przepisy',acts:'Akty prawne',judgments:'Orzeczenia',notices:'Teksty jednolite'}
 let html=pagehead('Wyszukiwarka',labels[scope])+form(scope,q,mode)
 html+='<div class="tabrow">'+Object.entries(labels).filter(([k])=>k!=='judgments'||hasJudgments()||!info.judgments_mode).filter(([k])=>k!=='notices'||info.notices?.readable).map(([k,v])=>link(k,{q},v,'tab '+(scope===k?'active':''))).join('')+'</div>'
 if(scope==='acts'){
   const data=await api('acts',{q,offset})
   html+=`<p class="minor">${fmt(data.total)} wyników · najpierw nazwa aktu zgodna z zapytaniem, ustawy przed rozporządzeniami, akty zmieniające dalej. Skróty: kc, kpc, kpa, ppsa, ksh, pzp…</p>`+(data.results.map(actRow).join('')||empty)+pagers(scope,p,offset,data.total,30)
 }else if(scope==='judgments'){
   if(!hasJudgments())return html+installHint()
   if(userMode()||info.judgments_index)return html+await judgmentResults(p,q,offset)
   if(!q)return html+`<p class="minor">Wyszukaj sygnaturę lub wszystkie podane słowa.</p>`
   const data=await api('judgments',{q})
   html+=`<p class="minor">${data.match==='signature'?'Dokładna sygnatura':'Wszystkie słowa w dowolnej kolejności'} · do 30 rekordów według ID. Możliwe duplikaty.</p>`
   html+=data.results.map(j=>{const body=`<span class="tag">${e(j.decision_date||'Brak daty')}</span><h3>${e(j.signature||'Bez sygnatury')}</h3><div class="minor">${e(j.court||j.source)} · ${e(j.kind)}</div>`;return info.read_judgments?link('judgment',{id:j.id},body,'panel result'):'<div class="panel result">'+body+'</div>'}).join('')||empty
 }else if(scope==='notices'){
   if(!q)return html+'Szukaj w treści obwieszczeń wraz z załącznikami.'
   const data=await api('notice-search',{q})
   html+=data.results.map(n=>link('notice',{eli:n.eli,offset:n.page-1},`<span class="tag">${dz(n.notice)} · s. ${n.page}</span><h3>${e(n.title)}</h3><p>${e(n.preview)}</p>`,'panel result')).join('')||empty
 }else{
   if(info.semantic) html+='<div class="tabrow">'+[['hybrid','Hybrydowo'],['text','Po słowach'],['semantic','Po znaczeniu']].map(([k,v])=>link(scope,{q,mode:k},v,'tab '+(mode===k?'active':''))).join('')+'</div>'
   const hist=Object.values(info.by_scope?.history||{}).reduce((a,b)=>a+b,0)
   if(hist)html+=`<div class="tabrow" aria-label="Zakres aktów">${link(scope,{q,mode:p.mode},'Zakres domyślny','tab '+(p.history?'':'active'))}${link(scope,{q,mode:p.mode,history:1},'Także historia · '+fmt(hist)+' aktów','tab '+(p.history?'active':''))}</div>`
   if(!q)return html
   const data=await api('find',{q,mode,...(p.history&&hist?{history:1}:{})})
   if(data.acts?.length)html+=`<h2 class="group">Akty</h2>`+data.acts.map(actRow).join('')+`<h2 class="group">Przepisy</h2>`
   html+=`<p class="minor source">${data.mode==='address'?'Dokładny adres przepisu':'Do 25 fragmentów · wyniki mogą zawierać wcześniejsze wersje'}${data.relaxed?' · żaden fragment nie zawiera wszystkich słów, pokazano zawierające którekolwiek':''}</p>`
   // A preview cut from further in a long unit links to the reader page (20000 chars) holding it.
   const page=u=>Math.floor((u.preview_offset||0)/20000)*20000
   // The whole card is clickable through .cover; the version badge stays a separate link.
   html+=data.results.map(u=>`<article class="panel result"><div class="row"><span class="tag">${e(u.label)}</span><span class="minor">${dz(u.eli)} · s. ${pages(u)}</span>${u.scope==='history'?'<span class="tag">historia</span>':''}${u.preview_offset?'<span class="minor">· fragment z dalszej części</span>':''}${vbadge(u.version,u.eli)}</div>${link('unit',page(u)?{id:uid(u),offset:page(u)}:{id:uid(u)},`<h3>${e(u.title)}</h3>`,'cover')}<p>${e(u.preview)}</p></article>`).join('')||empty
 }
 return '<div class="searchpage">'+html+'</div>'
}
function warnings(u){
 let msg=[]
 if(u.flags.includes('duplicate_label'))msg.push('Powtórzony numer. Sprawdź fragment i stronę PDF.')
 if(u.flags.includes('original_with_amendments'))msg.push('Pierwotna publikacja aktu z późniejszymi zmianami. Sprawdź nowelizacje.')
 if(u.flags.includes('future_entry'))msg.push('Data wejścia w życie po dacie wydania indeksu.')
 if(u.flags.includes('ocr_unverified'))msg.push('Tekst rozpoznano automatycznie ze skanu.')
 if(u.flags.includes('shared_pdf'))msg.push('PDF obejmuje więcej niż jeden akt.')
 return msg.length?`<p class="notice">${msg.join(' ')}</p>`:''
}
const noticeWarnings={verify_notice_content:'Treść obwieszczenia nie została zweryfikowana z aktem i nowelizacjami.',changes_after_publication:'Po ogłoszeniu tekstu jednolitego akt był jeszcze zmieniany.',changes_after_announcement:'Część zmian ma datę późniejszą niż data wydania obwieszczenia (ale nie późniejszą niż jego ogłoszenie).',undated_changes:'Część zmian nie ma daty.',incomplete_notice_dates:'Metadane ELI nie podają pełnych dat obwieszczeń.',notice_order_conflict:'Wybór najnowszego obwieszczenia jest niepewny: numer pozycji i daty ELI dają różną kolejność.',date_order_conflict:'Inne obwieszczenie ma późniejszą datę ogłoszenia niż wybrane według pozycji w Dz.U.',year_mismatch:'Rok ogłoszenia w ELI różni się od rocznika Dz.U. w identyfikatorze.',undated_selection:'Wybrane obwieszczenie nie ma daty ogłoszenia w pobranych metadanych. Wybrano je według pozycji w Dz.U.',malformed_date:'Część dat obwieszczeń w ELI ma nieprawidłowy format i potraktowano je jako nieznane.',unparsed_id:'Część identyfikatorów obwieszczeń nie ma postaci DU/rok/pozycja.',missing:'PDF obwieszczenia nie jest dostępny lokalnie.',empty:'PDF nie ma warstwy tekstowej. Nie wykonano OCR.',sparse:'Część stron ma bardzo mało tekstu. Mogą to być skany bez OCR.'}
const missingDate='brak w metadanych'
const noticeDates=n=>`Ogłoszono w Dz.U.: ${e(n.published||missingDate)} · Data wydania: ${e(n.signed||missingDate)} · Wejście w życie: ${e(n.in_force||missingDate)} · Pobrano: ${n.fetched?e(n.fetched)+(n.fetched_basis==='file_mtime'?' (wg czasu modyfikacji pliku)':''):'brak zapisu'}`
const noticeSource=n=>n.source?`<a class="text" href="${e(n.source)}" target="_blank" rel="noopener noreferrer">Otwórz ELI ↗</a>`:''
function tabs(eli,active){
 return '<nav class="tabrow scroller" aria-label="Widoki aktu">'+[['act','Spis treści'],['links','Powiązania'],['graph','Graf'],['timeline','Oś zmian']].map(([k,v])=>link(k,{eli},v,'tab '+(active===k?'active':''))).join('')+(info.findings?.available?link('findings',{eli},'Znaleziska','tab'):'')+source(eli)+'</nav>'
}
const versionLabels={no_notice:'Tylko tekst pierwotny · brak tekstu jednolitego',later_amendments:'Zmiany po ostatnim tekście jednolitym',notice_matches_eli:'Wykaz zmian w tekście jednolitym zgodny z ELI',notice_unverified:'Tekst jednolity niezweryfikowany'}
const versionClasses={listed:'w wykazie obwieszczenia',before_base:'przed tekstem bazowym',later:'po wydaniu obwieszczenia',unlisted:'poza wykazem',undated:'bez daty ogłoszenia'}
async function actVersion(eli){return info.versions?.available?api('version',{eli}).catch(()=>null):null}
const ext=(url,label)=>url?`<a class="text" href="${e(url)}" target="_blank" rel="noopener noreferrer">${e(label)} ↗</a>`:''
function versionBox(v,full=true){
 if(!v?.category)return ''
 const head=`<b>Wersja tekstu: ${e(versionLabels[v.category]||v.category)}</b>`
 if(!full)return `<div class="notice version" data-category="${e(v.category)}">${head} · ${link('act',{eli:v.eli},'szczegóły','text')}</div>`
 const links=v.links.map(l=>ext(l.url,l.label)).join(' · ')+(v.local_notice?' · '+link('notice',{eli:v.eli,offset:(v.annex_page||1)-1},'Czytaj obwieszczenie lokalnie'+(v.annex_page?' (załącznik od s. '+v.annex_page+')':''),'text'):'')
 const ev=v.evidence,rows=ev.amendments.map(a=>`<li>${ext(a.url,dz(a.id))} <span class="minor">ogł. ${e(a.published||'brak daty')}${a.effective?' · wejście w życie wg ELI '+e(a.effective):''}${a.class?' · '+e(versionClasses[a.class]||a.class):''}</span></li>`).join('')
 const items=(ev.items||[]).map(i=>`<li>${i.ids.length?i.ids.map(dz).join(', '):'bez adresu'} <span class="minor">${e(i.text.slice(-160).replace(/^\S*\s/,'…'))}</span></li>`).join('')
 const excl=ev.exclusions?`<p class="minor">Wyłączenia („nie obejmuje”), pozycji: ${e(ev.exclusions.count)}. ${e(ev.exclusions.text)}</p>`:''
 const r=ev.repeal?.state?`<p class="minor">ELI: status ${e(ev.repeal.status)}, uchylenie ${e(ev.repeal.repeal_date||'brak')}, wygaśnięcie ${e(ev.repeal.expiration_date||'brak')}.</p>`:''
 return `<div class="notice version" data-category="${e(v.category)}">${head}<p>${e(v.explanation)}</p><p>${links}</p><details><summary>Dowody: wykaz zmian i akty zmieniające z ELI</summary>${items?'<h4>Wykaz w obwieszczeniu</h4><ol>'+items+'</ol>':''}${excl}<h4>Akty zmieniające według ELI (${ev.amendments.length})</h4><ul>${rows}</ul>${r}<p class="minor">Ocena automatyczna z lokalnych metadanych ELI i tekstu PDF, stan na ${e(ev.as_of)}. Nie potwierdza aktualności.</p></details></div>`
}
function tombstone(u){
 const next=u.possible_successor?` Możliwy następca (podobieństwo ${e(u.successor_similarity)}): ${link('unit',{id:u.possible_successor},e(u.possible_successor),'text')}.`:''
 return pagehead(dz(u.eli),u.title||u.eli)+tabs(u.eli,'')+`<section class="content panel"><h2>${e(u.last_label)} · usunięty</h2><p class="notice">Fragment ${e(u.unit_id)} nie występuje w tym wydaniu. Zniknął w wydaniu ${e(u.removed_in_release)} (rewizja źródła ${e(u.removed_in_revision.slice(0,12))}). Ostatnio obecny w wydaniu ${e(u.last_release)}. Jego tekst jest dostępny po uruchomieniu tamtego wydania.${next}</p><p class="minor">Zniknięcie w nowym pliku źródłowym nie przesądza o uchyleniu przepisu. Może wynikać z innego podziału tekstu.</p></section>`
}
function identityNote(u){
 if(!u.unit_id)return ''
 const moved=u.resolved_from&&u.resolved_from!==u.unit_id?` Adres ${e(u.resolved_from.slice(0,16))}… wskazuje teraz ten fragment.`:''
 const weak=u.confidence<1?` Dopasowanie do poprzedniego wydania: ${e(u.match)} (pewność ${e(u.confidence)}).`:''
 return `<p class="minor">Stały identyfikator: ${e(u.unit_id)}.${moved}${weak}</p>`
}
const refLabels={resolved:'dopasowano',ambiguous:'kilku kandydatów',range:'zakres',act_only:'nie dopasowano lokalnie',act_not_local:'akt spoza wydania',act_unidentified:'akt nierozpoznany',unparsed:'nie odczytano adresu'}
const grades={high:'wysoka',medium:'średnia',low:'niska'}
function refItem(r,dir){
 const targets=r.targets.map(t=>t.unit_id||t.fragment?link('unit',{id:t.unit_id||t.fragment},e(t.label)+' · '+dz(t.eli),'text'):'').join(', ')
 const missing=r.status!=='resolved'&&r.status!=='range'&&r.status!=='ambiguous'?`<span class="minor">${e(r.reason_label||r.status_label)}${r.target_eli?' · '+(r.target_url?`<a class="text" href="${e(r.target_url)}" target="_blank" rel="noopener noreferrer">${dz(r.target_eli)} ↗</a>`:dz(r.target_eli)):''}</span>`:''
 const where=dir==='in'?link('unit',{id:r.source_unit_id||r.source_fragment},e(r.source_label)+' · '+dz(r.source_eli),'text')+' ':''
 const time=r.flags.includes('target_version_differs')?' <span class="minor">· lokalny tekst celu może być innym brzmieniem niż cytowane</span>':''
 return `<li class="ref" data-status="${e(r.status)}"><span class="badge" data-status="${e(r.status)}">${e(refLabels[r.status]||r.status)}</span> ${where}<q>${e(r.cited)}</q>${dir==='out'&&targets?' → '+targets:''} ${missing} <span class="minor">· ${r.basis==='metadata'?'metadane ELI':'tekst'} · pewność ${e(grades[r.grade]||r.grade)} (${e(r.confidence)})</span>${time}</li>`
}
async function refsBox(u,p){
 const id=uid(u),rout=Number(p.rout||0),rin=Number(p.rin||0)
 const [o,i]=await Promise.all([api('references',{id,direction:'out',offset:rout}),api('references',{id,direction:'in',offset:rin})])
 const part=(d,dir,key,title)=>{
  const page=Object.fromEntries(Object.entries(p).filter(([k])=>k!==key)),n=d.offset
  const more=(n>0?link('unit',{...page,[key]:Math.max(0,n-d.links.length||20)},'← poprzednie','outline'):'')+(n+d.links.length<d.total?link('unit',{...page,[key]:n+d.links.length},'następne →','outline'):'')
  return `<h3>${title} (${fmt(d.total)})</h3>${d.total?`<ul class="refs">${d.links.map(r=>refItem(r,dir)).join('')}</ul>`:'<p class="minor">Brak.</p>'}${more?'<div class="row pagers">'+more+'</div>':''}`
 }
 return `<details class="references" open><summary>Odesłania do przepisów</summary>${part(o.outgoing,'out','rout','Ta jednostka odsyła do')}${part(i.incoming,'in','rin','Odsyłają do tej jednostki')}<p class="minor">${e(o.note)}</p></details>`
}
// N10: the provision in context (/api/explore = CLI explore = MCP explore_unit).
function contextBox(c){
 const u=c.unit,h=c.history,cmp=c.compare,g=c.graph,f=c.findings,j=c.judgments,items=[]
 const v=c.version
 items.push(`<li><b>Wersja</b> ${vbadge(v.badge,u.eli)||'<span class="minor">brak oceny wersji</span>'}${v.category?' · '+link('act',{eli:u.eli},'wyjaśnienie','text'):''}<ul class="caveats">${c.caveats.map(x=>'<li>'+e(x)+'</li>').join('')}</ul></li>`)
 if(h.available)items.push(`<li><b>Historia</b> <span class="minor">w ${fmt(h.releases)} ${h.releases===1?'wydaniu':'wydaniach'} · ${fmt(h.text_versions)} ${h.text_versions===1?'wersja':'wersje'} tekstu · od wydania ${e(h.first_release)}${h.label_changes?' · zmiany oznaczenia: '+fmt(h.label_changes):''}</span><details><summary>Rewizje</summary><ol>${h.revisions.map(r=>`<li>${e(r.release)} · ${e(r.label)} · ${e(r.match)}${r.confidence<1?' ('+e(r.confidence)+')':''}</li>`).join('')}</ol><p class="minor">Rewizja to wersja pliku źródłowego, nie stan prawny.</p></details></li>`)
 const pairs=[...cmp.same_label.map(b=>[b,'drugi '+e(u.label)]),...(cmp.previous?[[cmp.previous,'poprzednia jednostka']]:[]),...(cmp.next?[[cmp.next,'następna jednostka']]:[])]
 items.push(`<li><b>Porównanie</b> ${pairs.map(([b,t])=>link('compare',{a:u.unit_id||u.fragment_id,b},'z: '+t,'text')).join(' · ')||'<span class="minor">brak propozycji</span>'}</li>`)
 items.push(`<li><b>Graf ELI</b> ${link('graph',{eli:u.eli},'Powiązania aktu: '+fmt(g.total),'text')}</li>`)
 if(f.available)items.push(`<li><b>Znaleziska</b> ${f.total?link('findings',{unit:u.unit_id||u.fragment_id},fmt(f.total)+' przy tym przepisie','text'):'<span class="minor">brak przy tym przepisie</span>'}</li>`)
 let jh
 if(j.installed===false)jh=`<span class="minor">moduł orzeczeń nie jest zainstalowany</span> · ${link('judgments',{},'jak go dodać','text')}`
 else if(j.module==='shared')jh='<span class="minor">wspólny katalog orzeczeń: lista niżej</span>'
 else if(!j.linked)jh=`<span class="minor">${e(j.note)}</span>`
 else jh=j.total?`<span class="minor">${fmt(j.total)} powołujących ten przepis</span><ul class="plain">${j.results.slice(0,5).map(x=>`<li>${link('judgment',{id:x.judgment_id},e(x.signature||'Bez sygnatury'),'text')} <span class="minor">· ${e(x.court||x.source)} · ${e(x.date||'brak daty')} · pewność ${Math.round(x.confidence*100)}%</span></li>`).join('')}</ul><p class="minor">${e(j.note)}</p>`:'<span class="minor">brak powiązań w module orzeczeń</span>'
 items.push(`<li><b>Orzeczenia</b> ${jh}</li>`)
 return `<details class="references context" open><summary>Przepis w kontekście</summary><ul class="plain ctx">${items.join('')}</ul><p class="minor">Źródło: <code>${e(u.source||'')}</code> · ${source(u.eli)} · <code>${e(u.unit_id||u.fragment_id)}</code></p></details>`
}
// Jump to a number (D02): one form per view, suggestions from the act's outline.
function jumpForm(eli,a=''){
 return `<form class="jump" data-eli="${e(eli)}"${a?` data-a="${e(a)}"`:''} role="search" aria-label="Przejdź do przepisu"><label for="jump">Przejdź do art. / §</label><div class="row"><input id="jump" name="n" autocomplete="off" spellcheck="false" placeholder="np. 38a, art. 5, § 2" aria-describedby="jump-hint" aria-controls="jump-list"><button class="outline">Przejdź</button></div><p id="jump-hint" class="minor">Skrót: g · strzałka w dół: podpowiedzi · Esc: wyczyść</p><ul id="jump-list" class="suggest" aria-live="polite"></ul></form>`
}
const limitHint=t=>/limit\w*\s+wydatk/i.test(t)&&/\d\s*(?:tys\.|mln|mld)?\s*zł/.test(t)
function step(r,dir){
 if(!r)return `<span class="outline ghost" aria-hidden="true">${dir<0?'←':'→'}</span>`
 return `<a class="outline" rel="${dir<0?'prev':'next'}" data-step="${dir<0?'prev':'next'}" href="${e(url('unit',{id:uid(r)}))}" aria-label="${dir<0?'Poprzedni':'Następny'}: ${e(r.label)}">${dir<0?'← '+e(r.label):e(r.label)+' →'}</a>`
}
async function reader(p){
 const offset=Number(p.offset||0),u=await api('unit',{id:p.id,offset})
 if(u.status==='removed')return tombstone(u)
 const eli=u.eli,from=Math.max(0,u.seq-10),dup=u.flags.includes('duplicate_label')
 const [data,same]=await Promise.all([api('contents',{eli,offset:from}),dup?api('contents',{eli,label:u.label}).catch(()=>null):null])
 // Old fragment links keep working; the address bar switches to the stable unit_id.
 if(u.unit_id&&p.id!==u.unit_id)history.replaceState(history.state,'',url('unit',{...p,id:u.unit_id}))
 const prev=data.units.find(r=>r.seq===u.seq-1),next=data.units.find(r=>r.seq===u.seq+1)
 const v=u.flags.includes('original_with_amendments')?await actVersion(eli):null
 const ctx=await api('explore',{id:uid(u)}).then(contextBox).catch(()=>'')
 const refs=(info.references?.available?await refsBox(u,p).catch(()=>''):'')+(info.judgment_links&&!userMode()?await citingBox(u).catch(()=>''):'')+(info.findings?.available?await unitFindings(u).catch(()=>''):'')
 const others=(same?.units||[]).filter(r=>r.id!==u.id)
 const actions=`<div class="row actions">${others.map(o=>link('compare',{a:uid(u),b:uid(o)},`Porównaj z drugim ${e(o.label)} (s. ${pages(o)})`,'outline')).join('')}${link('compare',{a:uid(u)},others.length?'Porównaj z innym…':'Porównaj z…','outline')}${limitHint(u.body)?link('limits',{id:uid(u)},'Kalkulator sumy limitów','outline'):''}</div>`
 const toc=url('act',{eli,offset:Math.floor(Math.max(0,u.seq-1)/100)*100||undefined})
 return pagehead(dz(eli),u.title)+tabs(eli,'')+`<div class="reader"><aside class="side panel" aria-label="Spis jednostek aktu">${jumpForm(eli)}<h2 class="sideh">W tym akcie</h2>${data.units.map(r=>link('unit',{id:uid(r)},e(r.label)+(r.flags.includes('duplicate_label')?' · s. '+r.page_start:''),r.id===u.id?'active':'')).join('')}</aside>
 <section class="content panel" aria-labelledby="unit-label"><div class="row between"><h2 id="unit-label">${e(u.label)}</h2><span class="minor">PDF · s. ${pages(u)} · pozycja ${fmt(u.seq)} w akcie</span></div>${warnings(u)}${versionBox(v,false)}${identityNote(u)}${actions}<div class="body">${e(u.body)}</div>${pagers('unit',p,offset,u.total,20000)}${ctx}<p class="minor">Podział automatyczny. Przypisy, układ kolumn i oznaczenia zmian mogą wpływać na odczyt.</p>
 <nav class="readnav" aria-label="Sąsiednie jednostki">${step(prev,-1)}<a class="outline" href="${e(toc)}">Spis</a>${step(next,1)}</nav><p class="minor keys">Klawisze: j / → następny, k / ← poprzedni, g przejdź do numeru, / szukaj.</p>${refs}</section></div>`
}
async function contents(p){
 const offset=Number(p.offset||0),[data,v]=await Promise.all([api('contents',p),actVersion(p.eli)])
 let html=pagehead(dz(p.eli),data.title||'Poza zakresem wydania')+tabs(p.eli,'act')+versionBox(v)
 html+=jumpForm(p.eli)+`<p class="minor">${fmt(data.total)} fragmentów${p.label?' z etykietą '+e(p.label)+' · '+link('act',{eli:p.eli},'pokaż wszystkie','text'):''} · automatyczny podział PDF</p>`
 // Repeated labels on this page: offer the side-by-side comparison of each pair.
 const groups={}
 for(const u of data.units)if(u.flags.includes('duplicate_label'))(groups[u.label]??=[]).push(u)
 const pairs=Object.values(groups).filter(g=>g.length>1)
 if(pairs.length)html+=`<div class="notice dupes"><b>Powtórzone numery na tej stronie spisu.</b> ${pairs.slice(0,8).map(g=>link('compare',{a:uid(g[0]),b:uid(g[1])},`Porównaj oba ${e(g[0].label)} →`,'text')).join(' · ')}</div>`
 return html+(data.units.map(u=>link('unit',{id:uid(u)},`<b>${e(u.label)}</b><span class="minor">s. ${pages(u)}</span>${u.flags.includes('duplicate_label')?'<span class="tag">Powtórzony numer</span>':''}<span class="arrow">→</span>`,'item')).join('')||empty)+pagers('act',p,offset,data.total,100)
}
async function links(p){
 const [d,v]=await Promise.all([api('related',p),actVersion(p.eli)]),eli=p.eli,c=d.coverage
 let html=pagehead(dz(eli),d.node.title||eli)+tabs(eli,'links')+versionBox(v,false)
 if(c?.latest_notice){
   const n=info.notices?.available?await api('notice',{eli}).catch(()=>null):null
   const local=n?.available?link('notice',{eli},'Czytaj lokalnie →','text'):n&&!['no_local_notice','no_notice_index'].includes(n.reason)?link('notice',{eli},'Brak lokalnego tekstu · szczegóły','text'):'<span class="minor">Poza lokalnym indeksem obwieszczeń.</span>'
   html+=`<div class="notice">Tekst jednolity · ${dz(c.latest_notice)} · ogłoszono ${e(c.notice_published||missingDate)} · wydano ${e(c.notice_signed||missingDate)} · ${source(c.latest_notice)} ${local}<br>Sprawdź późniejsze zmiany aktu.</div>`
 }
 html+='<div class="tabrow">'+link('links',{eli},'Wszystkie','tab '+(!p.relation?'active':''))+Object.entries(d.counts).map(([k,n])=>link('links',{eli,relation:k},e(k)+' · '+n,'tab '+(k===p.relation?'active':''))).join('')+'</div>'
 return html+(d.links.map(l=>{const id=l.direction==='out'?l.dst:l.src
 return link('links',{eli:id},`<span class="tag">${l.direction==='out'?'→':'←'} ${e(l.rel)}</span><h3>${e(l.other_title||id)}</h3><span class="minor">${e(id)} ${e(l.art)} ${e(l.event_date)}</span>`,'panel result')}).join('')||empty)+pagers('links',p,d.offset,d.total,20)
}
const judgmentSource=j=>/^https:\/\/(www\.saos\.org\.pl\/judgments\/\d+|orzeczenia\.nsa\.gov\.pl\/doc\/[0-9A-F]+)$/.test(j.url||'')?` · <a class="text" href="${e(j.url)}" target="_blank" rel="noopener noreferrer">Otwórz źródło ↗</a>`:''
// C05: judgment search with filters and ranking (side index), links to provisions (JUDGMENTS.md).
const JF=['court','kind','from','to','source','sort','collapse','mode']
const jopt=(name,label,opts,cur)=>`<label class="field"><span>${label}</span><select name="${name}" data-filter>${opts.map(([k,t])=>`<option value="${e(k)}"${k===(cur||'')?' selected':''}>${e(t)}</option>`).join('')}</select></label>`
function judgmentFilters(p){
 const user=userMode()
 const courts=[['','Każdy sąd'],['powszechne','Sądy powszechne'],['administracyjne','Sądy administracyjne'],['SN','Sąd Najwyższy'],['NSA','NSA'],['WSA','WSA'],['SA','Sądy apelacyjne'],['SO','Sądy okręgowe'],['SR','Sądy rejonowe'],['TK','Trybunał Konstytucyjny'],['KIO','Krajowa Izba Odwoławcza'],['unknown','Sąd nieustalony']]
 if(p.court&&!courts.some(([k])=>k===p.court))courts.push([p.court,p.court])
 const kinds=[['','Każdy rodzaj'],...['wyrok','postanowienie','uchwała','zarządzenie','uzasadnienie','orzeczenie','inne'].map(k=>[k,k])]
 const sources=[['','Każde źródło'],...(user?(info.judgments_module?.sources||[]).map(x=>x.source):['saos','pl-court-enriched','pl-nsa-enriched','uzp-kio']).map(k=>[k,k])]
 const sorts=[['','Trafność'],['date_desc','Najnowsze'],['date_asc','Najstarsze']]
 return `<form class="filters" data-route="judgments" aria-label="Filtry orzeczeń"><input type="hidden" name="q" value="${e(p.q||'')}">${jopt('court','Sąd',courts,p.court)}${jopt('kind','Rodzaj',kinds,p.kind)}${jopt('source','Źródło',sources,p.source)}${jopt('sort','Kolejność',sorts,p.sort)}<label class="field"><span>Data od</span><input name="from" value="${e(p.from||'')}" placeholder="RRRR lub RRRR-MM-DD" maxlength="10"></label><label class="field"><span>Data do</span><input name="to" value="${e(p.to||'')}" placeholder="RRRR lub RRRR-MM-DD" maxlength="10"></label>${user?(p.mode?`<input type="hidden" name="mode" value="${e(p.mode)}">`:''):jopt('collapse','Duplikaty',[['','Zwiń to samo orzeczenie z kilku źródeł'],['0','Pokaż każdy rekord']],p.collapse)}<div class="row"><button class="primary">Filtruj</button>${JF.some(k=>k!=='mode'&&p[k])?link('judgments',{q:p.q,mode:p.mode},'Wyczyść filtry','text'):''}</div></form>`
}
const jstatus={resolved:'przepis',ambiguous:'kilka jednostek',range:'zakres',act_only:'tylko akt',act_not_local:'akt spoza wydania',act_unidentified:'akt nierozpoznany',unparsed:'nieczytelny numer'}
function jcard(j){
 const also=j.also_in?.length?` <span class="tag">też: ${e([...new Set(j.also_in.map(m=>m.source))].join(', '))}</span>`:''
 const body=`<span class="tag">${e(j.decision_date||'Brak daty')}</span>${also}<h3>${e(j.signature||'Bez sygnatury')}</h3><div class="minor">${e(j.court||'Sąd nieustalony')} · ${e(j.kind_norm||j.kind)} · ${e(j.source)}</div>`
 return info.read_judgments||userMode()?link('judgment',{id:j.judgment_id||j.id},body,'panel result'):'<div class="panel result">'+body+'</div>'
}
async function judgmentResults(p,q,offset){
 let html=judgmentFilters(p)
 if(userMode()&&info.judgments_model)html+='<div class="tabrow" aria-label="Ranking orzeczeń">'+[['','Po słowach (BM25)'],['hybrid','Hybrydowo']].map(([k,v])=>link('judgments',{...Object.fromEntries(JF.filter(x=>p[x]).map(x=>[x,p[x]])),q,mode:k},v,'tab '+((p.mode||'')===k?'active':''))).join('')+'</div>'
 const params=Object.fromEntries(JF.filter(k=>p[k]).map(k=>[k,p[k]]))
 if(!q&&!Object.keys(params).length)return html+`<p class="minor">Wpisz sygnaturę lub słowa albo wybierz filtr. Ta sama sygnatura może wystąpić w kilku sądach.</p>`
 const data=await api('judgments',{q,...params,offset})
 if(data.error==='module_not_installed')return html+installHint()
 const sorts={relevance:'trafność (BM25)',date_desc:'od najnowszych',date_asc:'od najstarszych'}
 const parts=[`${fmt(data.total)} wyników`]
 if(data.match==='signature')parts.push('najpierw dokładna sygnatura')
 parts.push(data.mode==='hybrid'?'kolejność: hybrydowo (BM25 i wektory, RRF)':'kolejność: '+(sorts[data.effective_sort||data.sort]||e(data.sort))+(data.exact===false?' (przybliżona)':''))
 if(data.excluded_defective_dates)parts.push(`pominięto ${fmt(data.excluded_defective_dates)} rekordów bez poprawnej daty`)
 if(!userMode()&&p.collapse!=='0')parts.push('duplikaty z kilku źródeł zwinięte')
 if(userMode())parts.push('każdy rekord osobno, bez łączenia źródeł')
 html+=`<p class="minor">${parts.join(' · ')}. Zapytanie: sygnatura, słowa (wszystkie), "fraza", OR, -wykluczenie, prefiks*.</p>`+(data.notes||[]).filter(n=>!/excluded_defective_dates|C04/.test(n)).map(n=>`<p class="minor">${e(n)}</p>`).join('')
 return html+(data.results.map(jcard).join('')||empty)+pagers('judgments',p,offset,data.total,30)
}
async function citedBox(p){return citedList(await api('judgment-links',{id:p.id}))}
function citedList(d){
 if(!d.processed)return `<details class="references"><summary>Powołane przepisy</summary><p class="minor">${e(d.note)}</p></details>`
 const shown=d.links.filter(l=>!['act_unidentified','unparsed'].includes(l.status))
 const item=l=>{const t=l.targets[0],cited=e(l.cited)
  const head=t?.unit_id?link('unit',{id:t.unit_id},cited,'text'):cited
  const v=l.flags.includes('target_version_differs')?' · lokalny tekst w innej wersji niż w dniu orzeczenia':''
  return `<li>${head} <span class="tag">${jstatus[l.status]||e(l.status)}</span> <span class="minor">${l.target_eli?dz(l.target_eli):''}${l.cited_address&&l.cited_address!==l.target_eli?' · powołano '+dz(l.cited_address):''}${v}${l.confidence>0?' · pewność '+Math.round(l.confidence*100)+'%':''}</span></li>`}
 const hidden=d.links.length-shown.length
 return `<details class="references" open><summary>Powołane przepisy (${fmt(d.total)})</summary><p class="notice">${e(d.note)}</p><ul class="refs">${shown.map(item).join('')}</ul><p class="minor">${hidden?`Bez rozpoznanego aktu: ${fmt(hidden)}. `:''}${d.total>d.links.length?`Pokazano pierwsze ${fmt(d.links.length)}.`:''}</p></details>`
}
async function citingBox(u){
 const d=await api('unit-judgments',{id:uid(u)})
 const row=j=>`<li>${link('judgment',{id:j.judgment_id||j.id},e(j.signature||'Bez sygnatury'),'text')} <span class="minor">· ${e(j.court||j.source)} · ${e(j.date||'brak daty')} · ${fmt(j.citations)}× · pewność ${Math.round(j.best*100)}%${j.also_in?.length?' · też w '+fmt(j.also_in.length)+' innym rekordzie':''}</span></li>`
 return `<details class="references"><summary>Orzeczenia powołujące ten przepis (${fmt(d.total)}${d.scope==='sample'?', próbka':''})</summary>${d.total?'<ul class="refs">'+d.results.map(row).join('')+'</ul>':'<p class="minor">Brak w przetworzonej próbce orzeczeń.</p>'}<p class="minor">${e(d.note)}</p></details>`
}
async function judgment(p){
 const j=await api('judgment',p),o=Number(p.offset||0)
 const view=j.format==='original'?' · '+link('judgment',{id:p.id},'Pokaż tekst','text'):j.format==='html'?' · '+link('judgment',{id:p.id,raw:1},'Pokaż oryginalny zapis HTML','text'):''
 const cited=userMode()?(j.provisions?citedList(j.provisions):''):info.judgment_links?await citedBox(p).catch(()=>''):''
 const secs=j.sections?.length?`<p class="minor">Rodzaj: ${e(j.kind_norm||'nieustalony')} · sekcje: ${j.sections.map(x=>e(x.kind)).join(', ')} (${e(j.section_rule==='heading'?'po nagłówku UZASADNIENIE':j.section_rule==='document_kind'?'z rodzaju dokumentu':'bez podziału')}) · <code>${e(j.judgment_id||'')}</code></p>`:''
 const also=j.also_in?.length?`<p class="minor">To samo orzeczenie także w: ${j.also_in.map(m=>link('judgment',{id:m.id},e(m.source),'text')).join(', ')}</p>`:''
 return '<div class="details">'+pagehead(e(j.decision_date),j.signature||'Orzeczenie')+`<p class="minor">${e(j.court)} · ${e(j.source)} · ${e(j.source_id)}${judgmentSource(j)}${view}</p>${secs}${also}<section class="content panel"><div class="body">${e(j.body)}</div></section>`+pagers('judgment',p,o,j.total,20000)+cited+'</div>'
}
async function notice(p){
 const n=await api('notice',p),o=Number(p.offset||0)
 if(!n.notice)return pagehead('Tekst jednolity · '+dz(n.eli),'Brak lokalnego obwieszczenia')+`<p class="minor">Akt: ${link('act',{eli:n.eli},dz(n.eli),'text')} · ${source(n.eli)}</p><p class="notice">${e(n.note||'')}</p>`
 const warn=['Obwieszczenie z załącznikami. Odrębny zbiór, nie zastępuje tekstu aktu. Może nie obejmować późniejszych zmian.',...(n.warnings||[]).map(w=>noticeWarnings[w]||w)]
 let html=pagehead('Tekst jednolity · '+dz(n.notice),n.title)+`<p class="minor">Akt: ${link('act',{eli:n.eli},dz(n.eli),'text')} · ${noticeDates(n)} · Źródło: ${e(n.notice)} ${noticeSource(n)}</p><p class="notice">${warn.map(e).join(' ')}</p>`
 if(!n.available)return html+`<p class="empty muted">Brak lokalnego tekstu obwieszczenia. Skorzystaj ze źródła ELI.</p>`
 return html+`<p>Strona ${o+1} z ${n.pages}</p><div class="panel content body">${e(n.body)}</div>`+pagers('notice',p,o,n.pages,1)
}
// N10: numerator and denominator per filter; without a denominator a count only.
function measuresCoverage(){
 const m=info.measures
 if(!m)return ''
 const l=m.lists,d=m.duplicates
 const miss=x=>x.missing?(x.missing.count?`<details><summary>${fmt(x.missing.count)}</summary><p class="minor">${x.missing.items.slice(0,20).map(dz).join(', ')}${x.missing.count>20?' …':''}</p></details>`:'0'):'<span class="minor">—</span>'
 const rows=m.items.map(x=>`<tr data-measure="${e(x.id)}"><th scope="row">${e(x.label)}<br><span class="minor">${e(x.filter)}</span></th><td class="num">${num(x.numerator)}</td><td class="num">${x.denominator==null?'<span class="minor">brak</span>':fmt(x.denominator)}</td><td class="num">${x.percent==null?'—':fmt(x.percent)+'\u00a0%'}</td><td>${miss(x)}</td></tr>`).join('')
 const notes=m.items.filter(x=>x.note||x.denominator_note).map(x=>`<li><b>${e(x.label)}:</b> ${e(x.denominator_note||'')} ${e(x.note||'')}${x.by_category?' Kategorie: '+Object.entries(x.by_category).map(([k,n])=>e(versionLabels[k]||k)+' '+fmt(n)).join(', ')+'.':''}</li>`).join('')
 const src=l?`Mianownik z list ELI (${e(l.source)}): roczniki ${e(l.years[0])}–${e(l.years[1])}, ${fmt(l.files)} plików, najnowsza publikacja ${e(l.latest_promulgation||'brak')}${l.missing_years.length?`, brak ${fmt(l.missing_years.length)} roczników`:''}${l.duplicate_eli?`, powtórzone ELI: ${fmt(l.duplicate_eli)}`:''}.`:'Brak lokalnych list ELI, więc bez mianownika podajemy tylko liczby.'
 const dup=d?.findings?` Znaleziska: ${fmt(d.findings.raw_occurrences)} wystąpień w plikach źródłowych, ${fmt(d.findings.distinct)} po deduplikacji.`:''
 return `<h2>Licznik i mianownik</h2><p class="minor">Stan wydania ${e(m.as_of)}. ${src} ${e(m.note)}</p><div class="tablewrap"><table class="ltable mtable"><caption>Pokrycie aktów i jakość tekstu</caption><thead><tr><th scope="col">Miara i filtr</th><th scope="col" class="num">Licznik</th><th scope="col" class="num">Mianownik</th><th scope="col" class="num">%</th><th scope="col">Braki</th></tr></thead><tbody>${rows}</tbody></table></div><ul class="minor">${notes}</ul><p class="minor">Powtórzenia:${dup} Powtórzony numer przepisu to osobna jednostka, nie duplikat.</p>`
}
function judgmentsCoverage(){
 const m=info.judgments_module||{},all=m.all_cases_poland?.note||''
 if(m.installed===true){
  const rows=m.sources.map(x=>`<tr><th scope="row">${e(x.title||x.source)}<br><span class="minor">${e(x.source)}${x.filter?.years?' · lata '+e(x.filter.years.join('–')):' · bez filtra lat'}</span></th><td class="num">${fmt(x.records)}</td><td>${x.date_range[0]?e(x.date_range[0])+' – '+e(x.date_range[1]):'brak dat'}${x.undated?` <span class="minor">(bez daty: ${fmt(x.undated)})</span>`:''}</td><td class="num">${x.portal.denominator==null?'<span class="minor">nieznany</span>':fmt(x.portal.denominator)}</td><td class="num">${x.portal.percent==null?'—':fmt(x.portal.percent)+'\u00a0%'}</td></tr>`).join('')
  return `<h2>Orzecznictwo (moduł użytkownika)</h2><div class="tablewrap"><table class="ltable mtable"><caption>Rekordy według źródła</caption><thead><tr><th scope="col">Źródło</th><th scope="col" class="num">Rekordy lokalnie</th><th scope="col">Zakres dat</th><th scope="col" class="num">Licznik portalu</th><th scope="col" class="num">%</th></tr></thead><tbody>${rows}</tbody></table></div><ul class="minor">${m.sources.map(x=>`<li><b>${e(x.source)}:</b> ${e(x.portal.note)}</li>`).join('')}</ul><p class="minor">Po deduplikacji: ${m.deduplicated==null?'nie obliczono':fmt(m.deduplicated)}. ${e(m.deduplicated_note)}</p><p class="minor">${e(all)}</p>`
 }
 if(m.module==='shared'||info.judgments)return `<h2>Orzecznictwo</h2><p>Indeks obejmuje dostępne lokalnie dokumenty, w tym postanowienia, uzasadnienia i powtarzające się publikacje. Zbiór NSA i WSA sięga 5 marca 2025 r. Brak wyniku nie wyklucza istnienia orzeczenia.</p><p class="minor">${e(all)}</p>`
 return `<h2>Orzecznictwo</h2><p>Moduł orzeczeń nie jest zainstalowany. Wyszukiwanie przepisów i znaleziska działają bez niego. ${link('judgments',{},'Jak dodać orzeczenia →','text')}</p><p class="minor">${e(all)}</p>`
}
function noticeCoverage(){
 const n=info.notices
 if(!n?.available)return '<h2>Teksty jednolite</h2><p>Brak lokalnego indeksu obwieszczeń.</p>'
 const g=n.gaps,d=n.scope.published||[],k=n.dates
 const known=k?` Daty (odrębne obwieszczenia, znane/brak): ogłoszenie ${fmt(k.published.known)}/${fmt(k.published.unknown)}, wydanie ${fmt(k.signed.known)}/${fmt(k.signed.unknown)}, wejście w życie ${fmt(k.in_force.known)}/${fmt(k.in_force.unknown)}, pobranie ${fmt(k.fetched.known)}/${fmt(k.fetched.unknown)}${k.fetched.file_mtime?' (w tym '+fmt(k.fetched.file_mtime)+' wg czasu pliku)':''}.`:''
 return `<h2>Teksty jednolite</h2><p>${e(n.scope.description)}. Indeks obejmuje ${fmt(n.documents)} aktów${n.scope.linked_acts!=null?' z '+fmt(n.scope.linked_acts)+' wskazanych':''}${d[0]?', obwieszczenia z lat '+e(d[0].slice(0,4))+'–'+e(d[1].slice(0,4)):''}. Tekst można czytać dla ${fmt(n.readable)}, łącznie ${fmt(n.pages)} stron (${fmt(n.indexed_pages)} z tekstem).</p><p>Braki: ${fmt(g.missing)} bez pobranego PDF, ${fmt(g.empty)} bez warstwy tekstowej, ${fmt(g.sparse)} z częściowym tekstem (bez OCR)${g.not_indexed?', '+fmt(g.not_indexed)+' poza indeksem':''}.${n.complete?'':' Zbiór jest niekompletny.'}${known} ${e(n.note)}</p>`
}
function versionCoverage(){
 const v=info.versions
 if(!v?.available)return '<h2>Wersje aktów zmienianych</h2><p>Brak oceny wersji (versions.sqlite).</p>'
 const c=v.categories,pr=v.parse
 return `<h2>Wersje aktów zmienianych</h2><p>Ocena ${fmt(v.total)} aktów, dla których lokalny tekst to pierwotna publikacja, a ELI wymienia zmiany: ${Object.entries(versionLabels).map(([k,l])=>e(l)+' '+fmt(c[k]||0)).join(', ')}.</p><p>Obwieszczenia: ${fmt(pr.notices)}, z odczytanym załącznikiem ${fmt(pr.annex_found)}, z odczytanym wykazem zmian ${fmt(pr.list_parsed)}, z wyłączeniami ${fmt(pr.exclusions_found)}. ${e(v.note)}</p>`
}
function referenceCoverage(){
 const r=info.references
 if(!r?.available)return ''
 const s=r.by_status
 return `<h2>Odesłania między przepisami</h2><p>Wyznaczono ${fmt(r.total)} odesłań z tekstu i metadanych ELI: ${Object.entries(refLabels).map(([k,l])=>e(l)+' '+fmt(s[k]||0)).join(', ')}. ${e(r.note)}</p>`
}
function coverage(){
 const f=info.flags
 return pagehead('Stan wydania · '+e(info.as_of),'Co obejmuje wyszukiwarka?')+stats()+`<section class="panel content details"><h2>Akty prawne</h2><p>Przeszukiwalny tekst jest dostępny dla ${fmt(info.with_indexed_pages)} z ${fmt(info.selected)} aktów z Dziennika Ustaw. Wybieramy ustawy i rozporządzenia ze statusem „obowiązujący” lub „akt posiada tekst jednolity”.</p><p>Indeks zawiera publikacje z różnych dat, w tym akty zmieniające. ${fmt(f.original_with_amendments)} aktów ma wskazane nowelizacje i pierwotny PDF. Dla ${fmt(f.future_entry)} data wejścia w życie wypada po dacie zestawienia. Zeskanowane dokumenty z OCR (${fmt(f.ocr_unverified||0)}) mogą zawierać błędy.</p>${measuresCoverage()}${noticeCoverage()}${versionCoverage()}${referenceCoverage()}${findingsCoverage()}${judgmentsCoverage()}<h2>Weryfikacja</h2><p>Materiały są przetwarzane automatycznie. Sprawdź wersję i kontekst w źródle. Powiązania pochodzą z metadanych ELI. Wyniki semantyczne pokazują podobieństwo treści, nie ocenę prawną.</p></section>`
}
const safe=(url,label)=>/^https:\/\/[^\s"'<>]+$/.test(url||'')?ext(url,label):e(label)
const fbadge=(kind,val,label)=>`<span class="badge" data-${kind}="${e(val)}">${e(label||val)}</span>`
function findingBadges(f){
 const fi=info.findings
 // S03: a public record shows its one label, never a status.
 return fbadge('type',f.verification_type,fi.types[f.verification_type])+(f.public_label?fbadge('flabel','ai',f.public_label):f.status?fbadge('fstatus',f.status,f.status_label||(fi.status_labels||{})[f.status]):'')+(f.editorial_class?fbadge('fclass',f.editorial_class,f.editorial_class_label):'')
}
// P04: upstream reference or series label of a working import file (a public record has neither, S04) and duplicate numbering.
const fref=f=>e(f.source_ref||f.series_label||f.series||'')
const sameLabel=x=>x.same_label>1?` <span class="minor">(numer powtarza się w akcie: ${fmt(x.same_label)} jednostek o etykiecie ${e(x.label||x.linked_label||'')})</span>`:''
const viaLabels={unit_id:'główny przepis',fragment_id:'główny przepis',provision:'przepis porównywany',unit_candidates:'kandydat redakcji',quote:'przepis z cytatem'}
function findingsCoverage(){
 const fi=info.findings
 if(!fi?.available)return ''
 if(fi.public){
  const cls=Object.entries(fi.editorial_classes||{}).map(([k,v])=>`${e(fi.class_labels[k]||k)} ${fmt(v)}`).join(', ')
  return `<h2>Znaleziska</h2><p>${fmt(fi.distinct_findings)} zatwierdzonych rekordów publicznych (reguły ${e(fi.rules_version)}, wydanie aktów ${e(fi.release)}). Według klasy: ${cls}. Etykieta: ${e(fi.label)}. ${e(fi.disclaimer)} Licencja: ${fi.licence?safe(fi.licence.licence_url,fi.licence.licence_id):'brak'} · ${e(fi.attribution||'')}. ${e(fi.note)} ${link('findings',{},'Przeglądaj →','text')}</p>`
 }
 const per=Object.entries(fi.series).map(([k,v])=>`${e(k)} ${fmt(v.distinct)} (${fmt(v.raw)})`).join(', ')
 const types=Object.entries(fi.verification_types).map(([k,v])=>`${e(fi.types[k]||k)} ${fmt(v.distinct)}`).join(', ')
 return `<h2>Znaleziska</h2><p>${fmt(fi.distinct_findings)} znalezisk po deduplikacji z ${fmt(fi.raw_occurrences)} wystąpień w plikach źródłowych. Według serii (w nawiasie wystąpienia): ${per}. Według typu weryfikacji: ${types}. ${e(fi.note)} ${link('findings',{},'Przeglądaj →','text')}</p>`
}
// Filters live in the address (series, type, status, eli, unit, q, offset); counts come from facets.
const FKEYS=['q','series','type','status','eli','unit']
function facetSelect(name,label,all,counts,current,names={}){
 const opts=Object.entries(counts).map(([k,n])=>[k,`${names[k]||k} (${fmt(n)})`])
 if(current&&!Object.hasOwn(counts,current))opts.unshift([current,`${names[current]||current} (0)`])
 return `<label class="field"><span>${label}</span><select name="${name}" data-filter>${[['',all],...opts].map(([k,t])=>`<option value="${e(k)}"${k===(current||'')?' selected':''}>${e(t)}</option>`).join('')}</select></label>`
}
async function findingsView(p){
 const fi=info.findings,offset=Number(p.offset||0)
 if(!fi?.available)return pagehead('Znaleziska','Brak zaimportowanych znalezisk')+`<p class="minor">${e(fi?.note)}</p>`
 const q=Object.fromEntries(FKEYS.filter(k=>p[k]).map(k=>[k,p[k]]))
 const d=await api('findings',{...q,offset}),fc=d.facets
 const drop=k=>Object.fromEntries(Object.entries(q).filter(([x])=>x!==k))
 let html=pagehead('Znaleziska z wcześniejszego badania','Znaleziska')
 html+=fi.public?`<p class="minor">${fmt(fi.distinct_findings)} zatwierdzonych rekordów publicznych · reguły ${e(fi.rules_version)} · zbudowano ${e(fi.as_of)}</p>`:`<p class="minor">${fmt(fi.distinct_findings)} po deduplikacji · ${fmt(fi.raw_occurrences)} wystąpień w plikach źródłowych · import ${e(fi.as_of)}</p>`
 html+=`<p class="notice">${e(fi.note)}${fi.stale?' Wydanie zmieniło się po imporcie: położenie cytatów i identyfikatory jednostek mogą być nieaktualne.':''}</p>`
 const acts=Object.fromEntries(fc.eli.map(a=>[a.eli,a.count])),actNames=Object.fromEntries(fc.eli.map(a=>[a.eli,dz(a.eli).replace(/&amp;/g,'&')+' · '+(a.act_title||'').replace(/^(Ustawa|Rozporządzenie [^z]*?) z dnia \d+ \S+ \d{4} r\.\s*-?\s*/,'').slice(0,70)]))
 html+=`<form class="filters" aria-label="Filtry znalezisk"><label class="field wide"><span>Słowa w opisie, przepisie lub akcie</span><input type="search" name="q" value="${e(q.q||'')}" maxlength="200" placeholder="np. limit wydatków, 38a"></label>${fi.public?'':facetSelect('series','Seria','Wszystkie serie',fc.series||{},q.series,fi.series_labels)}${facetSelect('type','Typ weryfikacji','Każdy typ',fc.verification_type,q.type,fi.types)}${fi.public?'':facetSelect('status','Status','Każdy status (bez wycofanych)',fc.status||{},q.status,fi.status_labels)}${facetSelect('eli','Akt','Każdy akt',acts,q.eli,actNames)}${q.unit?`<input type="hidden" name="unit" value="${e(q.unit)}">`:''}<div class="row"><button class="primary">Filtruj</button>${Object.keys(q).length?link('findings',{},'Wyczyść filtry','text'):''}</div></form>`
 const chips=Object.entries(q).map(([k,v])=>`<span class="chip">${e({q:'słowa',series:'seria',type:'typ',status:'status',eli:'akt',unit:'jednostka'}[k])}: ${k==='eli'?dz(v):e(k==='type'?fi.types[v]||v:k==='status'?(fi.status_labels||{})[v]||v:v)} ${link('findings',drop(k),`<span aria-hidden="true">×</span><span class="sr">Usuń filtr ${e(k)}</span>`,'chipx')}</span>`).join('')
 html+=`<p class="minor" role="status">${fmt(d.total)} wyników${chips?' · ':''}${chips}</p>`
 html+=d.results.map(f=>`<article class="panel result finding"><div class="row">${findingBadges(f)}${f.update_state?fbadge('ustate',f.update_state,ustates[f.update_state]):''}${f.link?fbadge('link',f.link,linkLabels[f.link]):''}<span class="minor">${fref(f)}${f.also_in?.length?' · też '+e(f.also_in.join(', ')):''}</span>${f.eli?vbadge(f.version,f.eli):''}</div>${link('finding',{id:f.id},`<h3>${e(f.title)}</h3>`,'cover')}<span class="minor">${f.eli?dz(f.eli):'akt nieustalony'}${f.provision?' · '+e(f.provision):''} · ${e(fi.match_labels[f.quote_match]||f.quote_match)}</span>${f.match?`<p class="snippet"><span class="minor">${e(fieldLabels[f.match.field]||f.match.field)}:</span> ${e(f.match.text)}</p>`:''}<p class="caveat">Zastrzeżenie: ${e(f.caveats[0])}${f.caveats.length>1?` <span class="minor">(+${f.caveats.length-1})</span>`:''}</p></article>`).join('')||empty
 return '<div class="searchpage">'+html+pagers('findings',p,offset,d.total,50)+'</div>'
}
async function findingView(p){
 const f=await api('finding',{id:p.id}),fi=info.findings
 const list=(items,fn)=>items.length?'<ul>'+items.map(x=>'<li>'+fn(x)+'</li>').join('')+'</ul>':'<p class="minor">Brak.</p>'
 const unit=f.unit_id?link('unit',{id:f.unit_id},'Czytaj przepis lokalnie →','text'):f.unit_candidates.length?'Kilka możliwych jednostek: '+f.unit_candidates.map(c=>link('unit',{id:c},e(c),'text')).join(', '):''
 const act=f.eli?(f.act_title?link('act',{eli:f.eli},dz(f.eli),'text')+' · '+e(f.act_title):dz(f.eli)+' · poza lokalnym wydaniem'):'Akt nieustalony'
 if(f.public)return publicFinding(f,fi,list,act)
 let html=pagehead(e(f.source_refs.join(' · ')),f.title)
 html+=`<div class="row">${findingBadges(f)}${f.status==='withdrawn'?'':''}</div>`
 html+=`<section class="panel content details finding-detail"><p>${e(f.claim)}</p><p class="minor">${act}${f.provision?' · '+e(f.provision):''}${unit?' · '+unit:''}${f.eli&&f.act_title?' · '+link('timeline',{eli:f.eli},'Oś zmian aktu','text'):''}${f.unit_id&&/limit/i.test(f.title)?' · '+link('limits',{id:f.unit_id},'Kalkulator sumy limitów','text'):''}</p>`
 html+='<h3>Przepis w tym wydaniu</h3>'+list(f.release_units||[],x=>`${x.status==='current'?link('unit',{id:x.unit_id},e(x.label||x.unit_id),'text'):e(x.label||x.unit_id)} ${fbadge('link',x.link,linkLabels[x.link])}${x.status!=='current'?' <span class="minor">'+e(provStatus[x.status]||x.status)+'</span>':''}`)
 html+=layers(f)
 html+=`<h3>Zastrzeżenia</h3><ul class="caveats">${f.caveats.map(c=>'<li>'+e(c)+'</li>').join('')}</ul>`
 html+=`<h3>Cytaty</h3><p class="minor">${e(fi.match_labels[f.quote_match]||f.quote_match)}</p>`+(f.quotes.length?f.quotes.map(q=>`<blockquote><q>${e(q.text)}</q><span class="minor"> · ${e(q.origin||'')} · ${e(fi.match_labels[q.match]||q.match||'')}${q.unit_ids?.length?' · '+q.unit_ids.map(u=>link('unit',{id:u},e(u),'text')).join(', '):''}</span></blockquote>`).join(''):'<p class="minor">Brak cytatu.</p>')
 html+=`<h3>Weryfikacja</h3><p>Typ główny: ${e(fi.types[f.verification_type])}. Inne ślady weryfikacji nie zmieniają typu.</p>`+list(f.evidence,v=>`<b>${e(fi.types[v.type]||v.type)}</b>: ${e(v.detail)}${v.file?' <span class="minor">('+e(v.file)+')</span>':''}`)
 html+=`<h3>Daty</h3><p class="minor">Data raportu: ${e(f.dates.reported.join(', ')||'brak')}</p>`+list(f.dates.about,d=>`${e(d.date)} · ${e(d.what)}`)
 if(f.judgments.length)html+='<h3>Orzeczenia</h3>'+list(f.judgments,j=>`${e(j.signature)}${j.court?' · '+e(j.court):''}${j.date?' · '+e(j.date):''}`)
 html+='<h3>Źródła</h3>'+list(f.sources,s=>safe(s.url,s.label))
 html+='<h3>Wystąpienia w plikach źródłowych</h3>'+list(f.occurrences,o=>`${e(o.origin)} · ${e(o.file)}${o.line_start?':'+e(o.line_start)+(o.line_end!==o.line_start?'–'+e(o.line_end):''):''} · ${e(o.anchor)}`)
 if(f.possibly_same.length)html+='<h3>Możliwe, że to samo</h3>'+list(f.possibly_same,x=>link('finding',{id:x.id},e(x.series)+' · '+e(x.title),'text')+` <span class="minor">(${e(x.reason)}, ${e(x.score)})</span>`)
 html+='<h3>Historia</h3>'+list(f.history,h=>`${e(h.at)} · ${e(h.change)}${h.field?' · '+e(h.field):''}${h.before||h.after?` <span class="minor">${e(String(h.before??'').slice(0,120))} → ${e(String(h.after??'').slice(0,120))}</span>`:''}`)
 if(f.reviews?.length)html+='<h3>Oceny i korekty ręczne</h3>'+list(f.reviews,r=>`${e(r.at)} · ${e(r.kind==='assessment'?'ocena':'korekta')}${r.field?' · '+e(r.field):''}: ${e(r.value)}${r.note?' <span class="minor">('+e(r.note)+')</span>':''}`)
 if(f.detail)html+=`<details><summary>Opis w źródle</summary><div class="body">${e(f.detail)}</div></details>`
 return '<div class="details">'+html+`<p class="minor">${e(f.note)} ID: ${e(f.id)}</p></section></div>`
}
// P04/S03: a public record (rules 3, one label) shown in full: problem, comparison, consequence,
// counter-argument, alternative readings, how to verify, checked wording, provisions
// (with duplicate numbering made explicit), quotes, evidence, dates, sources, licence.
const fieldLabels={title:'Tytuł',claim:'Opis problemu',detail:'Porównanie przepisów',consequence:'Konsekwencja',counter_argument:'Kontrargument',how_to_verify:'Jak sprawdzić',alternative_readings:'Alternatywne odczytanie',caveats:'Zastrzeżenie',provision:'Przepis',label:'Przepis',act_title:'Akt',eli:'Akt',id:'ID'}
function publicFinding(f,fi,list,act){
 const para=t=>String(t||'').split(/\n{2,}/).map(x=>`<p>${e(x)}</p>`).join('')
 let html=pagehead('Znalezisko',f.title) // S04: no series or discovery method in a public record
 html+=`<div class="row">${findingBadges(f)}</div><p class="notice">${e(f.disclaimer||'')}</p>`
 html+=`<section class="panel content details finding-detail"><p class="minor">${act}${f.provision?' · '+e(f.provision):''}${f.eli&&f.act_title?' · '+link('timeline',{eli:f.eli},'Oś zmian aktu','text'):''}</p>`
 html+='<h3>Opis problemu</h3>'+para(f.claim)
 html+='<h3>Porównanie przepisów</h3>'+para(f.detail)
 html+='<h3>Konsekwencja</h3>'+para(f.consequence)
 html+='<h3>Kontrargument</h3>'+para(f.counter_argument)
 if(f.alternative_readings.length)html+='<h3>Alternatywne odczytania</h3>'+list(f.alternative_readings,x=>e(x))
 html+='<h3>Jak sprawdzić</h3>'+para(f.how_to_verify)
 html+='<h3>Przepisy w tym wydaniu</h3>'+(f.ambiguous?.length?'<p class="notice">Niejednoznaczna numeracja: znalezisko wskazuje kilka jednostek o tym samym numerze i nie rozstrzyga, której dotyczy. Każda jest oznaczona jako kandydat.</p>':'')+list(f.release_units||[],x=>`${x.status==='current'?link('unit',{id:x.fragment_id||x.unit_id},e(x.label||x.unit_id),'text'):e(x.label||x.unit_id)} ${x.eli?'<span class="minor">'+dz(x.eli)+'</span> ':''}${fbadge('link',x.link,linkLabels[x.link])}${x.via?' <span class="minor">'+e(viaLabels[x.via]||x.via)+'</span>':''}${sameLabel(x)}${x.status!=='current'?' <span class="minor">'+e(provStatus[x.status]||x.status)+'</span>':''}`)
 html+='<h3>Sprawdzone brzmienie aktów</h3>'+list(f.acts_checked,a=>`${dz(a.eli)} · ${e(a.wording)}${a.version_category?' <span class="minor">('+e(a.version_category)+')</span>':''}`)
 html+=`<h3>Cytaty</h3><p class="minor">${e(fi.match_labels[f.quote_match]||f.quote_match)}</p>`+(f.quotes.length?f.quotes.map(q=>`<blockquote><q>${e(q.text)}</q><span class="minor"> · ${e(fi.match_labels[q.match]||q.match||'')}</span></blockquote>`).join(''):'<p class="minor">Brak cytatu.</p>')
 html+=`<h3>Weryfikacja</h3><p>Typ główny: ${e(fi.types[f.verification_type])}.</p>`+list(f.evidence,v=>`<b>${e(fi.types[v.type]||v.type)}</b>${v.detail?': '+e(v.detail):''}${v.scope?' <span class="minor">('+e(v.scope)+')</span>':''}`)
 html+=`<h3>Zastrzeżenia</h3><ul class="caveats">${f.caveats.map(c=>'<li>'+e(c)+'</li>').join('')}</ul>`
 html+=`<h3>Daty</h3><p class="minor">Analiza ${e(f.dates.analysed)} · brzmienie prawa na ${e(f.dates.law_as_of)} · sprawdzono ze źródłem ${e(f.dates.source_checked||'')}${f.dates.reported.length?' · raport '+e(f.dates.reported.join(', ')):''}</p>`+(f.dates.about.length?list(f.dates.about,d=>`${e(d.date)} · ${e(d.what||'')}`):'')
 html+='<h3>Źródła</h3>'+list(f.sources,x=>safe(x.url,x.label))
 html+=layers(f)
 html+=`<h3>Licencja</h3><p class="minor">${f.licence?safe(f.licence.licence_url,f.licence.licence_id)+' · '+e(f.licence.licence_scope):'Brak informacji.'}${f.attribution?'<br>'+e(f.attribution):''}</p>`
 return '<div class="details">'+html+`<p class="minor">${e(f.note)} ID: ${e(f.id)}</p></section></div>`
}
// N03: layers of a finding, state after an update of the law and provision -> findings.
const ustates={unchanged:'przepis bez zmian',provision_changed:'przepis zmieniony',provision_removed:'przepis usunięty',ambiguous:'dopasowanie niejednoznaczne',needs_review:'wymaga przeglądu',not_checked:'nie sprawdzano po aktualizacji'}
const linkLabels={direct:'przepis znaleziska',candidate:'jeden z kandydatów',correction:'korekta ręczna'}
const provStatus={removed:'usunięty w tym wydaniu',absent:'aktu brak w tym wydaniu',unknown:'nie odnaleziono'}
const testLabels={quote_location:'położenie cytatu',numbering:'numeracja',limit_sum:'suma limitów'}
function layers(f){
 const m=f.model,a=m.after_update,o=m.observation,ev=m.evidence_type,l=m.lean_scope,s=m.assessment
 const tests=(a.tests||[]).map(t=>`<li>${e(testLabels[t.test]||t.test)}: ${t.changed?'<b>zmiana</b>':'bez zmiany'}${t.test==='quote_location'?' · import '+e(t.imported)+' → teraz '+e(t.recomputed):t.test==='numbering'?' · jednostek z etykietą: '+e(t.baseline_units)+' → '+e(t.recomputed_units):''}</li>`).join('')
 let h='<h3>Warstwy znaleziska</h3><dl class="layers">'
 h+=`<dt>Obserwacja</dt><dd><p>${e(o.claim)}</p>${o.quote?`<blockquote><q>${e(o.quote.text)}</q></blockquote>`:''}<span class="minor">Źródło: ${o.source_refs?e(o.source_refs.join(', ')||'opracowanie redakcyjne'):e(f.series_label||f.series||'opracowanie redakcyjne')} · raport ${e(o.reported.join(', ')||'bez daty')}${m.source.pin?.commit?' · commit '+e(m.source.pin.commit.slice(0,12))+(m.source.pin.commit_date?' z '+e(m.source.pin.commit_date.slice(0,10)):''):m.source.pin?' · pliki SHA-256 '+e(m.source.pin.inputs_sha256.slice(0,12)):''} · wydanie ${e(m.version.release||'?')}</span></dd>`
 h+=`<dt>Typ dowodu</dt><dd>${e(ev.label)}. ${e(ev.note)}</dd>`
 h+=`<dt>Formalizacja Lean</dt><dd>${l.formalized?e(l.covers)+' Poza formalizacją: '+e(l.outside):e(l.outside)}${l.note?' <span class="minor">'+e(l.note)+'</span>':''}</dd>`
 h+=f.public?`<dt>Etykieta</dt><dd>${e(s.label)}. ${e(s.disclaimer)}</dd>`:`<dt>Ocena ręczna</dt><dd>${s.manual?e(s.manual_label):'Brak oceny ręcznej.'} Status w źródle: ${e(s.source_status_label||s.source_status)}.</dd>`
 h+=`<dt>Stan po aktualizacji prawa</dt><dd>${fbadge('ustate',a.state,ustates[a.state])}${a.state==='not_checked'?'':` <span class="minor">${e(a.baseline)} → ${e(a.release)} · ${e(a.checked_at)}${a.review?' · wymaga przeglądu':''}</span>`}${tests?'<ul>'+tests+'</ul><p class="minor">Wyniki przeliczone lokalnie, oddzielnie od zaimportowanych.</p>':''}</dd>`
 h+=`<dt>Odtworzenie</dt><dd>${e(m.reproduction.method.join(' '))}${m.reproduction.source_lines.length?' <span class="minor">'+e(m.reproduction.source_lines.join(', '))+'</span>':''}</dd>`
 h+=`<dt>Link zwrotny</dt><dd><code>${e(m.back_link.cli)}</code> · <code>${e(m.back_link.mcp)}</code></dd></dl>`
 return h
}
async function unitFindings(u){
 const d=await api('findings',{unit:uid(u)})
 if(!d.total)return ''
 return `<details class="references unit-findings" open><summary>Znaleziska przy tym przepisie</summary><p class="minor">${fmt(d.total)} w katalogu znalezisk. Kandydat oznacza jedną z kilku jednostek o tej samej etykiecie, której znalezisko nie rozstrzyga.</p><ul class="plain">${d.results.map(f=>`<li>${findingBadges(f)} ${fbadge('link',f.link,linkLabels[f.link])} ${link('finding',{id:f.id},fref(f)+' · '+e(f.title),'text')}${f.link_via?' <span class="minor">'+e(viaLabels[f.link_via]||f.link_via)+'</span>':''}${sameLabel(f)}</li>`).join('')}</ul>${d.total>d.results.length?link('findings',{unit:uid(u)},'Wszystkie →','text'):''}</details>`
}
// ---------------------------------------------------------------- D02 views
const outlines=new Map()
function outline(eli){
 if(!outlines.has(eli))outlines.set(eli,api('outline',{eli}).catch(err=>{outlines.delete(eli);throw err}))
 return outlines.get(eli)
}
const plDate=d=>d?e(String(d).slice(0,10).split('-').reverse().join('.')):'brak daty'
const sr=t=>`<span class="sr">${t}</span>`
function unitMeta(u){
 return `<p class="minor">${link('unit',{id:uid(u)},'Czytaj '+e(u.label),'text')} · stały identyfikator <code>${e(u.unit_id||u.id)}</code> · pozycja ${fmt(u.seq)} w akcie · PDF s. ${pages(u)}</p><p class="row">${vbadge(u.version,u.eli)}</p>${warnings(u)}`
}
// Column A shows its own words with deletions, column B with insertions. Markers are text, not colour only.
function diffSide(ops,side){
 return ops.map(o=>{
  const t=side==='a'?o.a:o.b
  if(o.op==='equal'||!t)return e(t)
  // Keep trailing spaces and line breaks outside the marker.
  const core=t.trimEnd(),rest=t.slice(core.length)
  return (side==='a'?`<del>${sr('[tylko w A: ')}${e(core)}${sr(']')}</del>`:`<ins>${sr('[tylko w B: ')}${e(core)}${sr(']')}</ins>`)+e(rest)
 }).join('')
}
async function compareView(p){
 if(!p.a)return pagehead('Porównanie','Porównaj dwie jednostki')+`<section class="panel content details"><p>Otwórz przepis i wybierz „Porównaj z…”. W akcie z powtórzonymi numerami spis treści i czytnik same proponują porównanie. Przykład: ${link('compare',{a:'DU/2010/857:art-38a',b:'DU/2010/857:art-38a:2'},'dwa art. 38a ustawy o sporcie','text')}.</p></section>`
 if(!p.b)return comparePicker(p)
 const d=await api('compare',{a:p.a,b:p.b})
 if(d.a.unit_id&&d.b.unit_id&&(p.a!==d.a.unit_id||p.b!==d.b.unit_id))history.replaceState(history.state,'',url('compare',{a:d.a.unit_id,b:d.b.unit_id}))
 const same=d.a.eli===d.b.eli
 let html=pagehead(same?dz(d.a.eli)+' · porównanie':'Porównanie',`${d.a.label} i ${d.b.label}`)
 if(same)html+=`<p class="minor">${link('act',{eli:d.a.eli},e(d.a.title),'text')}</p>`
 html+=`<p class="minor">Wspólne słowa: ${fmt(d.words.common)} z ${fmt(d.words.a)} w A i ${fmt(d.words.b)} w B · podobieństwo ${fmt(Math.round(d.similarity*100))}% · ${link('compare',{a:d.b.unit_id||p.b,b:d.a.unit_id||p.a},'Zamień strony','text')} · ${link('compare',{a:d.a.unit_id||p.a},'Wybierz inną jednostkę B','text')}</p>`
 html+=`<p class="minor legend"><del>przekreślone</del> – tylko w A · <ins>podkreślone</ins> – tylko w B · bez oznaczenia – w obu. ${e(d.note)}${d.truncated?' Porównano pierwsze 30 000 znaków.':''}</p>`
 html+=`<div class="row jumpto" aria-label="Kolumny">${['a','b'].map(s=>`<button type="button" class="outline" data-scroll="cmp-${s}">Kolumna ${s.toUpperCase()}</button>`).join('')}</div>`
 return html+`<div class="compare">${['a','b'].map(s=>{const u=d[s];return `<section class="panel content" aria-labelledby="cmp-${s}"><h2 id="cmp-${s}" tabindex="-1">${s.toUpperCase()} · ${e(u.label)}</h2>${same?'':`<p class="minor">${e(u.title)}</p>`}${unitMeta(u)}<div class="body diff">${diffSide(d.ops,s)}</div></section>`}).join('')}</div>`
}
async function comparePicker(p){
 const u=await api('unit',{id:p.a,offset:0})
 if(u.status==='removed')return tombstone(u)
 const o=await outline(u.eli),a=uid(u)
 const pick=(x,why)=>`<li>${link('compare',{a,b:x.unit_id||x.id},e(x.label)+' · s. '+pages(x),'outline')} <span class="minor">${why}</span></li>`
 const dupes=o.units.filter(x=>x.label===u.label&&x.id!==u.id),near=o.units.filter(x=>Math.abs(x.seq-u.seq)===1)
 return pagehead(dz(u.eli),`Porównaj ${u.label} z…`)+`<p class="minor">A: ${link('unit',{id:a},e(u.label),'text')} · ${e(u.title)}</p><section class="panel content details">${dupes.length||near.length?`<h2>Propozycje</h2><ul class="picks">${dupes.map(x=>pick(x,'ten sam numer')).join('')}${near.map(x=>pick(x,x.seq<u.seq?'poprzednia jednostka':'następna jednostka')).join('')}</ul>`:''}<h2>Inna jednostka</h2>${jumpForm(u.eli,a)}<p class="minor">Możesz też wpisać stały identyfikator jednostki z innego aktu, np. DU/1974/141:art-52.</p></section>`
}
// ------------------------------------------------ kalkulator sumy limitów
let limitState=[]
const checkText={years:c=>`Okres ${c.period.join('–')} z kwoty łącznej: ${c.missing.length?'brak pozycji dla roku '+c.missing.join(', '):''}${c.missing.length&&c.outside.length?'; ':''}${c.outside.length?'pozycje poza okresem: '+c.outside.join(', '):''}.`,parts:c=>`Rok ${e(c.year)}: suma części „w tym” ${Lex.zl(c.parts_sum)} wobec ${Lex.zl(c.row)} (różnica ${Lex.zl(c.difference)}).`}
function marked(body,spans){
 let out='',pos=0
 for(const s of spans.sort((x,y)=>x.start-y.start)){if(s.start<pos)continue;out+=e(body.slice(pos,s.start))+`<mark id="${s.id}" class="${s.cls}" tabindex="-1">${e(body.slice(s.start,s.end))}</mark>`;pos=s.end}
 return out+e(body.slice(pos))
}
function limitRows(n){
 const st=limitState[n]
 if(st.manual)return st.rows.map((r,i)=>{const g=Lex.amount(r.text);return `<tr><td><input data-edit="year" data-n="${n}" data-i="${i}" value="${e(r.year)}" aria-label="Rok, pozycja ${i+1}" inputmode="numeric"></td><td><input data-edit="text" data-n="${n}" data-i="${i}" value="${e(r.text)}" aria-label="Kwota, pozycja ${i+1}"${g===null?' aria-invalid="true"':''}></td><td class="num"><span data-out>${g===null?'<span class="minor">nie odczytano</span>':Lex.zl(g)}</span> <button type="button" class="outline small" data-remove="${i}" data-n="${n}" aria-label="Usuń pozycję ${i+1}">×</button></td></tr>`}).join('')
 return st.rows.map((r,i)=>`${r.subtotal?`<tr class="sub"><th scope="row" colspan="2">Suma listy ${r.subtotal.index+1} (${r.subtotal.years.join('–')})</th><td class="num">${Lex.zl(r.subtotal.sum)}</td></tr>`:''}<tr><th scope="row">${e(r.year)}</th><td><button type="button" class="linkish quote" data-mark="m${n}-${i}" aria-label="Pokaż w tekście: ${e(r.text)}"><q>${e(r.text)}</q></button>${r.parts?`<br><span class="minor">w tym ${r.parts.length} części, razem ${Lex.zl(r.parts_sum)}${r.parts_match?' – zgodne z kwotą roku':' – <b>różnica do sprawdzenia</b>'}</span>`:''}</td><td class="num">${Lex.zl(r.grosze)}</td></tr>`).join('')
}
function limitSum(n){
 const st=limitState[n]
 return st.manual?st.rows.reduce((s,r)=>s+(Lex.amount(r.text)??0),0):st.sum
}
function limitFoot(n){
 const st=limitState[n],sum=limitSum(n),bad=st.manual&&st.rows.some(r=>Lex.amount(r.text)===null)
 let h=`<tr class="total"><th scope="row" colspan="2">Suma pozycji${st.manual?' (wpisanych ręcznie)':''}${bad?' – pominięto kwoty nieodczytane':''}</th><td class="num">${Lex.zl(sum)}</td></tr>`
 for(const s of st.stated){const diff=sum-s.grosze
  h+=`<tr><th scope="row">Kwota łączna w tekście${s.years?' ('+s.years.join('–')+')':''}</th><td><button type="button" class="linkish quote" data-mark="${e(s.mark)}" aria-label="Pokaż w tekście: ${e(s.text.replace(/\s+/g,' '))}"><q>${e(s.text.replace(/\s+/g,' '))}</q></button></td><td class="num">${Lex.zl(s.grosze)}</td></tr><tr class="${diff?'diffrow':''}"><th scope="row" colspan="2">Różnica: suma pozycji − kwota łączna · ${diff?'<b>do sprawdzenia</b>':'zgodne'}</th><td class="num"><b>${Lex.zl(diff)}</b></td></tr>`}
 return h
}
function limitPanel(d,n,manualRows=null){
 const u=d.unit,src=(u.source||'').endsWith('-U.pdf')?'tekstu jednolitego (PDF U w ELI)':'pierwotnej publikacji aktu'
 const rows=[],spans=[]
 d.rows.forEach((r,i)=>{rows.push({...r,text:r.amount_text,subtotal:d.lists.length>1&&i&&r.list!==d.rows[i-1].list?d.lists[d.rows[i-1].list]:null});spans.push({start:r.start,end:r.end,id:`m${n}-${i}`,cls:'row'})})
 const stated=d.stated.map((s,i)=>({...s,mark:`s${n}-${i}`}))
 stated.forEach(s=>spans.push({start:s.start,end:s.end,id:s.mark,cls:'stated'}))
 limitState[n]={d,rows,stated,sum:d.sum,manual:Boolean(manualRows)||!d.rows.length,lists:d.lists}
 if(limitState[n].manual)limitState[n].rows=manualRows||[{year:'',text:''}]
 const lastList=d.lists.length>1?`<tr class="sub"><th scope="row" colspan="2">Suma listy ${d.lists.length} (${d.lists.at(-1).years.join('–')})</th><td class="num">${Lex.zl(d.lists.at(-1).sum)}</td></tr>`:''
 const outcome={parsed:`Odczytano ${d.rows.length} pozycji${d.lists.length>1?' w '+d.lists.length+' listach':''}. Pewność odczytu: ${{high:'wysoka',medium:'średnia',low:'niska'}[d.confidence]}.`,stated_only:'Tekst podaje kwotę łączną, ale nie odczytano kwot rocznych. Wpisz pozycje ręcznie.',no_pattern:'Nie znaleziono kwot przypisanych do lat. Możesz wpisać pozycje ręcznie.'}[d.outcome]
 const checks=d.checks.filter(c=>c.kind!=='total').map(c=>`<li>${checkText[c.kind](c)}</li>`).join('')
 const fnd=d.findings.length?`<h3>Znaleziska przy tej jednostce</h3><ul class="plain">${d.findings.map(f=>`<li>${findingBadges(f)} ${link('finding',{id:f.id},fref(f)+' · '+e(f.title),'text')}<p class="caveat">Zastrzeżenie: ${e(f.caveats[0])}</p></li>`).join('')}</ul>`:''
 return `<section class="panel content limits" aria-labelledby="lim-${n}"><h2 id="lim-${n}">${e(u.label)} · ${dz(u.eli)}</h2><p class="minor">${link('act',{eli:u.eli},e(u.title),'text')}</p>${unitMeta(u)}<p class="notice">Kwoty pochodzą z lokalnego ${src}. Późniejsze nowelizacje mogły je zmienić. Sprawdź brzmienie w ELI.</p><p>${e(outcome)}</p>
 <div class="tablewrap"><table class="ltable" data-n="${n}"><caption>Kwoty według lat${limitState[n].manual?' – wpisywane ręcznie':''}</caption><thead><tr><th scope="col">Rok</th><th scope="col">W tekście</th><th scope="col" class="num">Kwota</th></tr></thead><tbody>${limitRows(n)}${limitState[n].manual?'':lastList}</tbody><tfoot>${limitFoot(n)}</tfoot></table></div>
 <div class="row">${limitState[n].manual?`<button type="button" class="outline" data-add="${n}">Dodaj pozycję</button>`:''}<button type="button" class="outline" data-manual="${n}">${limitState[n].manual?'Pozycje odczytane z tekstu':'Edytuj pozycje ręcznie'}</button></div>
 ${checks?`<h3>Do sprawdzenia</h3><ul>${checks}</ul>`:''}${fnd}
 <details class="source-text"${d.rows.length?'':' open'}><summary>Tekst jednostki z zaznaczonymi kwotami</summary><div class="body">${marked(d.body,spans)}</div></details></section>`
}
function combined(all){
 const years={}
 all.forEach((d,n)=>d.rows.forEach(r=>{(years[r.year]??=[0,0])[n]+=r.grosze}))
 const keys=Object.keys(years).sort()
 if(!keys.length)return `<section class="panel content"><h2>Zestawienie obu jednostek</h2><p>W żadnej z jednostek nie odczytano kwot przypisanych do lat, więc nie ma czego sumować. Oba przepisy można porównać słowo po słowie: ${link('compare',{a:all[0].unit.unit_id||all[0].unit.id,b:all[1].unit.unit_id||all[1].unit.id},'porównanie →','text')}</p></section>`
 const sums=[0,1].map(n=>all[n].sum)
 return `<section class="panel content"><h2>Zestawienie obu jednostek</h2><div class="tablewrap"><table class="ltable"><caption>Kwoty odczytane z tekstu, według lat</caption><thead><tr><th scope="col">Rok</th><th scope="col" class="num">A · ${e(all[0].unit.label)}</th><th scope="col" class="num">B · ${e(all[1].unit.label)}</th><th scope="col" class="num">A + B</th></tr></thead><tbody>${keys.map(y=>`<tr><th scope="row">${e(y)}</th>${years[y].map(g=>`<td class="num">${Lex.zl(g)}</td>`).join('')}<td class="num">${Lex.zl(years[y][0]+years[y][1])}</td></tr>`).join('')}</tbody><tfoot><tr class="total"><th scope="row">Razem</th>${sums.map(g=>`<td class="num">${Lex.zl(g)}</td>`).join('')}<td class="num">${Lex.zl(sums[0]+sums[1])}</td></tr></tfoot></table></div></section>`
}
async function limitsView(p){
 if(!p.id){
  const f=info.findings?.available?await api('findings',{q:'limit wydatków'}).catch(()=>null):null
  return pagehead('Kalkulator','Suma limitów wydatków')+`<section class="panel content details"><p>Ustawy często określają maksymalny limit wydatków na każdy rok („w 2024 r. – 1,2 mln zł”) i kwotę łączną na cały okres. Kalkulator odczytuje te kwoty z tekstu jednostki, sumuje je i porównuje z kwotą łączną. Różnica jest sygnałem do sprawdzenia, nie stwierdzeniem wady: limity bywają pułapami, a lokalny tekst może poprzedzać nowelizacje.</p><p>Otwórz przepis z limitem wydatków i wybierz „Kalkulator sumy limitów”.</p>${f?.results.length?`<h2>Znaleziska o limitach wydatków</h2><ul class="plain">${f.results.map(x=>`<li>${findingBadges(x)} ${x.unit_id?link('limits',{id:x.unit_id},e(x.title),'text'):e(x.title)}</li>`).join('')}</ul>`:''}</section>`
 }
 const ids=[p.id,p.b].filter(Boolean),all=await Promise.all(ids.map(id=>api('limits',{id})))
 const canon=all.map((d,i)=>d.unit.unit_id||ids[i])
 if(canon.some((c,i)=>c!==ids[i]))history.replaceState(history.state,'',url('limits',{id:canon[0],b:canon[1]}))
 limitState=[]
 let html=pagehead('Kalkulator sumy limitów',all.map(d=>d.unit.label+' · '+dz(d.unit.eli).replace(/&amp;/g,'&')).join(' i '))
 html+=`<p class="minor">${e(all[0].note)} Kwoty liczone dokładnie, w groszach.</p><p class="limits-head">${all.length<2?'<button type="button" class="linkish" data-addunit>Dodaj drugą jednostkę do zestawienia</button>':link('limits',{id:canon[0]},'Pokaż tylko pierwszą','text')}</p>`
 if(all.length<2)html+=`<form class="pickunit" data-a="${e(canon[0])}" aria-label="Druga jednostka do zestawienia" hidden><label class="field wide"><span>Stały identyfikator drugiej jednostki</span><input name="b" placeholder="np. DU/2022/202:art-20" spellcheck="false"></label><button class="outline">Zestaw</button></form>`
 html+=all.map((d,n)=>limitPanel(d,n)).join('')
 if(all.length>1)html+=combined(all)
 return html
}
function rerenderLimits(n){
 const t=root.querySelector(`.ltable[data-n="${n}"]`)
 if(!t)return
 t.tBodies[0].innerHTML=limitRows(n)
 t.tFoot.innerHTML=limitFoot(n)
}
// ------------------------------------------------------------- oś zmian
const evLabels={publication:'Ogłoszenie aktu',in_force:'Wejście w życie',amendment:'Akt zmieniający',notice:'Tekst jednolity',repeal:'Uchylenie',correction:'Sprostowanie',ruling:'Orzeczenie TK',finding:'Znalezisko'}
let tlState=null
function evItem(ev){
 const t=tlState.t
 let what
 if(ev.type==='finding')what=link('finding',{id:ev.id},(ev.source_ref||ev.series?e(ev.source_ref||ev.series)+' · ':'')+e(ev.title),'text')+(ev.what?` <span class="minor">(${e(ev.what)})</span>`:'')
 else if(ev.type==='in_force'||(ev.type==='repeal'&&!ev.eli))what=e(ev.title)+' '+ext(ev.url,'ELI')
 else if(ev.type==='publication')what=`${dz(ev.eli)} · ${e(ev.title)} ${ext(ev.url,'ELI')}`
 else what=(ev.local?link('act',{eli:ev.eli},dz(ev.eli),'text'):dz(ev.eli))+(ev.title?' · '+e(ev.title):'')+' '+ext(ev.url,'ELI')+(ev.type==='notice'&&ev.latest&&info.notices?.available?' · '+link('notice',{eli:t.eli},'czytaj lokalnie','text'):'')
 const meta=[ev.signed&&ev.type!=='in_force'?'z dnia '+plDate(ev.signed):'',ev.effective?'w życie wg ELI '+plDate(ev.effective):'',ev.art?'przepis: '+e(ev.art):'',ev.class?e(versionClasses[ev.class]||ev.class):'',ev.type==='amendment'&&ev.vs_notice==='after'?'<b>ogłoszony po najnowszym tekście jednolitym</b>':ev.vs_notice==='before'&&!ev.class?'ogłoszony przed najnowszym tekstem jednolitym':'',ev.latest?'<b>najnowsze obwieszczenie</b>':''].filter(Boolean).join(' · ')
 return `<li class="ev" data-type="${e(ev.type)}"${ev.latest?' data-latest':''}>${ev.date?`<time datetime="${e(ev.date)}">${plDate(ev.date)}</time>`:'<span class="minor">data ogłoszenia nieznana</span>'}<span class="badge" data-ev="${e(ev.type)}">${e(evLabels[ev.type]||ev.type)}</span><span class="what">${what}${meta?`<br><span class="minor">${meta}</span>`:''}</span></li>`
}
function fillYear(det){
 const list=det.querySelector('ol.events')
 if(!list||list.childElementCount||!tlState)return
 list.innerHTML=(tlState.byYear[det.dataset.year]||[]).map(evItem).join('')
}
async function timelineView(p){
 const t=await api('timeline',{eli:p.eli}),byYear={}
 for(const ev of t.events)(byYear[ev.date.slice(0,4)]??=[]).push(ev)
 tlState={t,byYear}
 const years=Object.keys(byYear).sort().reverse(),openAll=t.events.length<=40
 const c=t.counts,parts=[[c.amendment,'aktów zmieniających'],[c.notice,'obwieszczeń'],[c.repeal,'uchyleń'],[c.ruling,'orzeczeń TK'],[c.correction,'sprostowań'],[c.finding,'znalezisk z datą']].filter(([n])=>n).map(([n,l])=>fmt(n)+' '+l).join(', ')
 const after=t.events.filter(ev=>ev.vs_notice==='after').length
 let html=pagehead(dz(t.eli),t.title)+tabs(t.eli,'timeline')
 html+=`<p class="minor">Z lokalnych metadanych ELI: ${parts||'brak zdarzeń poza ogłoszeniem'}. Lokalny tekst: ${t.badge?.text==='consolidated'?'tekst jednolity z PDF w ELI':'pierwotna publikacja'}. ${vbadge(t.badge,t.eli)}</p>`
 if(t.version)html+=`<div class="notice version" data-category="${e(t.version.category)}"><b>Wersja tekstu: ${e(versionLabels[t.version.category]||t.version.category)}</b><p>${e(t.version.explanation)}</p></div>`
 if(t.latest_notice)html+=`<p class="notice">Najnowszy tekst jednolity: ${dz(t.latest_notice)} · ogłoszono ${plDate(t.notice_published)} · z dnia ${plDate(t.notice_signed)}. ${after?`ELI wymienia ${fmt(after)} ${after===1?'akt zmieniający ogłoszony':'aktów zmieniających ogłoszonych'} później – oznaczone niżej.`:'ELI nie wymienia aktów zmieniających ogłoszonych później.'}</p>`
 html+=`<p class="minor">${e(t.note)} Od najnowszych lat. ${openAll?'':'Rozwinięto trzy ostatnie lata.'}</p><div class="row"><button type="button" class="outline" data-tl="open">Rozwiń wszystkie lata</button><button type="button" class="outline" data-tl="close">Zwiń wszystkie</button></div>`
 html+=`<ol class="years">${years.map((y,i)=>{const evs=byYear[y],k={};evs.forEach(ev=>k[ev.type]=(k[ev.type]||0)+1);return `<li><details data-year="${e(y)}"${openAll||i<3?' open':''}><summary><span class="year">${e(y)}</span> <span class="minor">${Object.entries(k).map(([x,n])=>e(evLabels[x])+(n>1?' ×'+n:'')).join(', ')}</span></summary><ol class="events"></ol></details></li>`}).join('')}</ol>`
 if(t.undated.length)html+=`<section class="undated"><h2>Bez daty ogłoszenia (${fmt(t.undated.length)})</h2><p class="minor">ELI nie podaje daty ogłoszenia tych pozycji. Nie ustalamy jej sami.</p><ol class="events">${t.undated.map(evItem).join('')}</ol></section>`
 if(t.findings_without_date.length)html+=`<section class="undated"><h2>Znaleziska bez daty zdarzenia (${fmt(t.findings_without_date.length)})</h2><ul class="plain">${t.findings_without_date.map(f=>`<li>${fbadge('type',f.verification_type,info.findings?.types?.[f.verification_type])} ${link('finding',{id:f.id},fref(f)+' · '+e(f.title),'text')}</li>`).join('')}</ul></section>`
 return html
}
// D03: one act and its nearest ELI neighbours (tools/graph.py). The SVG is drawn
// with createElementNS + textContent; the list below carries the same data.
const GCOLORS=['#006b61','#a14a1c','#4b5fb0','#8a3f87','#2f7d32','#9a6b00','#b0304a','#3d6f8f','#6b5b3e','#5a6b00','#7a4fa0','#00708a','#8c3b3b','#476b4a','#5c5c8a','#866100']
const DIRS={both:'Oba kierunki',in:'Przychodzące ←',out:'Wychodzące →'}
let graphState=null
const shortTitle=t=>String(t||'').replace(/\s+z dnia \d{1,2} \S+ \d{4} r\.\s*/,' ').trim()
const cut=(t,n)=>t.length>n?t.slice(0,n-1).trimEnd()+'…':t
async function graphView(p){
 const direction=['in','out','both'].includes(p.direction)?p.direction:'both'
 const g=await api('graph',{eli:p.eli,...(p.relation?{relation:p.relation}:{}),direction})
 const rels=Object.keys(g.counts),color=Object.fromEntries(rels.map((r,i)=>[r,GCOLORS[i%GCOLORS.length]]))
 // CSP forbids inline styles: the HTML swatch takes a class, the SVG a presentation attribute.
 const sw=r=>`<span class="swatch sw${rels.indexOf(r)%GCOLORS.length}" aria-hidden="true"></span>`
 const byEli=Object.fromEntries(g.nodes.map(n=>[n.eli,n]))
 graphState={g,color,byEli}
 const dirCount=c=>direction==='both'?c.in+c.out:c[direction]
 const all=Object.values(g.counts).reduce((s,c)=>s+dirCount(c),0)
 let html=pagehead(dz(g.eli),g.centre.title||g.eli)+tabs(g.eli,'graph')
 html+=`<p class="minor">${e(g.note)}</p>`
 html+='<nav class="tabrow scroller" aria-label="Kierunek">'+Object.entries(DIRS).map(([k,v])=>link('graph',{eli:g.eli,relation:p.relation,direction:k==='both'?'':k},e(v),'tab '+(k===direction?'active':''))).join('')+'</nav>'
 html+='<nav class="tabrow scroller" aria-label="Typ relacji">'+link('graph',{eli:g.eli,direction:direction==='both'?'':direction},'Wszystkie relacje · '+fmt(all),'tab '+(!p.relation?'active':''))+rels.filter(r=>dirCount(g.counts[r])).map(r=>link('graph',{eli:g.eli,relation:r,direction:direction==='both'?'':direction},`${sw(r)}${e(r)} · ${fmt(dirCount(g.counts[r]))}`,'tab '+(r===p.relation?'active':''))).join('')+'</nav>'
 if(g.truncated)html+=`<p class="notice">Pokazano ${fmt(g.shown)} z ${fmt(g.total)} powiązań (po kilka najnowszych z każdego typu). Zawęź typem relacji lub kierunkiem, aby zobaczyć więcej.</p>`
 if(!g.total){html+='<p class="empty muted">Brak powiązań ELI dla tego aktu'+(p.relation||direction!=='both'?' przy tych filtrach':'')+'.</p>';graphState=null;return html}
 html+='<div class="graphview"><div class="graphbox" id="graphbox"><p class="minor graphhint">Graf: strzałka biegnie od aktu, którego rekord ELI wymienia relację, do aktu wskazanego. Kliknij węzeł albo naciśnij Enter, aby go wyśrodkować.</p></div><div class="gdetail panel" id="gdetail" aria-live="polite"><span class="minor">Wskaż węzeł, aby zobaczyć tytuł i linki.</span></div>'
 html+='<section class="glist" aria-label="Lista powiązań"><h2>Lista powiązań</h2>'
 for(const dir of ['in','out']){
  for(const r of rels){
   const es=g.edges.filter(x=>x.direction===dir&&x.relation===r)
   if(!es.length)continue
   const n=g.counts[r][dir]
   html+=`<h3>${sw(r)}${dir==='in'?'← przychodzące':'→ wychodzące'} · ${e(r)} <span class="minor">(${es.length<n?'pokazano '+fmt(es.length)+' z '+fmt(n):fmt(n)})</span></h3><ol class="refs">`
   for(const x of es){
    const o=byEli[dir==='in'?x.source:x.target]
    html+=`<li><b>${e(o.title||'Akt bez tytułu w ELI')}</b><br><span class="minor">${dz(o.eli)}${o.published?' · ogłoszono '+e(o.published):''}${x.date?' · data zdarzenia w ELI '+e(x.date):''}</span><br>${link('graph',{eli:o.eli,direction:direction==='both'?'':direction},'Wyśrodkuj graf','text')} · ${o.local?link('act',{eli:o.eli},'Otwórz akt','text'):'<span class="minor">Brak tekstu lokalnie</span>'} · ${source(o.eli)}</li>`
   }
   html+='</ol>'
  }
 }
 return html+'</section></div>'
}
const SVGNS='http://www.w3.org/2000/svg'
function svgEl(tag,attrs={},text){
 const el=document.createElementNS(SVGNS,tag)
 for(const [k,v] of Object.entries(attrs))el.setAttribute(k,v)
 if(text!==undefined)el.textContent=text
 return el
}
function gdetail(n){
 const box=document.getElementById('gdetail')
 if(!box)return
 box.innerHTML=`<b>${e(n.title||'Akt bez tytułu w ELI')}</b><br><span class="minor">${dz(n.eli)}${n.type?' · '+e(n.type):''}${n.published?' · ogłoszono '+e(n.published):''}</span><br>${link('graph',{eli:n.eli},'Wyśrodkuj graf','text')} · ${n.local?link('act',{eli:n.eli},'Otwórz akt','text'):'<span class="minor">Brak tekstu lokalnie</span>'} · ${source(n.eli)}`
}
function drawGraph({g,color,byEli}){
 const box=document.getElementById('graphbox')
 if(!box)return
 const W=1000,BW=340,BH=44,GAP=8,HEAD=26,PAD=16,cols={in:PAD,out:W-PAD-BW},direction=g.direction
 const groups={in:[],out:[]}
 for(const x of g.edges){const list=groups[x.direction];let grp=list.find(k=>k.rel===x.relation);if(!grp)list.push(grp={rel:x.relation,items:[]});grp.items.push(x)}
 const place={},heights={}
 for(const dir of ['in','out']){
  let y=PAD
  for(const grp of groups[dir]){grp.y=y;y+=HEAD;for(const x of grp.items){place[dir+'|'+x.relation+'|'+x.source+'|'+x.target]=y;y+=BH+GAP}y+=10}
  heights[dir]=y
 }
 const H=Math.max(heights.in,heights.out,BH+2*PAD+40),cx=W/2,cy=H/2,CW=250,CH=64
 const svg=svgEl('svg',{viewBox:`0 0 ${W} ${H}`,width:W,height:H,class:'graph',role:'group','aria-label':`Graf powiązań ELI: ${g.centre.title||g.eli}, ${g.shown} powiązań. Ta sama treść jest w liście poniżej.`})
 const defs=svgEl('defs')
 Object.entries(color).forEach(([r,c],i)=>{const m=svgEl('marker',{id:'gm'+i,viewBox:'0 0 10 10',refX:'10',refY:'5',markerWidth:'8',markerHeight:'8',orient:'auto-start-reverse'});m.append(svgEl('path',{d:'M0 0L10 5L0 10z',fill:c}));defs.append(m)})
 svg.append(defs)
 const midx=Object.keys(color)
 const edges=svgEl('g',{'aria-hidden':'true'}),nodes=svgEl('g')
 for(const dir of ['in','out']){
  for(const grp of groups[dir]){
   const c=color[grp.rel],x0=cols[dir]
   const head=svgEl('text',{x:dir==='in'?x0:x0+BW,y:grp.y+17,'text-anchor':dir==='in'?'start':'end',class:'ghead',fill:c},(dir==='in'?'← ':'')+cut(grp.rel,34)+(dir==='out'?' →':'')+` (${grp.items.length}${grp.items.length<g.counts[grp.rel][dir]?' z '+g.counts[grp.rel][dir]:''})`)
   edges.append(head)
   for(const x of grp.items){
    const y=place[dir+'|'+x.relation+'|'+x.source+'|'+x.target],o=byEli[dir==='in'?x.source:x.target],my=y+BH/2
    // in: neighbour → centre (arrow at centre); out: centre → neighbour.
    const a=dir==='in'?[x0+BW,my]:[cx+CW/2,cy],b=dir==='in'?[cx-CW/2,cy]:[x0,my],k=(b[0]-a[0])/2
    edges.append(svgEl('path',{d:`M${a[0]} ${a[1]}C${a[0]+k} ${a[1]} ${b[0]-k} ${b[1]} ${b[0]} ${b[1]}`,fill:'none',stroke:c,'stroke-width':'1.4',opacity:'.75','marker-end':`url(#gm${midx.indexOf(x.relation)})`}))
    const label=(dir==='in'?'Przychodzące, ':'Wychodzące, ')+x.relation+': '+(o.title||o.eli)+', '+o.eli+'. Enter wyśrodkowuje graf.'
    const node=svgEl('a',{href:url('graph',{eli:o.eli,direction:direction==='both'?'':direction}),class:'gnode','aria-label':label})
    node.append(svgEl('title',{},(o.title||o.eli)+' ('+o.eli+') · '+x.relation))
    node.append(svgEl('rect',{x:x0,y,width:BW,height:BH,rx:7,stroke:c}))
    node.append(svgEl('rect',{x:dir==='in'?x0:x0+BW-5,y,width:5,height:BH,fill:c,class:'gbar'}))
    node.append(svgEl('text',{x:x0+12,y:y+17,class:'gtitle'},cut(shortTitle(o.title)||'Akt bez tytułu w ELI',46)))
    node.append(svgEl('text',{x:x0+12,y:y+34,class:'gmeta'},o.eli+(o.year?' · '+o.year:'')+(o.local?' · tekst lokalnie':'')))
    const show=()=>gdetail(o)
    node.addEventListener('focus',show);node.addEventListener('mouseenter',show)
    nodes.append(node)
   }
  }
 }
 const centre=svgEl('g',{class:'gcentre'})
 centre.append(svgEl('title',{},(g.centre.title||g.eli)+' ('+g.eli+')'))
 centre.append(svgEl('rect',{x:cx-CW/2,y:cy-CH/2,width:CW,height:CH,rx:10}))
 const words=shortTitle(g.centre.title)||g.eli
 centre.append(svgEl('text',{x:cx,y:cy-6,'text-anchor':'middle',class:'gctitle'},cut(words,32)))
 centre.append(svgEl('text',{x:cx,y:cy+15,'text-anchor':'middle',class:'gcmeta'},g.eli+(g.centre.year?' · '+g.centre.year:'')))
 svg.append(edges,centre,nodes)
 box.append(svg)
}
// Views with a "Kopiuj link" control next to their heading.
const SHARE=new Set(['act','unit','links','graph','timeline','compare','limits','finding','findings','judgment','notice'])
const SECTION={find:'home',act:'acts',unit:'acts',links:'acts',graph:'acts',notice:'acts',notices:'acts',timeline:'acts',compare:'acts',limits:'acts',judgment:'judgments',finding:'findings'}
let restoreFocus=null,firstView=true
const motion=()=>matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'
// After a view change focus goes to its heading (or back to the control that changed it).
function focusView(){
 // The first page load keeps the browser's own focus start (skip link first).
 if(firstView){firstView=false;return}
 if(restoreFocus){const el=root.querySelector(restoreFocus);restoreFocus=null;if(el){el.focus({preventScroll:true});return}}
 const h=root.querySelector('h1')||root.querySelector('h2')
 if(h){h.tabIndex=-1;h.focus({preventScroll:true})}
}
async function render(){
 const n=++version,{name:key,params:p}=Lex.parse(location.hash),section=SECTION[key]||key
 document.querySelectorAll('header nav a').forEach(a=>{const on=a.hash.slice(1)===section;a.classList.toggle('active',on);if(on)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current')})
 try{
  const views={home,coverage,act:contents,unit:reader,links,judgment,notice,findings:findingsView,finding:findingView,compare:compareView,limits:limitsView,timeline:timelineView,graph:graphView}
  let html=['find','acts','judgments','notices'].includes(key)?await results(key,p):await (Object.hasOwn(views,key)?views[key]:home)(p)
  if(n!==version)return
  root.innerHTML=html
  const head=root.querySelector('.pagehead')
  if(head&&SHARE.has(key))head.insertAdjacentHTML('beforeend',share())
  root.querySelectorAll('details[data-year][open]').forEach(fillYear)
  if(key==='graph'&&graphState)drawGraph(graphState)
  window.scrollTo(0,0)
  focusView()
 }catch(err){if(n===version){root.innerHTML='<p class="notice">'+e(err.message)+'</p><a href="#home">Wróć do wyszukiwania</a>';focusView()}}
}
function applyFilters(form,focus){
 const params=Object.fromEntries([...new FormData(form)].map(([k,v])=>[k,String(v).trim()]).filter(([,v])=>v))
 restoreFocus=focus||null
 location.hash=url(form.dataset.route||'findings',params)
}
const unitLike=v=>/[:/]/.test(v)||/^[0-9a-f]{64}$/.test(v)
function showSuggest(form,list,msg,focus){
 const a=form.dataset.a,ul=form.querySelector('.suggest')
 const target=x=>a?url('compare',{a,b:uid(x)}):url('unit',{id:uid(x)})
 ul.innerHTML=(msg?`<li class="minor">${e(msg)}</li>`:'')+list.slice(0,8).map(x=>`<li><a href="${e(target(x))}">${e(x.label)} <span class="minor">s. ${pages(x)}${x.duplicate?' · powtórzony numer':''}</span></a></li>`).join('')+(list.length>8?`<li class="minor">i ${fmt(list.length-8)} więcej – wpisz dokładniej</li>`:'')
 if(focus)ul.querySelector('a')?.focus()
}
async function jumpSubmit(form){
 const v=form.elements.n.value.trim(),a=form.dataset.a
 if(!v)return
 if(a&&unitLike(v)){location.hash=url('compare',{a,b:v});return}
 const o=await outline(form.dataset.eli),{exact,prefix}=Lex.jump(v,o.units)
 if(exact.length===1){location.hash=a?url('compare',{a,b:uid(exact[0])}):url('unit',{id:uid(exact[0])});return}
 showSuggest(form,exact.length?exact:prefix,exact.length>1?`${exact.length} jednostki o tym numerze – wybierz:`:prefix.length?'Brak dokładnego numeru. Podobne:':'Nie znaleziono tego numeru w akcie.',true)
}
let typing=null
document.addEventListener('input',ev=>{
 const t=ev.target
 if(t.matches('.jump input')){
  clearTimeout(typing)
  typing=setTimeout(async()=>{
   const v=t.value.trim(),form=t.form
   if(!v||(form.dataset.a&&unitLike(v))){form.querySelector('.suggest').innerHTML='';return}
   const o=await outline(form.dataset.eli).catch(()=>null)
   if(!o||t.value.trim()!==v)return
   const {exact,prefix}=Lex.jump(v,o.units)
   showSuggest(form,[...exact,...prefix],exact.length||prefix.length?'':'Brak takiego numeru w tym akcie.',false)
  },120)
 }else if(t.dataset.edit){
  const n=+t.dataset.n,i=+t.dataset.i,st=limitState[n]
  st.rows[i][t.dataset.edit]=t.value
  if(t.dataset.edit==='text'){
   const g=Lex.amount(t.value)
   if(g===null)t.setAttribute('aria-invalid','true');else t.removeAttribute('aria-invalid')
   t.closest('tr').querySelector('[data-out]').innerHTML=g===null?'<span class="minor">nie odczytano</span>':Lex.zl(g)
  }
  root.querySelector(`.ltable[data-n="${n}"]`).tFoot.innerHTML=limitFoot(n)
 }
})
document.addEventListener('submit',ev=>{
 ev.preventDefault()
 const form=ev.target
 if(form.matches('.jump'))return jumpSubmit(form)
 if(form.matches('.filters'))return applyFilters(form)
 if(form.matches('.pickunit')){const b=form.elements.b.value.trim();if(b)location.hash=url('limits',{id:form.dataset.a,b});return}
 const q=form.querySelector('input').value.trim()
 if(q)location.hash=url(form.dataset.scope,{q,mode:form.dataset.mode})
})
document.addEventListener('change',ev=>{
 if(ev.target.matches('[data-filter]'))applyFilters(ev.target.form,`[name="${ev.target.name}"]`)
})
document.addEventListener('toggle',ev=>{if(ev.target.matches?.('details[data-year]')&&ev.target.open)fillYear(ev.target)},true)
document.addEventListener('click',ev=>{
 const b=ev.target.closest('button,a.skip')
 if(!b)return
 const d=b.dataset
 if(d.copy!==undefined)copyLink(b)
 else if(b.matches('a.skip')){ev.preventDefault();firstView=false;focusView()}
 else if(d.scroll){const h=document.getElementById(d.scroll);h?.scrollIntoView({behavior:motion()});h?.focus({preventScroll:true})}
 else if(d.mark){const m=document.getElementById(d.mark);if(m){m.closest('details').open=true;m.scrollIntoView({block:'center',behavior:motion()});m.focus({preventScroll:true})}}
 else if(d.manual!==undefined){
  const n=+d.manual,st=limitState[n],sec=b.closest('section')
  sec.outerHTML=limitPanel(st.d,n,st.manual?null:st.rows.map(r=>({year:r.year,text:r.text})))
  root.querySelector(`[data-manual="${n}"]`)?.focus()
 }else if(d.add!==undefined){
  const n=+d.add;limitState[n].rows.push({year:'',text:''});rerenderLimits(n)
  root.querySelector(`.ltable[data-n="${n}"] tbody tr:last-child input`)?.focus()
 }else if(d.remove!==undefined){
  const n=+d.n;limitState[n].rows.splice(+d.remove,1);rerenderLimits(n)
  root.querySelector(`[data-add="${n}"]`)?.focus()
 }else if(d.tl){root.querySelectorAll('details[data-year]').forEach(x=>{x.open=d.tl==='open';if(x.open)fillYear(x)})}
 else if(d.addunit!==undefined){const f=root.querySelector('.pickunit');if(f){f.hidden=false;f.querySelector('input').focus()}}
})
// Shortcuts never fire while typing in a field or with a modifier key.
document.addEventListener('keydown',ev=>{
 const t=ev.target
 if(t.matches?.('.jump input')){
  if(ev.key==='ArrowDown'){const a=t.form.querySelector('.suggest a');if(a){ev.preventDefault();a.focus()}}
  else if(ev.key==='Escape'){t.value='';t.form.querySelector('.suggest').innerHTML=''}
  return
 }
 if(t.matches?.('.suggest a')){
  const form=t.closest('form'),links=[...form.querySelectorAll('.suggest a')],i=links.indexOf(t)
  if(ev.key==='ArrowDown'){ev.preventDefault();links[Math.min(i+1,links.length-1)].focus()}
  else if(ev.key==='ArrowUp'){ev.preventDefault();(i?links[i-1]:form.querySelector('input')).focus()}
  else if(ev.key==='Escape'){form.querySelector('.suggest').innerHTML='';form.querySelector('input').focus()}
  return
 }
 if(ev.ctrlKey||ev.metaKey||ev.altKey||ev.isComposing||ev.defaultPrevented)return
 if(t.closest?.('input,textarea,select,[contenteditable]'))return
 const go=sel=>{const a=root.querySelector(sel);if(a){ev.preventDefault();a.click()}}
 if(ev.key==='/'){ev.preventDefault();const s=root.querySelector('.searchbar input');if(s)s.focus();else{restoreFocus='.searchbar input';location.hash='#home'}}
 else if(ev.key==='g'){const j=root.querySelector('.jump input');if(j){ev.preventDefault();j.focus()}}
 else if(ev.key==='j'||ev.key==='ArrowRight')go('[data-step=next]')
 else if(ev.key==='k'||ev.key==='ArrowLeft')go('[data-step=prev]')
})
api('info').then(x=>{info=x;window.addEventListener('hashchange',render);render()}).catch(()=>{root.textContent='Nie można otworzyć bazy.'})
