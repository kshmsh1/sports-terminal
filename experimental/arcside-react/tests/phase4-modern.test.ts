import {afterEach,describe,expect,it,vi} from 'vitest';
import {mergeModern, modernIndex, modernPath} from '../src/modern';
import type {ModernIndex} from '../src/modern';
import type {SeasonSnapshot} from '../src/data';
import {getWithWithout,getGameDetail} from '../src/data';
import {buildRows,stintRows} from '../src/engine';
import {metricValue,researchMetricKeys,researchMetricValue,researchMetricFormat} from '../src/metricValue';
import {buildTeamRows} from '../src/ComparisonWorkspaces';

const file='a'.repeat(64)+'.json';
const index:ModernIndex={
 contract:'arcside-modern-v1',season:'2025-26',segment:'regular',games:{'0022500001':file},
 players:{'23':{deflections_pg:2.5,usage:0.23,drive_ppg:0,pace:104}},
 bases:{'23':{games:2,points:32,assists:11}},
 stints:{'23':{'7':{isolation_ppp:1.15}}},
 teams:{'7':{abbr:'AAA',metrics:{pace:104,net_rating:3}},'8':{abbr:'BBB',metrics:{}}},
 tables:[],sources:{},pairs:file
};
const snapshot:SeasonSnapshot={
 season_id:'2025-26',season_type:'regular',players:[{player_id:'p',nba_id:'23'}],
 player_season_totals:[{player_id:'p',games:2,points:32,team_ids:'AAA BBB',
  team_stints:[{player_id:'p',team_ids:'AAA'},{player_id:'p',team_ids:'BBB'}]}],
 team_records:[{team_id:'nba_team_7',pace:99}]
};
const response=(obj:unknown)=>new Response(JSON.stringify(obj),{headers:{'content-type':'application/json'}});
afterEach(()=>vi.unstubAllGlobals());
describe('NBA Stats overlay',()=>{
 it('preserves original totals and uses the requested rate for missing totals only',()=>{
  const merged=mergeModern(snapshot,index);
  const [row]=buildRows(merged,'perGame');
  expect(row.values.pts).toBe(16);
  expect(row.values.ast).toBe(5.5);
  expect(row.values.drive_ppg).toBe(0);
  expect(row.values.usage).toBe(.23);
  expect(metricValue(row,'deflections_pg')).toBe(2.5);
  expect(metricValue(row,'isolation_ppp')).toBeNull();
  expect(stintRows(row,'perGame').map(s=>metricValue(s,'isolation_ppp'))).toEqual([1.15,null]);
  expect(snapshot.player_season_totals[0].modern).toBeUndefined();
  expect(buildTeamRows(merged)[0].values).toMatchObject({pace:99,net_rtg:3});
 });
 it('prevents season mismatch, cross-player joins and mismatched totals',()=>{
  expect(()=>mergeModern(snapshot,{...index,segment:'playoffs'})).toThrow();
  const conflict={...snapshot,players:[...snapshot.players,{player_id:'q',nba_id:'23'}]};
  expect(buildRows(mergeModern(conflict,index),'totals')[0].values.drive_ppg).toBeNull();
  const partial={...snapshot,player_season_totals:[{player_id:'p',games:1}]};
  expect(buildRows(mergeModern(partial,index),'totals')[0].values.ast).toBeNull();
  expect(()=>modernPath(index,'../file.json')).toThrow();
 });
 it('links exact canonical xrefs and refuses conflicting IDs or totals',()=>{
  const raw={...snapshot,players:[{player_id:'p',nba_id:''}]};
  const [row]=buildRows(mergeModern(raw,{...index,identity_map:{p:'23'}}),'totals');
  expect(row.values.ast).toBe(11);
  expect(buildRows(mergeModern(snapshot,{...index,identity_map:{p:'24'}}),'totals')[0].values.ast).toBeNull();
  const different={...index,bases:{'23':{games:2,points:12,assists:11}}};
  expect(buildRows(mergeModern(snapshot,different),'totals')[0].values.ast).toBeNull();
 });
 it('exposes non-engine catalog values to Compare and Visualization',()=>{
  const newIndex={...index,players:{'23':{clutch_fga:12,three_dfg_pct:.005}}};
  const [row]=buildRows(mergeModern(snapshot,newIndex),'perGame');
  expect(researchMetricKeys).toContain('clutch_fga');
  expect(researchMetricValue(row,'clutch_fga')).toBe(12);
  expect(researchMetricValue(row,'three_dfg_pct')).toBe(.005);
  expect(researchMetricFormat('three_dfg_pct',.005)).toBe('0.5%');
 });
 it('keeps optional data optional and excludes later seasons',async()=>{
  const fetch=vi.fn().mockResolvedValue(new Response(null,{status:404}));
  vi.stubGlobal('fetch',fetch);
  expect(await modernIndex('2026-27','regular')).toBeNull();
  expect(fetch).not.toHaveBeenCalled();
  expect(await modernIndex('2025-26','regular')).toBeNull();
 });
 it('uses verified pairs for the selected team and retains PBP fallback',async()=>{
  const fetch=vi.fn().mockResolvedValueOnce(response(index)).mockResolvedValueOnce(response({
   season:index.season,segment:'regular',rows:[{team:'AAA',player_id:'23',teammate_id:'22',with:{},without:{}}]
  })).mockResolvedValueOnce(response(index)).mockResolvedValueOnce(response({season:index.season,segment:'regular',rows:[]}))
    .mockResolvedValueOnce(response({source:'PBP',rows:[]}));
  vi.stubGlobal('fetch',fetch);
  const a=await getWithWithout(index.season,'regular',undefined,'AAA');
  expect(a.units).toBe('nba_lineups_per36');
  expect(a.message).toContain('minutes');
  expect((await getWithWithout(index.season,'regular',undefined,'BBB')).source).toBe('PBP');
 });
 it('rejects a different game in an otherwise valid supplemental shard',async()=>{
  vi.stubGlobal('fetch',vi.fn().mockResolvedValueOnce(response({player_box_scores:[{}]}))
   .mockResolvedValueOnce(response(index)).mockResolvedValueOnce(response({season:index.season,segment:'regular',
    game:'0022500002',tables:{advanced:[{}]}})));
  const detail=await getGameDetail({file:'games/g.json',nba_game_id:22500001,season_id:index.season,season_type:'regular'});
  expect(detail).toEqual({player_box_scores:[{}]});
 });
});
