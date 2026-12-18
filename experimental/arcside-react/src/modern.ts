import type {JsonRow,SeasonSnapshot,SeasonType} from './data';

export type ModernIndex={
 contract:'arcside-modern-v1';season:string;segment:SeasonType;
 identity_map?:Record<string,string>;
 bios?:Record<string,JsonRow>;bases?:Record<string,JsonRow>;players:Record<string,JsonRow>;stints:Record<string,Record<string,JsonRow>>;
 provider_sources?:Record<string,Record<string,{provider:string;sha256:string;source_url:string;version:string;definition:string;basis:string}>>;
 teams:Record<string,{metrics:JsonRow;abbr?:string}>;
 sources:Record<string,{endpoint:string;variant:string;rows:number;captured:string;parameters:JsonRow}>;
 tables:Array<{request:string;dataset:string;path:string;count:number}>;
 games:Record<string,string>;pairs:string|null;
};
const token=(raw:unknown)=>String(raw??'').replace(/\.0+$/,'');
const canonicalId=(profile:JsonRow)=>String(profile.player_id||profile.player_key||profile.id||'');
const nbaCandidates=(profile:JsonRow,id:string,index:ModernIndex)=>
 [profile.nba_id,profile.nba_player_id,id.match(/^nba_(?:player_)?(\d+)$/)?.[1],index.identity_map?.[id]]
 .map(token).filter(candidate=>/^[1-9]\d*$/.test(candidate));
export function mergeModern(snapshot:SeasonSnapshot,index:ModernIndex):SeasonSnapshot{
 if(index.contract!=='arcside-modern-v1'||snapshot.season_id!==index.season||snapshot.season_type!==index.segment)
  throw Error('Modern NBA source scope mismatch');
 const candidates=new Map<string,Set<string>>(),owners=new Map<string,Set<string>>();
 for(const profile of [...snapshot.players,...snapshot.player_season_totals]){
  const id=canonicalId(profile);
  if(!id)continue;
  const ids=candidates.get(id)??new Set<string>();
  for(const pid of nbaCandidates(profile,id,index)){
   ids.add(pid);
   const claims=owners.get(pid)??new Set<string>();claims.add(id);owners.set(pid,claims);
  }
  candidates.set(id,ids);
 }
 const ids=new Map<string,string>();
 for(const [id,claims] of candidates){
  if(claims.size!==1)continue;
  const pid=[...claims][0];
  if(owners.get(pid)?.size===1)ids.set(id,pid);
 }
 const abbr=new Map(Object.entries(index.teams).filter(([,t])=>t.abbr).map(([id,t])=>[t.abbr,id]));
 const totals=snapshot.player_season_totals.map(row=>{
  const id=canonicalId(row);
  const pid=ids.get(id);
  if(!pid)return {...row,modern_sample_status:candidates.get(id)?.size?'ambiguous identity':'unlinked identity'};
  const stints=Array.isArray(row.team_stints)?row.team_stints.map((stint:JsonRow)=>{
   const tid=abbr.get(String(stint.team_ids??stint.team_abbreviation??''));
   return tid&&String(stint.player_id??stint.id)===id?
    {...stint,modern:index.stints[pid]?.[tid]}:stint;
  }):row.team_stints;
  const base=index.bases?.[pid];
  const gp=row.games??row.gp??row.g;
  // Never combine a shorter canonical sample with missing totals from a full season.
  const mismatch=!base?'no NBA base':row.is_team_stint?'team stint':
   gp==null?'missing canonical games':Number(gp)!==Number(base.games)?'games mismatch':
   [[row.points??row.pts,base.points],[row.field_goal_attempts??row.fga,base.field_goal_attempts]]
    .some(([a,b])=>a!=null&&b!=null&&Number(a)!==Number(b))?'count mismatch':'aligned';
  const aligned=mismatch==='aligned';
  const bio=index.bios?.[pid];
  const modern={...index.players[pid]};
  // Provider exports are certified against exact NBA season games. Do not use
  // them for a team stint or a shorter historical player sample.
  if(!aligned)for(const key of Object.keys(index.provider_sources?.[pid]??{}))delete modern[key];
  return {...row,bio_college:row.bio_college??bio?.bio_college,bio_country:row.bio_country??bio?.bio_country,
   modern:index.players[pid]?modern:undefined,modern_player_id:pid,modern_sample_status:mismatch,modern_base:aligned?base:undefined,team_stints:stints};
 });
 return {...snapshot,player_season_totals:totals,modern:index};
}

export async function modernIndex(season:string,segment:SeasonType,signal?:AbortSignal):Promise<ModernIndex|null>{
 if(!/^\d{4}-\d\d$/.test(season)||season<'1996-97'||season>'2025-26')return null;
 try{
  const res=await fetch('/data/nba_static/modern/'+season+'/'+segment+'/index.json',{signal,credentials:'same-origin'});
  if(res.status===404)return null;
  if(!res.ok||!res.headers.get('content-type')?.includes('json'))return null;
  const data:ModernIndex=await res.json();
  if(data.contract!=='arcside-modern-v1'||data.season!==season||data.segment!==segment||
     !data.players||!data.teams||!data.stints||!data.games||!data.sources||!Array.isArray(data.tables))
   throw Error('Invalid NBA Stats publication');
  return data;
 }catch(e){
  if(signal?.aborted)throw e;
  console.warn('Optional NBA Stats supplement unavailable',e);
  return null;
 }
}
export function modernPath(index:ModernIndex,name:string){
 if(!/^[a-f0-9]{64}\.json$/.test(name))throw Error('Invalid NBA Stats file');
 return 'modern/'+index.season+'/'+index.segment+'/'+name;
}

