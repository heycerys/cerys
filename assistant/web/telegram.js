'use strict';
// Her Telegram, in Settings (server/telegram.py): set the bot up, pair their account, switch it on and off. The token goes one way:
// it is typed in here and never comes back. Uses $, api and confirmTap from app.js.
const Telegram = (() => {
  let now = null, link = '', timer = null;

  const STATE = {
    no_bot: () => 'Not set up. Nothing talks to Telegram.',
    off: (s) => `Switched off. Her bot is @${s.bot}.`,
    unpaired: (s) => `@${s.bot} is ready. Pair your account, so that she listens to you and to nobody else.`,
    pairing: (s) => `@${s.bot} is waiting for you to press Start.`,
    connecting: (s) => `Connecting as @${s.bot}…`,
    connected: (s) => `Connected as @${s.bot}, for your account only.`,
    error: (s) => `@${s.bot}: ${s.error}.`,
  };

  function say(text, bad = false) {
    $('#tgMsg').textContent = text;
    $('#tgMsg').classList.toggle('error', bad);
  }

  function draw(s) {
    now = s;
    $('#tgStatus').textContent = (STATE[s.state] || (() => s.state))(s)
      + (s.strangers ? ` ${s.strangers} message${s.strangers === 1 ? '' : 's'} from other people ignored.` : '');
    $('#tgSetup').hidden = !!s.bot;
    $('#tgReady').hidden = !s.bot;
    $('#tgOn').checked = s.enabled;
    $('#tgNotices').checked = s.notices;
    $('#tgNotices').closest('.row').hidden = !s.paired;
    $('#tgPair').hidden = s.paired;
    $('#tgUnpair').hidden = !s.paired;
    $('#tgTest').hidden = !s.paired || !s.enabled;
    link = s.state === 'pairing' && typeof s.link === 'string' && /^https:\/\/t\.me\/[A-Za-z0-9_/?=&-]+$/.test(s.link) ? s.link : '';
    $('#tgLink').hidden = !link;
    $('#tgOpen').href = link || 'https://t.me/';
    clearTimeout(timer);
    if ((link || s.state === 'connecting') && !$('#settings').hidden && !document.hidden) timer = setTimeout(load, 2500);
  }

  async function call(method, path = '', json) {
    return (await api(`/api/telegram${path}`, { method, ...(json ? { json } : {}) })).json();
  }

  async function load() {
    try { draw(await call('GET')); } catch { $('#tgStatus').textContent = "Can't tell right now."; }
  }

  // One thing at a time; what went wrong is said under the buttons.
  function act(button, work) {
    return async () => {
      button.disabled = true;
      say('');
      try { await work(); } catch (e) { say(e.message[0].toUpperCase() + e.message.slice(1), true); await load(); }
      button.disabled = false;
    };
  }

  const on = (id, work) => $(id).addEventListener('click', act($(id), work));
  on('#tgSave', async () => {
    const token = $('#tgToken').value.trim();
    if (!token) { say('Paste the token from BotFather first.', true); return; }
    say('Asking Telegram…');
    try { draw(await call('PUT', '/bot', { token })); } finally { $('#tgToken').value = ''; }
    say('That works. Now pair your account.');
  });
  on('#tgPair', async () => {
    const s = await call('POST', '/pair');
    draw(s);
  });
  on('#tgTest', async () => { await call('POST', '/test'); say('Sent. Look at Telegram.'); });
  for (const [id, key] of [['#tgOn', 'enabled'], ['#tgNotices', 'notices']]) {
    $(id).addEventListener('change', act($(id), async () => draw(await call('PUT', '', { [key]: $(id).checked }))));
  }
  confirmTap($('#tgUnpair'), 'Sure?', act($('#tgUnpair'), async () => { draw(await call('DELETE', '/pair')); say('Unpaired. She no longer answers there.'); }));
  confirmTap($('#tgRemove'), 'Sure?', act($('#tgRemove'), async () => {
    draw(await call('DELETE', '/bot'));
    say('Removed here. To end the token for good, send /revoke to @BotFather. What was written stays in Telegram until you delete that chat.');
  }));

  document.addEventListener('cerys-view', (e) => { if (e.detail === 'settings') { say(''); load(); } else clearTimeout(timer); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && now && !$('#settings').hidden) load(); });
  return { load };
})();
