import {
  h,
  $,
  btn,
  api,
  tag,
  empty,
  field,
  group,
  line,
  drawer,
  closeDrawer,
  form,
  actions,
  notice,
  paint,
  split,
  date,
  direction,
  states,
  facts,
  changes,
  jobLink,
  sourceLink,
} from './ui.js';
import { openReport } from './monitor.js';

export function focusPanel(onSave) {
  drawer('Focus Profile', async () => {
    const profile = await api('focus');
    const fields = {};
    const controls = [
      ['regions', '关注地区（如美国、中国、欧洲、全球）'],
      ['topics', '关注主题'],
      ['risks', '重点风险（如利率、出口管制）'],
      ['priority_symbols', '优先标的'],
      ['muted_categories', '静音类别'],
    ].map(([key, label]) => {
      const input = h('textarea', { rows: 2, placeholder: '使用逗号或换行分隔' }, profile[key].join(', '));
      fields[key] = input;
      return field(label, input);
    });
    const overrides = h(
      'textarea',
      { rows: 3, placeholder: '每行一个类别与级别，例如 industry=2' },
      Object.entries(profile.tier_overrides)
        .map(([k, v]) => k + '=' + v)
        .join('\n'),
    );
    const cadence = h('input', { type: 'number', min: 1, max: 10080, step: 1,
      value: profile.digest_interval_minutes, placeholder: '沿用服务简报时段' });
    return form([...controls, field('简报间隔（分钟）', cadence), field('类别分级规则', overrides),
      h('a', { href: '/status' }, '查看信源覆盖与缺口')], '保存偏好', async () => {
      const changes = {};
      const minutes = cadence.value === '' ? null : Number(cadence.value);
      if (minutes !== profile.digest_interval_minutes) changes.digest_interval_minutes = minutes;
      for (const [key, input] of Object.entries(fields)) {
        const values = split(key === 'priority_symbols' ? input.value.toUpperCase() : input.value);
        if (JSON.stringify(values) !== JSON.stringify(profile[key])) changes[key] = values;
      }
      if (overrides.value !== overrides.defaultValue) {
        const pairs = overrides.value
          .split('\n')
          .map((s) => s.trim())
          .filter(Boolean)
          .map((s) => {
            const i = s.lastIndexOf('='),
              key = s.slice(0, i).trim(),
              val = Number(s.slice(i + 1).trim());
            if (i < 1 || !key || ![1, 2, 3].includes(val)) throw new Error('每行填写 类别=1、2 或 3');
            return [key, val];
          });
        changes.tier_overrides = Object.fromEntries(pairs);
      }
      await api('focus', changes);
      closeDrawer();
      notice('关注偏好已保存');
      if (typeof onSave === 'function') await onSave();
    });
  });
}
function asCSV(entries) {
  const columns = [
    'ticker',
    'conid',
    'security_type',
    'listing_exchange',
    'routing_exchange',
    'currency',
  ].filter((k) => k === 'ticker' || entries.some((e) => e[k]));
  return [columns.join(','), ...entries.map((e) => columns.map((k) => e[k] || '').join(','))].join('\n');
}
function edit(groupInfo) {
  drawer(groupInfo ? '更新名单快照' : '导入自选名单', async () => {
    const id = h('input', {
      required: true,
      maxlength: 100,
      placeholder: '例如 personal',
      value: groupInfo?.id,
      readonly: !!groupInfo,
    });
    const name = h('input', { maxlength: 160, value: groupInfo?.name, placeholder: '例如 核心观察' });
    const snapshot = groupInfo?.active_snapshot_id;
    let baseSnapshot = groupInfo?.last_snapshot_id ?? null;
    const entries = snapshot ? await api('watchlists/snapshots/' + encodeURIComponent(snapshot)) : [];
    const csv = h(
      'textarea',
      { rows: 9, spellcheck: 'false', placeholder: 'ticker\nAAPL\nMSFT' },
      entries.length ? asCSV(entries) : '',
    );
    const complete = h('input', { type: 'checkbox', checked: !!groupInfo });
    return form(
      [
        field('名单 ID', id),
        field('名称', name),
        field('按顺序输入代码或证券 CSV', csv),
        h('label.check', complete, '这是该名单的全部成员'),
      ],
      '保存快照',
      async () => {
        const r = await api('watchlists', {
          source_id: id.value.trim(),
          name: name.value.trim() || null,
          csv: csv.value,
          complete: complete.checked,
          base_snapshot_id: baseSnapshot,
        });
        baseSnapshot = r.id;
        if (r.state === 'rejected') throw new Error(r.reason);
        closeDrawer();
        notice(r.state === 'active' ? '名单已更新' : r.reason);
        await watchlists();
      },
    );
  });
}
function review(g) {
  const s = g.last_snapshot;
  drawer('核对候选快照', async () => {
    const entries = await api('watchlists/snapshots/' + encodeURIComponent(s.id));
    return group(
      h('h2', g.name),
      h('p', s.reason),
      h('small', '候选名单 · ' + entries.length + ' 个标的'),
      line(entries.map((e) => tag(e.ticker || e.conid))),
      s.complete
        ? btn(
            '确认使用这份完整名单',
            async () => {
              await api('watchlists/' + encodeURIComponent(s.id) + '/accept', {});
              closeDrawer();
              notice('已启用快照');
              await watchlists();
            },
            { cls: 'primary' },
          )
        : btn('提交完整快照', () => edit(g)),
    );
  });
}
const checkStates = {
  now: '优先复查', review: '待复查', waiting: '等新证据', verify: '有补录待核对',
  incomplete: '覆盖有限', unassessed: '待建立判断', tracking: '有观察点',
};
const instructions = [
  ['reason', '为什么关注', 800], ['indicator', '重点经营指标', 500],
  ['invalidation', '什么会推翻判断', 800], ['next_check', '下次检查什么', 500],
];
function editIntent(company) {
  drawer('关注依据 · ' + company.ticker, () => {
    const current = company.intent, inputs = {};
    const fields = instructions.map(([id, title, maxlength]) => {
      inputs[id] = h('textarea', { rows: 2, maxlength }, current[id] || '');
      return field(title, inputs[id]);
    });
    const save = async (intent) => {
      await api('watchlists/' + encodeURIComponent(company.instrument_id) + '/intent',
        { revision: current.revision, intent });
      closeDrawer();
      notice(intent.clear ? '当前关注依据已清除，旧版仍保留在历史中' : '已更新关注依据');
      await watchlists();
    };
    return group(
      h('p', '写下想让助手在新消息到来时核对的问题。请勿填入持仓、账户或密钥。'),
      form(fields, '保存关注依据', () => {
        const data = Object.fromEntries(Object.entries(inputs).map(([k, input]) => [k, input.value.trim()]));
        if (!Object.values(data).some(Boolean)) throw new Error('至少写下一项关注依据。');
        return save(data);
      }),
      current.recorded_at && h('details', h('summary', '不再使用这份依据'),
        btn('清除当前依据，保留历史', () => save({ clear: true }))),
    );
  });
}
const delta = (x) => (Number(x) > 0 ? '+' : '') + Number(x).toFixed(2);
function statementTable(rows, cutoff) {
  if (!rows.length) return null;
  const value = (x) => String(x).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  const evidence = (key, label) => h('a', {
    href:'/research/evidence/' + encodeURIComponent(key) + '?cutoff=' + encodeURIComponent(cutoff),
  }, label);
  return group(
    h('small', rows[0].baseline_period + ' → ' + rows[0].current_period),
    h('div.study-table.accounts-table',
      h('table', h('thead', h('tr', ['项目', '上年同期', '本期', '同比'].map((v) => h('th', {scope:'col'}, v)))),
        h('tbody', rows.map((r) => h('tr', h('td', r.label),
          h('td', {'data-field':'上年同期'}, evidence(r.input_ids[1], value(r.baseline_value))),
          h('td', {'data-field':'本期'}, evidence(r.input_ids[0], value(r.current_value))),
          h('td', {'data-field':'同比'}, r.percent_change == null ? '—' : delta(r.percent_change) + '%')))))),
  );
}
function operatingQuestion(c) {
  const a = c.accounts, f = a?.focus, active = c.operating_review;
  if (!f) return null;
  return group(
    h('h3', '财报观察 · ' + f.topic + '？'),
    h('p', f.observation),
    h('small', f.alternative),
    active ? jobLink(active.id, active.state === 'accepted' ? '本期复核与引文 →' :
      active.state === 'gap' ? '查看本期复核缺口 →' : '研究中 · 查看进度 →') :
      a.drivers?.document_id && btn('请助手复核这组数据', async () => {
        const result = await api('watchlists/' + encodeURIComponent(c.instrument_id) + '/review',
          {document_id:a.drivers.document_id});
        location.href = '/research?job=' + encodeURIComponent(result.job_id);
      }, { cls:'text-btn' }),
  );
}
function accounts(a, stamp) {
  if (!a?.status) return null;
  const records = ['revenue','operating_income','net_income'].map((k) => a.metrics?.[k]).filter(Boolean),
    margin = a.operating_margin, extra = a.drivers,
    metrics = ['gross_profit','research_expense','cash_flow','period_revenue','period_income','period_operating','period_rd','ppe']
      .map((k) => extra?.metrics?.[k]).filter(Boolean),
    short = metrics.filter((r) => r.duration !== 'reported_cumulative'),
    other = metrics.filter((r) => r.duration === 'reported_cumulative');
  return group(
    h('h3', '最近定期报告' + (a.form ? ' · ' + a.form : '')),
    a.end && h('small', (records[0]?.duration === 'fiscal_year' ? '全年' : '单季') +
      '截至 ' + a.end + ' · ' + records[0].basis + ' · ' + records[0].unit),
    statementTable(records,a.checked_at || stamp),
    margin && h('p', '营业利润占所列收入的比例 ' + margin.baseline_pct + '% → ' + margin.current_pct +
      '%，变动 ' + delta(margin.change_pp) + ' 个百分点。'),
    a.reason && h('p.amber', a.reason + (a.retry_at ? ' 预计重试 ' + date(a.retry_at) : '')),
    extra?.reason && h('p.amber', extra.reason),
    metrics.length > 0 && h('details', h('summary', '核对经营变量与现金流'),
      short.length > 0 && h('h4', a.form.startsWith('10-Q') ? '单季' : '全年'),
      statementTable(short,extra.checked_at),
      other.length > 0 && h('h4', '累计期间 · 单独同比'),
      statementTable(other,extra.checked_at),
      extra.cash_margin && h('p','经营现金流占同期所列收入的比例 ' +
        extra.cash_margin.baseline_pct + '% → ' + extra.cash_margin.current_pct + '%。'),
      extra.matching_margin && h('p','营业利润占同期所列收入的比例 ' +
        extra.matching_margin.baseline_pct + '% → ' + extra.matching_margin.current_pct + '%。'),
      extra.reinvestment && h('p','购建固定资产现金支出占同期经营现金流的比例 ' +
        extra.reinvestment.baseline_pct + '% → ' + extra.reinvestment.current_pct + '%。'),
      h('small', '金额单位 ' + records[0].unit + ' · 本地复算 ' + date(extra.checked_at))),
    a.url && line(sourceLink(a.url,a.origin === 'sec_inline' ? '核对定期报告中的原始标记' : '定期报告'),
      a.source_url !== a.url && sourceLink(a.source_url,'SEC 数据')),
    records.length > 0 && h('details', h('summary', '核对口径与时间'),
      h('p', '采用本期申报内相同会计项目、相同币种的两期数值。对比期可能重列，基数非正时省略同比百分比。'),
      a.metrics.revenue?.tag.startsWith('RevenueFromContract') && h('p', '合同收入可能未涵盖租赁等收入，计算比例时以表中收入为分母。'),
      [...records,...metrics].map((r) => h('p', r.label + ' · ' + r.tag)),
      h('small', 'SEC 受理 ' + date(a.published_at) + ' · 本地核对 ' + date(a.checked_at))),
  );
}
function closingPrice(p) {
  if (!p?.status) return null;
  if (p.split_check?.state === 'unverified')
    return h('a.amber',{href:'/status#splits'},'拆并股口径待核，暂停显示涨跌幅 →');
  if (!p.close) return h('small',p.reason);
  const sources = ['前收盘', '本次收盘', 'SPY 前收盘', 'SPY 本次收盘'];
  return h('details', { open:p.unusual && p.status === 'ready' },
    h('summary', p.day + ' 收盘 · ' + p.close + ' USD · ' + delta(p.change_pct) + '%' +
      (p.status === 'stale' ? ' · 历史' : p.unusual ? ' · 待核' : '')),
    p.reason && h('p.amber',p.reason),
    h('p', '从 ' + p.previous_day + ' 的 ' + p.previous_close + ' 美元变至 ' + p.close +
      ' 美元。同期 SPY ' + delta(p.benchmark_pct) + '%，相差 ' + delta(p.excess_pp) + ' 个百分点。'),
    p.rank != null && h('p', '与 SPY 涨跌幅的绝对差在同类中排第 ' + p.rank + '，共 ' + p.peers + ' 只。'),
    p.limited && h('p.amber', '两日样本分别为 ' + p.before_count + ' 和 ' + p.after_count +
      ' 只，成功配对 ' + p.paired + ' 只，覆盖差异较大，暂停排名。'),
    p.check_adjustment && h('p.amber','变动幅度较大，先检查拆并股和其他公司行动。'),
    h('small','美股隔夜数据 · 本机收到 ' + date(p.received_at) + '。价格已调整拆股，不含股息。SPY 仅供对照。'),
    h('small','按股票、ETF 分组，排名要求两日价格都不低于 5 美元且有成交。差距可能来自杠杆、行业或分红，无法直接解释原因。'),
    line(p.inputs.map((key,n) => h('a',{href:'/research/evidence/' + encodeURIComponent(key) +
      '?cutoff=' + encodeURIComponent(p.received_at)},sources[n])),sourceLink(p.source_url,'行情说明')));
}
function fundPanel(c) {
  const f = c.fund;
  if (!f?.status) return null;
  const frozen = (key, title) => h('a', {href:'/research/evidence/' +
    encodeURIComponent(key) + '?cutoff=' + encodeURIComponent(c.as_of)}, title);
  return group(
    h('h3', f.period ? '基金披露 · ' + f.period : '基金披露'),
    f.reason && h('p.amber', f.reason),
    f.period && group(
      h('p', f.positions + ' 行资产中有 ' + f.equity_lines + ' 行可核实的普通股多头，占当期净资产 ' +
        f.equity_pct + '%。' + (f.top.length ? '其中前 ' + f.top.length + ' 行合计 ' + f.top_pct + '%。' : '')),
      h('small', '按报告期末的基金组合计算，未覆盖现金、衍生品和空头等风险，实际持仓可能已变动。'),
      f.top.length > 0 && h('details', h('summary', '查看主要股票与原始权重'),
        f.top.map((row,i) => line(h('span', row.issuer), frozen(f.refs[3+i*2],row.percent + '%'))),
        h('small', '按证券明细行列示，同一公司不同证券分别计算。')),
      f.overlaps?.length > 0 && h('details', h('summary', '已核同日持股重叠 · ' + f.overlaps[0].ticker +
          ' ' + f.overlaps[0].weight + '%'),
        f.overlaps.map((peer) => line(h('strong',peer.ticker),h('span',peer.weight + '%'),
          h('small',peer.count + ' 个共同证券'),sourceLink(peer.source_url,'同日原件'))),
        h('p','按相同国际证券识别码（ISIN）取双方较小权重，再求和。仅比较持仓日期相同、可识别普通股多头均占净资产 80% 至 105% 的基金。未识别证券可能增加重叠，不能据此推断收益相关性。')),
      !f.comparable && h('small.amber','普通股代码或权重覆盖有限，暂不比较持仓重叠。'),
      f.comparable && f.status==='reported' && !f.overlaps?.length && h('small','其他基金没有口径和日期都匹配的记录。'),
      h('details', h('summary','核对范围与日期'),
        h('p', '可按 ISIN 匹配的多头占净资产 ' + f.identified_pct + '%。排除其他类型 ' + f.excluded +
          ' 行，另有 ' + f.unverified + ' 行权重未核实。'),
        line(frozen(f.refs[0], '报告期末 ' + f.period), frozen(f.refs[1],
          (f.series ? '系列' : '基金') + '净资产 ' + f.net_assets_usd + ' 美元')),
        h('small','SEC 索引 ' + date(f.indexed_at) + ' · 收到 ' + date(f.received_at)))),
    f.cik && h('details',h('summary','核对基金身份与申报'),
      line(tag('CIK ' + f.cik),f.series && tag(f.series),f.share_class && tag(f.share_class)),
      f.directory_ref ? frozen(f.directory_ref,'系列和份额类别') : h('small','按单一代码信托的 SEC 索引核对。'),
      (f.filings || []).map((r) => line(sourceLink(r.source_url,r.form + ' · ' + (r.period || date(r.indexed_at,false))),
        frozen(r.index_ref,'申报号 ' + r.accession)))),
  );
}
function judgments(c) {
  const i = c.intent;
  const times = { new: '新披露', late_capture: '事后补录', reference: '历史参照', unknown: '时间待核' };
  return group(
    line(tag(checkStates[c.state], ['now', 'review'].includes(c.state) ? 'amber' : ''), tag(c.coverage_label)),
    facts('下一步', c.next_check),
    operatingQuestion(c),
    i.binding_changed && h('p.amber', '发行人身份有变化，已暂停使用旧依据。'),
    i.recorded_at && h('details', h('summary', '我的关注依据 · ' + date(i.recorded_at, false)),
      instructions.map(([key, label]) => facts(label, i[key]))),
    btn(i.recorded_at ? '编辑关注依据' : '写下关注依据', () => editIntent(c), { cls: 'text-btn', icon: 'note' }),
    closingPrice(c.price),
    c.split_checks?.map((s) => h('a',{href:'/status#splits'}, s.effective_day + ' · ' +
      s.old_units + ' 份换 ' + s.new_units + ' 份 · 查看复权核对 →')),
    fundPanel(c),
    c.security_evidence && line(h('small', '证券类别已核对 · ' + c.security_evidence.security_type),
      sourceLink(c.security_evidence.source_url,'核对报告封面'),
      c.security_evidence.review_id && h('a',{href:'/research/evidence/' +
        encodeURIComponent(c.security_evidence.review_id) + '?cutoff=' + encodeURIComponent(c.as_of)}, '核对上市说明')),
    accounts(c.accounts, c.as_of),
    c.judgments.map((j, n) => h('details', { open: n === 0 },
      h('summary', j.question),
      h('small', '研究截止 ' + date(j.cutoff) + (j.method ? ' · ' + j.method : '')),
      facts('当时判断', j.judgment), facts('其他解释', j.counter),
      facts('失效条件', j.invalidation), facts('待核对', j.next_check),
      j.updates.map((u) => btn(group(tag(changes[u.change]), h('strong', u.headline), h('small', u.reason)),
        () => openReport(u.report_id), { cls: 'list-btn' })),
      jobLink(j.job_id, '研究方法、数据与原文 →'))),
    c.disclosures.length > 0 && h('details', { open: ['review', 'now'].includes(c.state) },
      h('summary', c.after ? '判断后收到的披露' : '最近披露'),
      c.disclosures.map((d) => h('div.fact',
        line(tag(times[d.timing]), h('strong', d.title)),
        h('small', '公开 ' + date(d.published_at) + ' · 收到 ' + date(d.received_at)),
        h('p', d.summary),
        line(sourceLink(d.url, '原始披露'), d.report_id &&
          btn('查看分析', () => openReport(d.report_id), { cls: 'text-btn' }))))),
  );
}
function identify(m, list) {
  const path = 'watchlists/' + encodeURIComponent(m.id) + '/listings/' + encodeURIComponent(list.active_snapshot_id);
  const choose = (choice) => drawer('确认上市证券', () => group(
    h('h2', m.ticker + ' → ' + choice.ticker),
    h('p',choice.name),
    choice.exchange_name !== choice.name && h('small',choice.exchange_name),
    line(tag(choice.listing_exchange), tag(choice.security_type),tag('USD'),choice.cik && tag('CIK ' + choice.cik)),
    h('p','只替换「' + list.name + '」中的这一行。系统保留原快照，旧研究和关注依据不会转给新代码。'),
    h('small','不修改券商名单、合约或实际持仓。'),
    btn('确认并保存新快照',async () => {
      await api(path,choice);
      closeDrawer();
      notice('已开始跟踪 ' + choice.ticker + '，等待新资料。');
      await watchlists();
    }, {cls:'primary'})));
  drawer('核对 ' + m.ticker, async () => {
    const query = h('input',{type:'search',maxlength:80,placeholder:'上市代码或英文公司名'});
    const matches = h('div.stack');
    const draw = (items) => matches.replaceChildren(items.length ?
      group(items.map((v)=>btn(group(line(h('strong',v.ticker),tag(v.listing_exchange),tag(v.security_type)),
        h('small',v.name)),()=>choose(v),{cls:'list-btn'}))) :
      h('p','本地目录缺少可核对的上市资料。可更换关键词，也可以保留原代码。'));
    draw(await api(path));
    return group(h('p','在本机美国上市证券目录中核对。相似写法仅供参考，选择后还需确认。'),
      form([field('查找证券',query)],'查找',async()=>draw(await api(path+'?q='+encodeURIComponent(query.value.trim())))),
      matches);
  });
}
function stockCard(m, model, health, profile, list) {
  const name = m.ticker || m.conid || m.id,
    signal = model.recent_signals[m.ticker],
    info = model.coverage[m.id] || {},
    tone = info.coverage === 'issuer' || info.fund?.status === 'reported' ? 'mint' : 'amber';
  const priority = profile.priority_symbols.includes(m.ticker);
  const detail = () =>
    drawer(name, async () =>
      group(
        h('h2', m.issuer_name || info.fund?.name || name),
        m.resolution_status === 'provisional' && !m.conid && !m.listing_exchange && !m.currency && !m.security_type &&
          list.active_snapshot_id === list.last_snapshot_id && !list.id.startsWith('ibkr-watch-') &&
          btn('核对上市代码', () => identify(m,list), {cls:'primary'}),
        judgments(await api('watchlists/' + encodeURIComponent(m.id) + '/judgment')),
        h('p', '最近 7 天 · ' + (signal?.count || 0) + ' 个重要事件'),
        signal &&
          btn(signal.latest.headline, () => openReport(signal.latest.report_id, signal.latest), {
            cls: 'list-btn',
          }),
        signal && h('a', { href: '/monitor?symbol=' + encodeURIComponent(m.ticker) }, '该标的全部事件 →'),
        h('h3', '覆盖与识别'),
        line(tag(m.listing_exchange || '交易所待解析'), tag(m.resolution_status)),
        health.sources.filter((s) => m.source_ids.includes(s.source_id)).map((s) =>
          line(h('span', s.source_id.startsWith('sec-fund:') ? '基金申报' :
            s.source_id === 'sec-fund-classes' ? '基金目录' : s.source_id), tag(s.overdue ? '采集逾期' : states[s.coverage] || s.coverage))),
        !info.fund?.status && h('small', 'CIK · ' + (m.cik || '尚未核实')),
        model.iex_trades
          .filter((t) => t.symbol === m.ticker)
          .map((t) => h('p', 'IEX 最近成交 ' + t.price + ' USD · ' + date(t.traded_at))),
        h('a.btn', { href: '/research?instrument_id=' + encodeURIComponent(m.id) }, '查看研究时间轴 →'),
        btn('编辑关注偏好', () => focusPanel(watchlists), { icon: 'sliders' }),
      ),
    );
  return btn([
    line(h('strong.ticker', name), priority && tag('优先', 'mint')),
    h('small', m.issuer_name || info.fund?.name || m.listing_exchange || '身份待补全'),
    h(
      'div.stock-signal',
      h('b', info.state === 'tracking' ? info.operating_question : checkStates[info.state] || '身份待核'),
      signal && tag(signal.count + ' 个事件'),
      signal && direction(signal.direction),
    ),
    info.revenue_yoy != null && h('small', info.period_end + ' 收入同比 ' + delta(info.revenue_yoy) + '%'),
    info.price?.status === 'ready' && h('small', info.price.day + ' 收盘 ' + delta(info.price.change_pct) +
      '%' + (info.price.unusual ? ' · 偏离较大' : '')),
    info.price?.status === 'missing' && h('small.amber', '相邻收盘价缺失'),
    info.price?.status === 'adjustment_check' && h('small.amber','拆并股口径待核实'),
    info.price?.status === 'stale' && h('small.amber', '收盘价待更新'),
    line(h('span.dot', { class: 'dot ' + tone }), h('small', info.coverage_label)),
  ], detail, { cls: 'stock-card' });
}
let chosen = '',
  filter = new URLSearchParams(location.search).get('filter') || 'all';
