// 生成 ontology/data.ttl（确定性，可重复运行）
// 输入：data/materials.csv、data/bom.csv（由 data/gen-materials.mjs 产出）
// 输出：ontology/data.ttl
//
// 生成口径（均取自 docs/oa/ 的裁决，不在此处新造语义）：
//   1) 物料类型 → oa:InHouseItem / oa:PurchasedItem（产品同时是 oa:Product）；
//   2) 成品库存数 → 产品行的 FinishedStock；物料库存数 → 其余行的 MaterialStock；
//   3) 结构边 → hasChildMaterial / hasParentMaterial / dependsOn；
//   4) 物料用量 = 该产品到该外购物料的所有路径「单件用量连乘」之和；
//   5) 状态按事实派生（规则见 deriveStatus，仅生成期使用，不进本体）：
//        外购：无 PO → 待申请采购；有 PO 且库存>0 → 已入库；有 PO 无库存但在途 → 采购中
//        自制：有库存 → 已生产；下级全部有库存 → 已齐套可生产；否则 → 依赖物料未齐套
//        齐套只认已入库：在途不参与 ready()（业务方 2026-12-05）
//   6) 需求预测放 2 条模拟单，供 CQ-01 绑定与 CQ-04 追溯。

import { readFileSync, writeFileSync } from 'node:fs';

const NS_OA = 'https://ontologyworkshop.example.org/oa#';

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

