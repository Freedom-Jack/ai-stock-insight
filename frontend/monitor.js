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
  changes,
  jobLink,
} from './ui.js';
import { focusPanel } from './watchlist.js';

const tabs = { analysis: '实时重要事件', digest: '定时简报', catch_up: '断档补报' };
const checks = {
  identity: '发行人和证券', terms: '商业条件', confounders: '同期影响因素', comparison: '独立对照',
  adoption: '客户与使用反馈', expectations: '事前预期', market: '市场反应',
};
const support = { direct: '直接证据', indirect: '间接证据', unconfirmed: '待核实' };
const shift = { stronger: '假设增强', weaker: '假设减弱', unchanged: '维持判断', open: '尚无定论' };
let mode = new URLSearchParams(location.search).get('view') === 'catch_up' ? 'catch_up' : 'analysis',
  tier = '',
  rows = [],
  cursor = null,
  feedVersion = 0;
const symbol = new URLSearchParams(location.search).get('symbol') || '';

function rating(id, item) {
  if (item.feedback === undefined) return null;
  const box = line();
  const render = (value) => box.replaceChildren(...Object.entries({
    useful:'有用', noise:'无用', duplicate:'重复', missed:'有遗漏',
  }).map(([outcome, label]) => btn(label, async () => {
    const r = await api('monitor/reports/' + encodeURIComponent(id) + '/feedback', {outcome});
    render(r.outcome);
    notice('已记录反馈，提醒规则保持不变');
  }, { cls: outcome === value ? 'btn selected' : 'btn', pressed:outcome === value })));
  render(item.feedback);
  return group(h('h3', '这份提醒有帮助吗？'), box);
}

function storyCheck(id, check) {
  if (!check) return null;
  const select = h('select', { 'aria-label': '核对时可补入的官方材料' },
    h('option', { value: '' }, '只核对同一事件已引用的资料'),
    check.official.map((o) => h('option', { value: o.passage_id }, date(o.published_at) + ' · ' + o.title)));
  const preview = h('div.stack');
  select.onchange = () => {
    const source = check.official.find((o) => o.passage_id === select.value);
    preview.replaceChildren();
    if (source) preview.append(group(h('small', '本机收到 ' + date(source.received_at)), sourceLink(source.url, source.title)));
  };
  return group(
    check.checks.slice(0,1).map((result) => group(
      h('h3', '后续核对 · ' + date(result.cutoff)),
      result.answer && h('p', result.answer),
      jobLink(result.id, (states[result.state] || result.state) + ' · 打开核对与引文 →'))),
    h('details', h('summary', '同一事件与后续核对'),
      check.history.map((entry) => btn(date(entry.created_at) + (entry.tier === 3 ? ' · 静默 · ' : ' · ') + entry.headline,
        () => openReport(entry.id), { cls: 'text-btn' })),
      h('small', '以现在为截止点重新核对。可补选一份同期公告，时间相近并不表示有关。'),
      select, preview, btn('核对现有证据', async () => {
        const r = await api('monitor/reports/' + encodeURIComponent(id) + '/verify', { extra: select.value || null });
        location.assign('/research?job=' + encodeURIComponent(r.job_id));
      }, { icon: 'notebook' })));
}

