/* ==========================================================================
   Tripway — global notification + API layer
   --------------------------------------------------------------------------
   One component for the whole site.

     showNotification("Verified. Taking you to your dashboard...", "success");

   Types: success | error | warning | info
   Options: { title, duration, type }   (duration 0 = stay until dismissed)

   Also included:
     TripwayApi.request(url, options)  → fetch + automatic toast for API errors
                                         and for {"message": "..."} responses
     TripwayAuth.*                     → session helpers (save/clear/logout)
   ========================================================================== */
(function (global) {
  'use strict';

  /* ------------------------------------------------------------------ */
  /* Configuration                                                       */
  /* ------------------------------------------------------------------ */
  const config = {
    maxVisible: 4,
    loginUrl: '/login/',
    sessionExpiredMessage: 'Your session has expired. Please sign in again.',
    redirectOnSessionExpiry: true,
    sessionRedirectDelay: 2400
  };

  const DEFAULT_DURATIONS = {
    success: 4000,
    info: 4500,
    warning: 5200,
    error: 6000
  };

  const ICONS = {
    success:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>',
    error:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>',
    warning:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
    info:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>'
  };

  const ICON_CLOSE =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';

  let region = null;

  /* ------------------------------------------------------------------ */
  /* Helpers                                                             */
  /* ------------------------------------------------------------------ */
  function normalizeType(type) {
    const value = String(type || 'info').toLowerCase();
    if (value === 'danger' || value === 'failure' || value === 'failed') return 'error';
    if (value === 'warn') return 'warning';
    if (value === 'debug' || value === 'notice' || value === 'primary') return 'info';
    return Object.prototype.hasOwnProperty.call(DEFAULT_DURATIONS, value) ? value : 'info';
  }

  function prefersReducedMotion() {
    return global.matchMedia && global.matchMedia('(prefers-reduced-motion: reduce)').matches;
  }

  function ensureRegion() {
    if (region && document.body && document.body.contains(region)) return region;

    region = document.getElementById('tw-toast-region');
    if (!region) {
      region = document.createElement('div');
      region.id = 'tw-toast-region';
      document.body.appendChild(region);
    }
    region.className = 'tw-toast-region';
    region.setAttribute('role', 'region');
    region.setAttribute('aria-label', 'Notifications');
    region.setAttribute('aria-live', 'polite');
    return region;
  }

  function isOnLoginPage() {
    return global.location.pathname === config.loginUrl ||
      global.location.pathname.indexOf('/login') === 0;
  }

  function makeTimer(callback, duration) {
    let remaining = duration;
    let startedAt = 0;
    let handle = null;

    return {
      start() {
        if (duration <= 0 || handle) return;
        startedAt = Date.now();
        handle = global.setTimeout(callback, remaining);
      },
      pause() {
        if (!handle) return;
        global.clearTimeout(handle);
        handle = null;
        remaining = Math.max(0, remaining - (Date.now() - startedAt));
      },
      resume() {
        if (handle || remaining <= 0 || duration <= 0) return;
        startedAt = Date.now();
        handle = global.setTimeout(callback, remaining);
      },
      clear() {
        if (handle) global.clearTimeout(handle);
        handle = null;
        remaining = 0;
      }
    };
  }

  /* ------------------------------------------------------------------ */
  /* Toast component                                                     */
  /* ------------------------------------------------------------------ */
  function dismiss(toast, immediate) {
    if (!toast || toast.dataset.twState === 'closing') return;
    toast.dataset.twState = 'closing';

    if (toast._twTimer) toast._twTimer.clear();

    const remove = () => {
      if (toast.parentNode) toast.parentNode.removeChild(toast);
    };

    if (immediate || prefersReducedMotion()) {
      remove();
      return;
    }

    toast.classList.remove('is-visible');
    toast.classList.add('is-leaving');

    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      remove();
    };

    toast.addEventListener('transitionend', (event) => {
      if (event.target === toast) finish();
    });
    global.setTimeout(finish, 500);
  }

  function enforceLimit() {
    const current = ensureRegion();
    const visible = Array.prototype.slice.call(
      current.querySelectorAll('.tw-toast:not(.is-leaving)')
    );
    while (visible.length > config.maxVisible) {
      dismiss(visible.shift(), true);
    }
  }

  function findExisting(kind, message, title) {
    if (!region) return null;
    const nodes = region.querySelectorAll('.tw-toast:not(.is-leaving)');
    for (let i = 0; i < nodes.length; i += 1) {
      const node = nodes[i];
      if (node.dataset.twType === kind &&
          node.dataset.twMessage === message &&
          node.dataset.twTitle === title) {
        return node;
      }
    }
    return null;
  }

  function restartToast(toast, duration) {
    if (toast._twTimer) toast._twTimer.clear();

    const progress = toast.querySelector('.tw-toast__progress');
    if (progress) {
      const clone = progress.cloneNode(true);
      progress.parentNode.replaceChild(clone, progress);
    }

    toast.classList.remove('is-paused');
    toast.style.setProperty('--tw-toast-duration', duration + 'ms');
    toast._twTimer = makeTimer(() => dismiss(toast), duration);
    toast._twTimer.start();
  }

  function show(message, type, options) {
    if (type && typeof type === 'object') {
      options = type;
      type = options.type;
    }
    if (message && typeof message === 'object') {
      options = message;
      message = options.message || options.title;
      type = options.type;
    }

    options = options || {};

    const text = message == null ? '' : String(message).trim();
    const title = options.title == null ? '' : String(options.title).trim();
    if (!text && !title) return null;

    const kind = normalizeType(type || options.type);
    const duration = options.duration === 0
      ? 0
      : (Number(options.duration) > 0 ? Number(options.duration) : DEFAULT_DURATIONS[kind]);

    const existing = findExisting(kind, text, title);
    if (existing) {
      restartToast(existing, duration);
      return existing;
    }

    const parent = ensureRegion();

    const toast = document.createElement('div');
    toast.className = 'tw-toast tw-toast--' + kind + (duration === 0 ? ' tw-toast--persistent' : '');
    toast.style.setProperty('--tw-toast-duration', duration + 'ms');
    toast.setAttribute('role', kind === 'error' || kind === 'warning' ? 'alert' : 'status');
    toast.setAttribute('aria-live', kind === 'error' ? 'assertive' : 'polite');
    toast.setAttribute('aria-atomic', 'true');
    toast.dataset.twType = kind;
    toast.dataset.twMessage = text;
    toast.dataset.twTitle = title;
    toast.tabIndex = -1;

    const icon = document.createElement('span');
    icon.className = 'tw-toast__icon';
    icon.setAttribute('aria-hidden', 'true');
    icon.innerHTML = ICONS[kind];

    const body = document.createElement('div');
    body.className = 'tw-toast__body';

    if (title) {
      const heading = document.createElement('p');
      heading.className = 'tw-toast__title';
      heading.textContent = title;
      body.appendChild(heading);
    }

    const paragraph = document.createElement('p');
    paragraph.className = 'tw-toast__message';
    paragraph.textContent = text;
    body.appendChild(paragraph);

    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'tw-toast__close';
    close.setAttribute('aria-label', 'Dismiss notification');
    close.innerHTML = ICON_CLOSE;
    close.addEventListener('click', () => dismiss(toast));

    toast.appendChild(icon);
    toast.appendChild(body);
    toast.appendChild(close);

    if (duration > 0) {
      const progress = document.createElement('span');
      progress.className = 'tw-toast__progress';
      progress.setAttribute('aria-hidden', 'true');
      toast.appendChild(progress);
    }

    parent.appendChild(toast);

    // Two frames so the entrance transition reliably runs. The timer is a
    // fallback for throttled/background tabs where rAF may not fire soon.
    let revealed = false;
    const reveal = () => {
      if (revealed) return;
      revealed = true;
      toast.classList.add('is-visible');
    };
    global.requestAnimationFrame(() => {
      global.requestAnimationFrame(reveal);
    });
    global.setTimeout(reveal, 120);

    toast._twTimer = makeTimer(() => dismiss(toast), duration);
    toast._twTimer.start();

    // Readability: pause while the pointer or keyboard focus is inside.
    toast.addEventListener('pointerenter', () => {
      toast._twTimer.pause();
      toast.classList.add('is-paused');
    });
    toast.addEventListener('pointerleave', () => {
      toast._twTimer.resume();
      toast.classList.remove('is-paused');
    });
    toast.addEventListener('focusin', () => {
      toast._twTimer.pause();
      toast.classList.add('is-paused');
    });
    toast.addEventListener('focusout', (event) => {
      if (toast.contains(event.relatedTarget)) return;
      toast._twTimer.resume();
      toast.classList.remove('is-paused');
    });
    toast.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        dismiss(toast);
      }
    });

    enforceLimit();
    return toast;
  }

  function clearAll() {
    if (!region) return;
    const nodes = Array.prototype.slice.call(region.querySelectorAll('.tw-toast'));
    // "Clear all" means gone now, not a staggered exit animation.
    nodes.forEach((node) => dismiss(node, true));
  }

  /* ------------------------------------------------------------------ */
  /* API layer                                                           */
  /* ------------------------------------------------------------------ */
  class ApiError extends Error {
    constructor(message, details) {
      super(message);
      this.name = 'ApiError';
      details = details || {};
      this.status = details.status || 0;
      this.data = details.data || null;
      this.notified = !!details.notified;
      this.network = !!details.network;
      this.retryAfterSeconds = details.retryAfterSeconds || 0;
    }
  }

  function extractMessage(data) {
    if (data == null) return '';
    if (typeof data === 'string') return data.trim();
    if (typeof data.number === 'number' && typeof data.message === 'string') return data.message.trim();

    if (Array.isArray(data)) {
      for (let i = 0; i < data.length; i += 1) {
        const found = extractMessage(data[i]);
        if (found) return found;
      }
      return '';
    }

    if (typeof data !== 'object') return '';

    const preferred = ['message', 'detail', 'error', 'errors', 'non_field_errors'];
    for (let i = 0; i < preferred.length; i += 1) {
      if (Object.prototype.hasOwnProperty.call(data, preferred[i])) {
        const found = extractMessage(data[preferred[i]]);
        if (found) return found;
      }
    }

    const keys = Object.keys(data);
    for (let i = 0; i < keys.length; i += 1) {
      const found = extractMessage(data[keys[i]]);
      if (found) return found;
    }

    return '';
  }

  function getAccessToken() {
    try {
      return global.localStorage.getItem('access_token');
    } catch (error) {
      return null;
    }
  }

  function getRefreshToken() {
    try {
      return global.localStorage.getItem('refresh_token');
    } catch (error) {
      return null;
    }
  }

  function authHeaders() {
    const token = getAccessToken();
    return token ? { Authorization: 'Bearer ' + token } : {};
  }

  let refreshPromise = null;

  // Exchange the stored refresh token for a fresh access token.
  // Concurrent callers share one request so a page with several API calls
  // does not fire a burst of refreshes. Returns the new access token or null.
  function refreshAccessToken() {
    const refresh = getRefreshToken();
    if (!refresh) return Promise.resolve(null);
    if (refreshPromise) return refreshPromise;

    refreshPromise = (async function () {
      try {
        const response = await global.fetch('/api/auth/refresh/', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
          body: JSON.stringify({ refresh: refresh }),
          credentials: 'same-origin'
        });

        if (!response.ok) {
          // Only discard the session when the refresh token is truly rejected.
          if (response.status === 401 || response.status === 403) clearSession();
          return null;
        }

        const data = await response.json();
        if (!data || !data.access) return null;

        saveSession({ access: data.access, refresh: data.refresh || refresh });
        return data.access;
      } catch (error) {
        // Network hiccup: keep the session so the next call can retry.
        return null;
      } finally {
        refreshPromise = null;
      }
    })();

    return refreshPromise;
  }

  async function sendRequest(url, method, headers, payload, timeout) {
    const controller = new global.AbortController();
    const timer = global.setTimeout(() => controller.abort(), timeout);

    try {
      const response = await global.fetch(url, {
        method: method,
        headers: headers,
        body: method === 'GET' || method === 'HEAD' ? undefined : payload,
        credentials: 'same-origin',
        signal: controller.signal
      });

      const raw = await response.text();
      let data = {};
      if (raw) {
        try {
          data = JSON.parse(raw);
        } catch (error) {
          data = { message: raw };
        }
      }

      return { response: response, data: data };
    } finally {
      global.clearTimeout(timer);
    }
  }

  // In-flight dedup for idempotent GETs: concurrent identical GETs share
  // one network request (header + page + dashboard calling /api/profile/
  // at the same time → 1 HTTP request, not 3).
  var inflightGets = new Map();
  function getInflightKey(url) {
    return String(url || '');
  }

  async function request(url, options) {
    options = options || {};

    const method = (options.method || 'GET').toUpperCase();
    // Dedupe concurrent identical GETs (profile/bookings/search).
    if (method === 'GET' && options.dedupe !== false) {
      var key = getInflightKey(url + '|' + (options.auth ? 'a' : 'n'));
      if (inflightGets.has(key)) return inflightGets.get(key);
      var inflight = doRequest(url, options).finally(function () {
        inflightGets.delete(key);
      });
      inflightGets.set(key, inflight);
      return inflight;
    }
    return doRequest(url, options);
  }

  async function doRequest(url, options) {
    options = options || {};

    const method = (options.method || 'GET').toUpperCase();
    const timeout = Number(options.timeout) > 0 ? Number(options.timeout) : 15000;
    const notifySuccess = options.notifySuccess !== false;
    const notifyError = options.notifyError !== false;
    const successMessage = options.successMessage;
    const errorMessage = options.errorMessage;
    const useAuth = options.auth === true;
    const redirectOn401 = options.redirectOn401 !== undefined
      ? options.redirectOn401
      : useAuth;

    // Loading overlay: `loading: true`, `loading: 'Custom message'`, or
    // `loading: { message: '…' }`. Opens on request start, closes on success
    // or failure — see TripwayLoading in loading.js.
    const loadingOption = options.loading;
    const showLoading = loadingOption === true || typeof loadingOption === 'string' ||
      (loadingOption && typeof loadingOption === 'object' && loadingOption.show !== false);
    const loadingMessage = (typeof loadingOption === 'string' && loadingOption) ||
      options.loadingMessage ||
      (loadingOption && loadingOption.message) || undefined;
    if (showLoading && global.TripwayLoading) {
      global.TripwayLoading.show({ message: loadingMessage });
    }

    const headers = Object.assign(
      { Accept: 'application/json' },
      useAuth ? authHeaders() : {},
      options.headers || {}
    );

    let payload = options.body;

    if (payload && typeof payload === 'object' &&
        !(payload instanceof global.FormData) &&
        !(payload instanceof global.Blob)) {
      const hasContentType = Object.keys(headers).some(
        (key) => key.toLowerCase() === 'content-type'
      );
      if (!hasContentType) headers['Content-Type'] = 'application/json';
      payload = JSON.stringify(payload);
    }

    try {
      let result = await sendRequest(url, method, headers, payload, timeout);

      // A 401 usually means the 15-minute access token aged out. Use the
      // 30-day refresh token once, then replay the original request.
      if (result.response.status === 401 && useAuth) {
        const newAccess = await refreshAccessToken();
        if (newAccess) {
          const retryHeaders = Object.assign({}, headers, {
            Authorization: 'Bearer ' + newAccess
          });
          result = await sendRequest(url, method, retryHeaders, payload, timeout);
        }
      }

      const response = result.response;
      const data = result.data;

      if (!response.ok) {
        // Respect 429 Retry-After: never retry in a loop. Surface the wait
        // so callers can back off (syncProfile cooldown already handles it).
        var retryAfterSeconds = 0;
        if (response.status === 429) {
          var headerWait = Number(response.headers.get('Retry-After'));
          if (isFinite(headerWait) && headerWait > 0) retryAfterSeconds = headerWait;
          else if (data && Number(data.retry_after_seconds) > 0) retryAfterSeconds = Number(data.retry_after_seconds);
          var friendly = retryAfterSeconds > 0
            ? 'Too many requests. Please wait ' + Math.ceil(retryAfterSeconds / 60) + ' minutes and try again.'
            : 'Too many requests. Please wait a bit and try again.';
          var throttledMessage = friendly;
          throw new ApiError(throttledMessage, {
            status: 429,
            data: data,
            notified: false,
            retryAfterSeconds: retryAfterSeconds
          });
        }
        const message = errorMessage || extractMessage(data) ||
          ('Request failed (' + response.status + '). Please try again.');

        const sessionExpired = response.status === 401 && redirectOn401 && !isOnLoginPage();

        if (sessionExpired) {
          show(config.sessionExpiredMessage, 'warning', { duration: 3000 });
          if (config.redirectOnSessionExpiry) {
            global.setTimeout(() => {
              if (!isOnLoginPage()) global.location.href = config.loginUrl;
            }, config.sessionRedirectDelay);
          }
        } else if (notifyError) {
          show(message, 'error');
        }

        throw new ApiError(message, {
          status: response.status,
          data: data,
          notified: sessionExpired || notifyError
        });
      }

      if (notifySuccess) {
        const message = successMessage || extractMessage(data);
        if (message) show(message, 'success');
      }

      return data;
    } catch (error) {
      if (error instanceof ApiError) throw error;

      let message;
      if (error && error.name === 'AbortError') {
        message = 'The server took too long to respond. Please try again.';
      } else if (error instanceof TypeError) {
        message = 'Network error. Check your connection and try again.';
      } else {
        message = (error && error.message) || 'Something went wrong. Please try again.';
      }

      if (notifyError) show(message, 'error');

      throw new ApiError(message, { notified: notifyError, network: true });
    } finally {
      if (showLoading && global.TripwayLoading) global.TripwayLoading.hide();
    }
  }

  /* ------------------------------------------------------------------ */
  /* Session helpers                                                     */
  /* ------------------------------------------------------------------ */
  function cleanPhotoUrl(url) {
    if (!url) return '';
    var s = String(url).trim();
    if (!s) return '';
    return s.split('?')[0].split('#')[0].trim();
  }

  function normalizeUser(raw) {
    if (!raw || typeof raw !== 'object') return raw;
    var rawPhoto = raw.profile_photo_url || raw.avatar_url || raw.profile_photo || '';
    var photo = cleanPhotoUrl(rawPhoto);
    return {
      id: raw.id || raw.user_id || null,
      user_id: raw.user_id || raw.id || null,
      first_name: raw.first_name || '',
      last_name: raw.last_name || '',
      email: raw.email || '',
      phone: raw.phone || raw.phone_number || '',
      phone_number: raw.phone_number || raw.phone || '',
      role: raw.role || 'user',
      profile_photo: photo,
      profile_photo_url: photo,
      avatar_url: photo,
      two_factor_enabled: !!raw.two_factor_enabled
    };
  }

  function displayNameOf(u) {
    if (!u) return 'Profile';
    var name = [u.first_name, u.last_name].filter(Boolean).join(' ').trim();
    if (name) return name;
    return (u.email || '').split('@')[0] || 'Profile';
  }

  function initialsOf(u) {
    if (!u) return 'T';
    var a = (u.first_name || '').trim().charAt(0);
    var b = (u.last_name || '').trim().charAt(0);
    var value = (a + b).toUpperCase();
    return value || ((u.email || '').charAt(0) || 'T').toUpperCase();
  }

  function photoUrlOf(u) {
    if (!u) return '';
    return cleanPhotoUrl(u.profile_photo_url || u.avatar_url || u.profile_photo || '');
  }

  function roleLabelOf(role) {
    var r = (role || 'user').toLowerCase();
    if (r === 'vendor') return 'Vendor';
    if (r.indexOf('admin') !== -1) return 'Admin';
    return 'Traveller';
  }

  function absolutePhotoUrl(photo) {
    var p = cleanPhotoUrl(photo);
    if (!p) return '';
    if (p.indexOf('http://') === 0 || p.indexOf('https://') === 0 || p.indexOf('data:') === 0 || p.indexOf('//') === 0) return p;
    if (p.charAt(0) === '/') return p;
    return '/' + p.replace(/^\/+/, '');
  }

  // Single shared renderer for every avatar: header, summary card, preview.
  // Circular, object-fit cover, no stretch/distort; missing or broken
  // images fall back to initials and never leave a blank circle.
  //
  // IMPORTANT (infinite image reload fix): uses a STABLE URL (no Date.now()
  // cache-buster) and reuses the existing <img> when the URL is unchanged.
  // The browser then serves the photo from disk/memory cache — no re-download
  // on every render. New URL appears only after a real upload returns a new
  // path from the backend.
  function setAvatar(el, photo, initials, alt) {
    if (!el) return;
    var url = absolutePhotoUrl(photo);
    var wantInitials = initials || 'T';

    // Reuse existing nodes when nothing changed (avoids DOM churn + refetch).
    var existingImg = el.querySelector('img');
    var existingSpan = el.querySelector('[data-initials]');

    if (url && existingImg) {
      var currentSrc = cleanPhotoUrl(existingImg.src || existingImg.getAttribute('src'));
      var targetSrc = cleanPhotoUrl(url);
      if (currentSrc === targetSrc || currentSrc.endsWith(targetSrc) || targetSrc.endsWith(currentSrc)) {
        if (existingImg.alt !== (alt || 'Profile photo')) existingImg.alt = alt || 'Profile photo';
        if (existingSpan) existingSpan.style.display = 'none';
        existingImg.style.display = 'block';
        return; // identical photo already showing — no reload
      }
    }
    if (!url && existingSpan && !existingImg && existingSpan.textContent === wantInitials) {
      return; // already showing correct initials
    }
    el.textContent = '';
    var span = global.document.createElement('span');
    span.setAttribute('data-initials', '');
    span.textContent = wantInitials;
    span.style.display = 'inline-flex';
    span.style.alignItems = 'center';
    span.style.justifyContent = 'center';
    span.style.width = '100%';
    span.style.height = '100%';
    if (!url) {
      el.appendChild(span);
      return;
    }
    var img = global.document.createElement('img');
    img.alt = alt || 'Profile photo';
    img.src = url;
    img.loading = 'lazy';
    img.decoding = 'async';
    img.style.width = '100%';
    img.style.height = '100%';
    img.style.objectFit = 'cover';
    img.style.borderRadius = '50%';
    img.style.display = 'block';
    img.onerror = function () {
      img.onerror = null;
      img.remove();
      span.style.display = 'inline-flex';
      if (!span.parentNode) el.appendChild(span);
    };
    el.appendChild(span);
    el.appendChild(img);
    span.style.display = 'none';
  }

  function applyHeaderAuthState(authed) {
    if (!global.document) return;
    var docEl = global.document.documentElement;
    var body = global.document.body;
    if (authed) {
      if (docEl) { docEl.classList.add('tw-user-logged-in'); docEl.classList.remove('tw-user-logged-out'); }
      if (body) { body.classList.add('tw-user-logged-in'); body.classList.remove('tw-user-logged-out'); }
    } else {
      if (docEl) { docEl.classList.add('tw-user-logged-out'); docEl.classList.remove('tw-user-logged-in'); }
      if (body) { body.classList.add('tw-user-logged-out'); body.classList.remove('tw-user-logged-in'); }
    }
    var authOutElements = global.document.querySelectorAll('.tw-header__auth-out, #tw-auth-login');
    authOutElements.forEach(function (el) {
      el.hidden = authed;
      if (authed) {
        el.style.setProperty('display', 'none', 'important');
      } else {
        el.style.setProperty('display', 'inline-flex', 'important');
      }
    });
    var authInElements = global.document.querySelectorAll('.tw-header__auth-in, #tw-profile-container');
    authInElements.forEach(function (el) {
      el.hidden = !authed;
      if (authed) {
        el.style.setProperty('display', 'inline-flex', 'important');
      } else {
        el.style.setProperty('display', 'none', 'important');
      }
    });
  }

  // Render the shared identity into every avatar/name slot on the page.
  //
  // Deliberately no "identity unchanged" early return: this function is called
  // first from the header (before <main> exists) and again from page scripts.
  // Caching the identity meant the second call was skipped, leaving page-level
  // avatars (profile card, photo preview) on their static placeholder. setAvatar
  // already avoids redundant image reloads, so re-running is safe and cheap.
  function renderHeaderUser(user) {
    user = normalizeUser(user) || {};
    var isAuthed = !!(user && (user.id || user.user_id || user.email || user.first_name));
    applyHeaderAuthState(isAuthed);
    if (!isAuthed) return;

    var displayName = displayNameOf(user);
    var initials = initialsOf(user);
    var photo = photoUrlOf(user);
    var roleLabel = roleLabelOf(user.role);

    // Header avatar
    setAvatar(global.document.getElementById('tw-auth-avatar'), photo, initials, displayName);
    // Left summary card avatar
    setAvatar(global.document.getElementById('profile-avatar'), photo, initials, displayName);
    // Personal Details preview — same shared state, same circular style
    setAvatar(global.document.getElementById('photo-preview'), photo, initials, 'Profile photo');
    // Legacy page avatars (home/dashboard pre-migration)
    ['header-avatar', 'home-avatar', 'dashboard-avatar'].forEach(function (id) {
      setAvatar(global.document.getElementById(id), photo, initials, displayName);
    });

    var twName = global.document.getElementById('tw-auth-name');
    if (twName) twName.textContent = displayName;
    var twRole = global.document.getElementById('tw-auth-role');
    if (twRole) twRole.textContent = roleLabel;
    ['header-name', 'home-username', 'summary-name', 'greeting-name'].forEach(function (id) {
      var el = global.document.getElementById(id);
      if (el) el.textContent = displayName;
    });
    var summaryRole = global.document.getElementById('summary-role');
    if (summaryRole) summaryRole.textContent = roleLabel;
    var summaryEmail = global.document.getElementById('summary-email');
    if (summaryEmail && user.email) summaryEmail.textContent = user.email;
    var summaryPhone = global.document.getElementById('summary-phone');
    if (summaryPhone) summaryPhone.textContent = (user.phone_number || user.phone) || 'Not added';
  }

  function emitUserUpdated(user) {
    try {
      global.dispatchEvent(new global.CustomEvent('tripway:user-updated', { detail: { user: user } }));
    } catch (e) { }
    renderHeaderUser(user);
  }

  function saveSession(data) {
    if (!data) return;
    try {
      if (data.access) {
        global.localStorage.setItem('access_token', data.access);
        try {
          if (global.document) {
            global.document.cookie = "access_token=" + encodeURIComponent(data.access) + "; path=/; max-age=2592000; SameSite=Lax";
          }
        } catch (ce) { }
      }
      if (data.refresh) global.localStorage.setItem('refresh_token', data.refresh);
      if (data.user) {
        var normalized = normalizeUser(data.user);
        global.localStorage.setItem('tripway_user', JSON.stringify(normalized));
        emitUserUpdated(normalized);
      }
      applyHeaderAuthState(true);
    } catch (error) { }
  }

  function updateProfile(profileData) {
    if (!profileData || typeof profileData !== 'object') return null;
    var normalized = normalizeUser(profileData);
    // Keep the full payload for the profile page (avoids a second fetch).
    if (profileData && (profileData.address !== undefined || profileData.emergency_contact_name !== undefined || profileData.preferred_destinations !== undefined)) {
      lastFullProfile = profileData;
    }
    try {
      var previous = currentUser() || {};
      var prevPhoto = cleanPhotoUrl(previous.profile_photo_url || previous.profile_photo || '');
      var newPhoto = cleanPhotoUrl(normalized.profile_photo_url || normalized.profile_photo || '');
      var prevName = ((previous.first_name || '') + ' ' + (previous.last_name || '')).trim();
      var newName = ((normalized.first_name || '') + ' ' + (normalized.last_name || '')).trim();
      var prevEmail = (previous.email || '').toLowerCase().trim();
      var newEmail = (normalized.email || '').toLowerCase().trim();
      var isUnchanged = (prevPhoto === newPhoto && prevName === newName && prevEmail === newEmail && previous.role === normalized.role);

      var merged = Object.assign({}, previous, normalized);
      if (previous.id && !merged.id) merged.id = previous.id;
      if (previous.user_id && !merged.user_id) merged.user_id = previous.user_id;
      if (previous.email && !merged.email) merged.email = previous.email;
      if (!newPhoto) {
        merged.profile_photo = '';
        merged.profile_photo_url = '';
        merged.avatar_url = '';
        if (lastFullProfile) {
          lastFullProfile.profile_photo = null;
          lastFullProfile.profile_photo_url = '';
          lastFullProfile.avatar_url = '';
        }
      }
      global.localStorage.setItem('tripway_user', JSON.stringify(merged));

      if (!isUnchanged) {
        emitUserUpdated(merged);
      } else {
        renderHeaderUser(merged);
      }
      return merged;
    } catch (error) { }
    return normalized;
  }

  // Shared profile state (AuthContext equivalent for vanilla JS).
  // ONE fetch per page load; all components reuse this. fetchFullProfile
  // remembers the raw /api/profile/ payload so the profile page does not
  // issue a second HTTP request for the same data.
  var profileSyncPromise = null;
  var lastProfileSync = 0;
  var lastFullProfile = null;
  var PROFILE_SYNC_COOLDOWN_MS = 60000; // 60s cooldown: prevents header/dashboard loops
  function syncProfile(options) {
    options = options || {};
    if (!options.force) {
      if (profileSyncPromise) return profileSyncPromise;
      // Skip redundant refetch within cooldown (header + dashboard both call).
      if (Date.now() - lastProfileSync < PROFILE_SYNC_COOLDOWN_MS) {
        return Promise.resolve(lastFullProfile || currentUser());
      }
    }
    if (!isAuthenticated()) return Promise.resolve(currentUser());
    // Claim the slot BEFORE the async hop so re-entrant calls (triggered by
    // tripway:user-updated emit below) dedupe instead of looping.
    profileSyncPromise = (async function () {
      try {
        var profile = await request('/api/profile/', {
          method: 'GET',
          auth: true,
          notifySuccess: false,
          notifyError: false,
          redirectOn401: false
        });
        lastProfileSync = Date.now();
        lastFullProfile = profile || null;
        updateProfile(profile || {}); // header/summary (normalized, cached)
        return lastFullProfile;
      } catch (e) {
        // 429: respect Retry-After — back off, do NOT retry in a loop.
        if (e && e.status === 429 && e.retryAfterSeconds) {
          lastProfileSync = Date.now();
          return lastFullProfile || currentUser();
        }
        lastProfileSync = Date.now();
        return lastFullProfile || currentUser();
      } finally {
        profileSyncPromise = null;
      }
    })();
    return profileSyncPromise;
  }

  function getFullProfile() {
    return lastFullProfile || currentUser();
  }

  function clearSession() {
    try {
      global.localStorage.removeItem('access_token');
      global.localStorage.removeItem('refresh_token');
      global.localStorage.removeItem('tripway_user');
      // Admin dashboards mirror the session under dedicated keys.
      global.localStorage.removeItem('tripway_admin_token');
      global.localStorage.removeItem('tripway_admin_refresh');
      global.localStorage.removeItem('tripway_admin_user');
      try {
        if (global.document) {
          global.document.cookie = "access_token=; path=/; max-age=0; SameSite=Lax";
        }
      } catch (ce) { }
    } catch (error) {
      /* ignore */
    }
    applyHeaderAuthState(false);
    // Let the global header re-render immediately on the current page.
    try {
      global.dispatchEvent(new global.CustomEvent('tripway:user-updated', { detail: { user: null } }));
    } catch (error) {
      /* ignore */
    }
  }

  function currentUser() {
    try {
      const raw = global.localStorage.getItem('tripway_user');
      return raw ? JSON.parse(raw) : null;
    } catch (error) {
      return null;
    }
  }

  function decodeJwt(token) {
    try {
      const part = token.split('.')[1];
      if (!part) return null;
      const base64 = part.replace(/-/g, '+').replace(/_/g, '/');
      const padded = base64 + '==='.slice((base64.length + 3) % 4);
      return JSON.parse(global.atob(padded));
    } catch (error) {
      return null;
    }
  }

  function tokenIsValid(token) {
    if (!token) return false;
    const payload = decodeJwt(token);
    if (!payload) return false;
    if (payload.exp && payload.exp * 1000 <= Date.now()) return false;
    return true;
  }

  function isAuthenticated() {
    if (tokenIsValid(getAccessToken())) return true;

    // A valid 30-day refresh token still counts as signed in: the access
    // token is renewed automatically on the next API call.
    if (tokenIsValid(getRefreshToken())) {
      refreshAccessToken();
      return true;
    }

    // User session fallback: if a user profile is saved in localStorage, treat as logged in
    var u = currentUser();
    if (u && (u.email || u.id || u.user_id || u.first_name)) {
      return true;
    }

    return false;
  }

  function requireAuth(options) {
    options = options || {};

    if (isAuthenticated()) return true;

    const message = (getAccessToken() || getRefreshToken())
      ? config.sessionExpiredMessage
      : 'Please sign in to continue.';

    show(message, 'warning', { duration: 2600 });

    if (options.redirect !== false) {
      global.setTimeout(() => {
        if (!isOnLoginPage()) global.location.href = config.loginUrl;
      }, options.delay || 2000);
    }

    return false;
  }

  function logout(options) {
    options = options || {};
    // Revoke this browser's refresh token server-side before clearing it.
    // `keepalive` lets the request survive the page navigation below.
    try {
      const refresh = getRefreshToken();
      if (refresh) {
        global.fetch('/api/auth/logout/', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
          body: JSON.stringify({ refresh: refresh }),
          credentials: 'same-origin',
          keepalive: true
        }).catch(function () { });
      }
    } catch (error) {
      /* local cleanup below still signs the browser out */
    }

    clearSession();
    // Drop stale toasts so the sign-out message is unambiguous.
    clearAll();
    show(options.message || 'Signed out successfully.', 'success', { duration: 1600 });
    global.setTimeout(() => {
      // `replace` keeps the signed-out page out of the Back history.
      global.location.replace(options.redirectTo || config.loginUrl);
    }, options.delay || 1200);
  }

  /* ------------------------------------------------------------------ */
  /* Public API                                                          */
  /* ------------------------------------------------------------------ */
  function configure(overrides) {
    Object.assign(config, overrides || {});
    return config;
  }

  global.showNotification = show;

  global.TripwayNotify = {
    show: show,
    success: (message, options) => show(message, 'success', options),
    error: (message, options) => show(message, 'error', options),
    warning: (message, options) => show(message, 'warning', options),
    info: (message, options) => show(message, 'info', options),
    clearAll: clearAll,
    configure: configure
  };

  global.TripwayApi = {
    request: request,
    ApiError: ApiError,
    extractMessage: extractMessage
  };

  global.TripwayAuth = {
    saveSession: saveSession,
    updateProfile: updateProfile,
    syncProfile: syncProfile,
    getFullProfile: getFullProfile,
    normalizeUser: normalizeUser,
    displayName: displayNameOf,
    initials: initialsOf,
    photoUrl: photoUrlOf,
    roleLabel: roleLabelOf,
    renderHeaderUser: renderHeaderUser,
    applyHeaderAuthState: applyHeaderAuthState,
    clearSession: clearSession,
    currentUser: currentUser,
    isAuthenticated: isAuthenticated,
    requireAuth: requireAuth,
    logout: logout,
    getAccessToken: getAccessToken,
    getRefreshToken: getRefreshToken,
    refreshAccessToken: refreshAccessToken
  };

  // Reload the latest profile from the DB on every page load (single flight).
  // This keeps header name/photo/role in sync across navigation without
  // duplicate calls within the same page.
  function initHeaderAuth() {
    try {
      var tok = global.localStorage.getItem('access_token');
      if (tok && global.document && !global.document.cookie.includes('access_token=')) {
        global.document.cookie = "access_token=" + encodeURIComponent(tok) + "; path=/; max-age=2592000; SameSite=Lax";
      }
    } catch (ce) { }
    applyHeaderAuthState(isAuthenticated());
    syncProfile();
  }
  if (global.document && global.document.readyState !== 'loading') {
    initHeaderAuth();
  } else if (global.document) {
    global.document.addEventListener('DOMContentLoaded', initHeaderAuth);
  }

  // Short alias used by pages that want a plain fetch + automatic toasts.
  global.apiFetch = request;
})(window);
