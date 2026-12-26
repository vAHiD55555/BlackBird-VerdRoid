/** demo-auth.js — منطق ورود ساده/گیت‌هاب برای صفحه دمو.
 *  این اسکریپت روی /demo و /dashboard اجرا می‌شود.
 */
(function () {
  'use strict';

  const gsiWrap = document.getElementById('gsiWrap');
  const gsiFallback = document.getElementById('gsiFallback');
  const altLogin = document.getElementById('altLogin');
  const btnSimple = document.getElementById('btnSimpleLogin');
  const btnGithub = document.getElementById('btnGithubLogin');
  const demoNote = document.getElementById('demoNote');

  // ─ نمایش پیام موقت ─
  function showNote(text, isError = false) {
    demoNote.textContent = text;
    demoNote.hidden = false;
    demoNote.style.color = isError ? '#ff6b6b' : '#88d66c';
    setTimeout(() => { demoNote.hidden = true; }, 5000);
  }

  // ─ بارگذاری Google Identity Services (اختیاری) ─
  function loadGSI() {
    const clientId = (document.querySelector('meta[name="google-client-id"]')?.content || '').trim();
    if (!clientId) {
      if (gsiFallback) gsiFallback.hidden = false;
      return;
    }
    // اگر اسکریپت GSI قبلاً لود شده باشد دوباره لود نکن
    if (window.google?.accounts?.id) {
      initGSI(clientId);
      return;
    }
    const script = document.createElement('script');
    script.src = 'https://accounts.google.com/gsi/client';
    script.async = true;
    script.defer = true;
    script.onload = () => initGSI(clientId);
    script.onerror = () => { if (gsiFallback) gsiFallback.hidden = false; };
    document.head.appendChild(script);
  }

  function initGSI(clientId) {
    if (!gsiWrap) return;
    google.accounts.id.initialize({
      client_id: clientId,
      callback: handleGoogleCredential,
      auto_select: false,
      cancel_on_tap_outside: true,
    });
    google.accounts.id.renderButton(gsiWrap, {
      theme: 'outline',
      size: 'large',
      type: 'standard',
      text: 'signin_with',
      shape: 'rectangular',
      logo_alignment: 'left',
      width: '100%',
    });
  }

  async function handleGoogleCredential(response) {
    if (!response.credential) return;
    showNote('در حال تأیید حساب گوگل…');
    try {
      const res = await fetch('/api/auth/google', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ credential: response.credential }),
      });
      const data = await res.json();
      if (data.ok) {
        window.location.href = data.redirect || '/dashboard';
      } else if (data.demo) {
        showNote(data.error || 'این حساب عضو سازمان نیست.', true);
      } else {
        showNote(data.error || 'ورود ناموفق بود.', true);
      }
    } catch (e) {
      showNote('خطای شبکه: ' + e.message, true);
    }
  }

  // ─ ورود ساده (یوزر/پسورد) ─
  async function doSimpleLogin() {
    const username = prompt('نام کاربری (ایمیل):');
    if (!username) return;
    const password = prompt('رمز عبور:');
    if (!password) return;
    showNote('در حال تأیید…');
    try {
      const res = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ username, password }),
      });
      const data = await res.json();
      if (data.ok) {
        window.location.href = data.redirect || '/dashboard';
      } else {
        showNote(data.error || 'ورود ناموفق بود.', true);
      }
    } catch (e) {
      showNote('خطای شبکه: ' + e.message, true);
    }
  }

  // ─ ورود با GitHub ─
  async function doGithubLogin() {
    showNote('هدایت به GitHub…');
    try {
      const res = await fetch('/api/auth/github', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({}),
      });
      const data = await res.json();
      if (data.ok && data.redirect_url) {
        window.location.href = data.redirect_url;
      } else {
        showNote(data.error || 'ورود GitHub فعال نیست.', true);
      }
    } catch (e) {
      showNote('خطای شبکه: ' + e.message, true);
    }
  }

  // ─ Event listeners ─
  if (btnSimple) btnSimple.addEventListener('click', doSimpleLogin);
  if (btnGithub) btnGithub.addEventListener('click', doGithubLogin);

  // ─ در صورت وجود توکن در URL (GitHub callback) ─
  (async function checkUrlToken() {
    const params = new URLSearchParams(window.location.search);
    const token = params.get('token');
    const error = params.get('error');
    if (error) {
      showNote('ورود GitHub ناموفق: ' + error, true);
      history.replaceState({}, '', '/demo');
      return;
    }
    if (token) {
      showNote('در حال تأیید نشست…');
      try {
        const res = await fetch('/api/auth/token', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify({ token }),
        });
        const data = await res.json();
        if (data.ok) {
          window.location.href = data.redirect || '/dashboard';
        } else {
          showNote(data.error || 'نشست نامعتبر.', true);
        }
      } catch (e) {
        showNote('خطای شبکه: ' + e.message, true);
      }
      history.replaceState({}, '', '/demo');
    }
  })();

  // ─ نمایش ورود GitHub/ساده بر اساس وضعیت سرور ─
  (async function loadAuthMethods() {
    try {
      const res = await fetch('/api/public/status', { cache: 'no-store', headers: { 'Accept': 'application/json' } });
      const data = await res.json();
      const methods = (data && data.auth_methods) || {};
      if (btnGithub) btnGithub.hidden = !methods.github_enabled;
      if (btnSimple) btnSimple.hidden = !methods.simple_auth_enabled;
      if (altLogin && (methods.github_enabled || methods.simple_auth_enabled)) {
        altLogin.hidden = false;
      }
    } catch (e) { /* ignore */ }
  })();

  // ─ بارگذاری GSI ─
  loadGSI();

  // نمایش گزینه‌های جایگزین اگر GSI لود نشد
  setTimeout(() => {
    if (gsiWrap && gsiWrap.children.length === 0 && altLogin) {
      altLogin.hidden = false;
    }
  }, 1500);
})();