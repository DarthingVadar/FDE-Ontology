// 生成 ontology/supplychain/data.ttl（确定性，可重复运行）
// 输入：data/materials.csv（外购物料与采购提前期）、data/bom.csv（产品到外购物料的组成关系）
// 输出：ontology/supplychain/data.ttl
//
// 生成口径（不在此处新造语义）：
//   1) 只给「外购物料」建供货方案；自制件/产品由产品本体回答，不重复建模；
//   2) 每个物料 1~3 个供货方案，份额之和恒为 100；主供一定可接单，备选/临时有少量停用；
//   3) 供应商按区域分配；采购提前期 <15 天的物料不分配给海外供应商，<10 天不分配给西南，
//      保证「报价提前期 + 运输天数」不会明显短于产品本体的采购提前期；
//   4) 主供报价提前期 = 产品本体采购提前期 - 该线路运输天数；备选在此基础上加 4~12 天；
//   5) 单源判定只数「可接单」的供应商；停用的备选不算第二来源；
//   6) 供应商名称脱敏为「区域 + 品类 + 序号」，不生成真实企业名、价格或合同。

import { readFileSync, writeFileSync } from 'node:fs';

const NS_SC = 'https://ontologyworkshop.example.org/sc#';
const NS_SCD = 'https://ontologyworkshop.example.org/sc/data#';
const NS_OAD = 'https://ontologyworkshop.example.org/oa/data#';

function parseCsv(path) {
  const text = readFileSync(path, 'utf8').replace(/^\uFEFF/, '');
  const rows = [];
  let row = [], field = '', quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') { field += '"'; i++; }
      else if (ch === '"') quoted = false;
      else field += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === ',') { row.push(field); field = ''; }
    else if (ch === '\n') { row.push(field); rows.push(row); row = []; field = ''; }
    else if (ch === '\r') { /* skip */ }
    else field += ch;
  }
  if (field.length || row.length) { row.push(field); rows.push(row); }
  const header = rows.shift();
  return rows.filter((r) => r.length === header.length).map((r) => Object.fromEntries(header.map((h, i) => [h, r[i]])));
}

// FNV-1a：跨平台稳定，不依赖 Node 的随机源
function hash(s) {
  let h = 2166136261 >>> 0;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return h >>> 0;
}
const pick = (arr, h) => arr[h % arr.length];
const int = (v) => String(Math.trunc(Number(v)));
const dec = (v, digits = 3) => Number(v).toFixed(digits).replace(/0+$/, '').replace(/\.$/, '.0');

const materials = parseCsv('data/materials.csv');
const bom = parseCsv('data/bom.csv');
const purchased = materials.filter((r) => r['物料类型'] === '外购物料');
if (purchased.length === 0) throw new Error('materials.csv 中没有外购物料');

const byCode = new Map(materials.map((r) => [r['物料编码'], r]));
const children = new Map();
for (const e of bom) {
  const p = e['上级物料编码'];
  if (!children.has(p)) children.set(p, []);
  children.get(p).push(e['下级物料编码']);
}
const reachable = (root) => {
  const out = new Set();
  const walk = (code) => {
    for (const c of children.get(code) || []) {
      const row = byCode.get(c);
      if (!row) continue;
      if (row['物料类型'] === '外购物料') out.add(c);
      else walk(c);
    }
  };
  walk(root);
  return out;
};

const REGIONS = [
  { key: 'east', code: 'RG-EAST', name: '华东' },
  { key: 'south', code: 'RG-SOUTH', name: '华南' },
  { key: 'north', code: 'RG-NORTH', name: '华北' },
  { key: 'central', code: 'RG-CENTRAL', name: '华中' },
  { key: 'west', code: 'RG-WEST', name: '西南' },
  { key: 'oversea', code: 'RG-OVERSEA', name: '海外' },
];
const REGION_BY_KEY = new Map(REGIONS.map((r) => [r.key, r]));

const WAREHOUSES = [
  { key: 'east', code: 'WH-EAST', name: '华东主仓', type: '工厂仓', region: 'east' },
  { key: 'south', code: 'WH-SOUTH', name: '华南备仓', type: '区域仓', region: 'south' },
  { key: 'north', code: 'WH-NORTH', name: '华北中转仓', type: '中转仓', region: 'north' },
];
const WAREHOUSE_BY_KEY = new Map(WAREHOUSES.map((w) => [w.key, w]));

