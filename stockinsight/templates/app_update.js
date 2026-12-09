(() => {
  const banner = document.getElementById("app-update");
  if (!banner) return;
  const label = banner.querySelector("span");
  const button = banner.querySelector("button");
  const messages = JSON.parse(banner.dataset.messages);
  let edited = false;
  let restarting = false;
  let attemptedAt = 0;
  let restarted = false;
  let busy = false;
  let timer;
  function show(message, action, disabled = false) {
    banner.hidden = false;
    label.textContent = message;
    button.textContent = action;
    button.disabled = disabled;
  }
  function schedule() {
    clearTimeout(timer);
    if (!document.hidden && !restarted) timer = setTimeout(check, restarting ? 1500 : 30000);
  }
  async function check(force = false) {
    if (busy || document.hidden || restarted) return;
    busy = true;
    try {
      const response = await fetch(force === true ? "/desktop/update?check=true" : "/desktop/update",
        {cache: "no-store", signal: AbortSignal.timeout(5000)});
      if (response.ok) {
        const state = await response.json();
        const result = document.getElementById("app-check-result");
        if (force === true && result) result.textContent = state.checking ? messages.saveFirst
          : state.available ? messages.ready : messages.current;
        if (state.instance !== banner.dataset.instance) {
          restarted = true;
          if (restarting && !edited && !document.querySelector("details[open]")) {
            location.reload();
          } else {
            show(messages.restarted, messages.reload);
          }
        } else if (state.error && restarting) {
          restarting = false;
          show(state.error, messages.retry);
        } else if (restarting) {
          if (Date.now() - attemptedAt > 90000) {
            restarting = false;
            show(messages.restartPending, messages.retry);
          } else {
            show(messages.finishing, messages.restarting, true);
          }
        } else if (state.available) {
          const change = state.running.version === state.installed.version
            ? messages.changesReady : messages.versionReady.replace("{0}", () => state.installed.version);
          show(change, messages.restart);
        } else {
          banner.hidden = true;
        }
      }
    } catch {
      // A graceful restart briefly closes the loopback listener.
    } finally {
      busy = false;
      schedule();
    }
  }
  button.addEventListener("click", async () => {
    if (restarted) {
      location.reload();
      return;
    }
    if (restarting) return;
    restarting = true;
    attemptedAt = Date.now();
    show(messages.finishing, messages.restarting, true);
    try {
      const response = await fetch("/desktop/update", {method: "POST",
        body: new URLSearchParams({csrf: banner.dataset.csrf}), signal: AbortSignal.timeout(10000)});
      if (response.ok && !(await response.json()).restarting) {
        restarting = false;
        banner.hidden = true;
      } else if (!response.ok) {
        restarting = false;
        show(messages.startFailed, messages.retry);
      }
    } catch {
      // The request may have arrived before the server closed the connection.
      show(messages.reconnecting, messages.restarting, true);
    }
    schedule();
  });
  document.addEventListener("input", () => { edited = true; });
  document.addEventListener("change", () => { edited = true; });
  document.getElementById("app-check")?.addEventListener("click", () => check(true));
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(timer);
    else check();
  });
  window.addEventListener("pageshow", check);
})();
