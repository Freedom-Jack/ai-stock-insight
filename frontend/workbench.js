import { setup, $, notice, date } from './ui.js';
import { monitor, openReport } from './monitor.js';
import { watchlists } from './watchlist.js';
import { research } from './research.js';
import { portfolio } from './portfolio.js';

setup();
const views = { Monitor: monitor, Watchlists: watchlists, Research: research, Portfolio: portfolio };
const refresh = async () => {
  const active = views[document.body.dataset.section];
  if (!$('#view') || !active) {
    location.reload();
    return;
  }
  $('#refresh').disabled = true;
  try {
    await active();
  } catch (error) {
    notice(error.message);
  } finally {
    $('#refresh').disabled = false;
  }
};
$('#refresh').onclick = refresh;
if ($('#view')) refresh();
if (document.body.dataset.section === 'Status') {
  const copyInstructions = (source) => async (e) => {
    const button = e.currentTarget;
    try {
      await navigator.clipboard.writeText(source.value);
      button.textContent = '已复制';
    } catch {
      source.select();
      button.textContent = '已选中，请手动复制';
    }
  };
  $('#copy-instructions')?.addEventListener('click', copyInstructions($('#dot-instructions')));
  $('#copy-brief')?.addEventListener('click', copyInstructions($('#brief-instructions')));
  document.querySelectorAll('time[datetime]').forEach((el) => { el.textContent = date(el.dateTime); });
  document.querySelectorAll('a[data-report]').forEach((link) => {
    link.onclick = (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      openReport(link.dataset.report);
    };
  });
}

// Keep the live feed current while the reader is looking at it. Preserve
// paged history, keyboard focus and open analyses during background updates.
if ($('#view') && document.body.dataset.section === 'Monitor') {
  const report = new URLSearchParams(location.search).get('report');
  if (report) openReport(report);
  setInterval(() => {
    if (
      document.visibilityState === 'visible' &&
      !$('#drawer').open &&
      window.scrollY < 100 &&
      !$('#refresh').disabled &&
      document.activeElement === document.body &&
      !document.querySelector('.signal-hero details[open]') &&
      !document.querySelector('.feed-rows[data-paged]')
    )
      refresh();
  }, 60000);
}
