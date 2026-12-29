// Display-only port of Omura independent evaluator, 2026-12-07 candidate.
// No writes to the race, prediction, fly probabilities, or ticket data.
(function(root) {
  "use strict";
  const N=50, GRADE={A1:100,A2:72,B1:44,B2:24};
  const RANKS=[[90,"S+"],[80,"S"],[70,"S-"],[65,"A+"],[59,"A"],[55,"A-"],[45,"B+"],[40,"B"],[35,"B-"],[29,"C+"],[24,"C"],[0,"C-"]];
  const num=(v,d=null)=>{
    if(v===null||v===undefined||typeof v==="boolean") return d;
    const t=String(v).replace(/[%着]/g,"").trim();
    if(!t||t==="-"||t==="－") return d;
    const n=Number(t);return Number.isFinite(n)?n:d;
  };
  const clamp=(v,lo=0,hi=100)=>Math.max(lo,Math.min(hi,v));
  const round=(v,d=2)=>Number(v.toFixed(d));
  const mean=(a,d=N)=>a.length?a.reduce((x,y)=>x+y,0)/a.length:d;
  const weight=a=>a.length?a.reduce((s,[v,w])=>s+(v??N)*w,0)/a.reduce((s,[,w])=>s+w,0):N;
  const sigmoid=v=>1/(1+Math.exp(-clamp(v,-20,20)));
  const rate=(v,lo,hi)=>num(v)===null?null:clamp((num(v)-lo)*100/Math.max(.001,hi-lo));
  const ratio=v=>num(v)===null?null:num(v)>1?num(v)/100:num(v);
  const validSt=v=>v!==null&&v>=0&&v<=.4;
  const validOrder=a=>Array.isArray(a)&&a.length===6&&a.map(Number).sort((a,b)=>a-b).join(",")==="1,2,3,4,5,6";
  const dayNumber=(v,eventDay)=>v==="初日"?1:v==="最終日"?eventDay:num(String(v??"").match(/\d+/)?.[0]);
  function meeting(r,course,day,raceNo) {
    // Season groups, when supplied, are restricted to earlier days/races.
    const runs=Array.isArray(r.season_groups)?r.season_groups.flatMap(g=>{
      const dayNo=dayNumber(g.day,day);
      if(dayNo===null||dayNo>day)return [];
      return (g.runs||[]).filter(x=>dayNo<day||(num(String(x.race??"").match(/\d+/)?.[0],Infinity)<raceNo));
    }):(r.season_runs||[]);
    const starts=runs.map(x=>num(x.st)).filter(validSt);
    const finishes=runs.map(x=>num(x.finish)).filter(v=>v!==null&&v>=1&&v<=6);
    const normal=num(r.avg_st), official=r.official_course_st_3m||{}, recent=r.recent_course_6m_by_course?.[course]||{};
    let cs=null, count=0;
    if((num(official.course,course)||course)===course){cs=num(official.average_st);count=num(official.starts,0);}
    if(cs===null){cs=num(recent.average_st);count=num(recent.starts,0);}
    const parts=[];
    if(normal!==null)parts.push([normal,1]);
    if(cs!==null)parts.push([cs,.35+.65*count/(count+6)]);
    const base=parts.length?weight(parts):null, ms=starts.length?mean(starts):null;
    const mw=day<=1||!starts.length?0:base===null?1:starts.length/(starts.length+4);
    const fused=mw===0?base:mw===1?ms:base*(1-mw)+ms*mw;
    return {fusedSt:fused,formScore:round(mean(finishes.map(v=>({1:100,2:82,3:66,4:48,5:32,6:18})[v])))};
  }
  function aptitude(r,course) {
    const row=r.recent_course_6m_by_course?.[course]||r.recent_course_6m||{}, starts=num(row.starts,0);
    const a=num(row.aptitude_score), w=ratio(row.win_rate), t=ratio(row.top3_rate), parts=[];
    if(a!==null)parts.push([a,.45]);if(w!==null)parts.push([clamp(w*180+25),.25]);if(t!==null)parts.push([clamp(t*100),.30]);
    return parts.length?N+(weight(parts)-N)*starts/(starts+8):null;
  }
  function technique(r,course) {
    const rates=(course===1?[r.boaters_escape_rate]:course===2?[r.boaters_sashi_rate,r.boaters_makuri_rate]:[r.boaters_makuri_rate,r.boaters_makuri_sashi_rate]).map(v=>num(v)).filter(v=>v!==null);
    const row=r.recent_course_6m_by_course?.[course]||{}, k=row.kimarite||{}, starts=num(row.starts,0);
    if(starts>0){
      const wins=course===1?num(k["逃げ"],0):course===2?num(k["差し"],0)+num(k["まくり"],0):num(k["まくり"],0)+num(k["まくり差し"],0);
      rates.push(wins/starts*100);
    }
    return rates.length?clamp(mean(rates)*2.5):null;
  }
  function motor(r) {
    const m=r.motor_recent||{}, parts=[[rate(m.top2_rate,15,55),.35],[rate(m.top3_rate,30,75),.25],[rate(r.motor_2,20,50),.25],[rate(r.motor_3,35,70),.15]];
    return parts.some(([v])=>v!==null)?weight(parts):null;
  }
  function entryMap(rows){return Object.fromEntries((rows||[]).filter(r=>Number(r.lane)>=1&&Number(r.lane)<=6).map(r=>[Number(r.lane),r]));}
  function ranks(rows,key) {
    const valid=Object.entries(rows).map(([l,r])=>[num(r[key]),Number(l)]).filter(([v])=>v!==null).sort((a,b)=>a[0]-b[0]||a[1]-b[1]);
    return Object.fromEntries(valid.map(([,l],i)=>[l,100-i*100/Math.max(1,valid.length-1)]));
  }
  function preDeadlineFinal(payload,race) {
    const final=race.predictionFinal||race.prediction;
    const live=race.live;
    if(!live||!final||!(final.phase==="final"||final.finalPredictionStatus==="complete")) return false;
    const date=payload.date, deadline=race.deadline, stamp=final.liveInput?.fetchedAt||final.generatedAt;
    if(!/^\d{4}-\d{2}-\d{2}$/.test(date||"")||!/^\d{1,2}:\d{2}$/.test(deadline||"")||!stamp)return false;
    const cutoff=Date.parse(date+"T"+deadline.padStart(5,"0")+":00+09:00"), fetched=Date.parse(stamp);
    return Number.isFinite(cutoff)&&Number.isFinite(fetched)&&fetched<cutoff&&fetched>=Date.parse(date+"T00:00:00+09:00")&&validOrder(live.actual_entry)&&Object.keys(entryMap(live.exhibition?.entries)).length===6;
  }
  const ALL=[1,2,3,4,5,6];
  const SUPPORTED=["karatsu","kiryu","toda","fukuoka","tokoname","heiwajima","naruto","ashiya"];
  const sameLanes=(a,b)=>Array.isArray(a)&&a.length===b.length&&a.map(Number).sort((x,y)=>x-y).join(",")===b.slice().sort((x,y)=>x-y).join(",");
  function validDocument(payload,race,doc) {
    if(!doc||doc.date!==payload.date||!SUPPORTED.includes(payload.venueId)||doc.venue!==payload.venueId||Number(doc.race_no)!==Number(race.race)||!["partial","complete","withdrawal"].includes(doc.status)||!doc.data)return false;
    if(!/^\d{4}-\d{2}-\d{2}$/.test(payload.date||"")||!/^\d{1,2}:\d{2}$/.test(race.deadline||""))return false;
    const cutoff=Date.parse(payload.date+"T"+race.deadline.padStart(5,"0")+":00+09:00"), fetched=Date.parse(doc.fetched_at);
    return Number.isFinite(cutoff)&&Number.isFinite(fetched)&&fetched<cutoff&&fetched>=Date.parse(payload.date+"T00:00:00+09:00");
  }
  function withdrawal(payload,race,docs={}) {
    const direct=validDocument(payload,race,docs?.direct)?docs.direct.data:null;
    const ex=validDocument(payload,race,docs?.exhibition)?docs.exhibition.data:null;
    const orig=validDocument(payload,race,docs?.original_exhibition)?docs.original_exhibition.data:null;
    const source=race.racers||race.entries||[];
    const marked=[...source.filter(r=>r.withdrawn===true).map(r=>Number(r.lane)),...(direct?.racers||[]).filter(r=>r.withdrawn===true).map(r=>Number(r.lane))];
    const explicit=[...(Array.isArray(race.withdrawals)?race.withdrawals:[]),...(Array.isArray(direct?.withdrawals)?direct.withdrawals:[])].map(Number).filter(n=>ALL.includes(n));
    const flagged=[...new Set(marked.filter(n=>ALL.includes(n)))];
    // Structured per-boat flags are authoritative. The parser's text flags are
    // accepted only when corroborated by exactly five official active entries.
    const confirmed=flagged.length?flagged:[...new Set(explicit)].filter(n=>{
      if(Array.isArray(race.withdrawals)&&race.withdrawals.map(Number).includes(n))return true;
      const active=ALL.filter(l=>l!==n);
      const validRows=(ex?.entries||[]).filter(r=>num(r.start_time)!==null||num(r.exhibition_time)!==null).map(r=>Number(r.lane));
      return sameLanes(direct?.actual_entry,active)||sameLanes(validRows,active);
    });
    if(confirmed.length!==1)return confirmed.length?{unsupported:true}:null;
    const lane=confirmed[0],active=ALL.filter(l=>l!==lane);
    const directOrder=(direct?.actual_entry||[]).map(Number).filter(l=>l!==lane);
    const exhibitionRows=(ex?.entries||[]).filter(r=>Number(r.lane)!==lane);
    const exhibitionOrder=exhibitionRows.slice().sort((a,b)=>Number(a.exhibition_course)-Number(b.exhibition_course)).map(r=>Number(r.lane));
    const courses=exhibitionRows.map(r=>num(r.exhibition_course)).filter(v=>v!==null);
    const exactEx=sameLanes(exhibitionOrder,active)&&courses.length===5&&new Set(courses).size===5&&courses.every(v=>Number.isInteger(v)&&v>=1&&v<=6);
    const order=exactEx?exhibitionOrder:sameLanes(directOrder,active)?directOrder:active;
    const final=Boolean(direct&&ex&&exactEx&&exhibitionRows.some(r=>num(r.start_time)!==null||num(r.exhibition_time)!==null));
    return {lane,order,final,live:final?{weather:direct,exhibition:{entries:exhibitionRows},original:{entries:(orig?.entries||[]).filter(r=>Number(r.lane)!==lane)}}:{}};
  }
  // Kiryu uses half-lap; Toda, Fukuoka and Tokoname use full-lap.
  // Use only the independent, timestamped pre-close LIVE documents.
  function independentLiveDocuments(payload,race,docs={}) {
    const live=race.live||{}, stamps=live.sourceFetchedAt||race.predictionFinal?.liveInput?.fetchedAt||{};
    const embedded={direct:live.direct,exhibition:live.exhibition,original_exhibition:live.original_exhibition};
    const selected={};
    for(const kind of Object.keys(embedded)){
      const raw=docs?.[kind], fallback=embedded[kind]?{date:payload.date,venue:payload.venueId,race_no:race.race,status:"partial",fetched_at:stamps[kind],data:embedded[kind]}:null;
      const options=[raw,fallback].filter(doc=>validDocument(payload,race,doc)).sort((a,b)=>Date.parse(b.fetched_at)-Date.parse(a.fetched_at));
      if(options.length)selected[kind]=options[0];
    }
    return selected;
  }
  function independentLive(docs) {
    const direct=docs.direct?.data, ex=docs.exhibition?.data, original=docs.original_exhibition?.data;
    if(!direct||!ex||!validOrder(direct.actual_entry)||!validOrder((ex.entries||[]).map(r=>r.lane)))return null;
    const orderByEx=ex.entries.slice().sort((a,b)=>Number(a.exhibition_course)-Number(b.exhibition_course)).map(r=>Number(r.lane));
    const order=validOrder(ex.entries.map(r=>r.exhibition_course))?orderByEx:direct.actual_entry.map(Number);
    return {actual_entry:order,weather:direct,exhibition:ex,original_exhibition:original||{entries:[]}};
  }
  function evaluate(payload,race,docs={}) {
    if(!SUPPORTED.includes(payload?.venueId)||!race)return null;
    const venue=payload.venueId, scope=venue+"_display_only", modelVersion=venue+"_attack_independent_v1_trial_"+(venue==="ashiya"?"20261228":venue==="naruto"?"20261228":venue==="heiwajima"?"20261227":venue==="tokoname"?"20261225":"20261224");
    const rawLiveVenue=["kiryu","toda","fukuoka","tokoname","heiwajima","naruto","ashiya"].includes(venue);
    if(rawLiveVenue)docs=independentLiveDocuments(payload,race,docs);
    const absence=withdrawal(payload,race,docs);
    if(absence?.unsupported)return null;
    const withdrawnLane=absence?.lane??null;
    const racers=(race.racers||race.entries||[]).filter(r=>Number(r.lane)!==withdrawnLane);
    const unavailable=()=>withdrawnLane?{status:"incomplete",scope,stage:absence.final?"final":"morning",modelVersion,withdrawnLane,entryOrder:[...absence.order,withdrawnLane],boats:absence.order.map((lane,i)=>({lane,entryCourse:i+1})),pairComparisonCount:10,pairComparisons:[],headFlyProbability:null,completeFlyProbability:null,primaryAttacker:null,linkedAttacker:null,lane1Defense:null,lane1Survival:null}:null;
    if(withdrawnLane?!sameLanes(racers.map(r=>r.lane),absence.order):!validOrder(racers.map(r=>r.lane)))return unavailable();
    const rawLive=rawLiveVenue?independentLive(docs):null;
    const final=absence?absence.final:rawLiveVenue?Boolean(rawLive):preDeadlineFinal(payload,race);
    const live=absence?absence.live:rawLiveVenue?(rawLive||{}):final?race.live:{};
    const order=absence?absence.order:final?live.actual_entry.map(Number):racers.map(r=>Number(r.lane)).sort((a,b)=>a-b);
    const day=num(race.eventDay??payload.eventDay,1), raceNo=num(race.race,0);
    const boats={}, components={};
    for(const r of racers){
      const lane=Number(r.lane), entryCourse=order.indexOf(lane)+1, st=meeting(r,entryCourse,day,raceNo);
      const c={nationalAbility:rate(r.nat_win,3,8),grade:GRADE[r.class||r.grade]??null,courseAptitude:aptitude(r,entryCourse),technique:technique(r,entryCourse),start:validSt(st.fusedSt)?clamp(50+(.17-st.fusedSt)*300):null,meetingForm:st.formScore,motor:motor(r)};
      // Missing components must not become neutral scores or hide other boats.
      const scoreWhenKnown=parts=>parts.every(([v])=>v!==null)?round(weight(parts)):null;
      const attack=scoreWhenKnown([[c.nationalAbility,.18],[c.grade,.10],[c.courseAptitude,.16],[c.technique,.19],[c.start,.17],[c.meetingForm,.08],[c.motor,.12]]);
      const wall=scoreWhenKnown([[c.start,.30],[c.nationalAbility,.20],[c.grade,.12],[c.courseAptitude,.16],[c.meetingForm,.10],[c.motor,.12]]);
      components[lane]=Object.fromEntries(Object.entries(c).map(([k,v])=>[k,v===null?null:round(v)]));
      const score=components[lane].motor;
      boats[lane]={lane,entryCourse,stFusion:{fusedSt:validSt(st.fusedSt)?st.fusedSt:null},attack,wall,motorPower:score===null?{available:false,score:null,grade:null}:{available:true,score,grade:RANKS.find(([threshold])=>score>=threshold)?.[1],source:venue+"_omura_independent_port"}};
    }
    if(final){
      const ex=entryMap(live.exhibition?.entries), orig=entryMap((live.original_exhibition||live.original)?.entries);
      const straight=ranks(orig,"straight_time"), turn=ranks(orig,"turn_time"), lap=ranks(orig,venue==="kiryu"?"half_lap_time":"lap_time"), exhibition=ranks(ex,"exhibition_time");
      const w=live.weather||live.direct||{}, env=clamp((num(w.wind_speed,0)-3)*4+(num(w.wave_height,0)-3)*2,0,24);
      for(const b of Object.values(boats)){
        const l=b.lane, shown=num(ex[l]?.start_time), fused=b.stFusion.fusedSt;
        const ss=fused===null||shown===null||shown<-.2||shown>.4?N:clamp(N+(fused-shown)*220);
        const composite=weight([[ss,.28],[straight[l],.24],[turn[l],.20],[lap[l],.18],[exhibition[l],.10]]);
        const delta=round(clamp((composite-N)*.12+(b.entryCourse>=3?env*.08:b.entryCourse===1?-env*.08:0),-8,8));
        if(b.attack!==null)b.attack=round(clamp(b.attack+delta));if(b.wall!==null)b.wall=round(clamp(b.wall+delta*.55));
      }
    }
    const pairs=[];
    for(let i=0;i<order.length;i++)for(let j=i+1;j<order.length;j++){
      const insideLane=order[i],outsideLane=order[j];
      const a=boats[outsideLane].attack,w=boats[insideLane].wall;
      const edge=a===null||w===null?null:a-w;
      pairs.push({insideLane,insideCourse:i+1,outsideLane,outsideCourse:j+1,attackWallEdge:edge===null?null:round(edge),outsideAdvantage:edge===null?null:round(sigmoid(edge/12)*100)});
    }
    const partial=Object.values(boats).some(b=>b.attack===null||b.wall===null);
    const candidates=[];
    if(!partial)for(const lane of order){
      if(lane===1||(withdrawnLane===1&&boats[lane].entryCourse===1))continue;
      const b=boats[lane],c=components[lane],idx=b.entryCourse-1;
      const breakthrough=mean(order.slice(0,idx).map(l=>sigmoid((b.attack-boats[l].wall)/12)*100));
      const linked=order.slice(idx+1).map(l=>[l,weight([[boats[l].attack,.55],[clamp(100-Math.abs(components[l].start-c.start)),.45]])]).filter(([,s])=>s>=50).sort((a,b)=>b[1]-a[1]);
      const linkage=mean(linked.map(([,s])=>s));
      const strength=weight([[b.attack,.48],[breakthrough,.38],[linkage,.14]]);
      Object.assign(b,{breakthrough:round(breakthrough),linkage:round(linkage),candidateStrength:round(strength),linkedLanes:linked.map(([l])=>l)});
      candidates.push([strength,lane]);
    }
    candidates.sort((a,b)=>b[0]-a[0]||b[1]-a[1]);
    const primary=candidates.length?boats[candidates[0][1]]:null,c=components[1],r=racers.find(r=>Number(r.lane)===1);
    let defense=null,survival=null,head=null,complete=null;
    if(withdrawnLane!==1&&[c.nationalAbility,c.grade,c.courseAptitude,c.start,c.motor].every(v=>v!==null)&&(!partial||num(r.boaters_escape_rate)!==null)){
    const vulnerability=mean([num(r.boaters_sashare_rate,20)||20,num(r.boaters_makurare_rate,15)||15,num(r.boaters_makurare_zashi_rate,15)||15]);
    defense=clamp(weight([[c.nationalAbility,.16],[c.grade,.10],[c.courseAptitude,.18],[c.start,.17],[rate(r.boaters_escape_rate,30,75),.17],[c.meetingForm,.10],[c.motor,.12]])-Math.max(0,vulnerability-20)*.35);
    if(primary){
    const wallChain=mean(order.slice(1,primary.entryCourse-1).map(l=>boats[l].wall));
    survival=weight([[defense,.70],[wallChain,.30]]); const pressure=primary.candidateStrength;
    head=sigmoid(-.90+(pressure-defense)/18+(N-wallChain)/90)*100;
    complete=Math.min(head,head*sigmoid(-1.25+(pressure-survival)/22));
    }
    }
    return {status:partial?"partial":"complete",scope,stage:final?"final":"morning",modelVersion,estimateStatus:"provisional_unverified_coefficients",headFlyProbability:head===null?null:round(head,1),completeFlyProbability:complete===null?null:round(complete,1),primaryAttacker:primary?.lane??null,linkedAttacker:primary?.linkedLanes[0]??null,lane1Defense:defense===null?null:round(defense,1),lane1Survival:survival===null?null:round(survival,1),withdrawnLane,entryOrder:withdrawnLane?[...order,withdrawnLane]:order,pairComparisonCount:pairs.length,pairComparisons:pairs,boats:order.map(l=>boats[l])};
  }
  if(typeof module!=="undefined"&&module.exports)module.exports={evaluate,validDocument};
  else root.KaratsuAttackDisplay={evaluate,validDocument};
})(typeof globalThis!=="undefined"?globalThis:this);






