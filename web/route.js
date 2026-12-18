// Pure helpers of the web reader (WEB.md): hash routes, jump-to-number, amounts.
// No DOM access, so `node web/route.test.js` can test them. Loaded before app.js.
;(function(root){
 'use strict'
 // Parameter order in generated links: stable, readable, independent of call order.
 const KEYS=['q','mode','history','eli','relation','direction','id','a','b','label','series','type','status','unit','offset','rout','rin','raw']
 // Old or alternative route names that keep working.
 const ALIASES={search:'find',szukaj:'find',ustawa:'act',akt:'act',przepis:'unit',porownaj:'compare',limity:'limits',os:'timeline'}
 function build(name,params={}){
  const keys=Object.keys(params).filter(k=>params[k]!==undefined&&params[k]!==null&&params[k]!=='')
  keys.sort((x,y)=>{const a=KEYS.indexOf(x),b=KEYS.indexOf(y);return (a<0?99:a)-(b<0?99:b)||(x<y?-1:x>y?1:0)})
  const p=new URLSearchParams()
  for(const k of keys)p.set(k,String(params[k]))
  const s=p.toString()
  return '#'+name+(s?'?'+s:'')
 }
 function parse(hash){
  const h=String(hash||'').replace(/^#/,''),i=h.indexOf('?')
  const raw=(i<0?h:h.slice(0,i))||'home'
  const params=Object.fromEntries(new URLSearchParams(i<0?'':h.slice(i+1)))
  for(const k of Object.keys(params))if(params[k]==='')delete params[k]
  return {name:ALIASES[raw]||raw,params}
 }
 // Jump to a number: "38a", "art. 38a", "Art 38a", "§ 5", "par. 5", "118", "9h2" or "9h²".
 const SUP={'⁰':'0','¹':'1','²':'2','³':'3','⁴':'4','⁵':'5','⁶':'6','⁷':'7','⁸':'8','⁹':'9'}
 function labelKey(label){
  let s=String(label||'').toLowerCase().normalize('NFC').trim()
  let kind=''
  const m=s.match(/^(art(?:ykuł|ykul)?\.?|§|par(?:agraf)?\.?)\s*/)
  if(m){kind=m[1].startsWith('art')?'art':'par';s=s.slice(m[0].length)}
  s=s.replace(/[⁰¹²³⁴⁵⁶⁷⁸⁹]+/g,x=>'^'+[...x].map(c=>SUP[c]).join('')).replace(/[\s.]+/g,'')
  return {kind,num:s}
 }
 function jump(query,units){
  const q=labelKey(query)
  if(!q.num)return {exact:[],prefix:[]}
  const flat=n=>n.replace(/\^/g,'')
  const strict=[],loose=[],prefix=[]
  for(const u of units){
   const k=labelKey(u.label)
   if(q.kind&&k.kind&&q.kind!==k.kind)continue
   if(k.num===q.num)strict.push(u)
   else if(flat(k.num)===flat(q.num))loose.push(u)
   else if(k.num.startsWith(q.num)||flat(k.num).startsWith(flat(q.num)))prefix.push(u)
  }
  // "9h2" finds "Art. 9h²" only when no label is literally "9h2".
  return strict.length?{exact:strict,prefix:[...loose,...prefix]}:{exact:loose,prefix}
 }
 // Amounts typed by a reader: "1 200 000 zł", "1,2 mln", "24,91 mln zł", "500 tys.", "1.5 mld". Grosze or null.
 function amount(text){
  let s=String(text||'').toLowerCase().replace(/[   ]/g,' ').replace(/zł|złotych|pln/g,'').trim()
  const m=s.match(/^(-?[\d .,]+?)\s*(tys\.?|tysięcy|mln|milion\w*|mld|miliard\w*)?$/)
  if(!m)return null
  let num=m[1].replace(/ /g,'')
  if(/^-?\d{1,3}(\.\d{3})+(,\d+)?$/.test(num))num=num.replace(/\./g,'')
  num=num.replace(',','.')
  if(!/^-?\d+(\.\d+)?$/.test(num))return null
  const [w,f='']=num.replace('-','').split('.')
  const scale=!m[2]?0:m[2].startsWith('tys')?3:m[2].startsWith('mln')||m[2].startsWith('milion')?6:9
  const digits=(f+'0'.repeat(scale+2)).slice(0,scale+2)
  if(f.length>scale+2&&/[1-9]/.test(f.slice(scale+2)))return null
  const v=Number(BigInt(w+digits))
  if(!Number.isSafeInteger(v))return null
  return num.startsWith('-')?-v:v
 }
 function zl(grosze){
  const neg=grosze<0,g=Math.abs(grosze),whole=Math.floor(g/100),part=String(g%100).padStart(2,'0')
  return (neg?'−':'')+String(whole).replace(/\B(?=(\d{3})+(?!\d))/g,' ')+','+part+' zł'
 }
 const api={build,parse,labelKey,jump,amount,zl,KEYS,ALIASES}
 if(typeof module==='object'&&module.exports)module.exports=api
 else root.Lex=api
})(typeof globalThis!=='undefined'?globalThis:this)
