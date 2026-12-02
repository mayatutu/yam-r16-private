const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync('eval_gui.html','utf8');
const station=fs.readFileSync('station.js','utf8');
const history=station.slice(station.indexOf('// Historical unknown receipts'),station.indexOf('function b6Controls'));
const poll=html.slice(html.indexOf('const busyPolls=new Map()'),html.indexOf('// ---- live link'));
const detail=html.slice(html.indexOf('async function loadDetail(id)'),html.indexOf('let submissionBusy=false'));
const progress=html.slice(html.indexOf('function submissionLabel(d)'),html.indexOf('// \"To review\"')).trim();
const timers=new Map(),messages=[];let seq=0,requests=0,refreshes=0;
const statusNodes={submissionBadge:{textContent:''},submissionBanner:{innerHTML:''}};
const node={textContent:'',innerHTML:'',value:'',classList:{toggle(){}}};
const ctx={Map,AbortController,console,STATION_BASE:'',view:'review',evSel:'one',detailLoad:0,displayedDetail:null,
 CFG:{},pref:'',factors:{},LBL:{},esc:x=>x||'',tr:x=>x,$:()=>node,
 clearPlayback(){},bindPlayback(){},bindReviewLayout(){},clearReviewDraft(){},projectHistoricalFeishu:d=>d,feishuLabel:s=>({queued:'等待飞书调度',preparing:'正在准备飞书提交',sending:'正在提交飞书'}[s]||s),document:{querySelectorAll:()=>[],getElementById:id=>statusNodes[id]||null},
 setTimeout(fn,ms){const key=++seq;timers.set(key,{fn,ms});return key},clearTimeout:id=>timers.delete(id),
 toast:m=>messages.push(m),loadEvals:()=>refreshes++,
 api:async()=>({busy:true,state:'submitting',runs:[],feedback:''}),
 fetch:async()=>{requests++;if(requests===1)throw Error('network');return {ok:true,json:async()=>requests===2?
 {busy:true,state:'feishu_pending',feishu:{status:'sending'}}:{busy:requests===3,state:'submitted',feishu:{status:'sent',receipt:{verified_record:true}}}}}
};
vm.createContext(ctx);vm.runInContext(history+'\n'+progress+'\n'+poll+'\n'+detail,ctx);
async function next(){const [id,t]=[...timers].find(([,t])=>t.ms!==15000);timers.delete(id);await t.fn()}
(async()=>{
 assert.equal(ctx.submissionLabel({state:'submitted',busy:true,feishu:{status:'sent'}}),'等待数据导出');
 assert.equal(ctx.submissionLabel({state:'feishu_pending',busy:true,feishu:{status:'sending'}}),'正在提交飞书');
 assert.ok(ctx.submissionProgress({state:'submitted',busy:true,feishu:{status:'sent'}}).includes('飞书已提交成功'));
 await ctx.loadDetail('one'); // browser refresh while ordinary evaluation is busy
 assert.equal(timers.size,1);
 ctx.pollBusy('one');ctx.pollBusy('one');assert.equal(timers.size,1,'one poll per evaluation');
 await next();assert.equal(timers.size,1);assert.ok(messages[0].includes('自动重试'));
 await next();assert.equal(timers.size,1);assert.equal(refreshes,0,'Router completion is not terminal');assert.equal(statusNodes.submissionBadge.textContent,'正在提交飞书');assert.ok(statusNodes.submissionBanner.innerHTML.includes('正在提交飞书'));
 await next();assert.equal(timers.size,1);assert.equal(refreshes,0,'Keep polling while dataset export continues after Feishu success');assert.equal(statusNodes.submissionBadge.textContent,'等待数据导出');assert.ok(statusNodes.submissionBanner.innerHTML.includes('等待数据导出'));
 await next();assert.equal(timers.size,0);assert.equal(refreshes,1);assert.ok(messages.at(-1).includes('飞书记录已确认写入'));
 ctx.fetch=async()=>({ok:true,json:async()=>({busy:false,state:'feishu_unknown',feishu:{status:'unknown',error:'待核实'}})});
 ctx.pollBusy('one');await next();assert.equal(messages.at(-1),'待核实');
 ctx.fetch=async()=>({ok:false});ctx.pollBusy('one');await next();assert.equal(timers.size,1);
 ctx.fetch=async(_url,{signal})=>new Promise((_resolve,reject)=>signal.addEventListener('abort',()=>reject(Error('timeout'))));
 const pending=next();await Promise.resolve();
 const timeout=[...timers.values()].find(t=>t.ms===15000);assert.ok(timeout);timeout.fn();await pending;
 assert.equal(timers.size,1,'hung request resumes polling after abort');
 console.log('PASS: refresh recovery, deduplication, transient/HTTP failure retry, Feishu completion gate and unknown status');
})().catch(e=>{console.error(e);process.exitCode=1});
