// Fukuoka H: fixed 2026-12-29 replay coefficients. No odds or result input.
"use strict";
const {evaluate}=require("./fukuoka_slit_display.js");
const L=[1,2,3,4,5,6], clamp=(x,l=-1,h=1)=>Math.max(l,Math.min(h,x)), avg=x=>x.reduce((a,b)=>a+b,0)/x.length;
function norm(values,exclude=[]){const a=values.map((v,i)=>exclude.includes(i+1)?0:v),s=a.reduce((x,y)=>x+y,0);if(!Number.isFinite(s)||s<=0)throw Error("invalid distribution");return a.map(v=>v/s)}
function decide({payload,race,pred,raw,docs}){
 if(payload.venueId!=="fukuoka"||pred.phase!=="final")return null;
 const slit=evaluate(payload,race,docs);
 if(!slit||slit.status!=="complete"||slit.stage!=="final"||slit.boats.length!==6||slit.withdrawnLane||!slit.boats.every(b=>Number.isFinite(b.stFusion?.fusedSt)&&Number.isFinite(b.attack)&&Number.isFinite(b.wall)))return null;
 const f=race.racers,b=slit.boats,byCourse=Object.fromEntries(b.map(x=>[x.entryCourse,x.lane])),boat=Object.fromEntries(b.map(x=>[x.lane,x]));
 if(Object.keys(byCourse).length!==6||!L.every(i=>boat[i]))return null;
 const meanST=avg(b.map(x=>x.stFusion.fusedSt));
 const gate=[4,5,6].map(c=>{let x=boat[byCourse[c]],p=boat[byCourse[c-1]],gap=p.stFusion.fusedSt-x.stFusion.fusedSt,edge=x.attack-p.wall;
 return {course:c,lane:x.lane,gap,edge,strong:gap>=.02&&edge>=0,primary:x.lane===slit.primaryAttacker&&x.attack>=50&&x.stFusion.fusedSt<=meanST&&edge>=-5}}).filter(x=>x.strong||x.primary);
 if(!gate.length)return null;
 const p1=L.map(i=>pred.win[i]),p2=L.map(i=>pred.second[i]),p3=L.map(i=>pred.third[i]);
 if(![...p1,...p2,...p3].every(v=>Number.isFinite(v)&&v>=0))return null;
 const score=L.map(i=>{let x=boat[i],j=x.entryCourse,st=clamp((meanST-x.stFusion.fusedSt)/.05),prev=boat[byCourse[j-1]],gap=prev?clamp((prev.stFusion.fusedSt-x.stFusion.fusedSt)/.05):st,edge=prev?clamp((x.attack-prev.wall)/20):0;
 let eligible=j>=4&&prev&&((prev.stFusion.fusedSt-x.stFusion.fusedSt>=.015&&x.attack>=prev.wall-12)||(x.attack>=prev.wall+8&&x.stFusion.fusedSt<=meanST+.025)||(i===slit.primaryAttacker&&x.stFusion.fusedSt<=meanST+.015));let potential=eligible?Math.max(.1,.45*st+.4*gap+.4*edge+.4):0;
 let evidence=[x.motorPower?.available&&x.motorPower.score>=45,x.stFusion.fusedSt<=meanST+.03,x.attack>=35].filter(Boolean).length;
 return {one:.22*st+.14*gap+.16*edge,other:.27*st+.20*gap+.18*edge,eligible,potential,evidence}});
 const ori=race.live.original_exhibition.entries,ex=race.live.exhibition.entries;
 const rank=(i,k,d)=>1+d.filter(x=>x[k]<d.find(x=>x.lane===i)?.[k]).length;
 function calc(active){
 const factor=(i,r)=>{let s=score[i-1];return !active?1:r===0?Math.exp(s.one):Math.exp(.5*s.other+(s.eligible?.22+.12*s.potential:0))};
 const A=norm(p1.map((v,i)=>v*factor(i+1,0))),B=norm(p2.map((v,i)=>v*factor(i+1,1))),C=norm(p3.map((v,i)=>v*factor(i+1,2)));
 let combos=[];const mk=()=>L.map(()=>1),mult=(a,c,v)=>a[byCourse[c]-1]*=v;
 function link(weights,head,second){if(!active||!slit.primaryAttacker||!slit.linkedAttacker)return;let h=slit.primaryAttacker,i=slit.linkedAttacker;
 if([head,second].includes(h)&&boat[i].stFusion.fusedSt<=boat[h].stFusion.fusedSt+.035&&boat[i].entryCourse>=4)weights[i-1]*=1.25;
 if(head===byCourse[1]&&boat[h].entryCourse>=3)for(let j of L.filter(j=>boat[j].entryCourse>=4&&score[j-1].eligible&&boat[j].entryCourse>boat[h].entryCourse&&boat[j].stFusion.fusedSt<=boat[h].stFusion.fusedSt+.035))weights[j-1]*=1.15}
 for(let h of L){let hc=boat[h].entryCourse,q=mk();
 if(hc===2){mult(q,1,1.5);mult(q,4,1.2);mult(q,5,1.2);let six=byCourse[6],escape=f.find(x=>x.lane===byCourse[1]).boaters_escape_rate;if(raw?.win[h]>=17&&escape>=25&&escape<=50&&(rank(six,"turn_time",ori)<=2||rank(six,"straight_time",ori)<=2))mult(q,6,2.5)}
 if(hc===3){mult(q,1,1.5);mult(q,4,1.35);mult(q,5,1.15)}
 if(hc===4){mult(q,1,1.55);mult(q,5,1.35);mult(q,6,1.18);let six=byCourse[6],m=f.find(x=>x.lane===six).motor_recent;if(raw?.win[h]>=8&&m?.top3_rate>=70&&m?.trend==="up"&&ex.find(x=>x.lane===six)?.start_rank<=2&&(rank(six,"turn_time",ori)<=2||rank(six,"straight_time",ori)<=2))mult(q,6,2.6)}
 if(hc===1)for(let c of [5,6]){let i=byCourse[c];if(p2[i-1]>=10&&(f.find(x=>x.lane===i).motor_recent?.top3_rate>=60||rank(i,"straight_time",ori)<=2))mult(q,c,1.7)}
 link(q,h,null);q=norm(q.map((x,i)=>x*B[i]),[h]);
 for(let s of L.filter(i=>i!==h)){let sc=boat[s].entryCourse,z=mk();
 if(hc===2&&sc===1){mult(z,3,1.25);mult(z,4,1.2);mult(z,5,1.15);mult(z,6,1.12)}
 if(hc===2&&sc===6){mult(z,3,1.8);mult(z,1,1.6)}
 if(hc===3&&sc===1){mult(z,4,1.7);mult(z,5,1.3)}
 if(hc===4&&sc===1){mult(z,5,1.7);mult(z,6,1.45);mult(z,3,1.3);mult(z,2,1.18)}
 if(hc===4&&sc===6)mult(z,1,2);
 if(hc===1&&[5,6].includes(sc)){mult(z,3,1.6);mult(z,4,1.25)}
 link(z,h,s);
 if(active)for(let c of [4,5,6]){let i=byCourse[c],x=score[i-1];if(x.evidence>=2)mult(z,c,c===4?1.12:1.25);if(c>=5&&x.eligible&&Math.max(hc,sc)>=3)mult(z,c,1.10)}
 z=norm(z.map((x,i)=>x*C[i]),[h,s]);for(let t of L.filter(i=>i!==h&&i!==s))combos.push({combo:`${h}-${s}-${t}`,p:A[h-1]*q[s-1]*z[t-1]});
 }}
 return {combos:combos.sort((a,b)=>b.p-a.p||b.combo.localeCompare(a.combo)),A};
 }
 const base=calc(false);if(!base.combos.slice(0,10).every((x,i)=>x.combo===pred.tickets?.[i]?.combo))return null; // Fail closed if historical engine drift.
 const E=calc(true),groups={};for(let q of E.combos){let [h,s,t]=q.combo.split("-").map(Number);(groups[`${h}-${s}`]??=[]).push({...q,h,s,t})}
 const head=byCourse[1],activated=[];
 for(let c of [5,6]){let s=byCourse[c],group=groups[`${head}-${s}`],mass=group.reduce((a,x)=>a+x.p,0);if(!score[s-1].eligible||mass/E.A[head-1]<.10)continue;
 let weighted=group.map(q=>{let t=boat[q.t],tc=t.entryCourse,tm=ori.find(z=>z.lane===q.t)?.turn_time,turns=ori.map(z=>z.turn_time).filter(Number.isFinite),turnScore=Number.isFinite(tm)&&turns.length>=4?1-2*(turns.filter(z=>z<tm).length/(turns.length-1)):0,wallScore=clamp((t.wall-50)/20),insideScore=tc===2?1:tc===3?.5:0,stScore=clamp((meanST-t.stFusion.fusedSt)/.05),soften=tc===3?Math.sqrt(1.6):tc===4?Math.sqrt(1.25):1;
 return q.p*Math.exp(.18*insideScore+.15*turnScore+.08*wallScore+.06*stScore)/soften});let sum=weighted.reduce((a,x)=>a+x,0);group.forEach((q,i)=>q.p=mass*weighted[i]/sum);activated.push(c)}
 let combos=Object.values(groups).flat().map(({combo,p})=>({combo,p})).sort((a,b)=>b.p-a.p||b.combo.localeCompare(a.combo)),marg=Array.from({length:3},()=>Array(6).fill(0));
 if(combos.length!==120||new Set(combos.map(q=>q.combo)).size!==120||combos.some(q=>!Number.isFinite(q.p)||q.p<0)||Math.abs(combos.reduce((s,q)=>s+q.p,0)-1)>1e-9)return null;
 for(let q of combos)q.combo.split("-").forEach((l,i)=>marg[i][+l-1]+=q.p);
 const mapped=a=>Object.fromEntries(L.map(i=>[String(i),Number((100*a[i-1]).toFixed(4))]));
 return {win:mapped(marg[0]),second:mapped(marg[1]),third:mapped(marg[2]),tickets:combos.slice(0,10).map((q,i)=>({combo:q.combo,role:i<6?"本線":i<8?"ずらし":"穴",prob:Number((100*q.p).toFixed(4))})),gate,activated};
}
module.exports={decide};
if(require.main===module){let s="";process.stdin.setEncoding("utf8");process.stdin.on("data",x=>s+=x);process.stdin.on("end",()=>{try{process.stdout.write(JSON.stringify(decide(JSON.parse(s))))}catch(e){process.stderr.write(String(e));process.exitCode=1}})}