const LANES = {
  east: { code: 'LN-EAST', mode: 'ModeRoad', modeLabel: '公路', transitDays: 2, distanceKm: 780, to: 'east' },
  south: { code: 'LN-SOUTH', mode: 'ModeRoad', modeLabel: '公路', transitDays: 3, distanceKm: 1250, to: 'south' },
  north: { code: 'LN-NORTH', mode: 'ModeRoad', modeLabel: '公路', transitDays: 2, distanceKm: 620, to: 'north' },
  central: { code: 'LN-CENTRAL', mode: 'ModeRail', modeLabel: '铁路', transitDays: 4, distanceKm: 980, to: 'east' },
  west: { code: 'LN-WEST', mode: 'ModeRail', modeLabel: '铁路', transitDays: 6, distanceKm: 1850, to: 'east' },
  oversea: { code: 'LN-OVERSEA', mode: 'ModeSea', modeLabel: '海运', transitDays: 12, distanceKm: 6200, to: 'east' },
};

const CATEGORIES = ['电子', '结构', '动力', '包装', '线缆', '紧固', '光电', '复合材料'];
const SUPPLIERS = [];
for (let i = 0; i < 24; i++) {
  const region = REGIONS[i % REGIONS.length];
  const seq = Math.floor(i / REGIONS.length) + 1;
  const risk = i % 11 === 0 ? 'high' : i % 4 === 0 ? 'medium' : 'low';
  const status = i % 13 === 0 ? 'probation' : i % 7 === 0 ? 'conditional' : 'qualified';
  let onTimeRate;
  if (risk === 'high') onTimeRate = 0.70 + ((i * 7) % 16) / 100;
  else if (risk === 'medium') onTimeRate = 0.84 + ((i * 5) % 10) / 100;
  else onTimeRate = 0.92 + ((i * 3) % 8) / 100;
  SUPPLIERS.push({
    code: `SUP${String(i + 1).padStart(4, '0')}`,
    name: `${region.name}${CATEGORIES[i % CATEGORIES.length]}供应商 ${String.fromCharCode(65 + seq)}`,
    region: region.key,
    tier: i % 3 === 0 ? 2 : 1,
    risk,
    status,
    onTimeRate: Math.min(0.995, onTimeRate),
    defectRate: 0.001 + ((i * 13) % 25) / 1000,
    lane: region.key,
  });
}

const RISK_LOCAL = { low: 'RiskLow', medium: 'RiskMedium', high: 'RiskHigh' };
const RISK_LABEL = { low: '低', medium: '中', high: '高' };
const STATUS_LOCAL = { qualified: 'StatusQualified', conditional: 'StatusConditional', probation: 'StatusProbation' };
const ROLE_LOCAL = ['RolePrimary', 'RoleBackup', 'RoleSpot'];
const ROLE_LABEL = ['主供', '备选', '临时'];
const MOQ = [50, 100, 200, 500, 1000];

