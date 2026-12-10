import {
  h,
  $,
  icon,
  svg,
  btn,
  tag,
  api,
  drawer,
  actions,
  empty,
  line,
  group,
  facts,
  clock,
  date,
  direction,
  sourceLink,
  paint,
  notice,
  states,
} from './ui.js';
import { focusPanel } from './watchlist.js';

const tabs = { analysis: '实时重要事件', digest: '定时简报', catch_up: '断档补报' };
let mode = 'analysis',
  tier = '',
  rows = [],
  cursor = null,
  feedVersion = 0;
const symbol = new URLSearchParams(location.search).get('symbol') || '';

export function openReport(id, summary = {}) {
  drawer('事件分析', async () => {
    const item = await api('monitor/reports/' + encodeURIComponent(id));
    if (Array.isArray(item.items)) return brief(id, item);
    const category = item.category || summary.category;
    const sources = item.sources?.length
      ? item.sources
      : item.kind === 'research_review' ? [] : [
          {
            source: item.source,
            url: item.source_url,
            published_at: item.published_at,
            received_at: item.observed_at,
            occurred_at: item.occurred_at,
            passage_ids: item.passage_ids,
          },
        ];
    const member = sources[0]?.member?.split('.');
    const eventId = summary.event_id || item.event_id || member?.[0];
    const version = summary.version || item.version || member?.[1];
    const feedback = h('div.stack');
    if (category) {
      const profile = await api('focus');
      const renderFeedback = (current) => {
        const buttons = [1, 2, 3].map((t) =>
          btn(
            'Tier ' + t,
            async () => {
              await api('focus/tier', { category, tier: t });
              renderFeedback(t);
              notice('已保存，将用于后续同类事件');
            },
            { cls: current === t ? 'btn selected' : 'btn', pressed: current === t },
          ),
        );
        feedback.replaceChildren(
          h('h3', '此类事件的优先级'),
          line(tag(category), ...buttons),
          h('small', 'Tier 1 紧急 · Tier 2 简报 · Tier 3 归档'),
        );
      };
      renderFeedback(profile.tier_overrides[category] ?? item.tier ?? summary.tier);
    }
    return group(
      line(
        tag('Tier ' + (item.tier || summary.tier || 1), 'tier' + (item.tier || summary.tier || 1)),
        direction(item.direction),
        ...(item.affected || []).map((s) => tag(s)),
      ),
      h('h2.detail-title', item.headline),
      h('small', '分析时间 ' + date(item.created_at || item.observed_at)),
      Object.keys(item.symbol_directions || {}).length > 0 &&
        line(Object.entries(item.symbol_directions).map(([s, d]) => line(tag(s), direction(d)))),
      facts('上次判断', item.prior_judgment),
      facts(item.kind === 'research_review' ? '本期复查' : '传导路径', item.transmission || item.impact),
      facts('利多因素', item.bullish, 'bullish'),
      facts('利空因素', item.bearish, 'bearish'),
      facts('不确定性', item.uncertainty),
      facts('待验证', item.next_check),
      facts('披露事实', item.detail),
      item.kind === 'research_review' && h('a.btn', {href:'/research/cases/'+encodeURIComponent(item.case_id)+'#'+encodeURIComponent(item.job_id)}, '查看原案与校准'),
      sources.length > 0 && h('h3', '原文与时间'),
      sources.map((s) =>
        h(
          'details',
          h('summary', s.source || '原始来源'),
          h('p', '发布 ' + date(s.published_at)),
          h('p', '本机收到 ' + date(s.received_at)),
          s.occurred_at && h('p', '发生 ' + date(s.occurred_at)),
          sourceLink(s.url, '打开原文'),
          (s.passage_ids || []).map((ref, i) =>
            h(
              'p',
              h(
                'a',
                {
                  href:
                    '/research/evidence/' +
                    encodeURIComponent(ref) +
                    '?cutoff=' +
                    encodeURIComponent(item.cutoff || s.received_at),
                },
                '证据段落 ' + (i + 1),
              ),
            ),
          ),
        ),
      ),
      feedback,
      eventId &&
        version &&
        btn(
          '开启事件研究',
          async () => {
            const r = await api(
              'research/events/' + encodeURIComponent(eventId) + '/' + encodeURIComponent(version),
              {},
            );
            location.assign('/research/cases/' + encodeURIComponent(r.case_id));
          },
          { icon: 'notebook' },
        ),
    );
  });
}
function brief(id, item) {
  const list = h('div.stack'),
    more = h('div');
  const append = (page) => {
    for (const r of page.items)
      list.append(btn(r.headline, () => openReport(r.report_id, r), { cls: 'list-btn', icon: 'chevron' }));
    more.replaceChildren();
    if (page.next_offset != null)
      more.append(
        btn('更多条目', async () =>
          append(await api('monitor/reports/' + encodeURIComponent(id) + '?offset=' + page.next_offset)),
        ),
      );
  };
  append(item);
  return group(
    tag(tabs[item.kind]),
    h('h2', item.headline),
    h('small', date(item.created_at) + ' · ' + item.total + ' 条分析'),
    item.unreviewed && h('p', '待复核 ' + item.unreviewed + ' 条'),
    list,
    more,
  );
}
function radar(items, stamp) {
  const box = h('div.radar'),
    chart = svg('svg', { viewBox: '0 0 260 260', 'aria-hidden': 'true' });
  for (let r of [30, 59, 88, 116]) chart.append(svg('circle', { cx: 130, cy: 130, r, class: 'orbit' }));
  for (let i = 0; i < 72; i++) {
    const angle = (Math.PI * i) / 36,
      inner = i % 6 === 0 ? 110 : 114;
    chart.append(
      svg('line', {
        x1: 130 + inner * Math.sin(angle),
        y1: 130 - inner * Math.cos(angle),
        x2: 130 + 118 * Math.sin(angle),
        y2: 130 - 118 * Math.cos(angle),
        class: 'tick',
      }),
    );
  }
  chart.append(svg('path', { d: 'M130 6v248M6 130h248M48 48l164 164M48 212 212 48', class: 'cross' }));
  const sweep = svg('g', { class: 'sweep' });
  sweep.append(
    svg('path', { d: 'M130 130l0-116a116 116 0 0 1 82 34z', fill: 'rgba(82,216,158,.085)' }),
    svg('path', { d: 'M130 130l82-82', stroke: '#80d8ae', 'stroke-width': 1 }),
  );
  chart.append(sweep, svg('circle', { cx: 130, cy: 130, r: 3, fill: '#adf5d5' }));
  box.append(chart);
  const slots = new Map();
  for (const r of items) {
    const slot = r.tier + '-' + Math.round((Date.parse(stamp) - Date.parse(r.created_at)) / 3600000);
    if (!slots.has(slot)) slots.set(slot, []);
    slots.get(slot).push(r);
  }
  for (const cluster of slots.values()) {
    const r = cluster[0];
    const a = ((Date.parse(stamp) - Date.parse(r.created_at)) / 86400000) * Math.PI * 2;
    const radius = r.tier === 1 ? 59 : 88;
    const multiple = cluster.length > 1;
    const title = multiple ? cluster.length + ' 个同级信号' : r.headline;
    const open = () =>
      multiple ? drawer(title, () => group(cluster.map(storyRow))) : openReport(r.report_id, r);
    const dot = btn(multiple ? String(cluster.length) : '', open, {
      cls: 'blip tier' + r.tier + (multiple ? ' cluster' : ''),
      aria: title,
      title,
    });
    dot.style.left = 50 + (radius * Math.sin(a)) / 2.6 + '%';
    dot.style.top = 50 - (radius * Math.cos(a)) / 2.6 + '%';
    box.append(dot);
  }
  return box;
}
function hero(o) {
  const top = o.recent.find((x) => x.tier === 1) || o.recent[0];
  return h(
    'div.signal-hero',
    h(
      'div.hero-copy',
      h('div.kicker', h('span.pip'), 'SIGNAL RADAR', h('span.period', '24H')),
      h(
        'h2',
        top
          ? btn(top.headline, () => openReport(top.report_id, top), { cls: 'headline-btn' })
          : '等待重要信号',
      ),
      h('p.clamp', top?.impact || (top ? '查看事件分析与原文。' : '过去 24 小时内暂无分级事件。')),
      h('div.hero-legend', tag('Tier 1 · 紧急', 'tier1'), tag('Tier 2 · 关注', 'tier2')),
    ),
    h(
      'div.radar-stage',
      radar(o.recent, o.as_of),
      h('span.radar-caption', '近 24h · 最新 ' + o.recent.length + ' 个信号'),
    ),
  );
}
const stat = (name, value, ico, style) =>
  h(
    'div.stat',
    h('span.stat-icon', { class: 'stat-icon ' + style }, icon(ico)),
    h('div', h('span.stat-label', name), h('strong', value)),
  );
