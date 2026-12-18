import type {Row,MetricKey} from './engine';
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
  .replaceAll('lb','').replaceAll('lbs','').replaceAll('in','').trim();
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
export function metricValue(row:Row,metricKey:string):number|null{
 const metric=advancedMetricCatalog[metricKey];
 if(!metric)return null;
 // Flutter reference resolver checks source-native aliases BEFORE computed engine values.
 // Normalize punctuation/casing in source keys as the Dart catalog resolver does.

 for(const alias of metric.raw){
  let v=rawNumber(row.raw[alias]);
  if(v===null){
   const match=indexed(row.raw).get(norm(alias));
   if(match)v=rawNumber(row.raw[match]);
  }
  if(v!==null)return metric.format==='percent'&&Math.abs(v)>1?v/100:v;
 }
 if(metric.engine && nativeEngineKeys.has(metric.engine as MetricKey)){
  const engine=row.values[metric.engine as MetricKey];
  if(engine!=null)return engine;
 }
 // Flutter only falls back to engine row.value(key), not arbitrary raw[key].
 // Source-native fields must have declared catalog aliases; avoid falsely
 // populating fields that Flutter genuinely considers unavailable.
 const extra=(row.raw.modern as Record<string,unknown>|undefined)?.[metricKey];
 if(typeof extra==='number'&&Number.isFinite(extra))return extra;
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
