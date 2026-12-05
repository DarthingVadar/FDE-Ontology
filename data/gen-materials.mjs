// 生成模拟物料主数据与 BOM 组成关系（确定性，可重复运行）
// 规则：编码 [A-Z]{2}[0-9]{6}，PR=产品、MT=物料；后 6 位全局唯一（PR/MT 共用号段）
// 结构：2 条产品线 × 1 个整机，3-5 级；自制件为内部节点，外购物料为叶子；含少量跨产品通用件
// 名称：每个零件类别只配它自己的规格与单位，避免"二极管 3.7V 2200mAh"这类乱搭
// 库存：按裁决 #13 口径 A 分两列——产品行的"成品库存数"是当前可供应量；
//       其余行的"物料库存数"才是算可生产量的输入；两列不共用一个数，避免重复计数
// 口径：当前可供应 = 成品库存；理论可生产 = 成品库存 + 按物料库存可生产数（逐层取瓶颈）；
//       在制、在途只作参考，不进任何口径
// 输出：data/materials.csv、data/bom.csv（UTF-8 带 BOM，便于 Excel 直接打开）

import { writeFileSync } from 'node:fs';

let s = 20261205 >>> 0;
function rnd() {
  s ^= s << 13; s >>>= 0;
  s ^= s >>> 17;
  s ^= s << 5; s >>>= 0;
  return s / 4294967296;
}
const ri = (a, b) => a + Math.floor(rnd() * (b - a + 1));
const pick = (arr) => arr[Math.floor(rnd() * arr.length)];
// 模拟基准日 2026-12-05；在途预计到货日落在 3-120 天后
const T0 = Date.UTC(2026, 11, 5);
const fmtDate = (days) => new Date(T0 + days * 86400000).toISOString().slice(0, 10);

const TOTAL = 2000;

const MODULES = {
  无人机: ['结构模块', '动力模块', '飞控模块', '导航模块', '通信模块', '载荷模块', '电源模块', '地面站模块', '包装模块', '工装模块', '起落模块', '任务模块'],
  导航: ['天线模块', '射频模块', '基带模块', '主控模块', '显示模块', '结构模块', '电源模块', '线缆模块', '按键模块', '包装模块', '散热模块', '支架模块'],
};
const ASSEMBLIES = {
  无人机: ['机臂组件', '电机组件', '桨叶组件', '飞控板组件', '电池组件', '云台组件', '相机组件', '图传组件', '天线组件', '起落架组件', '机架组件', '线束组件', '包装组件', '紧固组件', '散热组件'],
  导航: ['天线组件', '射频前端组件', '基带板组件', '主控板组件', '显示屏组件', '触摸屏组件', '外壳组件', '按键组件', '电源组件', '线束组件', '支架组件', '密封组件'],
};

// 零件类别 → 只属于它的规格与单位
const PART4 = [
  { n: '轴承座', specs: ['Φ20', 'Φ25', 'Φ30'], unit: '件' },
  { n: '端盖', specs: ['Φ60', 'Φ80'], unit: '件' },
  { n: '齿轮', specs: ['M1.5 Z20', 'M2 Z24'], unit: '件' },
  { n: '轴承', specs: ['6203', '6204', '6005'], unit: '个' },
  { n: 'PCB板', specs: ['4层 80×60', '6层 100×80'], unit: '片' },
  { n: '连接器', specs: ['XH2.54-4P', 'XH2.54-6P', 'SM-2P'], unit: '个' },
  { n: '线束', specs: ['200mm', '350mm', '500mm'], unit: '根' },
  { n: '支架', specs: ['L型', 'U型', 'Z型'], unit: '件' },
  { n: '外壳', specs: ['ABS 120×80', '铝合金 150×100'], unit: '件' },
  { n: '转轴', specs: ['Φ6×40', 'Φ8×50'], unit: '件' },
  { n: '磁钢', specs: ['N42 10×5', 'N52 12×6'], unit: '片' },
  { n: '线圈', specs: ['0.5mm 120匝', '0.8mm 80匝'], unit: '个' },
  { n: '散热片', specs: ['40×40×10', '60×60×12'], unit: '片' },
  { n: '减震垫', specs: ['Φ20×5', 'Φ30×8'], unit: '个' },
  { n: '密封圈', specs: ['O型 Φ25', 'O型 Φ40'], unit: '个' },
  { n: '螺钉', specs: ['M3×8', 'M4×12', 'M5×16'], unit: '个' },
  { n: '螺母', specs: ['M3', 'M4', 'M5'], unit: '个' },
  { n: '垫片', specs: ['M3', 'M4', 'M5'], unit: '个' },
  { n: '标签', specs: ['30×20', '50×30'], unit: '张' },
  { n: '说明书', specs: ['A5 8页', 'A4 12页'], unit: '本' },
];

