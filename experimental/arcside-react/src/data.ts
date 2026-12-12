import {mergeModern,modernIndex,modernPath} from './modern';
import type {ModernIndex} from './modern';
export type JsonRow = Record<string, unknown>;
export type SeasonType = 'regular' | 'playoffs';
export type RateBasis = 'perGame' | 'per36' | 'per48' | 'per75' | 'per100' | 'totals';
export interface Manifest {
  contract: string;
  static_schema_version: number;
  database_fingerprint: unknown;
  latest_season: string | null;
  season_count: number;
}
export interface Season { season_id: string; label?: string; start_year?: number; players?: number; }
export interface SeasonSnapshot {
  season_id: string;
  season_type: SeasonType;
  player_season_totals: JsonRow[];
  players: JsonRow[];
  modern?:ModernIndex;
  team_records?:JsonRow[];
  standings?:JsonRow[];
  teams?:JsonRow[];
  team_game_logs?:JsonRow[];
  source_season_id?: string;
}
const BASE = '/data/nba_static';
const version = 5;
export async function getJson(path: string, signal?: AbortSignal): Promise<unknown> {
  if (!/^[a-z0-9/_.-]+$/i.test(path) || path.includes('..')) throw Error('Invalid asset path');
  const res = await fetch(BASE + '/' + path, { signal, credentials: 'same-origin' });
  if (!res.ok) throw Error('Static source unavailable: ' + path + ' (' + res.status + '). Run the existing NBA static compiler first.');
  const type = res.headers.get('content-type') ?? '';
  if (!type.includes('json')) throw Error('Expected JSON at ' + path + '; received ' + type + '. Check static hosting.');
  return res.json();
}
function asObject(value: unknown): JsonRow {
  if (value === null || Array.isArray(value) || typeof value !== 'object') throw Error('Static NBA contract expected object.');
  return value as JsonRow;
}
function asRows(value: unknown, label: string): JsonRow[] {
  if (!Array.isArray(value) || value.some(x => !x || typeof x !== 'object' || Array.isArray(x))) {
    throw Error('Invalid NBA rows in ' + label);
  }
  return value as JsonRow[];
}
export async function getManifest(signal?: AbortSignal): Promise<Manifest> {
  const raw = asObject(await getJson('manifest.json', signal));
  if (raw.contract !== 'sports-terminal-static-nba-website-v5' || raw.static_schema_version !== version ||
      !raw.database_fingerprint || typeof raw.season_count !== 'number') {
    throw Error('Unsupported NBA static manifest. Expected verified v5 compiler output.');
  }
  return raw as unknown as Manifest;
}
export async function getSeasons(signal?: AbortSignal): Promise<Season[]> {
  const rows = asRows(await getJson('seasons.json', signal), 'seasons');
  return rows.map(r => {
    if (typeof r.season_id !== 'string' || !/^\d{4}-\d{2}$/.test(r.season_id)) throw Error('Malformed season ID.');
    return r as unknown as Season;
  }).sort((a,b) => b.season_id.localeCompare(a.season_id));
}
export async function getSeason(season: string, segment: SeasonType, signal?: AbortSignal): Promise<SeasonSnapshot> {
  if (!/^\d{4}-\d{2}$/.test(season)) throw Error('Invalid season.');
  const [data,index]=await Promise.all([getJson('seasons/'+season+'/'+segment+'.json',signal),modernIndex(season,segment,signal)]);
  const raw=asObject(data);
  if (raw.season_id !== season || raw.season_type !== segment) throw Error('Static season ID/segment mismatch.');
  const snapshot:SeasonSnapshot={
    season_id: season,
    season_type: segment,
    player_season_totals: asRows(raw.player_season_totals, 'player_season_totals'),
    players: asRows(raw.players ?? [], 'players'),
    team_records:asRows(raw.team_records??[], 'team_records'),
    standings:asRows(raw.standings??[], 'standings'),
    teams:asRows(raw.teams??[], 'teams'),
    team_game_logs:asRows(raw.team_game_logs??[], 'team_game_logs'),
    source_season_id: typeof raw.source_season_id === 'string' ? raw.source_season_id : undefined
  };
  return index?mergeModern(snapshot,index):snapshot;
}
export async function getPlayerIndex(signal?: AbortSignal): Promise<JsonRow[]> {
  return asRows(await getJson('players/index.json', signal), 'players/index');
}
export async function getPlayerDossier(playerKey: string, signal?: AbortSignal): Promise<JsonRow> {
  const index = await getPlayerIndex(signal);
  const record = index.find(row => row.player_key === playerKey || row.player_id === playerKey ||
    row.bref_id === playerKey || row.nba_id === playerKey);
  if (!record || typeof record.file !== 'string') throw Error('No canonical player dossier for ' + playerKey);
  return asObject(await getJson(record.file, signal));
}