const offers = [];
const offersByMaterial = new Map();
for (const row of purchased.sort((a, b) => a['物料编码'].localeCompare(b['物料编码']))) {
  const code = row['物料编码'];
  const leadProc = Math.max(1, Number(row['采购提前期天']) || 15);
  const allowed = SUPPLIERS.filter((s) => {
    if (leadProc < 15 && s.region === 'oversea') return false;
    if (leadProc < 10 && s.region === 'west') return false;
    return true;
  });
  const bucket = hash(`${code}:n`) % 100;
  const count = bucket < 62 ? 1 : bucket < 90 ? 2 : 3;

  const chosen = [];
  let idx = hash(`${code}:p`) % allowed.length;
  chosen.push(allowed[idx]);
  for (let i = 1; i < count; i++) {
    let guard = 0;
    do {
      idx = (idx + 1 + (hash(`${code}:b${i}`) % (allowed.length - 1))) % allowed.length;
      guard++;
    } while (chosen.includes(allowed[idx]) && guard < allowed.length * 2);
    chosen.push(allowed[idx]);
  }

  const lane = LANES[chosen[0].lane];
  const primaryLead = Math.max(1, leadProc - lane.transitDays);
  const shares = count === 1 ? [100] : count === 2 ? [65, 35] : [50, 30, 20];

  chosen.forEach((supplier, i) => {
    const supplierLane = LANES[supplier.lane];
    const quotedLeadDays = i === 0
      ? primaryLead
      : primaryLead + 4 + (hash(`${code}:lead${i}`) % 9);
    const active = i === 0 ? true : hash(`${code}:active${i}`) % 17 !== 0;
    const offer = {
      id: `SO-${code}-${i + 1}`,
      material: code,
      supplier,
      role: ROLE_LOCAL[i],
      roleLabel: ROLE_LABEL[i],
      share: shares[i],
      quotedLeadDays,
      transitDays: supplierLane.transitDays,
      totalLeadDays: quotedLeadDays + supplierLane.transitDays,
      moq: MOQ[hash(`${code}:moq${i}`) % MOQ.length],
      active,
      lane: supplierLane,
    };
    offers.push(offer);
    if (!offersByMaterial.has(code)) offersByMaterial.set(code, []);
    offersByMaterial.get(code).push(offer);
  });
}

// 份额自检：同一物料的计划份额之和必须为 100
for (const [code, list] of offersByMaterial) {
  const sum = list.reduce((a, x) => a + x.share, 0);
  if (sum !== 100) throw new Error(`${code} 份额之和 ${sum} != 100`);
}

const activeByMaterial = (code) => (offersByMaterial.get(code) || []).filter((o) => o.active);
const singleSource = (codes) => [...codes].filter((c) => activeByMaterial(c).length === 1);
const P5 = reachable('PR000005');
const P6 = reachable('PR000006');
const suppliersOf = (codes) => new Set([...codes].flatMap((c) => activeByMaterial(c).map((o) => o.supplier.code)));
const regionsOf = (codes) => new Set([...codes].flatMap((c) => activeByMaterial(c).map((o) => o.supplier.region)));
const highRiskPrimary = (codes) => new Set(
  [...codes].flatMap((c) => activeByMaterial(c)
    .filter((o) => o.role === 'RolePrimary' && o.supplier.risk === 'high')
    .map((o) => o.supplier.code))
);
const maxLead = (codes) => Math.max(...[...codes].flatMap((c) => activeByMaterial(c)
  .filter((o) => o.role === 'RolePrimary')
  .map((o) => o.totalLeadDays)));

const q = (v) => `"${String(v).replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
const lines = [];
const push = (s) => lines.push(s);

push('# 数据层：供应链本体 —— 由 data/gen-supplychain-data.mjs 自动生成，请勿手改。');
push('# 生成源：data/materials.csv（外购物料与采购提前期）、data/bom.csv（产品组成）。');
push('# 口径：供货方案是关系实体；份额之和恒为 100；单源只数可接单（offerActive=true）的供应商。');
push('# 脱敏：供应商为匿名样例，不含真实企业名、价格、合同与联系人。');
push('');
push(`@prefix sc:   <${NS_SC}> .`);
push(`@prefix scd:  <${NS_SCD}> .`);
push(`@prefix oa:   <https://ontologyworkshop.example.org/oa#> .`);
push(`@prefix oad:  <${NS_OAD}> .`);
push('@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .');
push('@prefix xsd:  <http://www.w3.org/2001/XMLSchema#> .');
push('');

push('### ------------------------------------------------------------ 区域');
push('');
for (const r of REGIONS) {
  push(`scd:region-${r.key} a sc:Region ;`);
  push(`    sc:regionCode ${q(r.code)} ;`);
  push(`    sc:regionName ${q(r.name)} .`);
  push('');
}

push('### ------------------------------------------------------------ 仓库');
push('');
for (const w of WAREHOUSES) {
  push(`scd:warehouse-${w.key} a sc:Warehouse ;`);
  push(`    sc:warehouseCode ${q(w.code)} ;`);
  push(`    sc:warehouseName ${q(w.name)} ;`);
  push(`    sc:warehouseType ${q(w.type)} ;`);
  push(`    sc:locatedIn scd:region-${w.region} .`);
  push('');
}

