/* ==========================================================================
   Tripway — reusable loading overlay (LoadingModal + LoadingIllustration)
   --------------------------------------------------------------------------
   Usage

     TripwayLoading.show({ message: 'Setting up your Visa Helpdesk…' });
     TripwayLoading.hide();                         // respects a 900ms floor
     TripwayLoading.setLoading(true, { message });  // manual isLoading control
     TripwayLoading.track(fetchPromise, { message });// show → hide automatically

   With TripwayApi (notifications.js): pass `loading: true` (or a string) in
   the request options and the modal opens on request start and closes on
   success *or* failure — no other wiring needed:

     TripwayApi.request('/api/visa/rules/?country=Japan', {
       loading: true,
       notifySuccess: false,
     });

   The same component is reused for Flights / Hotels / Visa / Tours; change
   the message, keep the modal.
   ========================================================================== */
(function (global) {
  'use strict';

  const DEFAULT_MESSAGE = 'Setting up your Visa Helpdesk for 150+ Countries';
  const MIN_DISPLAY_MS = 900;      // avoids flicker on fast responses
  const EXIT_TRANSITION_MS = 260;  // matches loading.css is-leaving

  let activeLoads = 0;
  let shownAt = 0;
  let hideTimer = null;
  let exitTimer = null;
  let lastFocused = null;

  /* ------------------------------------------------------------------ */
  /* LoadingIllustration — inline SVG, no external assets                */
  /* ------------------------------------------------------------------ */
  const LoadingIllustration = {
    build() {
      return (
        '<svg viewBox="0 0 260 170" role="img" aria-hidden="true" focusable="false">' +
          '<defs>' +
            '<radialGradient id="tw-loader-glow" cx="0.42" cy="0.42" r="0.75">' +
              '<stop offset="0" stop-color="#aeeecb" stop-opacity="0.95"/>' +
              '<stop offset="0.55" stop-color="#aeeecb" stop-opacity="0.28"/>' +
              '<stop offset="1" stop-color="#aeeecb" stop-opacity="0"/>' +
            '</radialGradient>' +
            '<linearGradient id="tw-loader-pass" x1="0" y1="0" x2="1" y2="1">' +
              '<stop offset="0" stop-color="#164b37"/>' +
              '<stop offset="1" stop-color="#0f3d2e"/>' +
            '</linearGradient>' +
          '</defs>' +

          /* soft green halo behind the passport */
          '<circle cx="130" cy="88" r="64" fill="url(#tw-loader-glow)"/>' +

          /* dotted flight path */
          '<path class="tw-loader-path" d="M16 132 C 78 104, 158 46, 246 30" ' +
                'fill="none" stroke="#c7d6cd" stroke-width="2.4" stroke-linecap="round"/>' +

          /* paper plane drifting along the path */
          '<g transform="translate(16,132)">' +
            '<g class="tw-loader-plane">' +
              '<path d="M-2 -8 C12 -5 24 -2 30 0 C24 2 12 5 -2 8 L5 0 Z" ' +
                    'fill="#ffffff" stroke="#00261a" stroke-width="1.6" stroke-linejoin="round"/>' +
              '<path d="M5 0 L16 0" stroke="#00261a" stroke-width="1.3" stroke-linecap="round" opacity="0.65"/>' +
            '</g>' +
          '</g>' +

          /* floating passport card */
          '<g class="tw-loader-float">' +
            '<g transform="rotate(-8 130 92)">' +
              '<rect x="92" y="26" width="76" height="120" rx="10" ' +
                    'fill="url(#tw-loader-pass)" stroke="#d9a441" stroke-width="2.6"/>' +
              '<rect x="104" y="42" width="52" height="3" rx="1.5" fill="#d9a441" opacity="0.92"/>' +
              /* gold star emblem */
              '<path d="M130 62l4.2 12.2 13 .1-10 7.6 3.4 12-10.6-6.5-10.6 6.5 3.4-12-10-7.6 13-.1z" ' +
                    'fill="#d9a441" opacity="0.96"/>' +
              '<text x="130" y="133" text-anchor="middle" fill="#aeeecb" ' +
                    'font-family="\'Plus Jakarta Sans\', system-ui, sans-serif" font-size="15" ' +
                    'font-weight="800" letter-spacing="4">VISA</text>' +
            '</g>' +
          '</g>' +

          /* dashed gold orbit + visa stamp */
          '<g class="tw-loader-orbit">' +
            '<circle cx="192" cy="128" r="26" fill="none" stroke="#d9a441" ' +
                  'stroke-width="2" stroke-linecap="round" stroke-dasharray="3 7" opacity="0.9"/>' +
          '</g>' +
          '<g class="tw-loader-stamp">' +
            '<circle cx="192" cy="128" r="19" fill="#ffb300" stroke="#7a4a00" stroke-width="1.8"/>' +
            '<circle cx="192" cy="128" r="13.5" fill="none" stroke="#7a4a00" ' +
                  'stroke-width="1.3" stroke-dasharray="2 3" opacity="0.85"/>' +
            '<text x="192" y="126" text-anchor="middle" fill="#3c2700" ' +
                  'font-family="\'Plus Jakarta Sans\', system-ui, sans-serif" font-size="9.5" ' +
                  'font-weight="800" letter-spacing="0.4">150+</text>' +
            '<text x="192" y="137" text-anchor="middle" fill="#3c2700" ' +
                  'font-family="\'Plus Jakarta Sans\', system-ui, sans-serif" font-size="6" ' +
                  'font-weight="800" letter-spacing="1.4">VISA</text>' +
          '</g>' +

          /* twinkling sparkles */
          '<path class="tw-loader-sparkle" d="M58 44l2.5 6.4 6.8.1-5.3 4.4 1.9 6.5-5.9-3.8-5.9 3.8 1.9-6.5-5.3-4.4 6.8-.1z" fill="#d9a441"/>' +
          '<path class="tw-loader-sparkle tw-loader-sparkle--late" d="M212 36l2 5.2 5.5.1-4.3 3.5 1.6 5.2-4.8-3-4.8 3 1.6-5.2-4.3-3.5 5.5-.1z" fill="#d9a441"/>' +
        '</svg>'
      );
    }
  };

  /* ------------------------------------------------------------------ */
  /* DOM                                                                  */
  /* ------------------------------------------------------------------ */
  function ensureDom() {
    let overlay = document.getElementById('tw-loading');
    if (overlay) return overlay;

    overlay = document.createElement('div');
    overlay.id = 'tw-loading';
    overlay.className = 'tw-loading';
    overlay.hidden = true;
    overlay.setAttribute('aria-hidden', 'true');
    overlay.innerHTML =
      '<div class="tw-loading__scrim" data-tw-loading-close></div>' +
      '<div class="tw-loading__dialog" id="tw-loading-dialog" role="alertdialog" ' +
           'aria-modal="true" aria-labelledby="tw-loading-message" tabindex="-1">' +
        '<div class="tw-loading__illustration">' + LoadingIllustration.build() + '</div>' +
        '<p class="tw-loading__text">' +
          '<span class="tw-loading__message" id="tw-loading-message"></span>' +
          '<span class="tw-loading__dots" aria-hidden="true">' +
            '<span>.</span><span>.</span><span>.</span>' +
          '</span>' +
        '</p>' +
        '<div class="tw-loading__bar" aria-hidden="true"></div>' +
      '</div>';
    document.body.appendChild(overlay);
    return overlay;
  }

  function setMessage(message) {
    const el = document.getElementById('tw-loading-message');
    if (el) el.textContent = message || DEFAULT_MESSAGE;
  }

  const LoadingModal = {
    show(options) {
      options = options || {};
      const overlay = ensureDom();

      if (hideTimer) {
        global.clearTimeout(hideTimer);
        hideTimer = null;
      }
      if (exitTimer) {
        global.clearTimeout(exitTimer);
        exitTimer = null;
      }

      activeLoads += 1;
      shownAt = Date.now();

      if (options.message) setMessage(options.message);
      else if (!document.getElementById('tw-loading-message').textContent) {
        setMessage(DEFAULT_MESSAGE);
      }

      if (overlay.hidden || !overlay.classList.contains('is-visible')) {
        lastFocused = document.activeElement && document.activeElement !== document.body
          ? document.activeElement
          : null;

        overlay.hidden = false;
        overlay.setAttribute('aria-hidden', 'false');
        overlay.classList.remove('is-leaving');
        // restart the enter transition even if the element was already in the DOM
        overlay.classList.remove('is-visible');
        void overlay.offsetWidth;
        overlay.classList.add('is-visible');
        document.body.classList.add('tw-loading-open');

        const dialog = document.getElementById('tw-loading-dialog');
        if (dialog && dialog.focus) dialog.focus({ preventScroll: true });
      }
    },

    hide() {
      activeLoads = Math.max(0, activeLoads - 1);
      if (activeLoads > 0) return;

      const overlay = document.getElementById('tw-loading');
      if (!overlay) return;

      const elapsed = Date.now() - shownAt;
      const wait = Math.max(0, MIN_DISPLAY_MS - elapsed);

      if (hideTimer) global.clearTimeout(hideTimer);
      hideTimer = global.setTimeout(() => {
        hideTimer = null;
        overlay.classList.remove('is-visible');
        overlay.classList.add('is-leaving');
        overlay.setAttribute('aria-hidden', 'true');

        exitTimer = global.setTimeout(() => {
          exitTimer = null;
          overlay.hidden = true;
          overlay.classList.remove('is-leaving');
          document.body.classList.remove('tw-loading-open');

          if (lastFocused && lastFocused.focus) {
            try { lastFocused.focus({ preventScroll: true }); } catch (error) { /* element may be gone */ }
          }
          lastFocused = null;
        }, EXIT_TRANSITION_MS);
      }, wait);
    },

    setLoading(isLoading, options) {
      if (isLoading) LoadingModal.show(options);
      else LoadingModal.hide();
    }
  };

  /* ------------------------------------------------------------------ */
  /* Public API                                                          */
  /* ------------------------------------------------------------------ */
  function track(promise, options) {
    LoadingModal.show(options);
    return Promise.resolve(promise).finally(() => LoadingModal.hide());
  }

  global.TripwayLoading = {
    LoadingModal: LoadingModal,
    LoadingIllustration: LoadingIllustration,
    show: LoadingModal.show,
    hide: LoadingModal.hide,
    setLoading: LoadingModal.setLoading,
    setMessage: setMessage,
    track: track
  };
})(window);
