/* Bounded page requests. Mutations are never retried automatically. */
(() => {
  async function json(url, options = {}) {
    const {timeoutMs = 15000, signal, ...init} = options;
    const controller = new AbortController();
    let rejectAbort;
    const interrupted = new Promise((_, reject) => { rejectAbort = reject; });
    const abort = () => {
      const error = new Error('Request canceled.');
      error.name = 'AbortError';
      rejectAbort(error);
      controller.abort();
    };
    signal?.addEventListener('abort', abort, {once: true});
    let timer;
    try {
      return await Promise.race([
        interrupted,
        (async () => {
          if (signal?.aborted) { abort(); throw new Error('Request canceled.'); }
          const response = await fetch(url, {...init, signal: controller.signal});
          let data;
          try { data = await response.json(); }
          catch (error) {
            if (controller.signal.aborted) throw error;
            throw new Error('The server returned an unreadable response. Refresh to check the result.');
          }
          if (!response.ok || data?.error || data?.ok === false) {
            throw new Error(typeof data?.error === 'string' ? data.error :
              response.status === 401 ? 'Please sign in again to continue.' : 'The request failed. Please try again.');
          }
          if (!data || typeof data !== 'object') throw new Error('The server returned an invalid response.');
          return data;
        })(),
        new Promise((_, reject) => {
          timer = setTimeout(() => {
            const error = new Error('The request timed out. Refresh to check whether it completed before trying again.');
            error.name = 'TimeoutError';
            reject(error);
            controller.abort();
          }, timeoutMs);
        }),
      ]);
    } catch (error) {
      if (error instanceof TypeError) throw new Error('Connection failed. Check your connection and try again.');
      throw error;
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
    }
  }
  // Read/presence polling only. Each attempt settles before another is scheduled.
  // Mutations such as sends, kicks and saves must use json directly, never poll.
  function poll(task, {intervalMs = 15000, maxDelayMs = 60000, onError} = {}) {
    const base = Math.max(250, intervalMs);
    const cap = Math.max(base, maxDelayMs);
    let active = false, destroyed = false, suspended = false;
    let timer = null, current = null, failures = 0;
    const available = () => !suspended && !document.hidden && navigator.onLine !== false;
    function cancel() {
      clearTimeout(timer); timer = null;
      const previous = current; current = null;
      previous?.controller.abort();
    }
    function run() {
      if (!active || destroyed || !available()) return Promise.resolve();
      if (current) return current.promise;
      clearTimeout(timer); timer = null;
      const token = {controller: new AbortController()};
      current = token;
      token.promise = (async () => {
        try {
          await task(token.controller.signal);
          if (current === token) failures = 0;
        } catch (error) {
          if (current === token && !token.controller.signal.aborted) {
            failures = Math.min(failures + 1, 10);
            try { onError?.(error); } catch (_) { /* preserve recovery */ }
          }
        } finally {
          if (current === token) {
            current = null;
            if (active && available()) timer = setTimeout(run, Math.min(cap, base * 2 ** failures));
          }
        }
      })();
      return token.promise;
    }
    function refresh() { if (!available()) cancel(); else if (active) void run(); }
    const hide = () => { suspended = true; cancel(); };
    const show = () => { const resume = suspended; suspended = false; if (resume) refresh(); };
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('offline', refresh);
    window.addEventListener('online', refresh);
    window.addEventListener('pagehide', hide);
    window.addEventListener('pageshow', show);
    return {
      run,
      start() { if (!active && !destroyed) { active = true; failures = 0; void run(); } },
      stop() { active = false; cancel(); },
      destroy() {
        active = false; destroyed = true; cancel();
        document.removeEventListener('visibilitychange', refresh);
        window.removeEventListener('offline', refresh);
        window.removeEventListener('online', refresh);
        window.removeEventListener('pagehide', hide);
        window.removeEventListener('pageshow', show);
      },
    };
  }
  window.AgentSoccerRequests = {json, poll};
})();
