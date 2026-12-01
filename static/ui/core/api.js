/* Transport for the panel.
 *
 * Every request goes through one place so three things stay true: the bearer
 * token is attached consistently, errors always arrive as `Error` with the
 * server message, and the loopback admin listener can only be reached through
 * `admin()`. The previous code had two near-identical copy-pasted fetchers.
 */

export function createApi(store) {
  /** Absolute base for the loopback admin listener; filled from /api/quick. */
  let adminUrl = '';

  async function call(base, path, { method = 'GET', body = null, auth = true, signal = null } = {}) {
    const headers = {};
    if (auth) headers.Authorization = 'Bearer ' + store.get().token;
    if (body !== null) headers['Content-Type'] = 'application/json';

    let response;
    try {
      response = await fetch(base + path, {
        method,
        headers,
        body: body === null ? undefined : JSON.stringify(body),
        cache: 'no-store',
        signal: signal || undefined,
      });
    } catch (error) {
      throw new Error(error.message === 'Failed to fetch' ? 'network' : error.message);
    }

    let data = {};
    const text = await response.text();
    if (text) {
      try { data = JSON.parse(text); } catch (_) { data = { error: text.slice(0, 200) }; }
    }
    if (!response.ok) {
      const message = data.error || `HTTP ${response.status}`;
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  return {
    setAdminUrl(url) {
      adminUrl = String(url || '').replace(/\/$/, '');
    },
    get adminUrl() { return adminUrl; },

    /** Same-origin bridge API. */
    request: (path, options) => call('', path, options),

    /**
     * Loopback-only admin listener.
     *
     * It requires the bearer token for everything except /bootstrap: the token
     * is exactly what proves the caller is the local panel rather than another
     * process on the machine.
     */
    admin: (path, options = {}) => call(
      adminUrl, path, { ...options, auth: !String(path).startsWith('/bootstrap') },
    ),

    /**
     * The only token delivery that is safe: the loopback listener on the target
     * machine. The legacy same-origin route stays as a fallback for the explicit
     * preview flag and is closed by default on the server.
     */
    async bootstrapToken() {
      const attempts = [
        () => this.admin('/bootstrap'),
        () => call('', '/api/local-bootstrap', { method: 'POST', body: {}, auth: false }),
      ];
      for (const attempt of attempts) {
        try {
          const data = await attempt();
          if (data && typeof data.token === 'string' && data.token.length >= 32) return data.token;
        } catch (_) { /* try the next one */ }
      }
      return '';
    },
  };
}