export interface DatedContractRecord {
 id:string;player:string;team:string;salaries:Record<string,number>;
 guaranteed:number|null;sourceStatus:string;sourceLabel:string;
}
export interface DatedContractSnapshot {
 kind:'ARCSIDE_ORIGINAL_FLUTTER_2026_27_CONTRACT_SEED_V1';
 asOf:string;sourceNote:string;dartSeedSha256:string;records:DatedContractRecord[];
}
export async function getDatedContracts(signal?:AbortSignal):Promise<DatedContractSnapshot|null>{
 const res=await fetch('/data/phase3/2026-27-contracts.json',{signal,credentials:'same-origin'});
 if(res.status===404)return null;
 if(!res.ok)throw Error('Original Flutter 2026–27 contract snapshot could not be loaded: '+res.status);
 const raw=asObject(await res.json());
 if(raw.kind!=='ARCSIDE_ORIGINAL_FLUTTER_2026_27_CONTRACT_SEED_V1'||!Array.isArray(raw.records)||
    typeof raw.asOf!=='string'||typeof raw.dartSeedSha256!=='string')
  throw Error('Unverified dated contract seed response.');
 return raw as unknown as DatedContractSnapshot;
}
export async function getFrontOfficeContracts(signal?:AbortSignal):Promise<JsonRow[]>{
 const res=await fetch('/data/nba_static/front_office/contracts.json',{signal,credentials:'same-origin'});
 if(res.status===404)return [];
 if(!res.ok)throw Error('Front-office static contract read failed: '+res.status);
 const data=await res.json();
 return asRows(data,'front_office/contracts.json');
}


export interface TeamCapLedgerRecord {
 team:string;totalCap:number;active:number;dead:number;retained:number;capHolds:number;
 incompleteRosterCharges:number;salaryPosition:number;guaranteedSalary:number;
 salaryPositionDeadMoney:number;hardCap:'first'|'second'|null;
}
export interface TeamCapLedgerSnapshot {
 kind:'ARCSIDE_ORIGINAL_DART_TEAM_CAP_LEDGER_2026_27_V1';operatingSeason:'2026-27';
 source:string;sourceNote:string;dartSourceSha256:string;dartSalarySourceSha256:string;teams:TeamCapLedgerRecord[];
}
export async function getOriginalTeamCapLedger(signal?:AbortSignal):Promise<TeamCapLedgerSnapshot>{
 const res=await fetch('/data/phase3/2026-27-team-cap-ledger.json',{signal,credentials:'same-origin'});
 if(!res.ok)throw Error('Original Flutter cap ledger not available ('+res.status+')');
 const raw=asObject(await res.json());
 const teams=asRows(raw.teams,'original Flutter cap ledger');
 if(raw.kind!=='ARCSIDE_ORIGINAL_DART_TEAM_CAP_LEDGER_2026_27_V1'||
  raw.operatingSeason!=='2026-27'||typeof raw.dartSourceSha256!=='string'||
  typeof raw.dartSalarySourceSha256!=='string'||
  teams.length!==30||new Set(teams.map(x=>x.team)).size!==30||
  teams.some(x=>typeof x.team!=='string'||typeof x.salaryPosition!=='number'||
   !Number.isFinite(x.salaryPosition)||x.salaryPosition<=0||typeof x.totalCap!=='number'||
   !Number.isFinite(x.totalCap)||x.totalCap<=0||
   !['first','second',null].includes(x.hardCap as 'first'|'second'|null)))
  throw Error('Original team-cap source ledger failed contract validation.');
 return raw as unknown as TeamCapLedgerSnapshot;
}


