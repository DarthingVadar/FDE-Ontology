/* 驾驶舱：KPI + 供量对比 + 分布 + 需求对照 + 数据质量 */
(() => {
  const { $, $$, api, esc, fmt, toast, badge, initShell } = OA;

  function kpi(label, value, unit, sub, flag = '') {
    const flagText = flag === 'ok' ? '通过' : flag === 'warn' ? '需关注' : '';
    return `<div class="card kpi">
      <div class="k-label">${esc(label)}${flagText ? ` ${badge(flagText, flag === 'ok' ? 'ok' : 'warn')}` : ''}</div>
      <div class="k-value">${fmt(value)}${unit ? `<small>${esc(unit)}</small>` : ''}</div>
      <div class="k-sub">${esc(sub || '')}</div>
    </div>`;
  }

  function bars(items, colorFn) {
    const max = Math.max(1, ...items.map((x) => x.count));
    return items
      .map(
        (x) => `<div class="bar-row">
          <div class="bl" title="${esc(x.label)}">${esc(x.label)}</div>
          <div class="bar-track"><div class="bar-fill ${colorFn ? colorFn(x) : ''}" style="width:${(x.count / max) * 100}%"></div></div>
          <div class="bv">${fmt(x.count)}</div>
        </div>`
      )
      .join('');
  }

  function supplyCard(s) {
    const total = Math.max(1, s.finished + s.producible);
    const finishedPct = (s.finished / total) * 100;
    const demandLines = (s.demands || [])
      .map(
        (d) => `<div class="demand-line">
          <b>${esc(d.no)}</b>：${fmt(d.qty)} 套 / ${esc(d.due)} → 需生产 ${fmt(d.needToProduce)} 套 ·
          ${badge(d.verdict.split('：')[0], d.verdict.startsWith('齐套') ? 'ok' : 'warn')}
          <span class="muted">缺口 ${fmt(d.shortMaterials)} 项 · 理论可覆盖 ${fmt(d.coverByTheory)} 套</span>
        </div>`
      )
      .join('');
    const bn = (s.bottleneck || [])
      .slice(0, 3)
      .map((b) => `<li><span class="mono">${esc(b.code)}</span><span>${esc(b.name)}</span><span class="muted">库存 ${fmt(b.stock)} ${esc(b.unit)} · 单套 ${fmt(b.unitUsage)} → ${fmt(b.sets)} 套</span></li>`)
      .join('');
    return `<div class="supply-card card" style="box-shadow:none">
      <div class="row"><h3>${esc(s.code)} · ${esc(s.name)}</h3><span class="spacer"></span>${badge('口径 A', 'teal')}</div>
      <div class="sub">${fmt(s.usages)} 项外购物料 · 瓶颈 ${fmt(s.bottleneckCount)} 项并列</div>
      <div class="supply-nums">
        <div><b>${fmt(s.finished)}</b><span>成品可用库存</span></div>
        <div><b>${fmt(s.producible)}</b><span>按物料库存可生产</span></div>
        <div><b>${fmt(s.theoretical)}</b><span>理论可生产量</span></div>
      </div>
      <div class="stack-bar">
        <span style="width:${finishedPct}%;background:#16305f"></span>
        <span style="width:${100 - finishedPct}%;background:#0d9488"></span>
      </div>
      <div class="legend">
        <span><i style="background:#16305f"></i>成品 ${fmt(s.finished)} 套</span>
        <span><i style="background:#0d9488"></i>可生产 ${fmt(s.producible)} 套</span>
      </div>
      ${demandLines || '<div class="demand-line muted">暂无绑定需求单</div>'}
      ${bn ? `<div class="section-note" style="margin-top:10px">瓶颈物料（<a href="/kg.html">查看结构</a>）</div><ul class="list-mini">${bn}</ul>` : ''}
    </div>`;
  }

  function render(d) {
    $('#basisLine').textContent = d.basis;
    const cq = d.quality.cq;
    $('#kpis').innerHTML =
      kpi('当前可供应量', d.totals.finishedStock, '套', '成品可用库存，不含在制 / 在途') +
      kpi('按物料库存可生产', d.totals.producible, '套', '沿组成结构逐层取瓶颈') +
      kpi('理论可生产量', d.totals.theoretical, '套', '成品 + 按物料库存可生产') +
      kpi('未下采购 PO', d.purchase.noPo, '个', `外购物料共 ${fmt(d.purchase.purchased)} 个`) +
      kpi('CQ 回归', `${cq.passed}/${cq.total}`, '', '期望行数全部命中', cq.failed ? 'warn' : 'ok') +
      `<div class="card kpi" id="kpiShacl"><div class="k-label">SHACL</div><div class="k-value">…</div><div class="k-sub">读取校验状态</div></div>`;

    $('#supplyCards').innerHTML = d.supply.map(supplyCard).join('');

    $('#statusBars').innerHTML = bars(
      d.statuses.map((x) => ({ label: x.label, count: x.count })),
      (x) => (x.count > 0 ? 'teal' : '')
    );
    $('#levelBars').innerHTML = bars(
      d.levels.map((x) => ({ label: `L${x.level}`, count: x.count })),
      () => 'navy'
    );

    const p = d.purchase;
    const total = Math.max(1, p.purchased);
    const issued = p.poIssued;
    $('#poBars').innerHTML = `
      <div class="stack-bar" style="height:14px">
        <span style="width:${(issued / total) * 100}%;background:#15803d"></span>
        <span style="width:${(p.noPo / total) * 100}%;background:#f59e0b"></span>
      </div>
      <div class="legend">
        <span><i style="background:#15803d"></i>已下 PO ${fmt(issued)} 个</span>
        <span><i style="background:#f59e0b"></i>未下 PO ${fmt(p.noPo)} 个</span>
      </div>
      <div class="section-note" style="margin-top:10px">在途参考：${fmt(p.transitMaterials)} 个物料有在途，合计 ${fmt(p.transitTotal)}（不进入两个供量口径，也不参与齐套）。</div>`;
    $('#poNote').textContent = `${((p.noPo / total) * 100).toFixed(0)}% 未下 PO`;

    const rows = [];
    d.supply.forEach((s) => {
      (s.demands || []).forEach((x) => {
        rows.push([
          x.no,
          `${s.code} ${s.name}`,
          `${fmt(x.qty)} 套`,
          x.due,
          fmt(s.finished),
          fmt(s.producible),
          fmt(s.theoretical),
          x.verdict,
        ]);
      });
    });
    $('#demandTable').innerHTML =
      `<thead><tr><th>需求单</th><th>产品</th><th>数量</th><th>交期</th><th>成品</th><th>可生产</th><th>理论</th><th>结论</th></tr></thead><tbody>` +
      rows
        .map((r) => `<tr>${r.map((c, i) => `<td class="${i >= 2 && i <= 6 ? 'num' : ''}">${esc(c)}</td>`).join('')}</tr>`)
        .join('') +
      `</tbody>`;

    $('#basisNote').textContent = d.basis;
    $('#qualityChips').innerHTML =
      badge(`物料 ${fmt(d.counts.materials)}`, 'line') +
      badge(`产品 ${fmt(d.counts.products)}`, 'line') +
      badge(`自制件 ${fmt(d.counts.inHouse)}`, 'line') +
      badge(`外购物料 ${fmt(d.counts.purchased)}`, 'line') +
      badge(`组成边 ${fmt(d.counts.edges)}`, 'line') +
      badge(`物料用量 ${fmt(d.counts.usages)}`, 'line') +
      badge(`CQ ${cq.passed}/${cq.total}`, cq.failed ? 'warn' : 'ok');
  }

  async function loadShacl() {
    for (let i = 0; i < 12; i += 1) {
      try {
        const s = await api('/api/ontology/shacl');
        const box = $('#kpiShacl');
        if (!box) return;
        if (s.running) {
          box.innerHTML = `<div class="k-label">SHACL</div><div class="k-value"><span class="spinner"></span></div><div class="k-sub">校验中（首次约 30 秒）</div>`;
          await new Promise((r) => setTimeout(r, 6000));
          continue;
        }
        if (s.conforms === true) {
          box.innerHTML = `<div class="k-label">SHACL ${badge('合规', 'ok')}</div><div class="k-value">通过</div><div class="k-sub">违规 0 条 · 形状文件 ${esc(s.shapesFile || '')}</div>`;
        } else if (s.conforms === false) {
          box.innerHTML = `<div class="k-label">SHACL ${badge('不合规', 'warn')}</div><div class="k-value">${fmt(s.count)}</div><div class="k-sub">违规项（详见本体页）</div>`;
        } else {
          box.innerHTML = `<div class="k-label">SHACL</div><div class="k-value">待校验</div><div class="k-sub">${esc(s.message || '')}</div>`;
        }
        return;
      } catch {
        return;
      }
    }
  }

  async function load() {
    try {
      const d = await api('/api/dashboard');
      render(d);
      loadShacl();
    } catch (e) {
      toast(e.message, 'err');
    }
  }

  $('#dashReload').addEventListener('click', load);
  initShell('dashboard');
  load();
})();
