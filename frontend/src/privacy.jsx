import React, { useEffect, useState } from 'react';

const CONSENT = 'icarus_consent';
const VISITOR = 'icarus_visitor';
const VISIT = 'icarus-analytics-visit';
const COOKIE_AGE = 180 * 24 * 60 * 60;
const TRACK_INTERVAL = 20_000;
const ANALYTICS_ACTION = 'icarus-analytics-action';
const COUNT_URL = '/api/analytics/visitor';

export function trackAction(action) {
  document.dispatchEvent(new CustomEvent(ANALYTICS_ACTION, { detail: action }));
}

function cookie(name) {
  return document.cookie.split(/;\s*/).find(value => value.startsWith(`${name}=`))?.split('=')[1];
}

function setCookie(name, value, age = COOKIE_AGE) {
  const secure = location.protocol === 'https:' ? '; Secure' : '';
  document.cookie = `${name}=${value}; Path=/; Max-Age=${age}; SameSite=Lax${secure}`;
}

function randomId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, '0')).join('');
}

function visitId() {
  try {
    const saved = sessionStorage.getItem(VISIT);
    if (saved) return saved;
    const id = randomId();
    sessionStorage.setItem(VISIT, id);
    return id;
  } catch {
    return randomId();
  }
}

function arrivalSource() {
  if (!document.referrer) return '';
  try {
    const source = new URL(document.referrer);
    return source.origin !== location.origin && ['http:', 'https:'].includes(source.protocol) ? source.origin : '';
  } catch {
    return '';
  }
}

export function useCookieSettings() {
  const [choice, setChoice] = useState(() => {
    const saved = cookie(CONSENT);
    return ['analytics', 'essential'].includes(saved) ? saved : null;
  });
  const [open, setOpen] = useState(false);
  const [languagePreference, setLanguagePreference] = useState(null);

  function rememberLanguage(language) {
    setLanguagePreference(language === 'en' ? { language } : {
      language, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
    });
  }

  function choose(value) {
    setCookie(CONSENT, value);
    if (value === 'essential') {
      try { sessionStorage.removeItem(VISIT); } catch { /* Session storage may be disabled. */ }
    }
    setChoice(value);
    setOpen(false);
  }

  useEffect(() => {
    if (!choice || cookie(CONSENT) !== choice) return undefined;
    if (!cookie(VISITOR)) setCookie(VISITOR, randomId());
    if (!cookie(VISITOR)) return undefined;
    if (choice === 'essential') {
      fetch(COUNT_URL, { method: 'POST', referrerPolicy: 'no-referrer', keepalive: true }).catch(() => {});
      return undefined;
    }
    const visit = visitId();
    const page = randomId();
    const referrer = arrivalSource();
    const language = navigator.language || '';
    const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
    const device = matchMedia('(max-width: 720px)').matches ? 'compact' : 'wide';
    const clicks = Object.create(null);
    let visibleFrom = document.visibilityState === 'visible' ? performance.now() : null;
    let visibleMs = 0;
    let lastBody;

    function send(preferBeacon = false) {
      if (cookie(CONSENT) !== 'analytics') return;
      const elapsed = visibleMs + (visibleFrom === null ? 0 : performance.now() - visibleFrom);
      const body = JSON.stringify({ visit, page, referrer, language, timezone, device, clicks,
        visible_seconds: Math.min(86_400, Math.floor(elapsed / 1000)) });
      if (body === lastBody) return;
      lastBody = body;
      if (preferBeacon && navigator.sendBeacon?.('/api/analytics', new Blob([body], { type: 'application/json' }))) return;
      fetch('/api/analytics', {
        method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json' }, body,
      }).then(response => {
        if (!response.ok && lastBody === body) lastBody = undefined;
      }).catch(() => {
        if (lastBody === body) lastBody = undefined;
      });
    }

    function capture(event) {
      if (!(event.target instanceof Element)) return;
      const control = event.target.closest('[data-analytics]');
      if (!control || (event.type === 'change') !== (control.tagName === 'SELECT')) return;
      count(control.dataset.analytics);
    }
    function count(action) {
      if (typeof action !== 'string' || cookie(CONSENT) !== 'analytics') return;
      clicks[action] = Math.min(10_000, (clicks[action] || 0) + 1);
    }
    const captureAction = event => count(event.detail);
    function onHide() {
      if (visibleFrom !== null) visibleMs += performance.now() - visibleFrom;
      visibleFrom = null;
      send(true);
    }
    function onShow() {
      if (document.visibilityState === 'visible' && visibleFrom === null) visibleFrom = performance.now();
    }
    function onVisibility() {
      if (document.visibilityState === 'visible') onShow();
      else onHide();
    }
    const timer = setInterval(() => { if (visibleFrom !== null) send(); }, TRACK_INTERVAL);
    document.addEventListener('click', capture, true);
    document.addEventListener('change', capture, true);
    document.addEventListener(ANALYTICS_ACTION, captureAction);
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('pagehide', onHide);
    window.addEventListener('pageshow', onShow);
    send();
    return () => {
      clearInterval(timer);
      document.removeEventListener('click', capture, true);
      document.removeEventListener('change', capture, true);
      document.removeEventListener(ANALYTICS_ACTION, captureAction);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('pagehide', onHide);
      window.removeEventListener('pageshow', onShow);
    };
  }, [choice]);

  useEffect(() => {
    if (choice !== 'essential' || !languagePreference || cookie(CONSENT) !== 'essential' || !cookie(VISITOR)) return;
    fetch(COUNT_URL, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      referrerPolicy: 'no-referrer', keepalive: true, body: JSON.stringify(languagePreference),
    }).catch(() => {});
  }, [choice, languagePreference]);

  return { choice, choose, noticeOpen: open || !choice, openCookies: () => setOpen(true), rememberLanguage };
}

