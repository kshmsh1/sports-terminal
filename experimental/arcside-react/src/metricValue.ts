import type {Row,MetricKey} from './engine';
import {formatMetric,metrics} from './engine';
import {advancedMetricCatalog} from './advancedCatalog';

const nativeEngineKeys=new Set<MetricKey>([
 'gp','min','age','pts','ast','reb','oreb','dreb','stl','blk','tov','pf','fgm','fga',
 'fg_pct','two_pm','two_pa','two_pct','three_pm','three_pa','three_pct','ftm','fta','ft_pct',
 'ts_pct','efg_pct','points_per_shot','ast_tov','three_rate','ft_rate','plus_minus','bpm',
 'game_score_proxy','stocks','defense_events','possessions_proxy','scoring_load'
]);
const rawNumber=(v:unknown):number|null=>{
 if(v===null||v===undefined||typeof v==='boolean')return null;
 // Match original Dart NbaTerminalMetricResolver._number normalization.
 const cleaned=String(v).replaceAll(',','').replaceAll('%','')
  .replaceAll('lbs','').replaceAll('lb','').replaceAll('in','').trim();
 if(cleaned==='')return null;
 const n=Number(cleaned);
 return Number.isFinite(n)?n:null;
};
const norm=(s:string)=>s.toLowerCase().replace(/[^a-z0-9]/g,'');
const rawIndexes=new WeakMap<Row['raw'],Map<string,string>>();
function indexed(raw:Row['raw']){
 let lookup=rawIndexes.get(raw);
 if(!lookup){
  lookup=new Map();
  for(const key of Object.keys(raw)){
   const token=norm(key);
   if(!lookup.has(token))lookup.set(token,key);
  }
  rawIndexes.set(raw,lookup);
 }
 return lookup;
}
export function metricInputs(row:Row,metricKey:string){
 const metric=advancedMetricCatalog[metricKey];
 if(!metric)return {canonical:null,engine:null,modern:null,alias:null};
 let canonical:number|null=null,selectedAlias:string|null=null;
 for(const alias of metric.raw){
  const match=rawNumber(row.raw[alias])!==null?alias:indexed(row.raw).get(norm(alias));
  if(!match)continue;
  const raw=row.raw[match],v=rawNumber(raw);
  if(v===null)continue;
  canonical=metric.format==='percent'&&(String(raw).includes('%')||Math.abs(v)>1)?v/100:v;
  selectedAlias=match;
  break;
 }
 const value=metric.engine&&nativeEngineKeys.has(metric.engine as MetricKey)?row.values[metric.engine as MetricKey]:null;
 const extra=(row.raw.modern as Record<string,unknown>|undefined)?.[metricKey];
 return {canonical,alias:selectedAlias,engine:typeof value==='number'&&Number.isFinite(value)?value:null,
         modern:typeof extra==='number'&&Number.isFinite(extra)?extra:null};
}
export function metricValue(row:Row,metricKey:string):number|null{
 if(!advancedMetricCatalog[metricKey])return null;
 const inputs=metricInputs(row,metricKey);
 const direct=inputs.canonical??inputs.engine??inputs.modern;
 if(direct!==null)return direct;
 // Explicit Flutter catalog fallbacks; missing inputs remain missing.
 if(metricKey==='pps'){
  const p=row.values.pts,a=row.values.fga;
  return p!==null&&a!==null&&a>0?p/a:null;
 }
 if(metricKey==='net_rating'){
  const offense=metricValue(row,'ortg'),defense=metricValue(row,'drtg');
  return offense!==null&&defense!==null?offense-defense:null;
 }
 if(metricKey==='contested_rpg'||metricKey==='uncontested_rpg'){
  const prefix=metricKey==='contested_rpg'?'contested':'uncontested';
  const offense=metricValue(row,prefix+'_orb_pg'),defense=metricValue(row,prefix+'_dreb_pg');
  return offense===null||defense===null?null:offense+defense;
 }
 return null;
}


// The comparison and visualization workspaces share the same catalog resolver
// as Advanced Stats and career profiles, while retaining legacy engine keys.
export const researchMetricKeys=[...new Set([...metrics.map(m=>m.key),
 ...Object.keys(advancedMetricCatalog).filter(k=>advancedMetricCatalog[k].format!=='text')])];
export function researchMetricValue(row:Row,key:string):number|null{
 if(advancedMetricCatalog[key])return metricValue(row,key);
 const v=row.values[key as MetricKey];
 return typeof v==='number'&&Number.isFinite(v)?v:null;
}
export function researchMetricLabel(key:string){
 return metrics.find(m=>m.key===key)?.label??advancedMetricCatalog[key]?.label??key;
}
export function researchMetricFormat(key:string,v:number|null){
 if(v===null||!Number.isFinite(v))return '—';
 if(metrics.some(m=>m.key===key))return formatMetric(key as MetricKey,v);
 const m=advancedMetricCatalog[key];
 if(!m)return String(v);
 if(m.format==='percent')return (100*v).toFixed(m.decimals)+'%';
 if(m.format==='integer')return String(Math.round(v));
 if(m.format==='feetInches')return Math.floor(Math.round(v)/12)+"'"+(Math.round(v)%12)+'"';
 return (m.format==='signed'&&v>=0?'+':'')+v.toFixed(m.decimals);
}
