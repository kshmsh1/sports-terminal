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
 const {advancedMetricCatalog}=await server.ssrLoadModule('/src/advancedCatalog.ts');
 const {metricValue}=await server.ssrLoadModule('/src/AdvancedStatsTable.tsx');
 const {buildRows}=await server.ssrLoadModule('/src/engine.ts');
 const keys=Object.keys(advancedMetricCatalog).filter(k=>advancedMetricCatalog[k].format!=='text');
 const coverage=[];
 function measure(snapshot){
  const rows=buildRows(snapshot,'perGame');
  const counts=Object.fromEntries(keys.map(k=>[k,0]));
  for(const row of rows)for(const key of keys){
   if(Number.isFinite(metricValue(row,key)))counts[key]++;
  }
  return {players:rows.length,counts,metrics:keys.filter(k=>counts[k]).length,
   absent:keys.filter(k=>!counts[k]),linked:rows.filter(r=>r.raw.modern).length};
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
   result.nba=measure(mergeModern(snapshot,index));
  }
  if(fs.existsSync(base)){
   const raw=read(base);
   if(raw.season_id!==season||raw.season_type!==segment)throw Error('Wrong v5 shard '+base);
   const snapshot={...raw,players:raw.players??[]};
   result.original=measure(snapshot);
   result.merged=index?measure(mergeModern(snapshot,index)):result.original;
  }
  coverage.push(result);
 }
 fs.writeFileSync(output,JSON.stringify({keys,coverage}));
}finally{await server.close()}
