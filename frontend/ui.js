const paths = {
  radar: 'M12 3a9 9 0 1 0 9 9 M12 7a5 5 0 1 0 5 5 M12 12l8-8',
  grid: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  notebook: 'M5 4h14v16H5z M8 4v16 M11 9h5 M11 13h4',
  network: 'M9 5H6v4m3 1 3 3m3-3-3 3m0 0v4 M4 3h5v5H4z M15 4h5v5h-5z M9 17h6v5H9z',
  activity: 'M2 12h5l3-8 4 16 3-8h5',
  panel: 'M3 4h18v16H3z M9 4v16',
  refresh: 'M20 10a8 8 0 1 0 0 5 M20 4v6h-6',
  back: 'm14 5-7 7 7 7',
  close: 'm6 6 12 12 M18 6 6 18',
  arrow: 'M5 12h14m-6-6 6 6-6 6',
  chevron: 'm9 5 7 7-7 7',
  sliders: 'M3 7h8m4 0h6 M3 17h3m4 0h11 M11 4h4v6h-4z M6 14h4v6H6z',
  layers: 'm12 3 10 5-10 5L2 8z M3 12l9 5 9-5 M3 16l9 5 9-5',
  bolt: 'm13 2-9 12h7l-1 8 10-13h-8z',
  plus: 'M12 5v14 M5 12h14',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v5l3 2',
  feed: 'M3 6h18M3 12h13M3 18h17',
  chip: 'M6 6h12v12H6z M9 2v4m6-4v4M9 18v4m6-4v4M2 9h4m-4 6h4m12-6h4m-4 6h4',
  antenna:
    'M12 13v8m-4 0h8 M8 7a6 6 0 0 0 0 8 M16 7a6 6 0 0 1 0 8 M5 4a10 10 0 0 0 0 14 M19 4a10 10 0 0 1 0 14',
  lock: 'M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3',
  note: 'M4 4h11l5 5v11H4z M14 4v6h6 M8 14h7',
  upload: 'M12 16V3m-5 5 5-5 5 5 M4 16v5h16v-5',
  link: 'M13 4h7v7 M20 4l-9 9 M9 6H4v14h14v-5',
  target: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0',
  bars: 'M4 20V10h3v10z M10 20V4h3v16z M16 20v-7h3v7z',
  search: 'M16 10a6 6 0 1 1-12 0 6 6 0 1 1 12 0 M15 15l6 6',
};
export function svg(tag, attrs) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}
export function icon(name) {
  const image = svg('svg', {
    viewBox: '0 0 24 24',
    width: 18,
    height: 18,
    fill: 'none',
    stroke: 'currentColor',
    'stroke-width': 1.65,
    'stroke-linecap': 'round',
    'stroke-linejoin': 'round',
    'aria-hidden': 'true',
  });
  image.append(svg('path', { d: paths[name] }));
  return image;
}
export function h(selector, ...parts) {
  const [tag, ...classes] = selector.split('.');
  const node = document.createElement(tag);
  if (classes.length) node.className = classes.join(' ');
  for (const part of parts.flat(Infinity)) {
    if (part == null || part === false) continue;
    if (typeof part !== 'object' || part instanceof Node) node.append(part);
    else
      for (const [key, value] of Object.entries(part)) {
        if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
        else if (value !== null && value !== undefined && value !== false)
          node.setAttribute(key, value === true ? '' : value);
      }
  }
  return node;
}
export const $ = (selector) => document.querySelector(selector);
export const group = (...children) => h('div.stack', children);
export const line = (...children) => h('div.line', children);
export const tag = (text, tone = '') => h('span.tag', { class: 'tag ' + tone }, text);
export const empty = (name, title, hint, action) =>
  h('div.empty', h('span.empty-icon', icon(name)), h('strong', title), h('p', hint), action);
export const field = (label, control) => h('label', label, control);
export const date = (stamp, time = true) =>
  stamp
    ? new Date(stamp).toLocaleString('zh-CN', {
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        ...(time ? { hour: '2-digit', minute: '2-digit', hour12: false } : {}),
      })
    : '未提供';
export const clock = (stamp) =>
  new Date(stamp).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