push('### ------------------------------------------------------------ 运输线路');
push('');
for (const r of REGIONS) {
  const l = LANES[r.key];
  const wh = WAREHOUSE_BY_KEY.get(l.to);
  push(`scd:lane-${r.key} a sc:TransportLane ;`);
  push(`    sc:laneCode ${q(l.code)} ;`);
  push(`    sc:transitDays ${int(l.transitDays)} ;`);
  push(`    sc:distanceKm ${int(l.distanceKm)} ;`);
  push(`    sc:viaMode sc:${l.mode} ;`);
  push(`    sc:fromRegion scd:region-${r.key} ;`);
  push(`    sc:toRegion scd:region-${wh.region} ;`);
  push(`    sc:toWarehouse scd:warehouse-${wh.key} .`);
  push('');
}

push('### ------------------------------------------------------------ 供应商（脱敏样例）');
push('');
for (const s of SUPPLIERS) {
  push(`scd:${s.code} a sc:Supplier ;`);
  push(`    sc:supplierCode ${q(s.code)} ;`);
  push(`    sc:supplierName ${q(s.name)} ;`);
  push(`    sc:supplierTier ${int(s.tier)} ;`);
  push(`    sc:onTimeRate ${dec(s.onTimeRate)} ;`);
  push(`    sc:defectRate ${dec(s.defectRate)} ;`);
  push(`    sc:hasSupplierStatus sc:${STATUS_LOCAL[s.status]} ;`);
  push(`    sc:riskLevel sc:${RISK_LOCAL[s.risk]} ;`);
  push(`    sc:locatedIn scd:region-${s.region} .`);
  push('');
}

push('### ------------------------------------------------------------ 供货方案（物料 × 供应商）');
push('');
for (const o of offers) {
  push(`scd:${o.id} a sc:SupplyOffer ;`);
  push(`    sc:offerCode ${q(o.id)} ;`);
  push(`    sc:suppliesMaterial oad:${o.material} ;`);
  push(`    sc:offeredBy scd:${o.supplier.code} ;`);
  push(`    sc:hasSupplyRole sc:${o.role} ;`);
  push(`    sc:allocationShare ${dec(o.share)} ;`);
  push(`    sc:quotedLeadDays ${int(o.quotedLeadDays)} ;`);
  push(`    sc:minimumOrderQty ${int(o.moq)} ;`);
  push(`    sc:offerActive ${o.active ? 'true' : 'false'} ;`);
  push(`    sc:usesLane scd:lane-${o.supplier.lane} .`);
  push('');
}

writeFileSync('ontology/supplychain/data.ttl', lines.join('\n'), 'utf8');

const p5Suppliers = suppliersOf(P5);
const p5Regions = regionsOf(P5);
const p5Single = singleSource(P5);
const p5High = highRiskPrimary(P5);
console.log('供货方案:', offers.length, '| 覆盖外购物料:', offersByMaterial.size, '/', purchased.length, '| 供应商:', SUPPLIERS.length);
console.log('单源物料（全部）:', singleSource(purchased.map((r) => r['物料编码'])).length, '/', purchased.length);
console.log(`PR000005 外购物料 ${P5.size} | 供应商 ${p5Suppliers.size} | 区域 ${p5Regions.size} | 单源 ${p5Single.length} | 高风险主供 ${p5High.size} | 最长提前期 ${maxLead(P5)} 天`);
console.log(`PR000006 外购物料 ${P6.size} | 供应商 ${suppliersOf(P6).size} | 区域 ${regionsOf(P6).size} | 单源 ${singleSource(P6).length} | 最长提前期 ${maxLead(P6)} 天`);
const m569 = offersByMaterial.get('MT000569') || [];
console.log('MT000569 方案:', m569.map((o) => `${o.supplier.code}/${o.roleLabel}/${o.share}%/${o.active ? '可接单' : '停用'}`).join(' | ') || '无');
console.log('高风险主供供应商:', [...p5High].sort().join(', '));
console.log('PR000005 覆盖区域:', [...p5Regions].sort().join(', '));
