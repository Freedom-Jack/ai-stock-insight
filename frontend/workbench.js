import { setup, $, notice } from './ui.js';
import { monitor } from './monitor.js';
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

// Keep the live feed current while the reader is looking at it. Preserve
// paged history, keyboard focus and open analyses during background updates.
if ($('#view') && document.body.dataset.section === 'Monitor') {
  setInterval(() => {
    if (
      document.visibilityState === 'visible' &&
      !$('#drawer').open &&
      window.scrollY < 100 &&
      !$('#refresh').disabled &&
      document.activeElement === document.body &&
      !document.querySelector('.feed-rows[data-paged]')
    )
      refresh();
  }, 60000);
}