export function CookieNotice({ choice, choose }) {
  const [selection, setSelection] = useState(choice || 'analytics');
  return <section className="panel cookie-notice" aria-labelledby="cookie-heading">
    <button type="button" className="cookie-close" aria-label="Dismiss and use required cookies only"
      onClick={() => choose('essential')}>×</button>
    <div>
      <h2 id="cookie-heading">Cookie preferences</h2>
      <p>To make the experience better</p>
      <a href="/privacy">Privacy policy</a>
    </div>
    <form className="cookie-actions" onSubmit={event => { event.preventDefault(); choose(selection); }}>
      <label className="filter">
        <span className="visually-hidden">Cookie level</span>
        <select value={selection} onChange={event => setSelection(event.target.value)}>
          <option value="analytics">All</option>
          <option value="essential">Required Only</option>
        </select>
      </label>
      <button type="submit" className="filter-jump">Allow</button>
    </form>
  </section>;
}

export function PrivacyPolicy({ openCookies }) {
  return <main className="workspace privacy-page">
    <a href="/">Back to Icarus</a>
    <h1>Privacy policy</h1>
    <section>
      <h2>Settings on this browser</h2>
      <p>Icarus remembers your cookie choice in a first-party cookie for up to 180 days. It also saves preferences such as your theme and language on this browser. Cookie choices apply to this browser and device.</p>
    </section>
    <section>
      <h2>Browser counts and optional analytics</h2>
      <p>Required Only keeps your theme and a random browser ID in a first-party cookie for up to 180 days. Icarus records the ID and date to count distinct browsers. Counts are estimates because a person may use several browsers or devices.</p>
      <p>If you select a language other than English, Required Only also saves that choice and your browser time zone. Returning to English clears those fields from the browser-count report.</p>
      <p>If you choose All, Icarus also stores a visit ID in the tab’s session storage to count visits and page loads.</p>
      <p>With All, Icarus also records browser language, time zone, a broad viewport size, the referring website when the browser provides it, counts for selected controls, and how long the tab is visible. The analytics database excludes IP addresses, full referrer URLs, search text, and button text.</p>
      <p>Analytics is stored by Icarus and used to measure how the site is used. Detailed records age out after 30 days as analytics runs. The lifetime visitor estimate uses aggregate statistics without retaining a permanent list of browser IDs.</p>
    </section>
    <section>
      <h2>Change your choice</h2>
      <p>Choose Required Only and select Allow to stop detailed analytics and remove the tab’s visit ID. Your theme and browser ID are kept. You can also clear Icarus site data in your browser. Earlier measurements age out of the reports.</p>
      <button type="button" className="theme-toggle" onClick={openCookies}>Cookie settings</button>
    </section>
    <section>
      <h2>Launch alerts</h2>
      <p>If you sign up for a launch alert, Icarus stores the email address you provide to send the launch announcement. Signing up is optional and independent of your analytics choice. A setting in the current tab keeps the signup prompt from repeating.</p>
    </section>
    <section>
      <h2>Public sources</h2>
      <p>Icarus displays public news reports and reactions with links to their sources. External sites apply their own privacy policies when you visit them.</p>
    </section>
  </main>;
}
