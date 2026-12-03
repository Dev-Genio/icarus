import React, { useEffect, useState } from 'react';
import Icon from './icons';
import { useLanguage } from './language';

const PROMPT_DELAY_MS = 7_000;
const PROMPT_SEEN = 'icarus_launch_prompt_seen';

function hasSeenPrompt() {
  try { return sessionStorage.getItem(PROMPT_SEEN) === '1'; } catch { return false; }
}

function rememberPrompt() {
  try { sessionStorage.setItem(PROMPT_SEEN, '1'); } catch { /* The popup still works without session storage. */ }
}

export default function LaunchAlert({ dialog, blocked }) {
  const { t } = useLanguage();
  const [ready, setReady] = useState(false);
  const [state, setState] = useState('idle');

  useEffect(() => {
    if (hasSeenPrompt()) return undefined;
    const timer = setTimeout(() => setReady(true), PROMPT_DELAY_MS);
    return () => clearTimeout(timer);
  }, []);

  useEffect(() => {
    if (!ready || blocked || hasSeenPrompt()) return undefined;
    function openWhenClear(event) {
      if (event?.target === dialog.current || document.querySelector('dialog[open]')) return;
      dialog.current.showModal();
      rememberPrompt();
      setReady(false);
    }
    document.addEventListener('close', openWhenClear, true);
    openWhenClear();
    return () => document.removeEventListener('close', openWhenClear, true);
  }, [ready, blocked, dialog]);

  async function signup(event) {
    event.preventDefault();
    if (state === 'saving') return;
    const email = new FormData(event.currentTarget).get('email');
    setState('saving');
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 12_000);
    try {
      const response = await fetch('/api/launch-alerts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email }),
        signal: controller.signal,
      });
      setState(response.ok ? 'saved' : response.status === 400 ? 'invalid' : 'error');
    } catch {
      setState('error');
    } finally {
      clearTimeout(timeout);
    }
  }

  return <dialog ref={dialog} className="panel launch-alert" aria-labelledby="launch-alert-heading"
    aria-describedby="launch-alert-description" onClose={() => { rememberPrompt(); setReady(false); }}>
    <button type="button" className="launch-alert-close icon-button" aria-label={t('Close launch alert')}
      onClick={() => dialog.current.close()} autoFocus><Icon name="close" size={18}/></button>
    <div className="launch-alert-mark"><Icon name="olympusFlame" size={26}/></div>
    <h2 id="launch-alert-heading">{t(state === 'saved' ? 'You’re on the list' : 'Get notified when Icarus launches')}</h2>
    <p id="launch-alert-description" role={state === 'saved' ? 'status' : undefined}>
      {t(state === 'saved' ? 'We’ll email you when Icarus goes live.' : 'Leave your email for a launch announcement.')}
    </p>
    {state === 'saved'
      ? <button type="button" className="launch-alert-submit" onClick={() => dialog.current.close()}>{t('Done')}</button>
      : <form onSubmit={signup}>
        <label htmlFor="launch-email">{t('Email address')}</label>
        <input id="launch-email" name="email" type="email" autoComplete="email" maxLength={254}
          placeholder="you@example.com" required/>
        {(state === 'invalid' || state === 'error') && <p role="alert" className="launch-alert-error">
          {t(state === 'invalid' ? 'Enter a valid email address.' : 'Signup failed. Please try again.')}
        </p>}
        <button type="submit" className="launch-alert-submit" disabled={state === 'saving'}>
          {t(state === 'saving' ? 'Saving…' : 'Notify me')}
        </button>
      </form>}
  </dialog>;
}
