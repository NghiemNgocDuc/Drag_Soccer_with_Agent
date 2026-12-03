/* Bounded page requests. Mutations are never retried automatically. */
(() => {
  async function json(url, options = {}) {
    const {timeoutMs = 15000, signal, ...init} = options;
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (signal?.aborted) abort();
    else signal?.addEventListener('abort', abort, {once: true});
    let timer;
    try {
      return await Promise.race([
        (async () => {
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
  window.AgentSoccerRequests = {json};
})();
