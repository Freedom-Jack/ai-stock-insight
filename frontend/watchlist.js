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
function coverage(member, health) {
  const sources = health.sources.filter((s) => member.source_ids.includes(s.source_id));
  const bad = sources.some((s) => s.coverage === 'degraded' || s.coverage === 'delayed');
  const ok = sources.filter((s) => s.coverage === 'ok').length;
  return {
    sources,
    label: bad ? '来源异常' : sources.length ? ok + '/' + sources.length + ' 来源正常' : '无专属来源',
    tone: bad ? 'amber' : ok === sources.length && ok ? 'mint' : '',
  };
}
function stockCard(m, model, health, profile) {
  const name = m.ticker || m.conid || m.id,
    signal = model.recent_signals[m.ticker],
    coverageInfo = coverage(m, health);
  const priority = profile.priority_symbols.includes(m.ticker);
  const detail = () =>
    drawer(name, () =>
      group(
        line(tag(m.listing_exchange || '交易所待解析'), tag(m.resolution_status)),
        h('h2', m.issuer_name || name),
        h('p', '最近 7 天 · ' + (signal?.count || 0) + ' 个重要事件'),
        signal &&
          btn(signal.latest.headline, () => openReport(signal.latest.report_id, signal.latest), {
            cls: 'list-btn',
          }),
        signal && h('a', { href: '/monitor?symbol=' + encodeURIComponent(m.ticker) }, '该标的全部事件 →'),
        h('h3', '覆盖与识别'),
        tag(coverageInfo.label, coverageInfo.tone),
        coverageInfo.sources.map((s) => line(h('span', s.source_id), tag(states[s.coverage] || s.coverage))),
        h('small', 'CIK · ' + (m.cik || '尚未核实')),
        model.iex_trades
          .filter((t) => t.symbol === m.ticker)
          .map((t) => h('p', 'IEX 最近成交 ' + t.price + ' USD · ' + date(t.traded_at))),
        h('a.btn', { href: '/research?instrument_id=' + encodeURIComponent(m.id) }, '查看研究时间轴 →'),
        btn('编辑关注偏好', () => focusPanel(watchlists), { icon: 'sliders' }),
      ),
    );
  const b = btn('', detail, { cls: 'stock-card' });
  b.append(
    line(h('strong.ticker', name), priority && tag('优先', 'mint')),
    h('small', m.issuer_name || m.listing_exchange || '身份待补全'),
    h(
      'div.stock-signal',
      h('b', signal ? signal.count + ' 个事件' : '暂无近期事件'),
      signal && direction(signal.direction),
    ),
    line(h('span.dot', { class: 'dot ' + coverageInfo.tone }), h('small', coverageInfo.label)),
  );
  return b;
}
let chosen = '',
  filter = 'all';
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
            const members = g.members.filter((m) =>
              filter === 'signal'
                ? model.recent_signals[m.ticker]
                : filter === 'priority'
                  ? profile.priority_symbols.includes(m.ticker)
                  : true,
            );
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
                    members.map((m) => stockCard(m, model, health, profile)),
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
    render();
    return group(h('div.filterbar', filters, picker), list);
  });
}
