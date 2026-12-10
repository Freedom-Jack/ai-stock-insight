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
} from './ui.js';

let selected = new URLSearchParams(location.search).get('instrument_id') || '';
const key = () => crypto.randomUUID();
function openJob(row) {
  drawer('研究节点', async () => {
    const c = await api('research/cases/' + encodeURIComponent(row.case_id)),
      job = c.jobs.find((j) => j.id === row.id),
      r = job.result;
    return group(
      line(tag(states[job.state] || job.state, 'violet'), row.ticker && tag(row.ticker)),
      h('h2.detail-title', job.question),
      h('small', '信息截止 ' + date(job.cutoff)),
      facts('当时判断', r?.hypothesis || r?.reason || '等待研究结果。'),
      facts('其他解释与反证', r?.alternative),
      facts('下一步验证', r?.next_check),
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
      (r?.citations || []).map((ref) =>
        h(
          'details',
          h('summary', ref.title || ref.locator),
          h('blockquote', ref.text),
          h('small', ref.locator + ' · ' + date(ref.received_at)),
          sourceLink(ref.source_url, '原文'),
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
      ),
      h('a.btn', { href: '/research/cases/' + encodeURIComponent(c.id) }, '查看案件与续问 →'),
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
    const cutoff = h('input', { placeholder: '可选，含时区偏移' }),
      requestKey = key();
    return form(
      [field('研究问题', question), field('关联标的', listing), field('信息截止时间', cutoff)],
      '提交研究',
      async () => {
        await api('research', {
          question: question.value.trim(),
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
    const [watch, allJobs, recentNotes] = await Promise.all([
      api('watchlists'),
      api('research/timeline'),
      api('memory'),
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
            state: states[j.state],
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
      btn('新建研究', () => ask(model, instruments.has(scope.value) ? scope.value : '', research), {
        cls: 'primary',
        icon: 'plus',
      }),
    );
    render();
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