export function openReport(id, summary = {}) {
  let digest;
  drawer('事件分析', async () => {
    if (digest) return digest;
    const item = await api('monitor/reports/' + encodeURIComponent(id));
    if (Array.isArray(item.items)) {
      digest = brief(id, item);
      return digest;
    }
    const category = item.category || summary.category;
    const title = item.brief?.title || item.headline;
    const impact = item.transmission || item.impact;
    const read = item.investment;
    const originals = item.source_report_ids || [];
    const previous = item.related_report || item.previous_alert_id;
    const sources = item.sources?.length
      ? item.sources
      : ['research_review', 'health'].includes(item.kind) ? [] : [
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
    const feedback = h('div');
    const preferences = async () => {
      const profile = await api('focus');
      const box = group();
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
        box.replaceChildren(
          h('h3', '此类事件的优先级'),
          line(tag(category), ...buttons),
          h('small', 'Tier 1 紧急 · Tier 2 简报 · Tier 3 归档'),
        );
      };
      renderFeedback(profile.tier_overrides[category] ?? item.tier ?? summary.tier);
      return box;
    };
    return group(
      h('h2.detail-title', title),
      item.brief?.impact && item.brief.impact !== title && h('p', item.brief.impact),
      h('small', '生成 ' + date(item.created_at || item.observed_at) + (item.cutoff ? ' · 证据截止 ' + date(item.cutoff) : '')),
      line(
        tag('Tier ' + (item.tier || summary.tier || 1), 'tier' + (item.tier || summary.tier || 1)),
        item.kind !== 'health' && direction(item.direction),
        item.evidence_status === 'source_only' && tag('原件首报 · 未经助手研判', 'amber'),
        item.evidence_status === 'assistant_analysis' && tag('助手研判', 'mint'),
        item.late_review && tag('任务过期后补查', 'amber'),
        ...(item.affected_groups || []).map((s) => tag(s)),
        ...(item.affected || []).map((s) => tag(s)),
      ),
      item.kind === 'health' && h('a', { href: '/status#coverage' }, '核对来源状态 →'),
      originals.map((ref, i) =>
        btn('查看原件首报' + (originals.length > 1 ? ' ' + (i + 1) : ''), () => openReport(ref), { cls: 'text-btn' }),
      ),
      previous && !originals.includes(previous) &&
        btn('查看上次报告', () => openReport(previous), { cls: 'text-btn' }),
      title !== item.headline && facts('事件事实', item.headline),
      facts('分发复盘', item.delivery_note),
      item.detail !== item.headline && facts(item.kind === 'health' ? '告警时的检查结果' : '披露事实', item.detail),
      read && group(
        line(tag(support[read.support]), tag(shift[read.change])),
        facts('投资假设', read.premise),
        facts('关键证据', read.fact),
        facts('其他解释', read.alternative),
        facts('改判条件', read.trigger),
      ),
      item.review_checks && group(
        h('h3', '公开资料复核'),
        h('small', '首次截止 ' + date(item.original_cutoff) + ' · 收到复核 ' + date(item.review_received_at)),
        item.comparison_status && tag(item.comparison_status === 'cited' ? '已引用外部对照，待核原文' : '缺少独立对照'),
        Object.entries(item.review_checks).map(([key, check]) =>
          facts(checks[key], check.finding + (check.refs.length ? '  ' + check.refs.join('、') : ''))),
        item.review_checks.comparison?.query && facts('对照检索', item.review_checks.comparison.query),
        (item.market_observations || []).map((q) => h('p', q.label + ' · ' + q.ref)),
        item.market_observations?.length > 0 && h('small', '先后顺序按新闻发布时间标记。跨越消息发布的涨跌幅不能单独归因。'),
      ),
      Object.keys(item.symbol_directions || {}).length > 0 &&
        line(Object.entries(item.symbol_directions).map(([s, d]) => line(tag(s), direction(d)))),
      facts('上次判断', item.prior_judgment),
      (item.reassessments || []).map((check) =>
        group(facts(changes[check.change], check.reason), jobLink(check.prior_job, '核对原判断与反证条件 →'))),
      item.why_it_matters !== impact && facts('为什么现在关注', item.why_it_matters),
      impact !== item.brief?.impact && facts(item.kind === 'health' ? '可能漏收' : item.kind === 'research_review' ? '本期复查' : '传导路径', impact),
      facts('利多因素', item.bullish, 'bullish'),
      facts('利空因素', item.bearish, 'bearish'),
      facts('不确定性', item.uncertainty),
      facts('待验证', item.next_check),
      storyCheck(id, item.current_check),
      item.review_sources?.length > 0 && h('h3', '复核引用 · 助手提供'),
      (item.review_sources || []).map((s) =>
        h('details', h('summary', s.ref + ' · ' + s.source + (s.published ? ' · ' + s.published : '')),
          s.origin && h('small', '原始数据提供方 · ' + s.origin),
          h('blockquote', s.excerpt), h('p', s.relevance), sourceLink(s.url, '核对原文'))),
      item.kind === 'research_review' && h('a.btn', {href:'/research/cases/'+encodeURIComponent(item.case_id)+'#'+encodeURIComponent(item.job_id)}, '查看原案与校准'),
      sources.length > 0 && h('h3', '原文与时间'),
      [...sources, ...(item.corroboration || [])].map((s) =>
        h(
          'details',
          h('summary', s.headline ? '核对依据 · ' + s.headline : s.source || '原始来源', s.member && ' · 第 ' + s.member.split('.').at(-1) + ' 版'),
          s.title && h('p', s.title),
          h('p', '发布 ' + (s.publication_date || date(s.published_at))),
          s.updated_at && h('p', '更新 ' + date(s.updated_at)),
          h('p', '本机收到 ' + date(s.received_at)),
          s.occurred_at && h('p', '发生 ' + (s.occurred_at.length === 10 ? s.occurred_at : date(s.occurred_at))),
          (s.excerpts || []).map((e) =>
            h('blockquote', e.text + (e.truncated ? '…' : ''), h('small', e.locator)),
          ),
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
      rating(id, item),
      category && h('details', { ontoggle: ({ target }) => {
        if (target.open && !feedback.hasChildNodes()) paint(feedback, preferences);
      } }, h('summary', '调整此类提醒'), feedback),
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
    for (const r of page.items) {
      const title = r.brief?.title || r.headline;
      const row = group(h('strong', title),
        r.brief?.impact && r.brief.impact !== title && h('small', r.brief.impact),
        r.evidence_status === 'source_only' && h('small', '原件首报 · 影响待核实'));
      list.append(btn(row, () => openReport(r.report_id, r), { cls: 'list-btn', icon: 'chevron' }));
    }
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
    item.window_start && h('p', '补查时段 ' + date(item.window_start) + ' 至 ' + date(item.window_end)),
    item.unreviewed > 0 && h('p.amber', '未研判 ' + item.unreviewed + ' 条'),
    item.unverified_count > 0 && h('details', h('summary', item.unverified_count + ' 个来源的覆盖待核实'),
      (item.unverified || []).map((gap) => facts(gap.source_id, gap.limitation))),
    list,
    more,
    rating(id, item),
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
  const b = o.brief, top = b.top, check = top?.followup, prices = b.closing_prices;
  const split = b.split_checks?.find((x) => ['missing','unverified'].includes(x.state)) ||
    b.split_checks?.find((x) => ['planned','waiting'].includes(x.state));
  const next = check?.next_check || top?.next_check;
  const status = b.issues.some((s) => ['main','worker','connection','unclaimed','unfetched'].includes(s))
    ? '/status#assistant' : '/status#coverage';
  const link = (href, name) => h('a', {href}, name + ' →');
  const agenda = [
    b.under_review > 0 && link('/watchlists?filter=review', b.under_review + ' 只自选待复查'),
    b.latest_statement && jobLink(b.latest_statement.job_id, b.latest_statement.ticker + ' · 最新财报复核 →'),
    split && link('/status#splits', split.ticker + ' · ' + split.effective_day + ' · ' + split.old_units +
      ' 份换 ' + split.new_units + ' 份' + (['missing','unverified'].includes(split.state) ? ' · 待核对' : '')),
    b.next_release && link('/status#trial', b.next_release.name + ' · 预计 ' + date(b.next_release.scheduled_at)),
  ].filter(Boolean);
  return h('div.signal-hero' + (b.blocking || b.urgent ? '.attention' : ''),
    h('div.hero-copy',
      h('div.kicker', h('span.pip'), '最近 24 小时',
        b.sources.last_success && h('span', '采集更新于 ' + clock(b.sources.last_success))),
      h('h2', b.title), h('p', b.action),
      b.blocking && h('a.health-link', {href:status}, (b.limitations[0] || '查看监控缺口') + ' →'),
      top && btn(top.headline + ' →', () => openReport(top.report_id, top), { cls: 'headline-btn' }),
      check && jobLink(check.job_id, '查看后续核对 · ' + date(check.checked_at) + ' →'),
      next && h('p.next-signal', h('b','下一步 '), next),
      agenda.length > 0 && h('div.agenda',agenda),
      h('details.brief-scope',
        h('summary', b.following + ' 只关注 · ' + b.active_reviews + ' 项跟踪研究',
          (b.unresolved || b.limitations.length || prices.limited) ?
            h('span.amber',' · 查看覆盖缺口') : ' · 查看覆盖'),
        h('div.scope-links',
          b.unresolved > 0 && link('/watchlists?filter=unresolved',b.unresolved + ' 只身份待核'),
          prices.eligible > 0 && link('/watchlists?filter=limited','已核对收盘 ' + prices.ready + '/' + prices.eligible +
            (prices.limited ? ' · ' + prices.limited + ' 只排名受限' : '')),
          link('/research','研究与下次复查'),
          b.split_checks?.length > 0 && link('/status#splits','全部拆并股核对'),
          b.recovered_24h > 0 && link('/monitor?view=catch_up',b.recovered_24h + ' 条历史补报'),
          b.late_reviewed_24h > 0 && h('small',b.late_reviewed_24h + ' 个逾期任务已补查'),
          b.pending > 0 && h('small', b.pending + ' 项研判中或待领取'),
          b.limitations.map((msg)=>h('a.amber',{href:status},msg + ' →'))))),
    h('div.radar-stage',radar(o.recent, o.as_of),
      h('span.radar-caption', '近 24h · 最新 ' + o.recent.length + ' 个信号')));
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
  const healthy = data.sources.filter((s) => s.coverage === 'ok' && !s.overdue).length;
  const failed = data.sources.length - healthy;
  const activity = data.worker_activity;
  const count = (state) => data.worker.filter((x) => x.state === state).reduce((s, x) => s + x.tasks, 0);
  const leased = activity.in_progress ?? count('leased');
  const waiting = activity.ready?.reduce((s, x) => s + x.tasks, 0) ?? count('ready');
  const poll = data.assistant_activity?.claim_task;
  const issues = data.continuity?.issues || [];
  const queueState = () => {
    if (activity.overdue) return '已过期未处理 ' + activity.overdue;
    if (waiting) return '待领取 ' + waiting;
    if (leased) return '处理中 ' + leased;
    if (activity.retrying) return '等待重试 ' + activity.retrying;
    if (activity.expired_last_hour) return '近 1h 过期 ' + activity.expired_last_hour;
    if (Object.keys(data.intake?.not_queued || {}).length) return '等待分批或入队';
    if (issues.includes('connection')) return '连接待核实';
    if (issues.includes('worker')) return '未接通 · 暂无待领任务';
    if (data.subscription_counts?.['agent.requested']) return '按事件唤醒 · 暂无待领任务';
    if (!data.assistant_activity) return activity.last_claim ? '队列空闲' : '暂无任务 · 未见领取';
    if (!poll) return '暂无任务 · 未见轮询';
    return poll.age_seconds >= 900 ? '近 15 分钟未见轮询' : '队列空闲';
  };
  const statusRow = (ico, label, value, cls) =>
    h('div.health-row', icon(ico), h('span', label), h('b', { class: cls }, value));
  return h(
    'section.card.health',
    h('div.card-title', icon('activity'), h('h2', '运行状态')),
    statusRow(
      'antenna',
      '数据源',
      failed
        ? healthy + '/' + data.sources.length + ' 正常 · ' + failed + ' 受限'
        : data.sources.length
          ? healthy + '/' + data.sources.length + ' 正常'
          : '等待首次采集',
      failed ? 'amber' : '',
    ),
    h(
      'div.source-strip',
      data.sources.map((s) =>
        h('i', { class: 's-' + (s.overdue ? 'degraded' : s.coverage),
          title: (s.label || s.source_id) + ' · ' + (s.overdue ? '检查逾期' : states[s.coverage] || s.coverage) }),
      ),
    ),
    statusRow(
      'chip',
      '后台研判',
      queueState(),
      activity.expired_last_hour || activity.overdue || issues.some((s) => ['worker','unclaimed','connection'].includes(s)) ? 'amber' : '',
    ),
    data.continuity?.recent_delivery && deliveryLink(data.continuity.recent_delivery),
    btn(
      '查看覆盖与缺口',
      () =>
        drawer('数据覆盖', () =>
          group(
            h(
              'small',
              'Worker 最近领取 ' + date(activity.last_claim) + ' · 待领取 ' + waiting + ' · 已领取 ' + leased,
            ),
            [...data.sources].sort((a,b) => Number(a.coverage==='ok' && !a.overdue) -
              Number(b.coverage==='ok' && !b.overdue)).map((s) =>
              h(
                'div.health-detail',
                line(h('strong', s.label || s.source_id), tag(s.overdue ? '检查逾期' : states[s.coverage] || s.coverage)),
                h('small','最近成功 ' + date(s.last_success) + ' · 下次检查 ' + date(s.next_due)),
                s.detail && h('p.amber',s.detail),
              ),
            ),
            h('h3', '覆盖缺口'),
            data.gaps.length ? data.gaps.map((g) => facts(g.label || g.source_id, g.detail)) : h('p', '暂无已记录缺口'),
            btn('查看原始收件', receipts, { icon: 'feed' }),
            h('a', { href: '/status' }, '完整系统状态 →'),
          ),
        ),
      { cls: 'text-btn', icon: 'arrow' },
    ),
  );
}
function deliveryLink(d) {
  const m = d.market;
  return h('a.delivery-link',{href:'/status#delivery'},
    h('div.health-row', icon('feed'), h('span','投研推送 · 24h'),
      h('b', '紧急 ' + m.urgent + ' · 简报 ' + m.digests + ' →')),
    h('small',{class:m.unread_after_grace || m.main_missed || m.phone_missed ? 'amber' : ''},d.reason));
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
        r.followup && tag('有后续核对', 'mint'),
        r.recovered && tag('历史补报', 'amber'),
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
          stat('紧急事项', o.urgent, 'bolt', 'amber'),
          stat('涉及标的', o.affected, 'target', 'violet'),
          stat('来源正常', o.brief.sources.healthy + '/' + s.sources.length, 'antenna', 'blue'),
        );
      },
      monitor,
    ),
  ]);
}
