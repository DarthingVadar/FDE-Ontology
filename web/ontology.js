/* 本体页：概念层 / 示例数据 / CQ 回归 / SHACL / SPARQL */
(() => {
  const { $, $$, api, esc, fmt, toast, badge, initShell } = OA;
  const state = {
    tab: 'summary',
    loaded: {},
    material: { offset: 0, limit: 20, total: 0, rows: [] },
    statuses: [],
  };

  // CQ 查询变量 → 中文表头（未命中的变量原样显示）
  const COL_LABELS = {
    code: '编码', name: '名称', matCode: '物料编码', matName: '物料名称',
    unitName: '单位', unitUsage: '单套用量', finished: '成品库存', needQty: '需生产',
    due: '要求交期', makeLead: '自制提前期', required: '需求数量', stock: '库存',
    gap: '缺口', transit: '在途', eta: '预计到货', procLead: '采购提前期',
    basis: '口径', prodSets: '可生产套数', theory: '理论可生产',
    bottleneckCodes: '瓶颈物料', level: '层级', products: '所属产品', forecasts: '需求单',
    statusLabel: '状态', typeLabel: '类型', childState: '下级情况', dir: '方向',
    demandQty: '需求数量', shortCount: '缺口项数', verdict: '结论', rule: '规则',
  };

  function renderTable(node, headers, rows) {
    node.innerHTML =
      `<thead><tr>${headers.map((h) => `<th>${esc(h)}</th>`).join('')}</tr></thead>` +
      `<tbody>${rows
        .map((r) => `<tr>${r.map((c) => `<td>${c === null || c === undefined ? '' : esc(c)}</td>`).join('')}</tr>`)
        .join('')}</tbody>`;
  }

  function kpi(label, value, sub, unit) {
    return `<div class="card kpi"><div class="k-label">${esc(label)}</div>
      <div class="k-value">${fmt(value)}${unit ? `<small>${esc(unit)}</small>` : ''}</div>
      ${sub ? `<div class="k-sub">${esc(sub)}</div>` : ''}</div>`;
  }

  /* ------------------------------------------------------------ 概念层 */
  async function loadSummary() {
    const s = await api('/api/ontology/summary');
    const c = s.counts;
    $('#summaryKpis').innerHTML =
      kpi('类', c.classes, `${c.anonymousClasses} 个匿名等价类`) +
      kpi('对象属性', c.objectProperties, '带 domain / range') +
      kpi('数据属性', c.dataProperties, '中文 label 与 comment') +
      kpi('状态值', c.statuses, '7 值枚举') +
      kpi('三元组', c.triples, '本体 + 数据');

    renderTable(
      $('#classTable'),
      ['类', '标识', '上级', '服务 CQ', '说明'],
      s.classes.map((x) => [
        x.label,
        x.name,
        (x.parentLabels || []).join('、') || '—',
        (x.serves || []).join('、') || '—',
        x.comment,
      ])
    );
    renderTable(
      $('#objTable'),
      ['标签', '标识', '定义域 → 值域', '反向', '单值', '说明'],
      s.objectProperties.map((p) => [
        p.label,
        p.name,
        `${p.domainLabel || p.domain || '—'} → ${p.rangeLabel || p.range || '—'}`,
        p.inverseOf || '—',
        p.functional ? '是' : '否',
        p.comment,
      ])
    );
    renderTable(
      $('#dataTable'),
      ['标签', '标识', '值域', '服务 CQ', '说明'],
      s.dataProperties.map((p) => [p.label, p.name, p.rangeLabel || p.range || '—', (p.serves || []).join('、') || '—', p.comment])
    );
    $('#statusList').innerHTML = (s.statuses || [])
      .map(
        (x) => `<div class="row" style="justify-content:space-between;padding:7px 0;border-bottom:1px solid var(--line)">
          <div><b>${esc(x.label)}</b> <span class="mono muted">${esc(x.name)}</span></div>
          <div class="section-note" style="max-width:60%;text-align:right">${esc(x.comment)}</div>
        </div>`
      )
      .join('');
  }

  /* ------------------------------------------------------------ 示例数据 */
  function bars(items, colorFor) {
    const max = Math.max(1, ...items.map((x) => x.count));
    return items
      .map(
        (x) => `<div class="bar-row">
          <div class="bl" title="${esc(x.label)}">${esc(x.label)}</div>
          <div class="bar-track"><div class="bar-fill ${colorFor ? colorFor(x) : ''}" style="width:${(x.count / max) * 100}%"></div></div>
          <div class="bv">${fmt(x.count)}</div>
        </div>`
      )
      .join('');
  }

  async function loadData() {
    const d = await api('/api/ontology/data?sample=0');
    const c = d.counts;
    $('#dataKpis').innerHTML =
      kpi('物料', c.materials, '含产品') +
      kpi('产品', c.products, '组成结构根') +
      kpi('自制件', c.inHouse, `其中组件 ${fmt(c.components)}`) +
      kpi('外购物料', c.purchased, '叶子，无下级') +
      kpi('组成边', c.edges, 'hasChildMaterial') +
      kpi('物料用量', c.usages, '产品 × 外购物料') +
      kpi('需求预测', c.forecasts, '模拟需求单') +
      kpi('库存节点', c.stocks, '成品 + 物料');

    $('#productCards').innerHTML = d.products
      .map(
        (p) => `<div class="card card-pad">
          <div class="row"><b>${esc(p.code)}</b><span>${esc(p.name)}</span><span class="spacer"></span>${badge('产品', 'teal')}</div>
          <dl class="kv">
            <dt>层级 / 单位</dt><dd>L${esc(p.level)} · ${esc(p.unit)}</dd>
            <dt>成品库存</dt><dd><b>${fmt(p.stock)}</b> 套（当前可供应量）</dd>
            <dt>状态</dt><dd>${esc(p.status || '—')}</dd>
          </dl>
          ${(p.demand || [])
            .map(
              (f) => `<div class="demand-line">需求 ${esc(f.no)}：<b>${fmt(f.qty)}</b> 套 / ${esc(f.due)}</div>`
            )
            .join('')}
        </div>`
      )
      .join('');

    renderTable(
      $('#forecastTable'),
      ['需求单号', '产品', '数量', '要求交期'],
      d.forecasts.map((f) => [f.no, `${f.product} ${f.productName}`, `${fmt(f.qty)} 套`, f.due])
    );

    $('#statusBars').innerHTML = bars(
      d.statuses.map((x) => ({ label: x.label, count: x.count })),
      (x) => (x.count > 0 ? 'teal' : '')
    );
    $('#levelBars').innerHTML = bars(
      d.levels.map((x) => ({ label: `L${x.level}`, count: x.count })),
      () => 'navy'
    );

    state.statuses = d.statuses;
    $('#mStatus').innerHTML =
      '<option value="">全部</option>' + d.statuses.map((x) => `<option>${esc(x.label)}</option>`).join('');
    loadMaterials();
  }

  async function loadMaterials() {
    const m = state.material;
    const params = new URLSearchParams({
      limit: String(m.limit),
      offset: String(m.offset),
    });
    const q = $('#mQ').value.trim();
    const type = $('#mType').value;
    const level = $('#mLevel').value;
    const status = $('#mStatus').value;
    if (q) params.set('q', q);
    if (type) params.set('type', type);
    if (level) params.set('level', level);
    if (status) params.set('status', status);
    try {
      const r = await api(`/api/ontology/materials?${params.toString()}`);
      m.total = r.total;
      m.rows = r.rows;
      renderTable(
        $('#materialTable'),
        ['编码', '名称', '类型', '层级', '库存', '单位', '状态'],
        r.rows.map((x) => [x.code, x.name, x.type, `L${x.level}`, fmt(x.stock), x.unit, x.status || '—'])
      );
      const from = r.total ? r.offset + 1 : 0;
      const to = r.offset + r.rows.length;
      $('#mPage').textContent = `${from}–${to} / ${fmt(r.total)}`;
      $('#materialTotal').textContent = `共 ${fmt(r.total)} 个物料`;
      $('#mPrev').disabled = r.offset <= 0;
      $('#mNext').disabled = r.offset + r.rows.length >= r.total;
    } catch (e) {
      toast(e.message, 'err');
    }
  }

  $('#mSearch').addEventListener('click', () => { state.material.offset = 0; loadMaterials(); });
  $('#mQ').addEventListener('keydown', (e) => { if (e.key === 'Enter') { state.material.offset = 0; loadMaterials(); } });
  $('#mPrev').addEventListener('click', () => {
    state.material.offset = Math.max(0, state.material.offset - state.material.limit);
    loadMaterials();
  });
  $('#mNext').addEventListener('click', () => {
    state.material.offset += state.material.limit;
    loadMaterials();
  });

  /* ------------------------------------------------------------ CQ */
  async function loadCQ() {
    const r = await api('/api/ontology/cq');
    $('#cqSummary').innerHTML =
      `命中 <b>${r.summary.passed}</b> / ${r.summary.total} 条` +
      (r.summary.failed ? ` · <span style="color:var(--danger)">${r.summary.failed} 条失败</span>` : '');
    $('#cqList').innerHTML = r.items
      .map((it) => {
        const cols = it.columns || [];
        const rows = (it.rows || []).slice(0, 20);
        return `<div class="card" style="margin-bottom:12px">
          <div class="card-head">
            <span class="mono" style="color:#1e40af">${esc(it.id)}</span>
            <h2 style="font-size:13px">${esc(it.title)}</h2>
            <span class="spacer"></span>
            ${badge(it.ok ? 'PASS' : 'FAIL', it.ok ? 'ok' : 'danger')}
            <span class="section-note">命中 ${fmt(it.hit)} / 期望 ${it.expected === null ? 'TBD' : fmt(it.expected)}</span>
          </div>
          <div class="card-pad">
            ${it.error ? `<div class="badge danger">${esc(it.error)}</div>` : ''}
            <div class="table-wrap"><table class="data cq-table"></table></div>
            <div class="section-note" style="margin-top:6px">显示前 ${rows.length} 行${it.truncated ? `（共 ${fmt(it.hit)} 行）` : ''}</div>
            <details class="data-box"><summary>查看 SPARQL</summary><pre></pre></details>
          </div>
        </div>`;
      })
      .join('');
    $$('.cq-table').forEach((table, idx) => {
      const it = r.items[idx];
      const cols = it.columns || [];
      const rows = (it.rows || []).slice(0, 20);
      table.innerHTML =
        `<thead><tr>${cols.map((c) => `<th title="${esc(c)}">${esc(COL_LABELS[c] || c)}</th>`).join('')}</tr></thead>` +
        `<tbody>${rows
          .map((row) => `<tr>${row.map((cell) => `<td>${esc(cell)}</td>`).join('')}</tr>`)
          .join('')}</tbody>`;
    });
    // SPARQL 原文按需拉取，避免首屏过大
    try {
      const q = await api('/api/ontology/queries');
      const map = Object.fromEntries(q.queries.map((x) => [x.id, x.sparql]));
      $$('#cqList details').forEach((det, idx) => {
        const id = r.items[idx].id;
        det.querySelector('pre').textContent = map[id] || '';
      });
    } catch (e) { /* 原文缺失不影响回归结果 */ }
  }

  $('#cqReload').addEventListener('click', () => { loadCQ().catch((e) => toast(e.message, 'err')); });

  /* ------------------------------------------------------------ SHACL */
  let shaclTimer = null;
  async function loadShacl(wait = false) {
    if (shaclTimer) { clearTimeout(shaclTimer); shaclTimer = null; }
    $('#shaclBody').innerHTML = `<div class="loading-line"><span class="spinner"></span><span>${wait ? '正在执行校验（约 30 秒）…' : '读取校验状态…'}</span></div>`;
    try {
      const s = await api(`/api/ontology/shacl${wait ? '?wait=1' : ''}`);
      if (s.running) {
        $('#shaclBody').innerHTML = `<div class="loading-line"><span class="spinner"></span><span>SHACL 校验进行中（首次约 30 秒，页面会自动刷新）</span></div>`;
        shaclTimer = setTimeout(() => loadShacl(false), 6000);
        return;
      }
      if (s.available === false) {
        $('#shaclBody').innerHTML = `<div class="badge danger">${esc(s.error || s.message || 'SHACL 不可用')}</div>`;
        return;
      }
      const ok = s.conforms === true;
      $('#shaclBody').innerHTML = `
        <div class="row">${badge(ok ? '合规' : '不合规', ok ? 'ok' : 'danger')}
          <span class="section-note">违规 ${fmt(s.count)} 条 · 形状文件 ${esc(s.shapesFile || '')}</span></div>
        <div class="table-wrap" style="margin-top:10px"><table class="data" id="violationTable"></table></div>`;
      renderTable(
        $('#violationTable'),
        ['焦点节点', '路径', '值', '消息'],
        (s.violations || []).map((v) => [v.focus, v.path || '—', v.value || '—', v.message])
      );
      if (!s.violations || !s.violations.length) {
        $('#violationTable').innerHTML = '<tbody><tr><td class="section-note">没有违规项：数据满足全部 SHACL 形状。</td></tr></tbody>';
      }
    } catch (e) {
      $('#shaclBody').innerHTML = `<div class="badge danger">${esc(e.message)}</div>`;
    }
  }
  $('#shaclReload').addEventListener('click', () => loadShacl(false));
  $('#shaclWait').addEventListener('click', () => loadShacl(true));

  /* ------------------------------------------------------------ SPARQL */
  const SAMPLES = {
    产品清单: `SELECT ?code ?name ?level WHERE {
  ?m a oa:Product ;
     oa:materialCode ?code ;
     oa:materialName ?name ;
     oa:materialLevel ?level .
} ORDER BY ?code`,
    状态计数: `SELECT ?statusLabel (COUNT(?m) AS ?n) WHERE {
  ?m oa:hasStatus ?s .
  ?s rdfs:label ?statusLabel .
} GROUP BY ?statusLabel ORDER BY DESC(?n)`,
    未下PO计数: `SELECT (COUNT(?m) AS ?n) WHERE {
  ?m a oa:PurchasedItem ; oa:poIssued false .
}`,
    组成边计数: `SELECT (COUNT(*) AS ?n) WHERE { ?p oa:hasChildMaterial ?c }`,
  };
  const DEFAULT_Q = SAMPLES['产品清单'];

  function renderSparql(r) {
    const box = $('#sparqlOut');
    if (r.kind === 'ASK') {
      box.innerHTML = `<div class="row">${badge(`ASK = ${r.boolean}`, r.boolean ? 'ok' : 'warn')}</div>`;
      return;
    }
    if (r.kind === 'CONSTRUCT' || r.kind === 'DESCRIBE') {
      box.innerHTML = `<div class="section-note">${esc(r.kind)} · ${fmt(r.triples)} 三元组</div><pre class="code mono" style="max-height:420px;overflow:auto">${esc(r.turtle)}</pre>`;
      return;
    }
    box.innerHTML =
      `<div class="table-wrap sparql-out"><table class="data" id="sparqlTable"></table></div>` +
      `<div class="section-note" style="margin-top:6px">${fmt(r.total)} 行${r.truncated ? '（已截断）' : ''}</div>`;
    renderTable(
      $('#sparqlTable'),
      r.columns,
      r.rows
    );
  }

  async function runSparql() {
    const query = $('#sparqlInput').value.trim();
    if (!query) return;
    $('#sparqlOut').innerHTML = `<div class="loading-line"><span class="spinner"></span><span>执行中…</span></div>`;
    try {
      const r = await api('/api/ontology/sparql', { method: 'POST', body: JSON.stringify({ query }) });
      renderSparql(r);
    } catch (e) {
      $('#sparqlOut').innerHTML = `<div class="badge danger" style="white-space:pre-wrap">${esc(e.message)}</div>`;
    }
  }

  $('#sparqlInput').value = DEFAULT_Q;
  $('#sparqlRun').addEventListener('click', runSparql);
  $('#sparqlClear').addEventListener('click', () => { $('#sparqlOut').innerHTML = ''; });
  $$('.sample-q').forEach((btn) => {
    btn.addEventListener('click', () => {
      $('#sparqlInput').value = SAMPLES[btn.textContent.trim()] || DEFAULT_Q;
      runSparql();
    });
  });
  $('#sparqlInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); runSparql(); }
  });

  /* ------------------------------------------------------------ 标签切换 */
  const loaders = {
    summary: loadSummary,
    data: loadData,
    cq: loadCQ,
    shacl: () => loadShacl(false),
    sparql: () => {},
  };

  function openTab(name) {
    state.tab = name;
    $$('.tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
    $$('.content > section').forEach((p) => p.classList.toggle('hidden', p.id !== `panel-${name}`));
    if (!state.loaded[name]) {
      state.loaded[name] = true;
      Promise.resolve(loaders[name]()).catch((e) => toast(e.message, 'err'));
    }
  }
  $$('.tab').forEach((btn) => btn.addEventListener('click', () => openTab(btn.dataset.tab)));

  openTab('summary');
  initShell('ontology');
})();
