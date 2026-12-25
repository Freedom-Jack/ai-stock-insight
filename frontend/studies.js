import { h, btn, api, tag, field, form, group, line, drawer, date, facts, sourceLink, jobLink, states } from './ui.js';

const samples = {
  not_after_close: '不符合盘后条件', not_mature: '未成熟', eps_gap: '每股收益资料缺失', price_gap: '价格缺失',
  not_beat: '未超预期', not_down: '反应日未收跌', observed: '已观察', late_receipt: '迟收，排除',
  missing_estimate: '未事先取得预期', await_actual: '等实际值', missing_actual: '实际值迟到或缺失',
  missing_reaction: '未及时取得反应日价格', await_close: '等反应日收盘', reaction_due: '等公开行情',
  await_exit: '观察期内', exit_due: '等期末行情', missing_exit: '期末 7 天后行情仍缺失', revised_reaction: '反应日价格被修订',
};
const signed = (n) => n == null ? '—' : (Number(n) > 0 ? '+' : '') + n;
const unit = (x) => Number(x).toLocaleString('zh-CN', {maximumFractionDigits: 4});
const grid = (headers, rows) =>
  h('div.study-table', h('table',
    h('thead', h('tr', headers.map((v) => h('th', {scope:'col'}, v)))),
    h('tbody', rows.map((row) => h('tr', row.map((v) => h('td', v)))))));
