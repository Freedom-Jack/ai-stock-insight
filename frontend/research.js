import {
  h,
  $,
  btn,
  api,
  tag,
  field,
  form,
  group,
  line,
  drawer,
  closeDrawer,
  actions,
  paint,
  empty,
  date,
  facts,
  sourceLink,
  notice,
  states,
  icon,
  jobLink,
} from './ui.js';
import { studyPanel, methodsPanel } from './studies.js';

let selected = new URLSearchParams(location.search).get('instrument_id') || '';
let requested = new URLSearchParams(location.search).get('job');
const key = () => crypto.randomUUID();
const levels = { exploratory: '探索性判断', candidate: '候选结论', scenario_only: '仅限假设情景', legacy_ungraded: '历史记录 · 未分级' };
const verdicts = { supported: '已核原文', contradicted: '原文相反', insufficient: '证据不足', interpretation: '助手解读' };
const safeguards = { frozen_passage:'冻结原文', primary_disclosure:'一级披露', timestamped_event:'事件公开时刻',
  actionable_prices:'可成交价格', benchmark_returns:'同期基准收益', historical_universe:'当时可选股票池',
  delisted_returns:'退市收益', as_reported_financials:'当时已披露的财务版本', costs:'交易成本',
  out_of_sample:'独立样本外检验', cited_sample_denominator:'有出处的样本分母', preregistered_method:'预先登记的研究方法' };
