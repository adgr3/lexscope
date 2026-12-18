// node web/route.test.js – tests of the pure helpers in web/route.js (run by test_d02.py).
'use strict'
const assert=require('node:assert/strict')
const L=require('./route.js')
// Round trips: every view state survives build → parse, in a stable parameter order.
const states=[
 ['home',{}],['find',{q:'art. 52 kp',mode:'text'}],['find',{q:'sport',mode:'text',history:'1'}],['acts',{q:'kodeks pracy',offset:'30'}],
 ['act',{eli:'DU/2010/857',label:'Art. 38a'}],['act',{eli:'DU/1964/93',offset:'100'}],
 ['unit',{id:'DU/2010/857:art-38a:2',offset:'20000'}],['notice',{eli:'DU/2023/920',offset:'1'}],
 ['judgment',{id:'999901',offset:'20000'}],['finding',{id:'fd-44439dccde8eb7a0'}],
 ['findings',{q:'limit wydatków',series:'D6',type:'interpretation',status:'confirmed',eli:'DU/2014/1863'}],
 ['compare',{a:'DU/2010/857:art-38a',b:'DU/2010/857:art-38a:2'}],['limits',{id:'DU/2014/1863:art-36',b:'DU/2022/202:art-20'}],
 ['timeline',{eli:'DU/1964/296'}],['unit',{id:'Art. 5 & „cudzysłów” #x?y=z'}],
]
for(const [name,params] of states){
 const h=L.build(name,params)
 assert.deepEqual(L.parse(h),{name,params},h)
 assert.equal(L.build(name,Object.fromEntries(Object.entries(params).reverse())),h,'order independent')
}
assert.equal(L.build('compare',{b:'B',a:'A'}),'#compare?a=A&b=B')
assert.equal(L.build('findings',{series:'',q:null,type:undefined}),'#findings')
// Old forms keep working: trailing "?", empty values, fragment IDs, aliases.
assert.deepEqual(L.parse('#findings?'),{name:'findings',params:{}})
assert.deepEqual(L.parse(''),{name:'home',params:{}})
assert.deepEqual(L.parse('#unit?id=06c226c0&offset='),{name:'unit',params:{id:'06c226c0'}})
assert.deepEqual(L.parse('#act?eli=DU%2F2010%2F857&label=Art.+38a'),{name:'act',params:{eli:'DU/2010/857',label:'Art. 38a'}})
assert.equal(L.parse('#search?q=x').name,'find')
// Jump to a number.
const units=[{label:'Początek'},{label:'Art. 5'},{label:'Art. 38'},{label:'Art. 38a',id:1},{label:'Art. 38a',id:2},{label:'Art. 38b'},{label:'Art. 118'},{label:'Art. 9h²'},{label:'§ 5'}]
const labels=r=>r.map(u=>u.label+(u.id?'#'+u.id:''))
assert.deepEqual(labels(L.jump('38a',units).exact),['Art. 38a#1','Art. 38a#2'])
assert.deepEqual(labels(L.jump('art. 38a',units).exact),['Art. 38a#1','Art. 38a#2'])
assert.deepEqual(labels(L.jump('Art 38A',units).exact),['Art. 38a#1','Art. 38a#2'])
assert.deepEqual(labels(L.jump('38',units).exact),['Art. 38'])
assert.deepEqual(labels(L.jump('38',units).prefix),['Art. 38a#1','Art. 38a#2','Art. 38b'])
assert.deepEqual(labels(L.jump('118',units).exact),['Art. 118'])
assert.deepEqual(labels(L.jump('§ 5',units).exact),['§ 5'])
assert.deepEqual(labels(L.jump('par. 5',units).exact),['§ 5'])
assert.deepEqual(labels(L.jump('5',units).exact),['Art. 5','§ 5'])
assert.deepEqual(labels(L.jump('art. 5',units).exact),['Art. 5'])
assert.deepEqual(labels(L.jump('9h2',units).exact),['Art. 9h²'])
assert.deepEqual(labels(L.jump('9h²',units).exact),['Art. 9h²'])
assert.deepEqual(L.jump('',units),{exact:[],prefix:[]})
assert.deepEqual(labels(L.jump('777',units).exact),[])
// Amounts typed in the calculator, in grosze.
const cases={'1 200 000 zł':120000000,'1,2 mln zł':120000000,'1,2 mln':120000000,'24,91 mln zł':2491000000,'500 tys. zł':50000000,'1,5 mld':150000000000,'0 zł':0,'10 000 zł':1000000,'1.000.000':100000000,'7,60':760,'1 541,55 mln zł':154155000000,'abc':null,'':null,'1,234 zł':null}
for(const [t,g] of Object.entries(cases))assert.equal(L.amount(t),g,t)
assert.equal(L.zl(154255000000),'1 542 550 000,00 zł')
assert.equal(L.zl(-100000000),'−1 000 000,00 zł')
console.log('route.test.js: ok')