if (!['all','review','limited','unresolved','signal','priority'].includes(filter)) filter = 'all';
export async function watchlists() {
  actions(
    btn('关注偏好', () => focusPanel(watchlists), { icon: 'sliders' }),
    btn('导入名单', () => edit(), { cls: 'primary', icon: 'plus' }),
  );
  await paint($('#view'), async () => {
    const [model, health, profile] = await Promise.all([
      api('watchlists'),
      api('monitor/health'),
      api('focus'),
    ]);
    const groups = model.watchlists;
    if (!groups.length)
      return h(
        'section.card',
        empty(
          'grid',
          '创建第一份自选名单',
          '按观察主题导入代码，系统将据此跟踪相关事件。',
          btn('导入名单', () => edit(), { icon: 'upload' }),
        ),
      );
    const find = h('input', {type:'search', placeholder:'代码或公司名', 'aria-label':'搜索自选'});
    const list = h('div.stack'),
      filters = h('div.segmented');
    const picker = h(
      'select',
      { 'aria-label': '选择自选名单' },
      h('option', { value: '' }, '全部名单'),
      groups.map((g) => h('option', { value: g.id }, g.name)),
    );
    picker.value = chosen;
    const render = () => {
      filters.replaceChildren(
        ...[
          ['all', '全部标的'],
          ['review', '待复查'],
          ['limited', '覆盖有限'],
          ['unresolved', '身份待核'],
          ['signal', '近期有事件'],
          ['priority', '优先关注'],
        ].map(([key, label]) =>
          btn(
            label,
            () => {
              filter = key;
              render();
            },
            { cls: filter === key ? 'selected' : '' },
          ),
        ),
      );
      list.replaceChildren(
        ...groups
          .filter((g) => !chosen || g.id === chosen)
          .map((g) => {
            const members = g.members.filter((m) => {
              const item = model.coverage[m.id] || {};
              if (![m.ticker, m.issuer_name, item.fund?.name].some((x) => (x || '').toLowerCase().includes(find.value.trim().toLowerCase()))) return false;
              if (filter === 'review') return ['review', 'now', 'verify'].includes(item.state);
              if (filter === 'unresolved') return ['unresolved','identity_changed'].includes(item.coverage);
              if (filter === 'limited') return (item.coverage !== 'issuer' && item.fund?.status !== 'reported') ||
                ['partial','unavailable','gap'].includes(item.accounts_status) || item.price?.limited ||
                (item.price?.status && item.price.status !== 'ready');
              if (filter === 'signal') return model.recent_signals[m.ticker];
              if (filter === 'priority') return profile.priority_symbols.includes(m.ticker);
              return true;
            });
            return h(
              'section.card',
              h(
                'div.card-title',
                h('h2', g.name),
                tag(g.members.length + ' 只'),
                btn('编辑快照', () => edit(g), { cls: 'text-btn push' }),
              ),
              g.last_snapshot?.state === 'candidate' &&
                btn('核对候选快照', () => review(g), { icon: 'layers' }),
              g.last_snapshot?.state === 'rejected' && h('p.form-error', g.last_snapshot.reason),
              members.length
                ? h(
                    'div.stock-grid',
                    members.map((m) => stockCard(m, model, health, profile, g)),
                  )
                : empty('grid', '暂无匹配标的', '可调整筛选或更新此名单。'),
            );
          }),
      );
    };
    picker.onchange = () => {
      chosen = picker.value;
      render();
    };
    find.oninput = render;
    render();
    return group(h('div.filterbar', filters, line(find, picker)), list);
  });
}