const esc = (v) => String(v).replace(/\\/g, '\\\\').replace(/"/g, '\\"');
const q = (v) => `"${esc(v)}"`;
const num = (v) => (v === '' || v == null ? null : Number(v));
const int = (v) => (v === '' || v == null ? null : String(Math.trunc(Number(v))));

const matRows = parseCsv('data/materials.csv');
const bomRows = parseCsv('data/bom.csv');

const nodes = new Map();
for (const r of matRows) {
  const code = r['物料编码'];
  nodes.set(code, {
    code,
    name: r['物料名称'],
    type: r['物料类型'],
    level: Number(r['层级']),
    line: r['产品线'],
    unit: r['单位'],
    finished: num(r['成品库存数']),
    stock: num(r['物料库存数']),
    wip: num(r['在制数']) ?? 0,
    transit: num(r['在途数']) ?? 0,
    eta: r['在途预计到货日'] || '',
    po: r['是否已下采购PO'] === '是' ? true : r['是否已下采购PO'] === '否' ? false : null,
    leadProc: num(r['采购提前期天']),
    leadMake: num(r['自制提前期天']),
    children: [],
  });
}
for (const r of bomRows) {
  const parent = nodes.get(r['上级物料编码']);
  const child = nodes.get(r['下级物料编码']);
  if (!parent || !child) throw new Error(`BOM 引用了不存在的编码: ${r['上级物料编码']} -> ${r['下级物料编码']}`);
  parent.children.push([child, Number(r['单件用量'])]);
}

const products = [...nodes.values()].filter((n) => n.type === '自制件' && n.level === 1);
if (products.length !== 2) throw new Error(`产品数异常: ${products.length}`);

// 物料用量：产品 × 外购物料，Σ(路径连乘)
const usage = new Map();
for (const p of products) {
  const acc = new Map();
  const walk = (node, qty, guard) => {
    if (guard > 10) throw new Error('组成结构出现环或过深');
    if (node.type === '外购物料') {
      acc.set(node.code, (acc.get(node.code) || 0) + qty);
      return;
    }
    for (const [child, usageQty] of node.children) walk(child, qty * usageQty, guard + 1);
  };
  walk(p, 1, 0);
  for (const [code, unitUsage] of acc) usage.set(`${p.code}|${code}`, { product: p.code, material: code, unitUsage });
  if (acc.size === 0) throw new Error(`${p.code} 没有展开出外购物料`);
}

// 状态派生（仅生成期规则）
const readyMemo = new Map();
const ready = (n) => {
  if (readyMemo.has(n.code)) return readyMemo.get(n.code);
  let ok;
  if (n.type === '外购物料') ok = (n.stock || 0) > 0;
  else ok = n.children.length > 0 && n.children.every(([c]) => ready(c));
  readyMemo.set(n.code, ok);
  return ok;
};

const STATUS = {
  produced: 'oa:StatusProduced',
  ready: 'oa:StatusReadyToProduce',
  notReady: 'oa:StatusDependencyNotReady',
  inStock: 'oa:StatusDependencyInStock',
  purchasing: 'oa:StatusDependencyPurchasing',
  toRequest: 'oa:StatusDependencyToRequest',
  demandConfirmed: 'oa:StatusDependencyDemandConfirmed',
};

const deriveStatus = (n) => {
  if (n.type === '外购物料') {
    if (n.po === false) return STATUS.toRequest;
    if ((n.stock || 0) > 0) return STATUS.inStock;
    if (n.transit > 0) return STATUS.purchasing;
    return STATUS.inStock;
  }
  if ((n.finished || 0) > 0 || (n.stock || 0) > 0) return STATUS.produced;
  return ready(n) ? STATUS.ready : STATUS.notReady;
};

const lines = [];
const push = (s) => lines.push(s);

push('# 数据层：无人机制造本体（navigation / drone）—— 由 data/gen-ontology-data.mjs 自动生成，请勿手改。');
push('# 生成源：data/materials.csv、data/bom.csv（模拟数据，见 Agent-Design-Card「数据与授权」）。');
push('# 口径：裁决 #13 口径 A —— 当前可供应 = 成品库存；理论可生产 = 成品库存 + 按物料库存可生产数；');
push('#       在制、在途只作参考，不进两口径，也不参与齐套（齐套只认已入库）。');
push('');
push(`@prefix oa:   <${NS_OA}> .`);
push('@prefix oad:  <https://ontologyworkshop.example.org/oa/data#> .');
push('@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .');
push('@prefix xsd:  <http://www.w3.org/2001/XMLSchema#> .');
push('');

const statusCount = new Map();
for (const n of [...nodes.values()].sort((a, b) => a.code.localeCompare(b.code))) {
  const status = deriveStatus(n);
  statusCount.set(status, (statusCount.get(status) || 0) + 1);
  const types = n.type === '外购物料' ? 'oa:PurchasedItem' : n.level === 1 ? 'oa:InHouseItem, oa:Product' : 'oa:InHouseItem';
  push(`oad:${n.code} a ${types} ;`);
  push(`    oa:materialCode ${q(n.code)} ;`);
  push(`    oa:materialName ${q(n.name)} ;`);
  push(`    oa:unitName ${q(n.unit)} ;`);
  push(`    oa:materialLevel ${int(n.level)} ;`);
  if (n.type === '外购物料') {
    push(`    oa:poIssued ${n.po ? 'true' : 'false'} ;`);
    push(`    oa:procurementLeadDays ${int(n.leadProc)} ;`);
    push(`    oa:transitQty ${int(n.transit)} ;`);
    if (n.eta) push(`    oa:transitEta ${q(n.eta)}^^xsd:date ;`);
  } else {
    push(`    oa:productionLeadDays ${int(n.leadMake)} ;`);
    push(`    oa:wipQty ${int(n.wip)} ;`);
  }
  push(`    oa:hasStock oad:stock-${n.code} ;`);
  push(`    oa:hasStatus ${status} .`);
  push('');
  const stockType = n.level === 1 ? 'oa:FinishedStock' : 'oa:MaterialStock';
  const stockQty = n.level === 1 ? n.finished : n.stock;
  push(`oad:stock-${n.code} a ${stockType} ;`);
  push(`    oa:stockQty ${int(stockQty)} .`);
  push('');
}

push('### ------------------------------------------------------------ 组成关系（结构 + 依赖）');
push('');
for (const parent of [...nodes.values()].sort((a, b) => a.code.localeCompare(b.code))) {
  for (const [child] of parent.children) {
    push(`oad:${parent.code} oa:hasChildMaterial oad:${child.code} ;`);
    push(`    oa:dependsOn oad:${child.code} .`);
    push(`oad:${child.code} oa:hasParentMaterial oad:${parent.code} .`);
  }
}
push('');

push('### ------------------------------------------------------------ 物料用量（产品 × 外购物料）');
push('');
for (const u of [...usage.values()].sort((a, b) => (a.product + a.material).localeCompare(b.product + b.material))) {
  push(`oad:usage-${u.product}-${u.material} a oa:MaterialUsage ;`);
  push(`    oa:usageOfProduct oad:${u.product} ;`);
  push(`    oa:usageOfMaterial oad:${u.material} ;`);
  push(`    oa:unitUsage ${u.unitUsage} .`);
}
push('');

push('### ------------------------------------------------------------ 需求预测（模拟单，2 条）');
push('');
push('oad:forecast-001 a oa:DemandForecast ;');
push('    oa:forecastNo "DF-2026-001" ;');
push('    oa:demandQty 50 ;');
push('    oa:requiredDate "2027-02-05"^^xsd:date ;');
push('    oa:forecastProduct oad:PR000005 .');
push('');
push('oad:forecast-002 a oa:DemandForecast ;');
push('    oa:forecastNo "DF-2026-002" ;');
push('    oa:demandQty 20 ;');
push('    oa:requiredDate "2027-03-10"^^xsd:date ;');
push('    oa:forecastProduct oad:PR000006 .');
push('');

writeFileSync('ontology/data.ttl', lines.join('\n'), 'utf8');

const typeCount = [...nodes.values()].reduce((m, n) => ((m[n.type] = (m[n.type] || 0) + 1), m), {});
console.log('data.ttl 已生成：物料', nodes.size, '| 组成边', bomRows.length, '| 物料用量', usage.size, '| 需求单 2');
console.log('类型分布:', JSON.stringify(typeCount), '| 状态分布:', JSON.stringify(Object.fromEntries([...statusCount].map(([k, v]) => [k.replace('oa:Status', ''), v]))));
console.log('用量样例:', [...usage.values()].slice(0, 2).map((u) => `${u.product}×${u.material}=${u.unitUsage}`).join(' | '));