export interface OriginalDraftAsset {
 id:string;team:string;year:number;round:1|2;label:string;description:string;
 tradable:boolean;frozen:boolean;conditional:boolean;swapRight:boolean;stepienSafe:boolean;
 protection:string|null;source:string;
}
export interface OriginalTradeException {
 id:string;team:string;expires:string;sourceTransaction:string;original:number;
 available:number;note:string|null;unusableAboveSecondApron:boolean;
}
export interface OriginalDraftExceptions {
 kind:'ARCSIDE_ORIGINAL_FLUTTER_DRAFT_TPE_2026_27_V1';sourceAsOf:string;
 firstSourceSha256:string;secondSourceSha256:string;tpeSourceSha256:string;
 draftAssets:OriginalDraftAsset[];exceptions:OriginalTradeException[];caveat:string;
}
export async function getOriginalDraftExceptions(signal?:AbortSignal):Promise<OriginalDraftExceptions>{
 const res=await fetch('/data/phase3/2026-27-draft-exceptions.json',
  {signal,credentials:'same-origin'});
 if(!res.ok)throw Error('Original Flutter draft/TPE source unavailable ('+res.status+')');
 const raw=asObject(await res.json()),draft=asRows(raw.draftAssets,'draft assets'),
  exceptions=asRows(raw.exceptions,'trade exceptions');
 if(raw.kind!=='ARCSIDE_ORIGINAL_FLUTTER_DRAFT_TPE_2026_27_V1'||
  typeof raw.firstSourceSha256!=='string'||typeof raw.secondSourceSha256!=='string'||
  typeof raw.tpeSourceSha256!=='string'||draft.length<380||exceptions.length<30||
  new Set(draft.map(a=>a.id)).size!==draft.length||
  draft.some(a=>typeof a.team!=='string'||typeof a.year!=='number'||
   ![1,2].includes(a.round as number)||typeof a.tradable!=='boolean')||
  exceptions.some(e=>typeof e.available!=='number'||!Number.isFinite(e.available)))
  throw Error('Original Flutter draft/TPE snapshot failed contract validation.');
 return raw as unknown as OriginalDraftExceptions;
}

export async function getGameIndex(signal?:AbortSignal):Promise<JsonRow[]> {
 return asRows(await getJson('games/index.json',signal),'games/index');
}
export async function getGameDetail(game:JsonRow,signal?:AbortSignal):Promise<JsonRow|null> {
 if(typeof game.file!=='string'||!game.file)return null;
 const original=asObject(await getJson(game.file,signal));
 const id=String(game.nba_game_id??'').padStart(10,'0');
 const season=String(game.season_id??'');
 if(!/^00[24]\d{7}$/.test(id)||!['regular','playoffs'].includes(String(game.season_type)))return original;
 const index=await modernIndex(season,game.season_type as SeasonType,signal);
 const file=index?.games[id];
 if(!index||!file)return original;
 try{
  const supplement=asObject(await getJson(modernPath(index,file),signal));
  if(supplement.game===id&&supplement.season===season&&supplement.segment===index.segment)
   return {...original,modernTables:asObject(supplement.tables)};
 }catch(e){if(signal?.aborted)throw e;console.warn('Game supplement unavailable',e)}
 return original;
}
export interface WithWithoutRow {
 team:string;player_id:string;teammate_id:string;minutes_with:number|null;minutes_without:number|null;
 with:Record<string,number|null>;without:Record<string,number|null>;
}
export interface WithWithoutData {
 available:boolean;source:string;rows:WithWithoutRow[];message:string;
 units?:string;coverage?:{canonical_games?:number;source_games?:number;games_with_stints?:number;accepted_periods?:number;verified_seconds?:number;score_verified_games?:number};
}
const asNullableNumber=(value:unknown):number|null=>{
 if(typeof value==='number'&&Number.isFinite(value))return value;
 if(typeof value==='string'&&value.trim()!==''&&Number.isFinite(Number(value)))return Number(value);
 return null;
};
export async function getWithWithout(season:string,segment:SeasonType,signal?:AbortSignal,team?:string):Promise<WithWithoutData>{
 const index=team?await modernIndex(season,segment,signal):null;
 if(index?.pairs){
  try{
   const split=asObject(await getJson(modernPath(index,index.pairs),signal));
   if(split.season===season&&split.segment===segment){
    const rows=asRows(split.rows,'NBA lineup pairs').filter(row=>row.team===team);
    if(rows.length)return {available:true,source:'NBA Stats · five-player lineups',units:'nba_lineups_per36',
     rows:rows as unknown as WithWithoutRow[],message:rows.some(r=>asObject(r.with).pts!=null)?'':'Team scoring did not reconcile. Only minutes are available.'};
   }
  }catch(e){if(signal?.aborted)throw e;console.warn('Lineup supplement unavailable',e)}
 }
 if(!/^\d{4}-\d{2}$/.test(season))throw Error('Invalid lineup season');
 const path='lineups/'+season+'/'+segment+'/with_without.json';
 const res=await fetch(BASE+'/'+path,{signal,credentials:'same-origin'});
 if(res.status===404)return {available:false,source:'',rows:[],message:'Lineup stint / play-by-play splits have not been materialized for this season yet.'};
 if(!res.ok)return {available:false,source:'',rows:[],message:'With/without dataset is unavailable ('+res.status+').'};
 if(!(res.headers.get('content-type')??'').includes('json'))return {available:false,source:'',rows:[],message:'Lineup split data has not been published for this season.'};
 const raw=asObject(await res.json());
 const data=asRows(raw.rows??[],'lineups');
 const records=data.map(row=>{
  const statMap=(obj:unknown):Record<string,number|null>=>!obj||Array.isArray(obj)||typeof obj!=='object'?{}:
   Object.fromEntries(Object.entries(obj).map(([key,val])=>[key,asNullableNumber(val)]));
  return {team:String(row.team??''),player_id:String(row.player_id??''),teammate_id:String(row.teammate_id??''),
   minutes_with:asNullableNumber(row.minutes_with),minutes_without:asNullableNumber(row.minutes_without),
   with:statMap(row.with),without:statMap(row.without)};
 });
 const cover=raw.coverage&&typeof raw.coverage==='object'&&!Array.isArray(raw.coverage)?raw.coverage:{};
 const numberField=(name:string)=>asNullableNumber((cover as Record<string,unknown>)[name])??undefined;
 return {available:records.length>0,source:String(raw.source??''),rows:records,
  units:String(raw.units??''),coverage:{canonical_games:numberField('canonical_games'),source_games:numberField('source_games'),
   games_with_stints:numberField('games_with_stints'),accepted_periods:numberField('accepted_periods'),
   verified_seconds:numberField('verified_seconds'),score_verified_games:numberField('score_verified_games')},
  message:records.length?'':'The lineup split file is present but contains no player-pair rows.'};
}

