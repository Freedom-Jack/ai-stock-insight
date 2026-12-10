import {
  h,
  $,
  svg,
  icon,
  tag,
  btn,
  line,
  group,
  empty,
  form,
  field,
  drawer,
  closeDrawer,
  actions,
  api,
  paint,
  notice,
  date,
  facts,
  sourceLink,
  states,
} from './ui.js';

const kinds = {
  supplies: '供应给',
  customer_of: '是其客户',
  invests_in: '投资于',
  cross_holding: '交叉持股',
  exposed_to: '因子敞口',
};
const percent = (n) => (n == null ? '—' : (n * 100).toFixed(1) + '%');
const number = (n) => (n == null ? '—' : n.toFixed(2));
let currentRef = '',
  generation = 0;

function heatmap(q) {
  const names = Object.keys(q.correlations);
  const table = h(
    'table.matrix',
    h('caption.sr', '日收益率相关性，点击单元格查看共同样本'),
    h(
      'thead',
      h(
        'tr',
        h('th'),
        names.map((s) => h('th', { scope: 'col' }, s)),
      ),
    ),
  );
  table.append(
    h(
      'tbody',
      names.map((a, i) =>
        h(
          'tr',
          h('th', { scope: 'row' }, a),
          names.map((b, j) => {
            const n = q.correlations[a][b];
            const cell = h(
              'button',
              {
                type: 'button',
                'data-row': i,
                'data-col': j,
                'aria-label': a + ' 与 ' + b + ' 相关性 ' + number(n),
              },
              number(n),
            );
            if (n != null)
              cell.style.backgroundColor =
                n >= 0
                  ? 'hsl(156 38% ' + (14 + Math.abs(n) * 20) + '%)'
                  : 'hsl(266 34% ' + (16 + Math.abs(n) * 23) + '%)';
            return h('td', cell);
          }),
        ),
      ),
    ),
  );
  table.onclick = (e) => {
    const cell = e.target.closest('button');
    if (!cell) return;
    const a = names[cell.dataset.row],
      b = names[cell.dataset.col],
      n = q.correlations[a][b];
    drawer('相关性明细', () =>
      group(
        h('h2', a + ' × ' + b),
        h('strong.big-value', number(n)),
        h('p', '共同收益率观测 ' + q.observations[a][b] + ' 个'),
        h('small', q.first_session + ' — ' + q.last_session),
        n == null && facts('数据缺口', '至少需要三个共同观测值，且两组收益率都存在波动。'),
      ),
    );
  };
  return h(
    'section.card.chart-card',
    h('div.card-title', icon('grid'), h('h2', '相关性热力图')),
    h('div.chart-caption', '日收益率 · ' + q.sessions + ' 个交易日'),
    h('div.matrix-scroll', { tabindex: 0, 'aria-label': '滚动相关性矩阵' }, table),
    h('div.scale', h('span', '−1'), h('i'), h('span', '+1'), h('small', '— 缺失')),
  );
}
function graphPanel(view, rerun) {
  const graph = view.graph;
  const panel = h(
    'section.card.chart-card',
    h('div.card-title', icon('network'), h('h2', '产业链依赖图')),
    h('div.chart-caption', '客户、供应、投资与共因子'),
  );
  if (!graph) {
    panel.append(
      empty(
        'network',
        states[view.graph_state] || view.graph_state,
        '关系与原文将在私有 Worker 完成分析后显示。',
        btn(
          ['unrequested', 'expired'].includes(view.graph_state) ? '请求关系分析' : '刷新任务状态',
          () => rerun(['unrequested', 'expired'].includes(view.graph_state)),
          { icon: 'refresh' },
        ),
      ),
    );
    return panel;
  }
  if (!graph.edges.length) {
    panel.append(empty('network', '暂无已证实关系', '本次研究记录了 ' + graph.gaps.length + ' 项证据缺口。'));
  } else {
    const edges = graph.edges,
      nodes = graph.nodes,
      related = (id) => edges.filter((e) => e.source === id || e.target === id);
    const sorted = [...nodes].sort(
      (a, b) => b.linked_positions - a.linked_positions || related(b.id).length - related(a.id).length,
    );
    const select = h(
      'select',
      { 'aria-label': '依赖图中心节点' },
      sorted.map((n) => h('option', { value: n.id }, n.id)),
    );
    const box = h('div.graph-box'),
      pager = h('div.graph-pages'),
      exposure = h('p.chart-caption');
    let page = 0;
    const details = (id) =>
      drawer('节点与依赖', () =>
        group(
          h('h2', id),
          tag(qWeight(id)),
          related(id).length
            ? related(id).map((e) =>
                h(
                  'section.fact',
                  h('h3', e.source + ' → ' + e.target),
                  tag(kinds[e.kind]),
                  h('p', e.explanation),
                  facts('不确定性', e.uncertainty),
                  e.citations.map((key) => {
                    const s = graph.evidence[key];
                    return s
                      ? h(
                          'details',
                          h('summary', s.locator || '引用依据'),
                          h('blockquote', s.quote || s.text || s.observation),
                          h('small', s.published_at || s.published || ''),
                          sourceLink(s.url || s.source_url, '打开原文'),
                        )
                      : h('small', key);
                  }),
                ),
              )
            : h('p', '该节点暂无已证实依赖。'),
          h('small', '研究截止 ' + date(graph.research_cutoff)),
        ),
      );
    function qWeight(id) {
      return Object.hasOwn(view.quantitative.weights, id)
        ? '组合权重 ' + percent(view.quantitative.weights[id])
        : '外部节点';
    }
    function draw() {
      const center = select.value,
        rels = related(center),
        focus = nodes.find((n) => n.id === center);
      const neighbors =
        nodes.length <= 7
          ? nodes.map((n) => n.id).filter((id) => id !== center)
          : [...new Set(rels.map((e) => (e.source === center ? e.target : e.source)))];
      const slice = neighbors.slice(page * 6, page * 6 + 6);
      exposure.textContent =
        center + ' 直接关联 ' + focus.linked_positions + ' 项持仓 · 合计权重 ' + percent(focus.linked_weight);
      const points = new Map([[center, [50, 50]]]);
      slice.forEach((id, i) => {
        const a = ((i + 0.5) * 2 * Math.PI) / slice.length;
        points.set(id, [50 + 34 * Math.sin(a), 50 - 34 * Math.cos(a)]);
      });
      const lines = svg('svg', {
        viewBox: '0 0 100 100',
        preserveAspectRatio: 'none',
        'aria-hidden': 'true',
      });
      const shown = edges.filter((e) => points.has(e.source) && points.has(e.target));
      for (const edge of shown) {
        const [x1, y1] = points.get(edge.source),
          [x2, y2] = points.get(edge.target);
        const length = Math.hypot(x2 - x1, y2 - y1),
          dx = (x2 - x1) / length,
          dy = (y2 - y1) / length;
        const ax = x1 + 0.66 * (x2 - x1),
          ay = y1 + 0.66 * (y2 - y1);
        lines.append(
          svg('line', {
            x1,
            y1,
            x2,
            y2,
            stroke: '#609988',
            'stroke-width': 0.6,
            'stroke-dasharray': edge.kind === 'exposed_to' ? '2 1' : 'none',
          }),
        );
        lines.append(
          svg('path', {
            d:
              'M' +
              (ax - 2 * dx - 1.5 * dy) +
              ' ' +
              (ay - 2 * dy + 1.5 * dx) +
              'L' +
              ax +
              ' ' +
              ay +
              'L' +
              (ax - 2 * dx + 1.5 * dy) +
              ' ' +
              (ay - 2 * dy - 1.5 * dx),
            fill: 'none',
            stroke: '#9feac7',
            'stroke-width': 0.65,
          }),
        );
      }
      box.replaceChildren(lines);
      for (const [id, [x, y]] of points) {
        const node = btn(id, () => details(id), {
          cls: 'graph-node ' + (Object.hasOwn(view.quantitative.weights, id) ? 'held' : ''),
          title: id + ' · ' + qWeight(id),
        });
        node.style.left = x + '%';
        node.style.top = y + '%';
        box.append(node);
      }
      pager.replaceChildren(
        tag('持仓', 'mint'),
        tag('外部节点'),
        h('small', '显示 ' + shown.length + '/' + edges.length + ' 条关系'),
      );
      if (neighbors.length > 6)
        pager.append(
          btn(page + 1 + '/' + Math.ceil(neighbors.length / 6) + ' ›', () => {
            page = (page + 1) % Math.ceil(neighbors.length / 6);
            draw();
          }),
        );
    }
    select.onchange = () => {
      page = 0;
      draw();
    };
    draw();
    panel.append(line(select, exposure), box, pager);
  }
  if (graph.gaps.length)
    panel.append(
      h(
        'details',
        h('summary', '证据缺口 · ' + graph.gaps.length),
        graph.gaps.map((g) => h('p', g)),
      ),
    );
  return panel;
}
function inputPositions(load) {
  drawer('输入持仓权重', () => {
    const input = h('textarea', {
      required: true,
      rows: 6,
      spellcheck: 'false',
      placeholder: 'AAPL  3\nMSFT  2',
    });
    const window = h('input', { type: 'number', min: 3, max: 252, value: 60, required: true }),
      fetchHistory = h('input', { type: 'checkbox' });
    return form(
      [
        field('每行填写代码和相对权重；仅填代码时假设等权', input),
        field('已完成交易日数', window),
        h('label.check', fetchHistory, '本地行情不足时获取免费行情'),
      ],
      '生成组合透视',
      async () => {
        const lines = input.value
          .trim()
          .split(/\r?\n/)
          .map((s) => s.trim())
          .filter(Boolean)
          .map((s) => s.split(/[\s,，]+/));
        const symbols = lines.map((v) => v[0].toUpperCase()),
          weighted = lines[0]?.length === 2;
        if (
          !lines.length ||
          new Set(symbols).size !== lines.length ||
          lines.some(
            (v) =>
              v.length !== (weighted ? 2 : 1) ||
              (weighted && (!Number.isFinite(Number(v[1])) || Number(v[1]) <= 0)),
          )
        )
          throw new Error('请输入不重复的代码，并统一使用正权重或等权格式。');
        const result = await api('portfolio/xray', {
          positions: weighted ? Object.fromEntries(lines.map((v, i) => [symbols[i], Number(v[1])])) : symbols,
          window: Number(window.value),
          refresh: fetchHistory.checked ? null : false,
        });
        closeDrawer();
        load(result);
        notice('已生成私有组合快照');
      },
    );
  });
}
export function portfolio() {
  const options = $('#snapshot-options').content.cloneNode(true);
  const picker = h(
    'select',
    { 'aria-label': '选择冻结快照' },
    h('option', { value: '' }, '选择冻结快照'),
    options,
  );
  const board = h('div');
  const show = (view) => {
    currentRef = view.snapshot_ref;
    if (![...picker.options].some((o) => o.value === currentRef))
      picker.append(h('option', { value: currentRef }, date(view.quantitative.as_of) + ' · ' + view.position_source));
    picker.value = currentRef;
    history.replaceState(null, '', '#' + encodeURIComponent(currentRef));
    const q = view.quantitative;
    const metric = (label, val) => h('div.stat', h('div', h('span.stat-label', label), h('strong', val)));
    return group(
      h(
        'div.metrics',
        metric('实际有效分散度', number(q.effective_bets)),
        metric('完整覆盖权重', percent(q.covered_weight)),
        metric('组合标的', Object.keys(q.weights).length),
        metric('相关簇集中度 HHI', number(q.cluster_hhi)),
      ),
      h('small', view.position_source + ' · 估值 ' + date(q.as_of)),
      h(
        'div.xray-grid',
        heatmap(q),
        graphPanel(view, (prepare) => load(view.snapshot_ref, prepare)),
      ),
      h(
        'details',
        h('summary', '持仓、覆盖缺口与计算范围'),
        h('p', '行情窗口 ' + q.first_session + ' 至 ' + q.last_session + ' · ' + q.return_basis),
        h('p', '已覆盖部分有效分散度 ' + number(q.effective_bets_covered)),
        Object.entries(q.weights).map(([s, v]) =>
          h(
            'div.health-row',
            h('b', s),
            h('span', percent(v)),
            h('small', q.gaps[s] ? q.sources[s]?.gap || q.gaps[s].detail : '覆盖完整'),
          ),
        ),
      ),
    );
  };
  const choose = (view) => {
    generation++;
    paint(board, () => show(view));
  };
  async function load(ref, prepare = false) {
    const id = ++generation;
    if (!ref) {
      currentRef = '';
      history.replaceState(null, '', location.pathname);
      await paint(board, () =>
        empty(
          'network',
          '载入第一份组合',
          '输入相对权重，或选择已冻结的快照。',
          btn('输入权重', () => inputPositions(choose), { icon: 'plus' }),
        ),
      );
      return;
    }
    currentRef = ref;
    await paint(board, async () => {
      const result = await api('portfolio/xray/' + encodeURIComponent(ref), prepare ? {} : undefined);
      return id === generation ? show(result) : h('div');
    });
  }
  picker.onchange = () => load(picker.value);
  window.onhashchange = () => load(location.hash.slice(1));
  actions(btn('输入权重', () => inputPositions(choose), { cls: 'primary', icon: 'plus' }));
  $('#view').replaceChildren(h('div.filterbar', field('冻结快照', picker)), board);
  $('#view').setAttribute('aria-busy', 'false');
  return load(location.hash.slice(1) || picker.options[1]?.value || '');
}
