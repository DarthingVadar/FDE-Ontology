/* 知识图谱页：层次布局的 BOM 子图 + 节点详情 */
(() => {
  const { $, $$, api, esc, fmt, toast, badge, initShell } = OA;

  const COLOR = {
    Product: '#16305f',
    InHouseItem: '#0d9488',
    PurchasedItem: '#ea580c',
    DemandForecast: '#6d28d9',
    Material: '#475569',
  };
  const TYPE_LABEL = {
    Product: '产品',
    InHouseItem: '自制件',
    PurchasedItem: '外购物料',
    DemandForecast: '需求预测',
    Material: '物料',
  };

  const state = {
    svgW: 900,
    svgH: 600,
    view: { x: 0, y: 0, k: 1 },
    drag: null,
    moved: 0,
    selected: null,
  };

  const svg = $('#kgSvg');

  function applyView() {
    const vp = svg.querySelector('#viewport');
    if (vp) vp.setAttribute('transform', `translate(${state.view.x},${state.view.y}) scale(${state.view.k})`);
  }

  function pointOf(evt) {
    const p = svg.createSVGPoint();
    p.x = evt.clientX;
    p.y = evt.clientY;
    const ctm = svg.getScreenCTM();
    return ctm ? p.matrixTransform(ctm.inverse()) : { x: p.x, y: p.y };
  }

  svg.addEventListener('wheel', (e) => {
    e.preventDefault();
    const before = pointOf(e);
    const factor = Math.exp(-e.deltaY * 0.0015);
    const k = Math.min(3, Math.max(0.35, state.view.k * factor));
    const scale = k / state.view.k;
    state.view.x = before.x - (before.x - state.view.x) * scale;
    state.view.y = before.y - (before.y - state.view.y) * scale;
    state.view.k = k;
    applyView();
  }, { passive: false });

  svg.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    state.drag = pointOf(e);
    state.moved = 0;
    svg.classList.add('dragging');
    svg.setPointerCapture(e.pointerId);
  });
  svg.addEventListener('pointermove', (e) => {
    if (!state.drag) return;
    const p = pointOf(e);
    const dx = p.x - state.drag.x;
    const dy = p.y - state.drag.y;
    state.view.x += dx;
    state.view.y += dy;
    state.moved += Math.abs(dx) + Math.abs(dy);
    state.drag = p;
    applyView();
  });
  const endDrag = (e) => {
    if (state.drag) {
      state.drag = null;
      svg.classList.remove('dragging');
      try { svg.releasePointerCapture(e.pointerId); } catch { /* ignore */ }
    }
  };
  svg.addEventListener('pointerup', endDrag);
  svg.addEventListener('pointercancel', endDrag);

  $('#kgReset').addEventListener('click', () => {
    state.view = { x: 0, y: 0, k: 1 };
    applyView();
  });

  $('#kgRender').addEventListener('click', () => render());
  $('#kgCode').addEventListener('keydown', (e) => { if (e.key === 'Enter') render(); });
  $('#kgProduct').addEventListener('change', (e) => {
    if (e.target.value) {
      $('#kgCode').value = e.target.value;
      render();
    }
  });

  async function loadProducts() {
    const r = await api('/api/kg/products');
    const sel = $('#kgProduct');
    sel.innerHTML =
      r.products.map((p) => `<option value="${esc(p.code)}">${esc(p.code)} · ${esc(p.name)}</option>`).join('') +
      '<option value="">自定义物料…</option>';
    if (r.products.length) {
      sel.value = r.products[0].code;
      $('#kgCode').value = r.products[0].code;
    }
  }

  function layout(nodes) {
    const groups = new Map();
    nodes.forEach((n) => {
      const lv = n.level === null || n.level === undefined ? 0 : Number(n.level);
      if (!groups.has(lv)) groups.set(lv, []);
      groups.get(lv).push(n);
    });
    const levels = [...groups.keys()].sort((a, b) => a - b);
    const MAX_PER_ROW = 14;
    const GAP_X = 64;
    const GAP_Y = 50;
    const PAD_X = 52;
    const PAD_Y = 48;
    const LEVEL_GAP = 34;

    const maxRowCount = Math.max(1, ...levels.map((lv) => Math.min(MAX_PER_ROW, groups.get(lv).length)));
    const width = Math.max(760, PAD_X * 2 + (maxRowCount - 1) * GAP_X);
    const pos = new Map();
    let cursorY = PAD_Y;
    levels.forEach((lv) => {
      const arr = groups.get(lv);
      const rows = Math.ceil(arr.length / MAX_PER_ROW);
      for (let r = 0; r < rows; r += 1) {
        const slice = arr.slice(r * MAX_PER_ROW, (r + 1) * MAX_PER_ROW);
        const span = (slice.length - 1) * GAP_X;
        const startX = (width - span) / 2;
        slice.forEach((n, i) => {
          pos.set(n.code, { x: startX + i * GAP_X, y: cursorY + r * GAP_Y });
        });
      }
      cursorY += rows * GAP_Y + LEVEL_GAP;
    });
    const height = Math.max(420, cursorY - LEVEL_GAP + PAD_Y);
    return { pos, width, height };
  }

  function draw(g) {
    if (!g.nodes.length) {
      svg.innerHTML = '';
      toast('这个物料没有可展示的邻居');
      return;
    }
    const { pos, width, height } = layout(g.nodes);
    state.svgW = width;
    state.svgH = height;
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');

    const edgeHtml = g.edges
      .map((e) => {
        const a = pos.get(e.source);
        const b = pos.get(e.target);
        if (!a || !b) return '';
        return `<line class="kg-edge ${e.rel === 'forecastProduct' ? 'demand' : ''}"
          x1="${a.x}" y1="${a.y}" x2="${b.x}" y2="${b.y}" marker-end="url(#arrow)" />`;
      })
      .join('');

    const showAllLabels = g.nodes.length <= 30;
    const nodeHtml = g.nodes
      .map((n) => {
        const p = pos.get(n.code);
        if (!p) return '';
        const color = COLOR[n.type] || COLOR.Material;
        const r = n.focus ? 13 : n.type === 'Product' ? 10 : n.type === 'DemandForecast' ? 9 : n.level >= 3 ? 6.5 : 8;
        const label = String(n.label || n.code);
        const short = label.length > 14 ? `${label.slice(0, 14)}…` : label;
        const labelVisible = showAllLabels || n.focus || n.type === 'Product' || n.level <= 2 || n.type === 'DemandForecast';
        return `<g class="kg-node" data-code="${esc(n.code)}">
          <title>${esc(n.code)} · ${esc(label)}${n.status ? ` · ${esc(n.status)}` : ''}</title>
          ${n.focus ? `<circle class="halo" cx="${p.x}" cy="${p.y}" r="${r + 6}" />` : ''}
          <circle cx="${p.x}" cy="${p.y}" r="${r}" fill="${color}" />
          ${labelVisible ? `<text x="${p.x + r + 5}" y="${p.y + 4}">${esc(short)}</text>` : ''}
        </g>`;
      })
      .join('');

    svg.innerHTML = `<defs>
        <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
          <path d="M 0 0 L 10 5 L 0 10 z" fill="#94a3b8"></path>
        </marker>
      </defs>
      <g id="viewport">
        <g class="kg-edges">${edgeHtml}</g>
        <g class="kg-nodes">${nodeHtml}</g>
      </g>`;
    applyView();

    $$('.kg-node', svg).forEach((node) => {
      node.addEventListener('click', (e) => {
        if (state.moved > 5) return;
        const code = node.dataset.code;
        selectNode(code);
        showDetail(code);
      });
    });
    $('#kgCounts').textContent = `${fmt(g.counts.nodes)} 节点 / ${fmt(g.counts.edges)} 边${g.truncated ? ' · 节点已截断' : ''}`;
    $('#kgDetailHint').textContent = g.focus;
  }

  function selectNode(code) {
    state.selected = code;
    $$('.kg-node', svg).forEach((n) => n.classList.toggle('selected', n.dataset.code === code));
  }

  async function showDetail(code) {
    const box = $('#kgDetail');
    box.innerHTML = `<div class="loading-line"><span class="spinner"></span><span>加载 ${esc(code)}…</span></div>`;
    try {
      const ent = await api(`/api/ontology/entity/${encodeURIComponent(code)}`);
      if (ent.type === 'DemandForecast') {
        box.innerHTML = `<h3 style="font-size:14px">${esc(ent.name)} ${badge('需求预测', 'violet')}</h3>
          <dl class="kv">
            <dt>需求数量</dt><dd><b>${fmt(ent.qty)}</b> 套</dd>
            <dt>要求交期</dt><dd>${esc(ent.due)}</dd>
            <dt>对应产品</dt><dd><a href="#" data-code="${esc(ent.product)}">${esc(ent.product)} ${esc(ent.productName)}</a></dd>
          </dl>`;
        $$('#kgDetail [data-code]').forEach((a) => a.addEventListener('click', (e) => {
          e.preventDefault();
          $('#kgCode').value = a.dataset.code;
          render();
          selectNode(a.dataset.code);
          showDetail(a.dataset.code);
        }));
        return;
      }
      let st = null;
      try { st = await api(`/api/ontology/structure/${encodeURIComponent(code)}`); } catch { /* 叶子或结构不可用 */ }
      const stock = ent.stock || {};
      const status = ent.status || {};
      const children = st ? st.children : ent.children || [];
      const parents = st ? st.parents : ent.parents || [];
      box.innerHTML = `
        <h3 style="font-size:15px">${esc(ent.name)}</h3>
        <div class="row" style="margin:6px 0 10px">
          ${badge(TYPE_LABEL[ent.type] || ent.type, ent.type === 'Product' ? 'teal' : ent.type === 'PurchasedItem' ? 'warn' : 'info')}
          <span class="badge line">L${esc(ent.level)}</span>
          ${status.label ? badge(status.label, 'line') : ''}
        </div>
        <dl class="kv">
          <dt>编码</dt><dd class="mono">${esc(ent.code)}</dd>
          <dt>类型</dt><dd>${esc(TYPE_LABEL[ent.type] || ent.type)}</dd>
          <dt>库存</dt><dd><b>${fmt(stock.qty)}</b> ${esc(ent.unit || '')}（${stock.kind === 'FinishedStock' ? '成品库存' : '物料库存'}）</dd>
          ${ent.poIssued !== null && ent.poIssued !== undefined ? `<dt>采购 PO</dt><dd>${ent.poIssued ? '已下' : '未下'}</dd>` : ''}
          <dt>提前期</dt><dd>${ent.poIssued !== null && ent.poIssued !== undefined ? `${ent.procurementLeadDays || '—'} 天（采购）` : `${ent.productionLeadDays || '—'} 天（自制）`}</dd>
          ${ent.transit ? `<dt>在途</dt><dd>${fmt(ent.transit)} ${esc(ent.unit || '')}${ent.transitEta ? ` · 预计 ${esc(ent.transitEta)}` : ''}</dd>` : ''}
          ${st ? `<dt>全展开下级</dt><dd>${fmt(st.descendants)} 个（直属 ${st.children.length}）</dd>` : ''}
        </dl>
        ${parents.length ? `<div class="section-note">上级</div><ul class="list-mini">${parents.map((p) => `<li><a href="#" data-code="${esc(p.code)}">${esc(p.code)}</a><span class="muted">L${esc(p.level)} ${esc(p.name)}</span></li>`).join('')}</ul>` : ''}
        ${children.length ? `<div class="section-note" style="margin-top:10px">直属下级（前 10）</div><ul class="list-mini">${children.slice(0, 10).map((c) => `<li><a href="#" data-code="${esc(c.code)}">${esc(c.code)}</a><span class="muted">${esc(c.name)}</span></li>`).join('')}</ul>` : ''}
        <div class="row" style="margin-top:14px">
          <button class="btn small primary" id="kgCenter">以它为中心渲染</button>
          <button class="btn small" id="kgAsk">去问智能体</button>
        </div>`;
      $('#kgCenter').addEventListener('click', () => {
        $('#kgCode').value = ent.code;
        render();
      });
      $('#kgAsk').addEventListener('click', () => {
        const q = ent.type === 'Product'
          ? `${ent.code} 现在最多可供多少套？`
          : `${ent.code} 现在是什么状态？`;
        location.href = `/?q=${encodeURIComponent(q)}`;
      });
      $$('#kgDetail [data-code]').forEach((a) => a.addEventListener('click', (e) => {
        e.preventDefault();
        const c = a.dataset.code;
        $('#kgCode').value = c;
        render();
        selectNode(c);
        showDetail(c);
      }));
    } catch (e) {
      box.innerHTML = `<div class="badge danger">${esc(e.message)}</div>`;
    }
  }

  async function render() {
    const code = ($('#kgCode').value.trim() || $('#kgProduct').value || '').trim();
    if (!code) { toast('请选择产品或输入物料编码'); return; }
    const depth = Number($('#kgDepth').value);
    const maxNodes = Number($('#kgMax').value);
    try {
      const g = await api(`/api/kg/subgraph?code=${encodeURIComponent(code)}&depth=${depth}&max_nodes=${maxNodes}`);
      draw(g);
      const focusNode = g.nodes.find((n) => n.focus);
      if (focusNode) showDetail(focusNode.code);
    } catch (e) {
      toast(e.message, 'err');
    }
  }

  (async () => {
    await initShell('kg');
    try {
      await loadProducts();
      await render();
    } catch (e) {
      toast(e.message, 'err');
    }
  })();
})();