/** Original Flutter WebsiteNbaStaticRepository teamIndex/teamDossier contract. */
export async function getTeamIndex(signal?:AbortSignal):Promise<JsonRow[]>{
 return asRows(await getJson('teams/index.json',signal),'teams/index');
}
export function resolveTeamIndex(index:JsonRow[],requested:string):JsonRow|null{
 const token=(v:unknown)=>String(v??'').toLowerCase().replace(/[^a-z0-9]/g,'');
 const needle=token(requested);
 if(!needle)return null;
 let best:JsonRow|null=null,score=-1,latest=-1;
 for(const item of index){
  const key=token(item.team_key),abbr=token(item.abbreviation),
   name=token(item.canonical_name),franchise=token(item.franchise_key);
  let rank=-1;
  if(key===needle)rank=100;
  else if(abbr===needle)rank=95;
  else if(name===needle)rank=90;
  else if(key.endsWith(needle)||key.includes(needle))rank=75;
  else if(franchise===needle||franchise.endsWith(needle))rank=70;
  else if(name.includes(needle)||needle.includes(name)&&name.length>0)rank=60;
  if(rank<0)continue;
  const season=String(item.active_to??'').match(/^\d{4}/);
  const year=season?Number(season[0]):9999;
  if(rank>score||rank===score&&year>latest){best=item;score=rank;latest=year}
 }
 return best;
}
export async function getTeamDossier(key:string,index?:JsonRow[],signal?:AbortSignal):Promise<JsonRow>{
 const entries=index??await getTeamIndex(signal);
 const item=resolveTeamIndex(entries,key);
 if(!item||typeof item.file!=='string'||!item.file)throw Error('Original team dossier unavailable: '+key);
 return asObject(await getJson(item.file,signal));
}
export async function getGamePlayByPlay(game:JsonRow,signal?:AbortSignal):Promise<JsonRow[]>{
 if(typeof game.pbp_file!=='string'||!game.pbp_file)return [];
 return asRows(asObject(await getJson(game.pbp_file,signal)).rows,'game play-by-play rows');
}
