// Count actual non-null React resolver outputs separately from the raw source inventory.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createServer} from 'vite';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const source=path.resolve(process.argv[2]), output=process.argv[3];
const server=await createServer({root,configFile:false,server:{middlewareMode:true,hmr:false},optimizeDeps:{noDiscovery:true}});
const read=file=>JSON.parse(fs.readFileSync(file,'utf8'));
try{
 const {mergeModern}=await server.ssrLoadModule('/src/modern.ts');
 const {advancedMetricCatalog,rateSensitiveKeys}=await server.ssrLoadModule('/src/advancedCatalog.ts');
 const {metricValue,metricInputs}=await server.ssrLoadModule('/src/metricValue.ts');
 const {buildRows}=await server.ssrLoadModule('/src/engine.ts');
 const keys=Object.keys(advancedMetricCatalog).filter(k=>advancedMetricCatalog[k].format!=='text');
 const recipes=read(path.join(root,'../../assets/data/nba/metadata/nba_api_metric_recipes.json')).recipes;
 const metricContracts=Object.values(advancedMetricCatalog).map(m=>{
  const declared=recipes.filter(r=>r.metric===m.key);
  return {key:m.key,definition:m.description,format:m.format,
   units:m.format==='percent'?'fraction':m.format==='text'?'text':m.format==='feetInches'?'inches':'source-defined; see definition',
   rateBasis:rateSensitiveKeys.has(m.engine)?'selected rate basis':'native metric basis',
   precedence:['canonical alias','supported engine','modern NBA/provider','explicit fallback'],
   rawAliases:m.raw,engine:m.engine,recipes:declared,
   aggregation:declared.length?declared.map(r=>r.operation):m.engine&&rateSensitiveKeys.has(m.engine)?['sum compatible counts before dividing by selected exposure']:null,
   denominator:declared.length?declared.map(r=>({inputs:r.inputs,operation:r.operation})):m.engine&&rateSensitiveKeys.has(m.engine)?'games, minutes or possessions according to selected basis':'source-native; definition review where not documented',
   review:declared.some(r=>r.status.includes('candidate'))||(!declared.length&&!m.engine)?'definition/source review required':'declared; production sample still requires validation'};
 });
 const coverage=[];
 function measure(snapshot,index=null){
  const rows=buildRows(snapshot,'perGame');
  const counts=Object.fromEntries(keys.map(k=>[k,0]));
  const delivery={published:0,resolved:0,missing:0,shadowed:0,unknownKeys:[],missingByMetric:{},shadowedByMetric:{},conflictsBySource:{},conflictExamples:[],unlinkedPlayers:[],unlinkedMetrics:{},sampleStatus:{},sampleExceptions:[]};
  const unknown=new Set();
  for(const row of rows){
   if(row.raw.modern_sample_status){
    const status=String(row.raw.modern_sample_status);
    delivery.sampleStatus[status]=(delivery.sampleStatus[status]??0)+1;
    if(status!=='aligned'&&delivery.sampleExceptions.length<200)
     delivery.sampleExceptions.push({player:row.id, nba_id:row.raw.modern_player_id??null,status});
   }
   for(const key of keys){
    const actual=metricValue(row,key);
    if(Number.isFinite(actual))counts[key]++;
    const supplied=row.raw.modern?.[key];
    if(!Number.isFinite(supplied))continue;
    delivery.published++;
    if(!Number.isFinite(actual)){
     delivery.missing++;delivery.missingByMetric[key]=(delivery.missingByMetric[key]??0)+1;
    }else{
     delivery.resolved++;
     if(Math.abs(actual-supplied)>1e-8*Math.max(1,Math.abs(supplied))){
      delivery.shadowed++;delivery.shadowedByMetric[key]=(delivery.shadowedByMetric[key]??0)+1;
      const inputs=metricInputs(row,key),source=inputs.canonical!==null?'canonical':inputs.engine!==null?'engine':'fallback';
      const category=source+':'+key;
      delivery.conflictsBySource[category]=(delivery.conflictsBySource[category]??0)+1;
      if(delivery.conflictExamples.length<200)delivery.conflictExamples.push({player:row.id,nba_id:row.raw.modern_player_id,key,selected:actual,supplied,source,alias:inputs.alias});

     }
    }
   }
   for(const key of Object.keys(row.raw.modern??{}))if(!keys.includes(key))unknown.add(key);
  }
  if(index){
   const linked=new Set(rows.map(r=>r.raw.modern_player_id).filter(Boolean));
   for(const [id,values] of Object.entries(index.players??{}))if(!linked.has(id)){
    delivery.unlinkedPlayers.push(id);
    for(const k of Object.keys(values))delivery.unlinkedMetrics[k]=(delivery.unlinkedMetrics[k]??0)+1;
   }
  }
  delivery.unknownKeys=[...unknown].sort();
  return {players:rows.length,counts,metrics:keys.filter(k=>counts[k]).length,
   absent:keys.filter(k=>!counts[k]),delivery,linked:rows.filter(r=>r.raw.modern).length};
 }
 for(let y=1946;y<=2025;y++)for(const segment of ['regular','playoffs']){
  const season=y+'-'+String((y+1)%100).padStart(2,'0');
  const base=path.join(source,'seasons',season,segment+'.json');
  const supplement=path.join(source,'modern',season,segment,'index.json');
  if(!fs.existsSync(base)&&!fs.existsSync(supplement))continue;
  const result={season,segment},index=fs.existsSync(supplement)?read(supplement):null;
  if(index){
   const totals=Object.entries(index.bases??{}).map(([id,data])=>({player_id:'nba_'+id,nba_id:id,...data}));
   // Real NBA totals only. No generated player, missing value or assumed canonical match.
   const snapshot={season_id:season,season_type:segment,player_season_totals:totals,players:[]};
   const providerIndex=index.provider_sources??{};
   const nbaPlayers=Object.fromEntries(Object.entries(index.players??{}).map(([pid,values])=>
    [pid,Object.fromEntries(Object.entries(values).filter(([key])=>!providerIndex[pid]?.[key]))]));
   result.nba=measure(mergeModern(snapshot,{...index,players:nbaPlayers,provider_sources:{}}));
   if(Object.keys(providerIndex).length)result.supplemented=measure(mergeModern(snapshot,index));
  }
  if(fs.existsSync(base)){
   const raw=read(base);
   if(raw.season_id!==season||raw.season_type!==segment)throw Error('Wrong v5 shard '+base);
   const snapshot={...raw,players:raw.players??[]};
   result.original=measure(snapshot);
   result.merged=index?measure(mergeModern(snapshot,index),index):result.original;
  }
  coverage.push(result);
 }
 fs.writeFileSync(output,JSON.stringify({keys,metricContracts,coverage}));
}finally{await server.close()}