const PART5 = [
  { n: '贴片电阻', specs: ['0603 10kΩ', '0805 4.7kΩ', '1206 100Ω'], unit: '个' },
  { n: '贴片电容', specs: ['0603 100nF', '0805 1μF'], unit: '个' },
  { n: '电感', specs: ['0603 10μH', '0805 22μH'], unit: '个' },
  { n: '二极管', specs: ['SOD-323', 'SMA 1N4007'], unit: '个' },
  { n: '连接器端子', specs: ['2.54mm', '1.25mm'], unit: '个' },
  { n: '螺钉', specs: ['M2×5', 'M3×8'], unit: '个' },
  { n: '螺母', specs: ['M2', 'M3'], unit: '个' },
  { n: '垫圈', specs: ['M2', 'M3'], unit: '个' },
  { n: '导线', specs: ['0.5mm²', '1.5mm²'], unit: '米' },
  { n: '热缩管', specs: ['Φ2', 'Φ4'], unit: '米' },
  { n: '泡棉', specs: ['20×20×5', '30×30×8'], unit: '片' },
  { n: '胶水', specs: ['502 20g', '环氧 50g'], unit: '瓶' },
  { n: '包装箱', specs: ['400×300×200', '500×400×300'], unit: '个' },
  { n: '干燥剂', specs: ['5g', '10g'], unit: '包' },
  { n: '标贴', specs: ['20×10', '30×15'], unit: '张' },
  { n: '插针', specs: ['2.54mm 单排', '2.54mm 双排'], unit: '个' },
  { n: '弹簧', specs: ['Φ4×10', 'Φ6×15'], unit: '个' },
  { n: '磁珠', specs: ['0603 600Ω', '0805 1kΩ'], unit: '个' },
  { n: '晶振', specs: ['8MHz', '16MHz'], unit: '个' },
  { n: '保险丝', specs: ['1A', '2A'], unit: '个' },
];

const LINES = [
  { line: '无人机', productCode: 'PR000005', productName: '无人机整机 WZ-100', oldCode: '382-000005' },
  { line: '导航', productCode: 'PR000006', productName: '导航整机 DH-200', oldCode: null },
].map((cfg) => ({ ...cfg, quotas: [1, 12, 60, 247, 680] }));

const seenNames = new Map();
const allNodes = [];
const edges = [];

for (const cfg of LINES) {
  const nodes = { 1: [], 2: [], 3: [], 4: [], 5: [] };
  for (let L = 1; L <= 5; L++) {
    for (let i = 0; i < cfg.quotas[L - 1]; i++) {
      nodes[L].push({ line: cfg.line, level: L, leaf: false, children: [], parents: [] });
    }
  }
  nodes[5].forEach((n) => { n.leaf = true; });
  nodes[4].slice(0, 60).forEach((n) => { n.leaf = true; });
  nodes[3].slice(0, 6).forEach((n) => { n.leaf = true; });

  const link = (parents, children) => {
    let i = 0;
    const add = (p, c) => {
      const qty = ri(1, 8);
      p.children.push(c); c.parents.push(p);
      edges.push({ parent: p, child: c, qty });
    };
    for (const p of parents) { if (i < children.length) add(p, children[i++]); }
    while (i < children.length) add(parents[Math.floor(rnd() * parents.length)], children[i++]);
  };
  for (let L = 1; L <= 4; L++) link(nodes[L].filter((n) => !n.leaf), nodes[L + 1]);

  const nameOf = (L) => {
    if (L === 1) return { name: cfg.productName, unit: '套' };
    if (L === 2) return { name: pick(MODULES[cfg.line]), unit: '套' };
    if (L === 3) return { name: pick(ASSEMBLIES[cfg.line]), unit: '套' };
    const item = pick(L === 4 ? PART4 : PART5);
    return { name: `${item.n} ${pick(item.specs)}`, unit: item.unit };
  };

  for (let L = 1; L <= 5; L++) {
    for (const n of nodes[L]) {
      n.type = n.leaf ? '外购物料' : '自制件';
      const { name, unit } = nameOf(L);
      let finalName = name;
      if (seenNames.has(finalName)) {
        const k = seenNames.get(finalName) + 1;
        seenNames.set(finalName, k);
        finalName = `${name}-${k}`;
      } else seenNames.set(finalName, 1);
      n.name = finalName;
      n.unit = unit;
      n.remark = '';
      allNodes.push(n);
    }
  }
}