function openJob(row) {
  drawer('研究节点', async () => {
    const c = await api('research/cases/' + encodeURIComponent(row.case_id)),
      job = c.jobs.find((j) => j.id === row.id),
      r = job.result;
    return group(
      line(tag(r?.evidence_job ? '已转入续查' : levels[r?.conclusion_level] || states[job.state] || job.state, 'violet'), row.ticker && tag(row.ticker)),
      h('h2.detail-title', job.question),
      h('small', '信息截止 ' + date(job.cutoff)),
      job.reuse_job && jobLink(job.reuse_job, '查看复用的方法与来源 →'),
      r?.evidence_job && jobLink(r.evidence_job, '查看取得原件后的新一期 →'),
      r?.fact_checks?.length
        ? h('section', h('h3', '逐项事实核查'), r.fact_checks.map((check) =>
            h('section.fact',
              line(tag(verdicts[check.verdict]), ['contradicted', 'insufficient'].includes(check.verdict) && h('small', '核查对象')),
              check.verdict !== 'supported' && h('p', check.statement),
              check.quote && h('blockquote',
                check.verdict !== 'supported' && h('small', '对照原文'),
                h('p', check.quote),
              ),
              check.passage_id && h('a', { href: '/research/evidence/' + encodeURIComponent(check.passage_id)
                + '?cutoff=' + encodeURIComponent(job.cutoff) }, '核对冻结证据'),
            )))
        : facts(r?.preflight?.claim_type === 'fact_check' && r.hypothesis ? '历史判断 · 未逐项核查' : r?.evidence_job ? '取证记录' : '当时判断',
            r?.hypothesis || r?.reason || '等待研究结果。'),
      studyPanel(job),
      facts('其他解释与反证', r?.alternative),
      r?.unverified_links?.length > 0 && h('details.amber', h('summary', '有 ' +
        r.unverified_links.length + ' 条链接没有对应的冻结证据，仅供另查'),
        r.unverified_links.map((url) => h('p', url))),
      facts('下一步验证', r?.next_check),
      facts('预先约定的证伪条件', r?.preflight?.falsifier),
      facts('尚缺的数据保障', r?.audit?.missing?.map((item) => safeguards[item] || item).join(' · ')),
      r?.derived?.length > 0 && h('details',h('summary','复算比例和差额'),
        r.derived.map((v) => group(h('p',v.label),
          h('strong',v.unit === '%' ? v.baseline_pct + '% → ' + v.current_pct + '%（变化 ' + v.change_pp + ' 个百分点）' :
            v.baseline_value + ' → ' + v.current_value + ' ' + v.unit),
          h('small',v.baseline_period + ' → ' + v.current_period)))),
      (r?.calculations || []).map((calc) =>
        h(
          'section.fact',
          h('h3', calc.metric),
          line(
            tag(calc.baseline_period),
            h('strong', calc.baseline_value),
            '→',
            tag(calc.current_period),
            h('strong', calc.current_value + ' ' + calc.unit),
          ),
          h(
            'p',
            '差额 ' +
              calc.difference +
              (calc.percent_change == null ? '' : ' · ' + calc.percent_change + '%'),
          ),
          calc.warnings?.map((s) => h('small', s)),
        ),
      ),
      r?.citations?.length > 0 && h('details', h('summary', '冻结原文 · ' + r.citations.length + ' 段'),
        r.citations.map((ref) =>
        h(
          'details',
          h('summary', ref.title || ref.locator),
          h('blockquote', ref.text),
          h('small', ref.locator + ' · ' + (ref.published_at ? '公开 ' + date(ref.published_at) + ' · ' : '') +
            '收到 ' + date(ref.received_at)),
          line(sourceLink(ref.source_url,ref.article_url ? '采集来源' : '原文'),
            ref.article_url && sourceLink(ref.article_url, '查看发布页（正文可能更新）')),
          h(
            'p',
            h(
              'a',
              {
                href:
                  '/research/evidence/' +
                  encodeURIComponent(ref.id) +
                  '?cutoff=' +
                  encodeURIComponent(job.cutoff),
              },
              '核对冻结证据',
            ),
          ),
        ),
      )),
      h('a.btn', { href: '/research/cases/' + encodeURIComponent(c.id) + '#'+encodeURIComponent(job.id) }, '查看跨期记录与复查条件 →'),
    );
  });
}
function ask(instruments, selectedId, reload) {
  drawer('新建研究', () => {
    const question = h('textarea', {
      required: true,
      minlength: 1,
      maxlength: 2000,
      rows: 4,
      placeholder: '希望验证什么判断？',
    });
    const listing = h(
      'select',
      h('option', { value: '' }, '跨公司或市场主题'),
      instruments.map((m) => h('option', { value: m.id }, m.ticker || m.id)),
    );
    listing.value = selectedId;
    const claim = h('select', Object.entries({
      '': '由研究助手判定', fact_check: '事实核查', operating_mechanism: '经营机制',
      event_study: '事件研究', stock_selection: '选股因子', market_timing: '择时', stress_scenario: '假设组合压力情景',
    }).map(([value, title]) => h('option', { value }, title)));
    const cutoff = h('input', { placeholder: '可选，含时区偏移' }),
      requestKey = key();
    return form(
      [field('研究问题', question), field('主张类型', claim), field('关联标的', listing), field('信息截止时间', cutoff)],
      '提交研究',
      async () => {
        await api('research', {
          question: question.value.trim(),
          claim_type: claim.value || null,
          instrument_id: listing.value || null,
          cutoff: cutoff.value.trim() || null,
          request_key: requestKey,
        });
        closeDrawer();
        notice('研究已创建');
        await reload();
      },
    );
  });
}
export async function research() {
  await paint($('#view'), async () => {
    const [watch, allJobs, recentNotes, methods] = await Promise.all([
      api('watchlists'),
      api('research/timeline'),
      api('memory'),
      api('research/methods'),
    ]);
    const instruments = new Map(watch.watchlists.flatMap((g) => g.members.map((m) => [m.id, m])));
    for (const j of allJobs)
      if (j.instrument_id && !instruments.has(j.instrument_id))
        instruments.set(j.instrument_id, { id: j.instrument_id, ticker: j.ticker });
    const model = [...instruments.values()],
      list = h('div'),
      scope = h(
        'select',
        { 'aria-label': '公司或标的' },
        h('option', { value: '' }, '全部公司与主题'),
        model.map((m) =>
          h('option', { value: m.id }, [m.ticker || m.id, m.listing_exchange].filter(Boolean).join(' · ')),
        ),
      );
    for (const sym of new Set(recentNotes.map((n) => n.symbol).filter(Boolean))) {
      if (!model.some((m) => m.ticker === sym))
        scope.append(h('option', { value: 'note:' + sym }, sym + ' · 笔记'));
    }
    scope.value = selected;
    const query = h('input', {
      type: 'search',
      placeholder: '查找研究主题或想法',
      'aria-label': '查找研究主题或想法',
    });
    const symbol = () =>
      instruments.get(scope.value)?.ticker || (scope.value.startsWith('note:') ? scope.value.slice(5) : '');
    const captureSymbol = h('input', { maxlength: 24, placeholder: '代码（可选）', value: symbol() });
    const text = h('textarea', {
      required: true,
      rows: 3,
      maxlength: 4000,
      placeholder: '写下一条观察或待验证的想法…',
    });
    const render = async () => {
      const params = new URLSearchParams({ symbol: symbol(), q: query.value.trim() });
      await paint(list, async () => {
        const notes = await api('memory?' + params),
          match = query.value.trim().toLowerCase();
        const jobs = allJobs.filter(
          (j) =>
            (!scope.value || j.instrument_id === scope.value) &&
            (!match || [j.question, j.topic, j.conclusion].some((v) => v?.toLowerCase().includes(match))),
        );
        const nodes = [
          ...jobs.map((j) => ({
            stamp: j.stamp,
            topic: j.ticker,
            title: j.question,
            caption: j.conclusion,
            state: j.evidence_job ? '已转入续查' : levels[j.conclusion_level] || states[j.state],
            open: () => openJob(j),
          })),
          ...notes.map((n) => ({
            stamp: n.created_at,
            topic: n.symbol,
            title: n.text,
            state: '随手记录',
            note: true,
            open: () =>
              drawer('随手记录', () =>
                group(
                  line(tag('笔记', 'mint'), n.symbol && tag(n.symbol)),
                  h('small', date(n.created_at)),
                  h('p.note-body', n.text),
                ),
              ),
          })),
        ].sort((a, b) => b.stamp.localeCompare(a.stamp));
        return nodes.length
          ? h(
              'div.feed-rows',
              nodes.map((n) => {
                const b = btn('', n.open, { cls: 'story research-node' });
                b.append(
                  h(
                    'div.time-col',
                    h('strong', date(n.stamp, false).slice(5)),
                    h('small', date(n.stamp, false).slice(0, 4)),
                  ),
                  h('span.timeline-dot', { class: 'timeline-dot ' + (n.note ? 'mint' : 'violet') }),
                  h(
                    'div.story-copy',
                    line(tag(n.state, n.note ? 'mint' : 'violet'), n.topic && tag(n.topic)),
                    h('h3.clamp', n.title),
                    n.caption && h('p.clamp', n.caption),
                  ),
                  icon('chevron'),
                );
                return b;
              }),
            )
          : empty('notebook', '暂无研究节点', '新建研究或记下想法，即可开始这条时间轴。');
      });
    };
    let timer;
    query.oninput = () => {
      clearTimeout(timer);
      timer = setTimeout(render, 160);
    };
    scope.onchange = () => {
      selected = scope.value;
      captureSymbol.value = symbol();
      render();
    };
    const composer = form([field('想法', text), field('关联标的', captureSymbol)], '保存笔记', async () => {
      const saved = await api('memory', {
        text: text.value,
        symbol: captureSymbol.value.trim().toUpperCase() || null,
      });
      text.value = '';
      notice('笔记已保存');
      if (
        saved.symbol &&
        !model.some((m) => m.ticker === saved.symbol) &&
        ![...scope.options].some((o) => o.value === 'note:' + saved.symbol)
      )
        scope.append(h('option', { value: 'note:' + saved.symbol }, saved.symbol + ' · 笔记'));
      await render();
    });
    actions(
      ...(methods.length ? [btn('研究方法 · ' + methods.length, () => methodsPanel(methods), {icon:'layers'})] : []),
      btn('新建研究', () => ask(model, instruments.has(scope.value) ? scope.value : '', research), {
        cls: 'primary',
        icon: 'plus',
      }),
    );
    render();
    if (requested) {
      const job = allJobs.find((j) => j.id === requested);
      requested = null;
      if (job) openJob(job);
      else notice('未找到对应的研究版本');
    }
    return h(
      'div.research-grid',
      h(
        'section.card',
        h('div.card-title', icon('clock'), h('h2', '观点时间轴')),
        h('div.filterbar', scope, query),
        list,
      ),
      h(
        'details.card.composer',
        { open: matchMedia('(min-width:691px)').matches },
        h('summary.card-title', icon('note'), h('span', '随手记录'), icon('plus')),
        composer,
      ),
    );
  });
}