export const split = (value) => [
  ...new Set(
    value
      .split(/[,，\n]/)
      .map((s) => s.trim())
      .filter(Boolean),
  ),
];
export function direction(key) {
  const names = { bullish: '↗ 利多', bearish: '↘ 利空', neutral: '→ 中性', mixed: '⇄ 分化' };
  return tag(names[key] || '· 待判定', key in names ? key : '');
}
export function sourceLink(url, label) {
  try {
    const dest = new URL(url);
    if (['https:', 'http:'].includes(dest.protocol))
      return h(
        'a.source',
        { href: dest.href, target: '_blank', rel: 'noopener noreferrer' },
        label || dest.hostname,
        icon('link'),
      );
  } catch {}
  return null;
}
export async function api(path, data) {
  const options = { credentials: 'same-origin', cache: 'no-store' };
  if (data !== undefined)
    Object.assign(options, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
  const res = await fetch('/api/v1/' + path, options);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const detail = typeof body.detail === 'string' ? body.detail : body.detail?.map((e) => e.msg).join(' · ');
    if (res.status === 403 && path.startsWith('portfolio/')) {
      const error = new Error('请重新解锁私有组合。');
      error.unlock = '/portfolio?unlock=true';
      throw error;
    }
    throw new Error(detail || '请求失败（' + res.status + '）');
  }
  return res.json();
}
let noticeTimer;
export function notice(message) {
  const box = $('#notice');
  ($('#drawer').open ? $('#drawer') : document.body).append(box);
  box.textContent = message;
  box.classList.add('visible');
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => box.classList.remove('visible'), 5500);
}
export function btn(label, fn, opts = {}) {
  const b = h(
    'button',
    {
      type: 'button',
      class: opts.cls ?? 'btn',
      title: opts.title,
      'aria-label': opts.aria,
      'aria-pressed': opts.pressed == null ? null : String(opts.pressed),
    },
    opts.icon && icon(opts.icon),
    label,
  );
  b.addEventListener('click', async () => {
    b.disabled = true;
    try {
      await fn();
    } catch (err) {
      notice(err.message);
    } finally {
      b.disabled = false;
    }
  });
  return b;
}
export function form(children, caption, submit) {
  const error = h('p.form-error', { role: 'alert' }),
    save = h('button.primary', { type: 'submit' }, caption);
  const node = h('form.stack', children, error, save);
  node.onsubmit = async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = true;
    error.textContent = '';
    save.textContent = '正在提交…';
    try {
      await submit();
    } catch (err) {
      error.textContent = err.message;
      if (err.unlock) error.append(' ', h('a', { href: err.unlock }, '解锁组合'));
    } finally {
      save.disabled = false;
      save.textContent = caption;
    }
  };
  return node;
}
const loads = new WeakMap();
export async function paint(host, render, retry) {
  const id = Symbol();
  loads.set(host, id);
  host.setAttribute('aria-busy', 'true');
  if (!host.childNodes.length) host.append(h('p.loading', { role: 'status' }, '正在载入…'));
  try {
    const result = await render();
    if (loads.get(host) === id) host.replaceChildren(result);
  } catch (error) {
    if (loads.get(host) === id) {
      const action = error.unlock
        ? h('a.btn', { href: error.unlock }, '解锁组合')
        : btn('重试', retry || (() => paint(host, render)));
      host.replaceChildren(empty('activity', '载入失败', error.message, action));
    }
  } finally {
    if (loads.get(host) === id) host.setAttribute('aria-busy', 'false');
  }
}
const panels = [];
function show() {
  const [title, render] = panels.at(-1);
  $('#drawer-title').textContent = title;
  $('#drawer-back').hidden = panels.length < 2;
  $('#drawer-body').replaceChildren();
  $('#drawer-body').scrollTop = 0;
  paint($('#drawer-body'), render);
}
export function drawer(title, render) {
  const dialog = $('#drawer');
  if (!dialog.open) {
    panels.length = 0;
    dialog.showModal();
  }
  panels.push([title, render]);
  show();
}
export function closeDrawer() {
  $('#drawer').close();
}
export function setup() {
  document.querySelectorAll('[data-icon]').forEach((n) => n.replaceChildren(icon(n.dataset.icon)));
  $('#drawer-close').onclick = closeDrawer;
  $('#drawer-back').onclick = () => {
    panels.pop();
    show();
  };
  $('#drawer').onclick = (e) => {
    if (e.target === $('#drawer') && e.clientX < $('#drawer').getBoundingClientRect().left) closeDrawer();
  };
  $('#today').textContent = new Date().toLocaleDateString('zh-CN', {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
    weekday: 'short',
  });
}
export function actions(...items) {
  $('#page-actions').replaceChildren(...items);
}
export function facts(label, value, tone = '') {
  return value ? h('section.fact', { class: 'fact ' + tone }, h('h3', label), h('p', value)) : null;
}
export const states = {
  ready: '等待领取',
  leased: '处理中',
  done: '已完成',
  cancelled: '已取消',
  expired: '已过期',
  unrequested: '尚未请求',
  pending: '待研究',
  running: '研究中',
  accepted: '已形成结论',
  gap: '证据不足',
  ok: '正常',
  partial: '覆盖不全',
  degraded: '采集失败',
  delayed: '来源延迟',
  empty: '来源暂无条目',
};
export const changes = {
  challenges: '出现反证', supports: '有新增支持', no_change: '未改变判断', uncertain: '影响待核实',
};
export const jobLink = (id, title) =>
  h('a', { href: '/research?job=' + encodeURIComponent(id) }, title);
