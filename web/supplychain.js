/* 供应链本体页：概念层 / 供应商网络 / CQ 回归 / SHACL / SPARQL */
(() => {
  const { $, $$, api, esc, fmt, toast, badge, initShell } = OA;
  const state = {
    tab: 'summary',
    loaded: {},
    suppliers: { limit: 100, offset: 0, total: 0, rows: [] },
  };

  const COL_LABELS = {
    code: '编码', name: '名称', materialCode: '物料编码', materialName: '物料名称',
    supplierCode: '供应商编码', supplierName: '供应商名称', roleLabel: '角色',
    share: '份额', quotedLeadDays: '报价提前期', transitDays: '运输天数',
    totalLeadDays: '总提前期', moq: 'MOQ', active: '可接单', regionName: '区域',
    laneCode: '线路', riskLabel: '风险', materialCount: '物料数',
    supplierCount: '供应商数', regionCount: '区域数', offerCount: '方案数',
    materials: '物料数', products: '覆盖产品', regionCode: '区域编码',
    suppliers: '供应商数', backupCount: '备选数', verdict: '结论',
    tier: '档位', status: '准入状态', risk: '风险', onTimeRate: '准时率', defectRate: '不良率',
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

  /* ------------------------------------------------------------ 概念层 */
  async function loadSummary() {
    const s = await api('/api/ontology/summary?module=supplychain');
    const c = s.counts;
    $('#scKpis').innerHTML =
      kpi('类', c.classes, `${c.anonymousClasses} 个匿名等价类`) +
      kpi('对象属性', c.objectProperties, '带 domain / range') +
      kpi('数据属性', c.dataProperties, '中文 label 与 comment') +
      kpi('枚举值', c.enums, '4 组枚举') +
      kpi('三元组', c.triples, '本体 + 数据 + 上游产品本体');

    renderTable(
      $('#scClassTable'),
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
      $('#scObjTable'),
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
      $('#scDataTable'),
      ['标签', '标识', '值域', '服务 CQ', '说明'],
      s.dataProperties.map((p) => [
        p.label,
        p.name,
        p.rangeLabel || p.range || '—',
        (p.serves || []).join('、') || '—',
        p.comment,
      ])
    );
    $('#scEnumList').innerHTML = (s.enums || [])
      .map(
        (e) => `<div class="card" style="margin-bottom:10px">
          <div class="row"><b>${esc(e.label)}</b><span class="mono muted">${esc(e.name)}</span></div>
          <div class="section-note" style="margin:4px 0 8px">${esc(e.comment)}</div>
          ${e.values
            .map(
              (v) => `<div class="row" style="justify-content:space-between;padding:6px 0;border-bottom:1px solid var(--line)">
                <div><b>${esc(v.label)}</b> <span class="mono muted">${esc(v.name)}</span></div>
                <div class="section-note" style="max-width:65%;text-align:right">${esc(v.comment)}</div>
              </div>`
            )
            .join('')}
        </div>`
      )
      .join('');

    $('#statusChips').innerHTML =
      `<span class="chip"><b>${fmt(c.classes)}</b> 类</span>` +
      `<span class="chip"><b>${fmt(c.enums)}</b> 枚举值</span>` +
      `<span class="chip"><b>${fmt(c.triples)}</b> 三元组</span>`;
    const side = $('#sideStatus');
    if (side) side.textContent = '供应链本体 · 只读';
  }

  /* ------------------------------------------------------------ 供应商网络 */
  async function loadNetwork() {
    const o = await api('/api/supplychain/overview');
    const c = o.counts;
    $('#scNetKpis').innerHTML =
      kpi('供应商', c.suppliers, `${c.regions} 个区域`) +
      kpi('供货方案', c.offers, `可接单 ${fmt(c.activeOffers)}`) +
      kpi('覆盖物料', c.materialsCovered, `未覆盖 ${fmt(c.uncoveredMaterials)}`) +
      kpi('单源物料', c.singleSourceMaterials, '只有 1 家可接单供应商') +
      kpi('高风险供应商', c.highRiskSuppliers, '需优先准备备选') +
      kpi('产品', c.products, '跨本体连接 BOM');

    $('#scProductCards').innerHTML = o.products
      .map(
        (p) => `<div class="card card-pad">
          <div class="row"><b>${esc(p.code)}</b><span>${esc(p.name)}</span><span class="spacer"></span>${badge('产品', 'teal')}</div>
          <dl class="kv">
            <dt>外购物料</dt><dd>${fmt(p.materials)} 个</dd>
            <dt>供应商</dt><dd><b>${fmt(p.suppliers)}</b> 家 / ${fmt(p.regions)} 个区域</dd>
            <dt>单源物料</dt><dd><b>${fmt(p.singleSource)}</b> 个</dd>
            <dt>最长供应链提前期</dt><dd>${fmt(p.maxLeadDays)} 天（报价 + 运输）</dd>
          </dl>
        </div>`
      )
      .join('');

    $('#scRegionBars').innerHTML = bars(
      o.byRegion.map((r) => ({ label: r.name, count: r.suppliers })),
      () => 'navy'
    );
    $('#scRiskBars').innerHTML =
      `<div class="section-note" style="margin-bottom:4px">供应商风险</div>` +
      bars(o.byRisk.map((x) => ({ label: x.label, count: x.count })), (x) => (x.label === '高' || x.label === '中' ? 'amber' : 'teal')) +
      `<div class="section-note" style="margin:12px 0 4px">供货方案角色</div>` +
      bars(o.byRole.map((x) => ({ label: x.label, count: x.count })), () => 'navy');

    $('#scSingleNote').textContent = `共 ${fmt(c.singleSourceMaterials)} 个；显示风险最高的 ${o.topSingleSource.length} 个`;
    renderTable(
      $('#scSingleTable'),
      ['物料编码', '物料名称', '供应商编码', '供应商名称', '区域', '风险'],
      o.topSingleSource.map((x) => [x.code, x.name, x.supplierCode, x.supplierName, x.region, x.risk])
    );

    $('#scSupRegion').innerHTML =
      '<option value="">全部</option>' +
      o.byRegion.map((r) => `<option value="${esc(r.code)}">${esc(r.name)}</option>`).join('');

    $('#statusChips').innerHTML =
      `<span class="chip"><b>${fmt(c.suppliers)}</b> 供应商</span>` +
      `<span class="chip"><b>${fmt(c.offers)}</b> 供货方案</span>` +
      `<span class="chip warn"><b>${fmt(c.singleSourceMaterials)}</b> 单源物料</span>`;
    const side = $('#sideStatus');
    if (side) side.textContent = `供应链本体 · ${fmt(c.offers)} 条供货方案`;

    await loadSuppliers();
  }

  async function loadSuppliers() {
    const m = state.suppliers;
    const params = new URLSearchParams({ limit: String(m.limit), offset: String(m.offset) });
    const q = $('#scSupQ').value.trim();
    const region = $('#scSupRegion').value;
    const risk = $('#scSupRisk').value;
    if (q) params.set('q', q);
    if (region) params.set('region', region);
    if (risk) params.set('risk', risk);
    try {
      const r = await api(`/api/supplychain/suppliers?${params.toString()}`);
      m.total = r.total;
      m.rows = r.rows;
      renderTable(
        $('#scSupplierTable'),
        ['编码', '名称', '区域', '档位', '准入状态', '风险', '准时率', '不良率', '方案数', '物料数'],
        r.rows.map((x) => [
          x.code, x.name, x.region, `T${x.tier}`, x.status, x.risk,
          `${(x.onTimeRate * 100).toFixed(1)}%`, `${(x.defectRate * 100).toFixed(2)}%`,
          fmt(x.offerCount), fmt(x.materialCount),
        ])
      );
      $('#scSupplierTotal').textContent = `共 ${fmt(r.total)} 家`;
    } catch (e) {
      toast(e.message, 'err');
    }
  }

  async function lookupMaterial() {
    const code = $('#scMaterial').value.trim();
    if (!code) { toast('请输入物料编码', 'warn'); return; }
    const box = $('#scLookupResult');
    box.innerHTML = `<div class="loading-line"><span class="spinner"></span><span>查询中…</span></div>`;
    try {
      const r = await api(`/api/supplychain/offers?material=${encodeURIComponent(code)}`);
      const s = r.summary;
      box.innerHTML =
        `<div class="row" style="margin-bottom:10px">
          <b>${esc(r.material.code)}</b><span>${esc(r.material.name)}</span>
          <span class="spacer"></span>
          ${badge(s.singleSource ? '单源' : '多源', s.singleSource ? 'warn' : 'ok')}
          ${badge(s.switchable ? '有可切换备选' : '无可切换备选', s.switchable ? 'ok' : 'danger')}
          <span class="section-note">${fmt(s.activeCount)} 家可接单 · 最长 ${fmt(s.maxLeadDays)} 天</span>
        </div>
        <div class="table-wrap"><table class="data" id="scOfferTable"></table></div>`;
      renderTable(
        $('#scOfferTable'),
        ['方案编码', '供应商', '角色', '份额', '可接单', '报价提前期', '运输天数', '总提前期', 'MOQ', '区域', '线路', '方式'],
        r.offers.map((x) => [
          x.offerCode, `${x.supplierCode} ${x.supplierName}`, x.role,
          `${x.share}%`, x.active ? '是' : '否', `${x.quotedLeadDays} 天`,
          `${x.transitDays} 天`, `${x.totalLeadDays} 天`, fmt(x.moq), x.region, x.laneCode, x.mode,
        ])
      );
    } catch (e) {
      box.innerHTML = `<div class="badge danger">${esc(e.message)}</div>`;
    }
  }

  $('#scLookup').addEventListener('click', lookupMaterial);
  $('#scMaterial').addEventListener('keydown', (e) => { if (e.key === 'Enter') lookupMaterial(); });
  $('#scSupSearch').addEventListener('click', () => { state.suppliers.offset = 0; loadSuppliers(); });
  $('#scSupQ').addEventListener('keydown', (e) => { if (e.key === 'Enter') { state.suppliers.offset = 0; loadSuppliers(); } });

  /* ------------------------------------------------------------ CQ */
  async function loadCQ() {
    const r = await api('/api/ontology/cq?module=supplychain');
    $('#scCqSummary').innerHTML =
      `命中 <b>${r.summary.passed}</b> / ${r.summary.total} 条` +
      (r.summary.failed ? ` · <span style="color:var(--danger)">${r.summary.failed} 条失败</span>` : '');
    $('#scCqList').innerHTML = r.items
      .map((it) => {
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
            <div class="table-wrap"><table class="data sc-cq-table"></table></div>
            <div class="section-note" style="margin-top:6px">显示前 ${rows.length} 行${it.truncated ? `（共 ${fmt(it.hit)} 行）` : ''}</div>
            <details class="data-box"><summary>查看 SPARQL</summary><pre></pre></details>
          </div>
        </div>`;
      })
      .join('');
    $$('.sc-cq-table').forEach((table, idx) => {
      const it = r.items[idx];
      const cols = it.columns || [];
      const rows = (it.rows || []).slice(0, 20);
      table.innerHTML =
        `<thead><tr>${cols.map((c) => `<th title="${esc(c)}">${esc(COL_LABELS[c] || c)}</th>`).join('')}</tr></thead>` +
        `<tbody>${rows
          .map((row) => `<tr>${row.map((cell) => `<td>${esc(cell)}</td>`).join('')}</tr>`)
          .join('')}</tbody>`;
    });
    try {
      const q = await api('/api/ontology/queries?module=supplychain');
      const map = Object.fromEntries(q.queries.map((x) => [x.id, x.sparql]));
      $$('#scCqList details').forEach((det, idx) => {
        const id = r.items[idx].id;
        det.querySelector('pre').textContent = map[id] || '';
      });
    } catch (e) { /* 原文缺失不影响回归结果 */ }
  }

  $('#scCqReload').addEventListener('click', () => { loadCQ().catch((e) => toast(e.message, 'err')); });

  /* ------------------------------------------------------------ SHACL */
  let shaclTimer = null;
  async function loadShacl(wait = false) {
    if (shaclTimer) { clearTimeout(shaclTimer); shaclTimer = null; }
    $('#scShaclBody').innerHTML = `<div class="loading-line"><span class="spinner"></span><span>${wait ? '正在执行校验…' : '读取校验状态…'}</span></div>`;
    try {
      const s = await api(`/api/ontology/shacl${wait ? '?wait=1&module=supplychain' : '?module=supplychain'}`);
      if (s.running) {
        $('#scShaclBody').innerHTML = `<div class="loading-line"><span class="spinner"></span><span>SHACL 校验进行中（页面会自动刷新）</span></div>`;
        shaclTimer = setTimeout(() => loadShacl(false), 4000);
        return;
      }
      if (s.available === false) {
        $('#scShaclBody').innerHTML = `<div class="badge danger">${esc(s.error || s.message || 'SHACL 不可用')}</div>`;
        return;
      }
      const ok = s.conforms === true;
      $('#scShaclBody').innerHTML = `
        <div class="row">${badge(ok ? '合规' : '不合规', ok ? 'ok' : 'danger')}
          <span class="section-note">违规 ${fmt(s.count)} 条 · 形状文件 ${esc(s.shapesFile || '')}</span></div>
        <div class="table-wrap" style="margin-top:10px"><table class="data" id="scViolationTable"></table></div>`;
      renderTable(
        $('#scViolationTable'),
        ['焦点节点', '路径', '值', '消息'],
        (s.violations || []).map((v) => [v.focus, v.path || '—', v.value || '—', v.message])
      );
      if (!s.violations || !s.violations.length) {
        $('#scViolationTable').innerHTML = '<tbody><tr><td class="section-note">没有违规项：供应链数据满足全部 SHACL 形状。</td></tr></tbody>';
      }
    } catch (e) {
      $('#scShaclBody').innerHTML = `<div class="badge danger">${esc(e.message)}</div>`;
    }
  }
  $('#scShaclReload').addEventListener('click', () => loadShacl(false));
  $('#scShaclWait').addEventListener('click', () => loadShacl(true));

  /* ------------------------------------------------------------ SPARQL */
  const SAMPLES = {
    供应商清单: `SELECT ?code ?name WHERE {
  ?s a sc:Supplier ;
     sc:supplierCode ?code ;
     sc:supplierName ?name .
} ORDER BY ?code`,
    单源物料计数: `SELECT (COUNT(*) AS ?n) WHERE {
  {
    SELECT ?m WHERE {
      ?o sc:suppliesMaterial ?m ;
         sc:offerActive ?a .
      FILTER(?a = true)
    } GROUP BY ?m HAVING(COUNT(DISTINCT ?o) = 1)
  }
}`,
    区域分布: `SELECT ?regionName (COUNT(DISTINCT ?s) AS ?suppliers) WHERE {
  ?s a sc:Supplier ;
     sc:locatedIn ?r .
  ?r sc:regionName ?regionName .
} GROUP BY ?regionName ORDER BY DESC(?suppliers)`,
    高风险主供: `SELECT ?supplierCode ?supplierName (COUNT(DISTINCT ?m) AS ?materials) WHERE {
  ?o sc:suppliesMaterial ?m ;
     sc:offeredBy ?s ;
     sc:hasSupplyRole ?role .
  FILTER(?role = sc:RolePrimary)
  ?s sc:supplierCode ?supplierCode ;
     sc:supplierName ?supplierName ;
     sc:riskLevel ?risk .
  FILTER(?risk = sc:RiskHigh)
} GROUP BY ?supplierCode ?supplierName ORDER BY DESC(?materials)`,
  };
  const DEFAULT_Q = SAMPLES['供应商清单'];

  function renderSparql(r) {
    const box = $('#scSparqlOut');
    if (r.kind === 'ASK') {
      box.innerHTML = `<div class="row">${badge(`ASK = ${r.boolean}`, r.boolean ? 'ok' : 'warn')}</div>`;
      return;
    }
    if (r.kind === 'CONSTRUCT' || r.kind === 'DESCRIBE') {
      box.innerHTML = `<div class="section-note">${esc(r.kind)} · ${fmt(r.triples)} 三元组</div><pre class="code mono" style="max-height:420px;overflow:auto">${esc(r.turtle)}</pre>`;
      return;
    }
    box.innerHTML =
      `<div class="table-wrap sparql-out"><table class="data" id="scSparqlTable"></table></div>` +
      `<div class="section-note" style="margin-top:6px">${fmt(r.total)} 行${r.truncated ? '（已截断）' : ''}</div>`;
    renderTable($('#scSparqlTable'), r.columns, r.rows);
  }

  async function runSparql() {
    const query = $('#scSparqlInput').value.trim();
    if (!query) return;
    $('#scSparqlOut').innerHTML = `<div class="loading-line"><span class="spinner"></span><span>执行中…</span></div>`;
    try {
      const r = await api('/api/ontology/sparql', {
        method: 'POST',
        body: JSON.stringify({ query, module: 'supplychain' }),
      });
      renderSparql(r);
    } catch (e) {
      $('#scSparqlOut').innerHTML = `<div class="badge danger" style="white-space:pre-wrap">${esc(e.message)}</div>`;
    }
  }

  $('#scSparqlInput').value = DEFAULT_Q;
  $('#scSparqlRun').addEventListener('click', runSparql);
  $('#scSparqlClear').addEventListener('click', () => { $('#scSparqlOut').innerHTML = ''; });
  $$('.sc-sample-q').forEach((btn) => {
    btn.addEventListener('click', () => {
      $('#scSparqlInput').value = SAMPLES[btn.textContent.trim()] || DEFAULT_Q;
      runSparql();
    });
  });
  $('#scSparqlInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); runSparql(); }
  });

  /* ------------------------------------------------------------ 标签切换 */
  const loaders = {
    summary: loadSummary,
    network: loadNetwork,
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

  initShell('supplychain').finally(() => openTab('summary'));
})();
