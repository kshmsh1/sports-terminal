import {useEffect,useMemo,useState} from 'react';
import {getJson} from './data';
import type {JsonRow} from './data';
import {modernPath} from './modern';
import type {ModernIndex} from './modern';

const human=(s:string)=>s.replaceAll('_',' ');
const primary=['PLAYER_NAME','PLAYERNAME','playerName','VS_PLAYER_NAME','GROUP_NAME','TEAM_ABBREVIATION',
 'TEAMABBREVIATION','teamAbbreviation','TEAM_NAME','PLAY_TYPE','TYPE_GROUPING','GP','MIN','PTS','PPP'];
const columnOrder=(key:string)=>primary.includes(key)?primary.indexOf(key):primary.length;
const value=(x:unknown)=>x===null||x===undefined?'—':String(x);

export function SourceTable({rows}:{rows:JsonRow[]}){
 const [query,setQuery]=useState(''),[page,setPage]=useState(0),[sort,setSort]=useState(''),[asc,setAsc]=useState(false);
 const columns=useMemo(()=>[...new Set(rows.flatMap(row=>Object.keys(row)))].filter(k=>
  rows.some(r=>r[k]!=null&&typeof r[k]!=='object')).sort((a,b)=>columnOrder(a)-columnOrder(b)),[rows]);
 const selected=useMemo(()=>{
  const text=query.toLowerCase().trim();
  const matches=rows.filter(r=>!text||columns.some(k=>value(r[k]).toLowerCase().includes(text)));
  return sort?matches.sort((a,b)=>{
   if(a[sort]==null||b[sort]==null)return Number(a[sort]==null)-Number(b[sort]==null);
   const x=Number(a[sort]),y=Number(b[sort]);
   const delta=Number.isFinite(x)&&Number.isFinite(y)?x-y:value(a[sort]).localeCompare(value(b[sort]));
   return (asc?1:-1)*delta;
  }):matches;
 },[rows,query,columns,sort,asc]);
 const offset=page*25;
 return <>
  <div className="toolbar">
   <label>Filter rows<input value={query} onChange={e=>{setQuery(e.target.value);setPage(0)}}/></label>
   <button disabled={!page} onClick={()=>setPage(page-1)}>Previous</button>
   <span>{selected.length?offset+1:0}–{Math.min(offset+25,selected.length)} of {selected.length.toLocaleString()}</span>
   <button disabled={offset+25>=selected.length} onClick={()=>setPage(page+1)}>Next</button>
  </div>
  <div className="table-scroll" tabIndex={0} role="region" aria-label="NBA source rows">
   <table className="stats-table modern-table"><thead><tr>{columns.map(k=><th key={k} scope="col"
    aria-sort={sort===k?(asc?'ascending':'descending'):'none'}>
    <button onClick={()=>{setSort(k);setAsc(k===sort?!asc:false);setPage(0)}}>{human(k)}{sort===k?(asc?' ↑':' ↓'):''}</button>
   </th>)}</tr></thead>
   <tbody>{selected.slice(offset,offset+25).map((r,i)=><tr key={i}>{columns.map(k=><td key={k}>{value(r[k])}</td>)}</tr>)}</tbody></table>
  </div>
 </>;
}

export function ModernTables({index}:{index:ModernIndex}){
 const [open,setOpen]=useState(false),[feed,setFeed]=useState(''),[key,setKey]=useState('');
 const [loaded,setLoaded]=useState<{file:string;rows:JsonRow[]}|null>(null),[error,setError]=useState('');
 const endpoints=[...new Set(index.tables.map(t=>index.sources[t.request].endpoint))];
 const tables=index.tables.filter(t=>index.sources[t.request].endpoint===(feed||endpoints[0]));
 const current=tables.find(t=>t.path===key)??tables[0];
 const path=current?.path;
 useEffect(()=>{
  if(!open||!path)return;
  const controller=new AbortController();
  setError('');setLoaded(null);
  getJson(modernPath(index,path),controller.signal).then(rows=>{
   if(!Array.isArray(rows)||rows.length!==current.count||rows.some(r=>!r||typeof r!=='object'||Array.isArray(r)))
    throw Error('NBA table does not match the source index.');
   if(!controller.signal.aborted)setLoaded({file:path,rows});
  }).catch(e=>{if(!controller.signal.aborted)setError(String(e))});
  return ()=>controller.abort();
 },[open,index,path,current?.count]);
 if(!current)return null;
 const source=index.sources[current.request];
 const split=(t:typeof current)=>{
  const {variant,parameters}=index.sources[t.request];
  const filter=Object.entries(parameters).find(([key])=>/^(shot_clock_range|dribble_range|close_def_dist_range|touch_time_range)/.test(key));
  return filter?human(filter[0].replace('_nullable',''))+' · '+filter[1]:human(variant);
 };
 return <details className="panel modern-panel" onToggle={e=>setOpen(e.currentTarget.open)}>
  <summary>NBA source tables · {index.season} {index.segment} · {index.tables.length} tables</summary>
  <div className="toolbar">
   <label>Source<select value={feed||endpoints[0]} onChange={e=>{setFeed(e.target.value);setKey('')}}>
    {endpoints.map(x=><option key={x} value={x}>{human(x)}</option>)}</select></label>
   <label>Split<select value={current.path} onChange={e=>setKey(e.target.value)}>
    {tables.map(t=><option key={t.request+t.dataset} value={t.path}>{split(t)} · {t.dataset}</option>)}</select></label>
  </div>
  <p className="subtle">NBA Stats · {source.captured.slice(0,10)} · source units {String(source.parameters.per_mode_detailed??source.parameters.per_mode_simple??'as reported')}{source.endpoint==='lineups'&&current.count>=2000?' · row limit reached, partial coverage':''}</p>
  {error?<p role="alert">{error}</p>:loaded?.file===path?<SourceTable key={path} rows={loaded.rows}/>:<p role="status">Loading NBA rows…</p>}
 </details>;
}