function receipts() {
  drawer('原始收件', async () => {
    const list = group(),
      more = h('div');
    const append = async (before = '') => {
      const page = await api('monitor/events' + (before ? '?before=' + before : ''));
      if (!before && !page.items.length)
        list.append(empty('antenna', '尚无收件', '来源完成采集后可在这里核对原始条目。'));
      for (const e of page.items)
        list.append(
          h(
            'a.list-btn',
            { href: '/monitor/events/' + encodeURIComponent(e.event_id) + '/' + e.version },
            group(h('small', e.source_id + ' · 收到 ' + date(e.received_at)), h('strong', e.title)),
          ),
        );
      more.replaceChildren();
      if (page.items.length === 100 && page.next_before)
        more.append(btn('更早收件', () => append(page.next_before)));
    };
    await append();
    return group(list, more);
  });
}
function sourcePanel(data) {
  const healthy = data.sources.filter((s) => s.coverage === 'ok').length;
  const failed = data.sources.filter((s) => ['degraded', 'delayed'].includes(s.coverage)).length;
  const leased = data.worker.filter((x) => x.state === 'leased').reduce((s, x) => s + x.tasks, 0);
  const waiting = data.worker.filter((x) => x.state === 'ready').reduce((s, x) => s + x.tasks, 0);
  const activity = data.worker_activity;
  const statusRow = (ico, label, value, cls) =>
    h('div.health-row', icon(ico), h('span', label), h('b', { class: cls }, value));
  return h(
    'section.card.health',
    h('div.card-title', icon('activity'), h('h2', '运行状态')),
    statusRow(
      'antenna',
      '数据源',
      failed
        ? failed + ' 个异常'
        : data.sources.length
          ? healthy + '/' + data.sources.length + ' 正常'
          : '等待首次采集',
      failed ? 'amber' : '',
    ),
    h(
      'div.source-strip',
      data.sources.map((s) =>
        h('i', { class: 's-' + s.coverage, title: s.source_id + ' · ' + (states[s.coverage] || s.coverage) }),
      ),
    ),
    statusRow(
      'chip',
      'Agent Worker',
      activity.expired_last_hour
        ? '近 1h 过期 ' + activity.expired_last_hour
        : leased
          ? '处理中 ' + leased
          : waiting
            ? '待领取 ' + waiting
            : '队列空闲',
      activity.expired_last_hour ? 'amber' : '',
    ),
    btn(
      '查看覆盖与缺口',
      () =>
        drawer('数据覆盖', () =>
          group(
            h(
              'small',
              'Worker 最近领取 ' + date(activity.last_claim) + ' · 待领取 ' + waiting + ' · 已领取 ' + leased,
            ),
            data.sources.map((s) =>
              h(
                'div.health-detail',
                line(h('strong', s.source_id), tag(states[s.coverage] || s.coverage)),
                h('small', '最近成功 ' + date(s.last_success)),
              ),
            ),
            h('h3', '覆盖缺口'),
            data.gaps.length ? data.gaps.map((g) => facts(g.source_id, g.detail)) : h('p', '暂无已记录缺口'),
            btn('查看原始收件', receipts, { icon: 'feed' }),
            h('a', { href: '/status' }, '完整系统状态 →'),
          ),
        ),
      { cls: 'text-btn', icon: 'arrow' },
    ),
  );
}
export function storyRow(r) {
  const b = btn('', () => openReport(r.report_id, r), { cls: 'story' });
  b.append(
    h('div.time-col', h('strong', clock(r.created_at)), h('small', date(r.created_at, false).slice(5))),
    h('span.timeline-dot', { class: 'timeline-dot tier' + r.tier }),
    h(
      'div.story-copy',
      line(
        tag('TIER ' + r.tier, 'tier' + r.tier),
        direction(r.direction),
        (r.affected || []).slice(0, 4).map((s) => tag(s)),
      ),
      h('h3', r.headline),
      h('small', r.category + ' · ' + r.source_count + ' 个来源'),
    ),
    icon('chevron'),
  );
  return b;
}
function feedBox() {
  const body = h('div'),
    controls = h('div.filterbar');
  const tabsBox = h('div.segmented', { 'aria-label': '事件类型' }),
    tierBox = h('div.tier-filters');
  const load = async (append = false) => {
    const seq = ++feedVersion;
    await paint(body, async () => {
      const query = new URLSearchParams({ kind: mode });
      if (mode === 'analysis' && tier) query.set('tier', tier);
      if (mode === 'analysis' && symbol) query.set('symbol', symbol);
      if (append && cursor) query.set('before', cursor);
      const result = await api('monitor/feed?' + query);
      if (seq !== feedVersion) return h('div');
      rows = append ? [...rows, ...result.items] : result.items;
      cursor = result.next_before;
      const contents = rows.map((r) =>
        mode === 'analysis'
          ? storyRow(r)
          : btn(
              line(
                tag(mode === 'digest' ? 'Digest' : 'Catch-up'),
                h('strong', r.headline),
                h('small', date(r.created_at) + ' · ' + r.total + ' 条'),
              ),
              () => openReport(r.id),
              { cls: 'list-btn' },
            ),
      );
      return h(
        'div.feed-rows',
        { 'data-paged': append ? 'yes' : null },
        contents.length
          ? contents
          : empty(
              mode === 'analysis' ? 'radar' : 'layers',
              mode === 'analysis' ? '暂无符合条件的事件' : '暂无' + tabs[mode],
              mode === 'analysis' ? '可调整分级筛选，或查看采集到的原始条目。' : '生成后的简报将按时间排列。',
              mode === 'analysis' && btn('查看原始收件', receipts, { cls: 'text-btn' }),
            ),
        cursor && btn('加载更多', () => load(true), { cls: 'more' }),
      );
    });
  };
  function select() {
    tabsBox.replaceChildren(
      ...Object.entries(tabs).map(([key, label]) =>
        btn(
          label,
          () => {
            mode = key;
            select();
          },
          { cls: key === mode ? 'selected' : '', pressed: key === mode },
        ),
      ),
    );
    tierBox.replaceChildren(
      ...(mode === 'analysis'
        ? ['', '1', '2'].map((t) =>
            btn(
              t ? 'Tier ' + t : '全部',
              () => {
                tier = t;
                select();
              },
              { cls: t === tier ? 'selected' : '', pressed: t === tier },
            ),
          )
        : []),
    );
    load();
  }
  controls.append(tabsBox, tierBox);
  select();
  return h(
    'section.card.feed',
    h(
      'div.card-title',
      icon('feed'),
      h('h2', '事件时间轴'),
      symbol && h('a', { href: '/monitor' }, symbol + ' ×'),
    ),
    controls,
    body,
  );
}
export async function monitor() {
  actions(btn('关注偏好', focusPanel, { icon: 'sliders' }));
  const top = h('div'),
    side = h('div'),
    stats = h('div');
  $('#view').replaceChildren(top, stats, h('div.monitor-grid', feedBox(), side));
  $('#view').setAttribute('aria-busy', 'false');
  const overview = api('monitor/overview'),
    health = api('monitor/health');
  await Promise.all([
    paint(top, async () => hero(await overview), monitor),
    paint(side, async () => sourcePanel(await health), monitor),
    paint(
      stats,
      async () => {
        const [o, s] = await Promise.all([overview, health]);
        return h(
          'div.metrics',
          stat('重要事件 · 24h', o.total, 'layers', 'mint'),
          stat('Tier 1 紧急', o.urgent, 'bolt', 'amber'),
          stat('关联标的 · 24h', o.affected, 'target', 'violet'),
          stat('监控来源', s.sources.length, 'antenna', 'blue'),
        );
      },
      monitor,
    ),
  ]);
}
