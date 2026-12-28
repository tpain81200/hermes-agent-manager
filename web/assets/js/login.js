// Sign-in page, and the very first step: choosing the password with the one-time setup code from the server.
const $ = (id) => document.getElementById(id);
try { const t = JSON.parse(localStorage.getItem('ham.theme')); if (t === 'light') document.documentElement.dataset.theme = t; } catch { /* default theme */ }

let setup = false;
const linkCode = new URLSearchParams(location.hash.slice(1)).get('setup') || '';
if (linkCode) history.replaceState(null, '', '/login'); // keep the code out of the address bar and the history

async function check() {
  let s;
  try { s = await (await fetch('/api/login', { credentials: 'same-origin' })).json(); }
  catch { $('note').textContent = 'Can’t reach the server. Trying again…'; setTimeout(check, 4000); return; }
  if (s.signed_in) { location.replace('/'); return; }
  setup = s.setup_needed;
  $('name').textContent = document.title = s.name || 'Hermes';
  $('note').textContent = !setup ? 'Sign in to continue.'
    : linkCode ? 'Welcome. Choose a password (at least 10 characters). Anyone who has it can control your agents.'
      : 'Welcome. To choose the password, run ./ham setup-link in the app’s folder on the server and open the link, or type the code from it here.';
  $('label').textContent = setup ? 'New password' : 'Password';
  $('password').autocomplete = setup ? 'new-password' : 'current-password';
  $('go').textContent = setup ? 'Save and continue' : 'Sign in';
  $('field').hidden = $('go').hidden = false;
  $('again-field').hidden = !setup; $('code-field').hidden = !setup || !!linkCode;
  (setup && !linkCode ? $('code') : $('password')).focus();
}

$('form').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('error').textContent = '';
  if (setup && $('password').value !== $('again').value) { $('error').textContent = 'Those two are different.'; return; }
  $('go').disabled = true;
  const typed = $('code').value.trim();
  const body = setup ? { code: linkCode || typed.split('setup=').pop(), password: $('password').value } : { password: $('password').value };
  try {
    const res = await fetch(setup ? '/api/setup' : '/api/login', { method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-HAM-Request': '1' }, body: JSON.stringify(body) });
    const out = await res.json().catch(() => ({}));
    if (res.ok) { location.replace(setup ? '/#/settings' : '/'); return; }
    $('error').textContent = out.error || 'Could not sign in.';
  } catch { $('error').textContent = 'Can’t reach the server.'; }
  if (!setup) $('password').value = '';
  $('password').focus(); $('go').disabled = false;
});
check();