function maturities(s) {
  return group(
    h('h3', s.line + ' · 百万美元'),
    line(tag(s.before.period), h('strong', unit(s.before.total)), '→', tag(s.after.period),
      h('strong', unit(s.after.total)), s.delta_pct != null && tag(signed(s.delta_pct) + '%')),
    s.earlier && h('p', '同一期较早披露 ' + date(s.earlier.accepted_at) +
      (s.unchanged_since_earlier ? ' · 正式报告的到期表与之相同。' : ' · 到期表有差异，需对照原件。')),
    h('details', h('summary', '逐年到期额与费用'),
      grid(['财年', '上期', '本期', '变动'],
        [...new Set([...Object.keys(s.before.buckets), ...Object.keys(s.after.buckets)])].sort().map((k) =>
          [k.replace(' remainder', ' 剩余'), s.before.buckets[k] ?? '—', s.after.buckets[k] ?? '—', signed(s.bucket_deltas[k])])),
      s.before.expense && s.after.expense && grid(['期间', '计提', '冲回', '净额'],
        [s.before, s.after].map((r) => [r.period, r.expense.provision, r.expense.release, r.expense.net]))),
  );
}
function ownership(s, refs) {
  return group(
    line(tag('原始表 ' + s.sample.observed + ' / ' + s.sample.eligible), tag('申报人 ' + s.distinct_filers),
      tag('单人表卖方 ' + s.single_owner_sellers), tag('单人表买方 ' + s.single_owner_buyers)),
    h('p', '非衍生交易按代码计数 · ' + (Object.entries(s.codes).map(([k, v]) => k + ' × ' + v).join('　') || '无')),
    h('small', '修订 ' + s.amendments.length + ' · 多人合报 ' + s.joint_filings + ' · 原件缺失 ' + s.missing.length),
    s.filings.map((f) => h('details', h('summary', f.accession + ' · 非衍生 ' + f.rows.length + ' 笔，衍生 ' + f.derivative_lines + ' 笔'),
      h('small', '受理 ' + date(f.accepted_at) + ' · 10b5-1 栏' + (f.plan_box ? '已勾选' : '未见勾选')),
      grid(['交易日', '代码', '股数', '脚注'], f.rows.map((r) =>
        [r.transaction_date, r.code, r.shares, r.footnotes.join(', ') || '—'])),
      sourceLink(refs.find((r) => r.id === f.source)?.source_url, '核对原表和脚注'))),
  );
}
function earnings(s) {
  const m = s.summary, interval = s.uncertainty.range_pp;
  return group(
    h('small', '历史重建 · 单边成本 ' + s.cost_per_side_bps + ' 基点 · 同期基准 ' + s.benchmark),
    s.from_day && h('p',s.from_day + ' 至 ' + s.to_day + (s.source_sha256 ? ' · 原样本中的单家公司，未新增独立样本。' : '')),
    h('p', 'D 为财报后首个交易日。' + s.rule),
    line(tag('样本 ' + m.n + ' / ' + s.sample.eligible), m.n > 0 && tag('晚进入占优 ' + m.wins + ' 次'),
      m.n > 0 && tag('晚进入盈利 ' + m.late_positive + ' 次')),
    m.n > 0 && grid(['情景', '平均净收益', '盈利次数'],
      [['D+1', signed(m.early_mean_pct) + '%', m.early_positive], ['D+3', signed(m.late_mean_pct) + '%', m.late_positive]]),
    m.n > 0 && h('p', '平均差 ' + signed(m.mean_pp) + ' 个百分点，最差 ' + signed(m.worst_pp) +
      '。扣除同期基准的差为 ' + signed(m.relative_mean_pp) + ' 个百分点。'),
    interval && h('p', '相对差的重抽区间 ' + interval.join(' 到 ') + ' 个百分点。' + s.uncertainty.basis),
    s.strict_week.n > 0 && h('small', '限恰好提前 7 天的预期 · ' + s.strict_week.n + ' 次，平均差 ' +
      signed(s.strict_week.mean_pp) + ' 个百分点'),
    h('details', h('summary', '逐次结果与排除原因 · ' + s.basis),
      s.events.map((e) => h('div.fact',
        line(h('strong', e.ticker + ' · ' + e.day), tag(samples[e.status] || e.status)),
        e.status === 'observed' && h('p', 'D+1 ' + signed(e.early_pct) + '%　D+3 ' + signed(e.late_pct) +
          '%　差 ' + signed(e.advantage_pp) + ' 个百分点'),
        line(sourceLink(e.url, 'SEC 披露'), e.estimate && sourceLink(e.estimate.url, '预期 ' + e.estimate.value),
          e.actual && sourceLink(e.actual.url, '实际 ' + e.actual.value))))),
  );
}
function tracking(t) {
  const status = { active: '静默观察中', stopped: '已停用', expired: '已到期' };
  return h('details', h('summary', t.ticker + ' · ' + status[t.state] + ' · 新披露 ' + t.samples.length),
    h('p', date(t.created_at, false) + ' 至 ' + date(t.due_at, false)),
    t.state === 'active' && h('small', '最近成功检查申报源 ' + date(t.source_checked_at) +
      (t.source_status !== 'ok' ? ' · 当前覆盖待核' : '')),
    h('small', '最近核对新版本 ' + date(t.checked_at) + (t.issue ? ' · 核对失败' : '')),
    t.next_preview && t.state === 'active' && h('p', '预计下次观察窗口在 ' + t.next_preview + ' 前后，实际日期以披露为准。'),
    t.measurements.map((a) => h('p', a.expected_day + (a.role === 'actual' ? ' 实际值' : ' 预期') +
      ' · ' + (a.gap || (a.passage_id ? '已取证' : states[a.state] || a.state)))),
    t.samples.map((a) => h('div.fact',
      line(tag(a.form), h('strong', a.day), a.state && tag(samples[a.state] || a.state)),
      a.review && jobLink(a.review.job_id, (states[a.review.state] || a.review.state) + ' · 查看本次复查 →'),
      h('small', '公开 ' + date(a.published_at) + ' · 收到 ' + date(a.received_at)),
      a.marks?.outcome?.advantage_pp != null && h('p', '模拟差 ' + signed(a.marks.outcome.advantage_pp) + ' 个百分点'),
      h('p', h('a', {href: '/research/evidence/' + encodeURIComponent(a.passage_id) +
        '?cutoff=' + encodeURIComponent(a.received_at)}, a.accession)))),
  );
}
export function reusable(row) {
  drawer('复用研究方法', async () => {
    const watch = await api('watchlists');
    const all = new Map(watch.watchlists.flatMap((g) => g.members.map((m) => [m.id, m])));
    const targets = [...all.values()].filter((m) =>
      m.cik && ['resolved', 'issuer_matched'].includes(m.resolution_status));
    if (!targets.length) return h('p', '请先核实自选标的的发行人。');
    const listing = h('select', {required:true}, h('option', {value:''}, '选择发行人'),
      targets.map((m) => h('option', {value:m.id}, m.ticker + ' · ' + (m.issuer_name || m.cik))));
    const ask = h('textarea', {required:true, maxlength:2000, rows:3, placeholder:'选择目标后自动填入，可以修改'});
    const key = crypto.randomUUID();
    let previous = '';
    listing.onchange = () => {
      if (!ask.value || ask.value === previous) {
        previous = listing.value ? '用「' + row.method.name + '」复查 ' + all.get(listing.value).ticker +
          '，检验原方法的适用性，保留反证和数据缺口。' : '';
        ask.value = previous;
      }
    };
    return group(h('h2', row.method.name), facts('适用范围', row.method.applicability),
      h('p', '沿用原版本的方法与证伪条件，重新收集目标公司的证据。任务需要后台助手领取。'),
      form([field('目标公司', listing), field('研究问题', ask)], '创建复查任务', async () => {
        const r = await api('research/reuse', {source_job:row.job_id, instrument_id:listing.value,
          question:ask.value.trim(), request_key:key});
        location.assign('/research?job=' + encodeURIComponent(r.job_id));
      }));
  });
}
export function studyPanel(job) {
  const r = job.result, s = r?.study || r?.unlinked_calculation, m = r?.preflight?.method;
  if (!m) return null;
  const renders = { 'maturities.v1': maturities, 'ownership.v1': ownership, 'delayed_entry.v1': earnings };
  return group(
    line(h('h3', m.name), tag(m.version)),
    r.unlinked_calculation && h('p.amber', '同次研究的计算记录与引用原件一致。原判断没有正式引用该计算，验收等级保持原样。'),
    s && renders[s.calculator]?.(s, r.citations),
    facts('适用边界', r.method_gap || s?.warning),
    h('details', h('summary', '研究方法与复算依据'),
      facts('样本范围', m.universe), facts('所需证据', m.data_requirements), facts('步骤', m.procedure),
      facts('比较基准', m.benchmark), facts('观察期限', m.horizon), facts('判断标准', m.decision_rule),
      facts('适用条件', m.applicability),
      s && h('small', '计算版本 ' + s.calculator + ' · 设计摘要 ' + s.design_hash.slice(0, 12) +
        ' · 输入摘要 ' + s.input_digest.slice(0, 12))),
    job.observations.map(tracking),
    r.state === 'accepted' && !r.method_gap && btn('复用这个方法', () => reusable({job_id:job.id, method:m}), {icon:'layers'}),
  );
}
export function methodsPanel(methods) {
  drawer('已保存的研究方法', () => group(methods.map((r) =>
    h('section.fact', line(h('strong', r.method.name), tag(r.method.version)), h('p', r.method.applicability),
      line(jobLink(r.job_id, '核对原研究'), btn('用在另一家公司', () => reusable(r), { cls:'text-btn' }))))));
}