// 跨产品线通用件：无人机的 30 个叶子同时挂在导航的 20 个末级内部件下
const airLeaves = allNodes.filter((n) => n.line === '无人机' && n.level === 5 && n.leaf).slice(0, 30);
const navParents = allNodes.filter((n) => n.line === '导航' && n.level === 4 && !n.leaf).slice(0, 20);
let sharedEdges = 0;
airLeaves.forEach((child, i) => {
  const parent = navParents[i % navParents.length];
  parent.children.push(child); child.parents.push(parent);
  child.remark = '通用件';
  edges.push({ parent, child, qty: ri(1, 3) });
  sharedEdges++;
});

// 编码分配：产品固定 5/6；导航某个叶子占 569（对应旧码 321-000569）；其余按全局号段顺排
const pool = [];
for (let i = 1; i <= TOTAL; i++) if (i !== 5 && i !== 6) pool.push(i);
const targetLeaf = allNodes.find((n) => n.line === '导航' && n.level === 4 && n.leaf);
pool.splice(pool.indexOf(569), 1);
const drones = allNodes.find((n) => n.line === '无人机' && n.level === 1);
const navs = allNodes.find((n) => n.line === '导航' && n.level === 1);
drones.code = 'PR000005';
navs.code = 'PR000006';
targetLeaf.code = 'MT000569';
targetLeaf.remark = '旧码 321-000569';
for (const n of allNodes) if (!n.code) n.code = 'MT' + String(pool.shift()).padStart(6, '0');
drones.remark = '旧码 382-000005';

// 单位用量：每个叶子对每个产品根的需求量（沿路径连乘）
const adj = new Map();
for (const e of edges) {
  if (!adj.has(e.parent)) adj.set(e.parent, []);
  adj.get(e.parent).push(e);
}
const reqMap = new Map();
const roots = [drones, navs];
for (const root of roots) {
  const walk = (node, qty) => {
    if (node.leaf) {
      const cur = reqMap.get(node.code) || {};
      cur[root.code] = (cur[root.code] || 0) + qty;
      reqMap.set(node.code, cur);
      return;
    }
    for (const e of adj.get(node) || []) walk(e.child, qty * e.qty);
  };
  walk(root, 1);
}

// 库存分两列：成品库存只挂产品行（当前可供应量），物料库存挂其余行（算可生产数）
// 内部自制件不给物料库存（0）：其可用性已由在制与本层可生产数表达，再给库存会与成品库存重复计数
for (const n of allNodes) {
  if (n.level === 1) {
    n.finished = ri(0, 30);
    n.stock = '';
    n.wip = 0; n.transit = 0; n.eta = ''; n.poPlaced = '';
    n.leadProc = ''; n.leadMake = ri(3, 8);
    continue;
  }
  n.finished = '';
  if (n.leaf) {
    const reqs = Object.values(reqMap.get(n.code) || {});
    const unitReq = Math.max(1, ...reqs);
    n.poPlaced = rnd() < 0.85 ? '是' : '否';
    // 已下 PO 的料留 20-40 个"套份"在途；未下 PO 的料库存给高一些，避免它成为理论口径的假瓶颈
    const base = ri(40, 120) + (n.poPlaced === '否' ? 80 : 0);
    n.stock = unitReq * base;
    n.transit = n.poPlaced === '是' ? unitReq * ri(20, 40) : 0;
    n.eta = n.transit > 0 ? fmtDate(ri(3, 120)) : '';
    n.wip = 0;
    n.leadProc = ri(7, 60);
    n.leadMake = '';
  } else {
    n.stock = 0;
    n.wip = ri(0, 30);
    n.transit = 0;
    n.eta = '';
    n.poPlaced = '';
    n.leadProc = '';
    n.leadMake = ri(1, 12);
  }
}

