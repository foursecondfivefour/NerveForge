/* Transport for the panel.
 *
 * Every request goes through one place so three things stay true: the bearer
 * token is attached consistently, errors always arrive as `Error` with the
 * server message, and the loopback admin listener can only be reached through
 * `admin()`. The previous code had two near-identical copy-pasted fetchers.
 */

export function createApi(store, i18n) {
  const t = (key, vars) => (i18n ? i18n.t(key, vars) : key);
  /**
   * Base for the loopback admin listener, filled from /api/quick.
   *
   * There is a chicken and egg here: the URL comes from /api/quick, and
   * /api/quick needs the token that only this listener can hand out. The first
   * bootstrap therefore tries the same origin (for an embedder that proxies the
   * listener) and then the panel's own host on the port the server reports in
   * its bootstrap hint. No port is hardcoded: the panel has no business owning
   * one, and a test enforces that.
   */
  let resolvedAdminUrl = '';
  function describeUnauthorized(raw) {
    const text = t('auth.unauthorized');
    return text === 'auth.unauthorized' ? raw : text;
  }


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
      // "unauthorized" alone tells the operator nothing: the cause is a missing
      // or stale token, and the fix is on another screen.
      const raw = data.error || `HTTP ${response.status}`;
      const message = response.status === 401 ? describeUnauthorized(raw) : raw;
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  return {
    setAdminUrl(url) {
      resolvedAdminUrl = String(url || '').replace(/\/$/, '');
    },
    // Empty until /api/quick or the bootstrap hint fills it in. It used to fall
    // back to an undeclared constant, which threw a ReferenceError on
    // the very first arm attempt in a browser that had not resolved it yet.
    get adminUrl() { return resolvedAdminUrl; },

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
      resolvedAdminUrl, path, { ...options, auth: !String(path).startsWith('/bootstrap') },
    ),

    /**
     * The only token delivery that is safe: the loopback listener on the target
     * machine. The legacy same-origin route stays as a fallback for the explicit
     * preview flag and is closed by default on the server.
     */
    async bootstrapSession() {
      const attempts = [];
      if (resolvedAdminUrl) attempts.push(() => this.admin('/bootstrap'));
      // Same origin: an embedder may proxy the listener under one port.
      attempts.push(() => call('', '/bootstrap', { auth: false }));
      // Then the loopback listener the server advertises on a public route. It
      // cannot come from /api/quick: that answer is behind the token this very
      // call is trying to obtain. The passphrase rides along for the same
      // reason: both are loopback-only credentials, neither belongs in a public
      // answer.
      attempts.push(() => call('', '/api/admin-hint', { auth: false }).then((hint) => {
        if (!hint || !hint.local_admin_url) throw new Error('no admin hint');
        resolvedAdminUrl = String(hint.local_admin_url).replace(/\/$/, '');
        return call(resolvedAdminUrl, '/bootstrap', { auth: false });
      }));
      for (const attempt of attempts) {
        try {
          const data = await attempt();
          if (data && typeof data.token === 'string' && data.token.length >= 32) {
            return { token: data.token, phrase: typeof data.phrase === 'string' ? data.phrase : '' };
          }
        } catch (_) { /* try the next one */ }
      }
      return { token: '', phrase: '' };
    },
  };
}
