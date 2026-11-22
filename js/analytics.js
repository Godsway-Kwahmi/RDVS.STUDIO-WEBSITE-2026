/**
 * RDVS STUDIO — Centralized Analytics & Conversion Tracking (GA4)
 * Loaded across all pages with defer. Zero network requests when GA4_MEASUREMENT_ID is empty.
 */
(function () {
  const GA4_MEASUREMENT_ID = ''; // Paste your Google Analytics 4 Measurement ID here (e.g. 'G-XXXXXXXXXX')

  const isConfigured = typeof GA4_MEASUREMENT_ID === 'string' && /^G-[A-Z0-9]+$/i.test(GA4_MEASUREMENT_ID.trim());

  if (isConfigured) {
    const id = GA4_MEASUREMENT_ID.trim();
    window.dataLayer = window.dataLayer || [];
    window.gtag = function () {
      window.dataLayer.push(arguments);
    };
    window.gtag('js', new Date());
    window.gtag('config', id, { anonymize_ip: true });

    const script = document.createElement('script');
    script.async = true;
    script.src = 'https://www.googletagmanager.com/gtag/js?id=' + encodeURIComponent(id);
    document.head.appendChild(script);
  }

  /**
   * Dispatch a GA4 custom event safely. No-op when GA4_MEASUREMENT_ID is not configured.
   * @param {string} eventName
   * @param {Object} [params]
   */
  window.rdvsTrack = function rdvsTrack(eventName, params) {
    if (!isConfigured || typeof window.gtag !== 'function' || !eventName) return;
    try {
      window.gtag('event', eventName, params || {});
    } catch (err) {
      /* ignore telemetry errors */
    }
  };

  document.addEventListener('click', function (e) {
    const link = e.target && e.target.closest ? e.target.closest('a') : null;
    if (!link) return;

    const href = link.getAttribute('href') || '';
    const pagePath = window.location.pathname || '/';

    if (href.indexOf('wa.me/') !== -1) {
      window.rdvsTrack('whatsapp_click', { link_url: href, page_path: pagePath });
      return;
    }

    if (href.indexOf('tel:') === 0) {
      window.rdvsTrack('phone_click', { link_url: href, page_path: pagePath });
      return;
    }

    if (href.indexOf('mailto:') === 0) {
      window.rdvsTrack('email_click', { link_url: href, page_path: pagePath });
      return;
    }

    if (link.closest('.footer-social-links, .hero-social-links')) {
      window.rdvsTrack('outbound_social_click', {
        platform: (link.textContent || '').trim(),
        page_path: pagePath
      });
    }
  });
})();