// 按物料库存可生产多少套：沿组成结构全展开到外购物料，逐层取瓶颈（在制/在途可选，仅作参考）
const capacity = (root, withTransit) => {
  let min = Infinity, bottleneck = null;
  for (const n of allNodes) {
    if (!n.leaf) continue;
    const req = (reqMap.get(n.code) || {})[root.code];
    if (!req) continue;
    const avail = Number(n.stock) + (withTransit ? Number(n.transit) : 0);
    const sets = Math.floor(avail / req);
    if (sets < min) { min = sets; bottleneck = n; }
  }
  return { min, bottleneck };
};

// 口径 A：当前可供应 = 成品库存；理论可生产 = 成品库存 + 按物料库存可生产数
const PLAN = (root) => {
  const byStock = capacity(root, false);
  const withTransit = capacity(root, true);
  return {
    now: Number(root.finished) || 0,
    theory: (Number(root.finished) || 0) + byStock.min,
    refTransit: (Number(root.finished) || 0) + withTransit.min,
    bottleneck: byStock.bottleneck,
    bottleneckTransit: withTransit.bottleneck,
  };
};

// 自检
const codes = new Set(allNodes.map((n) => n.code));
if (codes.size !== TOTAL) throw new Error('编码重复');
if (allNodes.some((n) => !/^(PR|MT)\d{6}$/.test(n.code))) throw new Error('编码格式异常');
if (roots.some((p) => p.parents.length !== 0)) throw new Error('产品不应有上级');
if (allNodes.some((n) => n.leaf !== (n.type === '外购物料'))) throw new Error('叶子类型不一致');
if (allNodes.some((n) => !n.leaf && n.children.length === 0)) throw new Error('非叶子无下级');
if (allNodes.some((n) => (n.level === 1) !== (n.finished !== ''))) throw new Error('成品库存只应挂在产品行');
if (allNodes.some((n) => (n.level !== 1) !== (n.stock !== ''))) throw new Error('物料库存只应挂在非产品行');
if (roots.some((r) => PLAN(r).theory < PLAN(r).now)) throw new Error('理论可生产不应小于当前可供应');

const esc = (v) => {
  const t = String(v ?? '');
  return /[",\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
};
const headerM = ['物料编码', '物料名称', '物料类型', '层级', '产品线', '单位', '成品库存数', '物料库存数', '在制数', '在途数', '在途预计到货日', '是否已下采购PO', '采购提前期天', '自制提前期天', '备注'];
const rowsM = allNodes
  .slice()
  .sort((a, b) => a.code.localeCompare(b.code))
  .map((n) => [n.code, n.name, n.type, n.level, n.line, n.unit, n.finished, n.stock, n.wip, n.transit, n.eta, n.poPlaced, n.leadProc, n.leadMake, n.remark]);
const headerB = ['上级物料编码', '下级物料编码', '单件用量', '备注'];
const rowsB = edges.map((e) => [e.parent.code, e.child.code, e.qty, e.child.remark === '通用件' ? '通用件' : '']);

writeFileSync('data/materials.csv', '\uFEFF' + [headerM, ...rowsM].map((r) => r.map(esc).join(',')).join('\r\n') + '\r\n');
writeFileSync('data/bom.csv', '\uFEFF' + [headerB, ...rowsB].map((r) => r.map(esc).join(',')).join('\r\n') + '\r\n');

const by = (f) => allNodes.reduce((m, n) => ((m[f(n)] = (m[f(n)] || 0) + 1), m), {});
console.log('物料行数:', allNodes.length, '| BOM 边数:', edges.length, '| 通用件边:', sharedEdges);
console.log('层级分布:', JSON.stringify(by((n) => n.level)), '| 类型分布:', JSON.stringify(by((n) => n.type)));
console.log('未下采购PO的外购物料:', allNodes.filter((n) => n.leaf && n.poPlaced === '否').length);
for (const root of roots) {
  const p = PLAN(root);
  console.log(`${root.code} 当前可供应 ${p.now} 套（成品库存）| 理论可生产 ${p.theory} 套 = 成品 ${p.now} + 按物料库存 ${p.theory - p.now}（瓶颈 ${p.bottleneck.code} ${p.bottleneck.name} 单套用量 ${reqMap.get(p.bottleneck.code)[root.code]}）`);
  console.log(`  参考（不进任何口径）：在途全部到货后可再生产至 ${p.refTransit} 套，瓶颈 ${p.bottleneckTransit.code}`);
}
console.log('名称样例:', allNodes.slice(0, 3).map((n) => n.code + ' ' + n.name).join(' | '), '…', allNodes.slice(-2).map((n) => n.code + ' ' + n.name).join(' | '));
