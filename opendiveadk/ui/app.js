// UI controller for the ADK bot. Python pushes messages via
// window.adkBot.receive(msg); user actions call window.pywebview.api.*.
// Open index.html?demo=1 in a normal browser to preview every state.
(function () {
  'use strict';

  const STATES = ['idle', 'connecting', 'listening', 'thinking', 'acting',
                  'speaking', 'confirming', 'error'];
  const DEFAULT_CAPTIONS = {
    idle: 'Tap to start',
    connecting: 'Connecting…',
    listening: 'Listening…',
    thinking: 'Thinking…',
    acting: 'Working on it…',
    speaking: 'Speaking…',
    confirming: 'Needs your OK',
    error: 'Something went wrong',
  };

  const body = document.body;
  const botButton = document.getElementById('bot');
  const caption = document.getElementById('caption');
  const confirmCard = document.getElementById('confirm');
  const confirmTitle = document.getElementById('confirm-title');
  const confirmDetail = document.getElementById('confirm-detail');

  let state = 'idle';
  let stopping = false;
  let pendingConfirmId = null;
  let levelTarget = 0;
  let levelShown = 0;

  function api() {
    return window.pywebview && window.pywebview.api;
  }

  // Calls a Python method; shows a visible error instead of failing silently.
  function callPython(name, ...args) {
    const bridge = api();
    if (!bridge || typeof bridge[name] !== 'function') {
      setState('error', 'Still starting up, try again in a second');
      console.error('pywebview api method missing:', name, bridge);
      return;
    }
    Promise.resolve(bridge[name](...args)).catch((err) => {
      setState('error', 'Error: ' + (err && err.message ? err.message : err));
      console.error('pywebview api call failed:', name, err);
    });
  }

  function setState(next, detail) {
    if (!STATES.includes(next)) return;
    STATES.forEach((s) => body.classList.remove('state-' + s));
    body.classList.add('state-' + next);
    state = next;
    // textContent only: never interpret model or tool text as HTML.
    caption.textContent = detail || DEFAULT_CAPTIONS[next];
    // The caption is hidden in the compact window: show it as a tooltip.
    botButton.title = caption.textContent;
    if (next === 'idle') {
      levelTarget = 0;
    }
  }

  // Transcripts are not shown; the bot and its caption carry the state.
  function showTranscript() {}

  function showConfirm(msg) {
    pendingConfirmId = msg.id;
    confirmTitle.textContent = msg.title;
    confirmDetail.textContent = msg.detail;
    confirmCard.classList.remove('hidden');
    updateWindowSize();
  }

  function hideConfirm(id) {
    if (id && id !== pendingConfirmId) return;
    pendingConfirmId = null;
    confirmCard.classList.add('hidden');
    updateWindowSize();
  }

  function answerConfirm(approved) {
    if (!pendingConfirmId) return;
    const id = pendingConfirmId;
    hideConfirm(id);
    callPython('confirm', id, approved);
  }

  function receive(msg) {
    switch (msg.type) {
      case 'state':
        if (stopping && msg.state !== 'idle' && msg.state !== 'error') break;
        if (msg.state === 'idle' || msg.state === 'error') stopping = false;
        setState(msg.state, msg.detail);
        if (msg.state === 'idle') hideConfirm();
        break;
      case 'transcript':
        showTranscript(msg.role, msg.text);
        break;
      case 'level':
        if ((msg.source === 'mic' && state === 'listening') ||
            (msg.source === 'speaker' && state === 'speaking')) {
          levelTarget = msg.value;
        }
        break;
      case 'confirm':
        showConfirm(msg);
        break;
      case 'confirm_done':
        hideConfirm(msg.id);
        break;
      case 'preferences':
        renderPreferences(msg);
        break;
      case 'need_api_key':
        askForKey();
        break;
      case 'error':
        caption.textContent = msg.message;
        break;
      default:
        break;
    }
  }

  // Smooth the audio level so the halo and mouth do not jitter.
  function animateLevel() {
    levelShown += (levelTarget - levelShown) * 0.35;
    levelTarget *= 0.92;
    body.style.setProperty('--level', levelShown.toFixed(3));
    requestAnimationFrame(animateLevel);
  }

  function toggleSession() {
    const active = state !== 'idle' && state !== 'error';
    if (active) {
      // Go to sleep immediately; ignore late events until Python confirms.
      stopping = true;
      setState('idle', 'Stopping…');
      callPython('stop_session');
    } else {
      stopping = false;
      setState('connecting');
      callPython('start_session');
    }
  }

  document.getElementById('bot').addEventListener('click', toggleSession);
  document.getElementById('allow').addEventListener('click', () => answerConfirm(true));
  document.getElementById('deny').addEventListener('click', () => answerConfirm(false));
  document.getElementById('quit').addEventListener('click', () => {
    callPython('quit');
  });
  document.getElementById('menu-quit').addEventListener('click', () => {
    callPython('quit');
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !menu.classList.contains('hidden')) {
      toggleMenu(false);
    } else if (e.key === 'Escape' && state !== 'idle') {
      toggleSession();
    }
  });

  // ---------- Settings menu ----------
  const menu = document.getElementById('menu');
  const voiceSelect = document.getElementById('voice-model');
  const voiceNameSelect = document.getElementById('voice-name');
  const screenSelect = document.getElementById('screen-model');
  const inputSelect = document.getElementById('input-device');
  const outputSelect = document.getElementById('output-device');

  function fillSelect(select, options, current, labelFor) {
    select.replaceChildren();
    (options || [current]).forEach((name) => {
      const option = document.createElement('option');
      option.value = name;
      option.textContent = labelFor ? labelFor(name) : name;  // textContent: never HTML.
      option.selected = name === current;
      select.appendChild(option);
    });
  }

  const keyInput = document.getElementById('api-key');
  const keyHint = document.getElementById('api-key-hint');
  const KEY_HINTS = {
    env: 'Using GOOGLE_API_KEY from the environment. Paste a key to replace it.',
    keychain: 'Saved in your system keychain. Paste a key to replace it.',
    file: 'Saved in a private file in your home folder. Paste a key to replace it.',
    '': 'Free at aistudio.google.com/apikey. Saved in your system keychain.',
  };
  let hasKey = true;

  function setKeyHint(text, kind) {
    keyHint.textContent = text;
    keyHint.classList.toggle('key-ok', kind === 'ok');
    keyHint.classList.toggle('key-error', kind === 'error');
  }

  function renderPreferences(prefs) {
    fillSelect(voiceSelect, prefs.voice_models, prefs.voice_model);
    if (voiceNameSelect && prefs.voice_name !== undefined) {
      fillSelect(voiceNameSelect, prefs.voice_names, prefs.voice_name);
    }
    fillSelect(screenSelect, prefs.screen_models, prefs.screen_model);
    if (inputSelect && prefs.input_device !== undefined) {
      fillSelect(
          inputSelect,
          prefs.input_devices,
          prefs.input_device,
          (name) => (name === 'default' ? 'System default' : name),
      );
    }
    if (outputSelect && prefs.output_device !== undefined) {
      fillSelect(
          outputSelect,
          prefs.output_devices,
          prefs.output_device,
          (name) => (name === 'default' ? 'System default' : name),
      );
    }
    if (prefs.has_api_key !== undefined) {
      hasKey = Boolean(prefs.has_api_key);
      keyInput.placeholder = hasKey ? '••••••••  (saved)' : 'Paste your key';
      menu.classList.toggle('needs-key', !hasKey);
      if (!keyHint.classList.contains('key-ok')) {
        setKeyHint(KEY_HINTS[prefs.api_key_source || ''] || KEY_HINTS[''], '');
      }
    }
  }

  // First run: open the menu at the key field.
  function askForKey() {
    toggleMenu(true);
    menu.classList.add('needs-key');
    setKeyHint('Paste a Gemini API key to start. ' + KEY_HINTS[''], '');
    setTimeout(() => keyInput.focus(), 50);
  }

  function saveKey() {
    const key = keyInput.value.trim();
    if (!key) { keyInput.focus(); return; }
    const bridge = api();
    if (!bridge || typeof bridge.set_api_key !== 'function') return;
    Promise.resolve(bridge.set_api_key(key)).then((result) => {
      if (result && result.ok) {
        keyInput.value = '';
        hasKey = true;
        menu.classList.remove('needs-key');
        setKeyHint(result.stored_in === 'keychain' ?
            'Saved in your system keychain.' :
            'Saved in a private file in your home folder.', 'ok');
      } else {
        setKeyHint((result && result.error) || 'Could not save the key.', 'error');
      }
    }).catch((err) => setKeyHint(String(err), 'error'));
  }

  // The window holds only the bot; it grows while the menu or an approval
  // card is open, then shrinks back.
  let expanded = false;
  function updateWindowSize() {
    const want = !menu.classList.contains('hidden') ||
        !confirmCard.classList.contains('hidden');
    if (want === expanded) return;
    expanded = want;
    body.classList.toggle('expanded', want);
    const bridge = api();
    if (bridge && typeof bridge.set_expanded === 'function') {
      Promise.resolve(bridge.set_expanded(want))
          .catch((err) => console.error('set_expanded failed', err));
    }
  }

  function loadPreferences() {
    const bridge = api();
    if (!bridge || typeof bridge.get_preferences !== 'function') return;
    Promise.resolve(bridge.get_preferences()).then(renderPreferences)
        .catch((err) => console.error('get_preferences failed', err));
  }

  function toggleMenu(show) {
    const open = show === undefined ? menu.classList.contains('hidden') : show;
    menu.classList.toggle('hidden', !open);
    // The window can only be dragged by the bot, and not while the menu is
    // open (pywebview reads the drag-region class on every mouse press).
    document.querySelectorAll('.drag-handle').forEach((el) => {
      el.classList.toggle('pywebview-drag-region', !open);
    });
    body.classList.toggle('menu-open', open);
    updateWindowSize();
    if (open) loadPreferences();
  }

  document.getElementById('menu-button').addEventListener('click', (e) => {
    e.stopPropagation();
    toggleMenu();
  });
  // Right-click anywhere on the bot window opens the menu.
  document.addEventListener('contextmenu', (e) => {
    e.preventDefault();
    toggleMenu(true);
  });
  document.addEventListener('click', (e) => {
    if (!menu.contains(e.target)) toggleMenu(false);
  });
  menu.addEventListener('click', (e) => e.stopPropagation());
  document.getElementById('menu-close').addEventListener('click', () => toggleMenu(false));
  document.getElementById('menu-done').addEventListener('click', () => toggleMenu(false));
  screenSelect.addEventListener('change', () => {
    callPython('set_preference', 'screen_model', screenSelect.value);
  });
  voiceSelect.addEventListener('change', () => {
    callPython('set_preference', 'voice_model', voiceSelect.value);
  });
  if (voiceNameSelect) {
    voiceNameSelect.addEventListener('change', () => {
      callPython('set_preference', 'voice_name', voiceNameSelect.value);
    });
  }
  if (inputSelect) {
    inputSelect.addEventListener('change', () => {
      callPython('set_preference', 'input_device', inputSelect.value);
    });
  }
  if (outputSelect) {
    outputSelect.addEventListener('change', () => {
      callPython('set_preference', 'output_device', outputSelect.value);
    });
  }
  document.getElementById('api-key-save').addEventListener('click', saveKey);
  keyInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); saveKey(); }
  });
  window.addEventListener('pywebviewready', () => {
    const bridge = api();
    if (!bridge || typeof bridge.get_preferences !== 'function') return;
    Promise.resolve(bridge.get_preferences()).then((prefs) => {
      renderPreferences(prefs);
      if (!prefs.has_api_key) askForKey();
    }).catch((err) => console.error('get_preferences failed', err));
  });

  window.adkBot = { receive: receive };
  setState('idle');
  requestAnimationFrame(animateLevel);

  // ---------- Demo mode (browser preview, no Python) ----------
  const params = new URLSearchParams(window.location.search);
  if (params.get('static')) body.classList.add('static');
  if (params.get('menu')) {
    renderPreferences({
      voice_model: 'gemini-3.8-live',
      screen_model: 'gemini-3.5-flash-lite',
      screen_models: ['gemini-3.8-flash', 'gemini-3.5-flash-lite'],
      voice_models: ['gemini-4-live', 'gemini-3.8-live'],
      voice_name: 'Puck',
      voice_names: ['Puck', 'Aoede', 'Charon', 'Fenrir', 'Kore'],
      input_device: 'default',
      input_devices: ['default', 'Headset (Wireless Earphones)'],
      output_device: 'default',
      output_devices: ['default', 'Speakers (Razer Leviathan V2)'],
    });
  }
  if (params.get('menu')) toggleMenu(true);
  const fixed = params.get('state');
  if (fixed) {
    setState(fixed, params.get('detail') || undefined);
    if (fixed === 'listening' || fixed === 'speaking') {
      setInterval(() => { levelTarget = 0.4 + Math.random() * 0.6; }, 90);
    }
    if (params.get('user')) showTranscript('user', params.get('user'));
    if (params.get('bot')) showTranscript('bot', params.get('bot'));
    if (fixed === 'confirming') {
      showConfirm({id: 'demo', title: 'Send iMessage',
                   detail: 'To: +1 555 0100\n\nRunning 5 min late!'});
    }
  } else if (params.get('demo')) {
    const script = [
      ['state', {state: 'connecting'}],
      ['state', {state: 'listening'}],
      ['transcript', {role: 'user', text: 'Add lunch with Sam tomorrow at noon'}],
      ['state', {state: 'thinking'}],
      ['state', {state: 'acting', detail: 'Adding "Lunch with Sam" to Calendar'}],
      ['state', {state: 'speaking'}],
      ['transcript', {role: 'bot', text: 'Done. Lunch with Sam is on your calendar for noon tomorrow.'}],
      ['state', {state: 'confirming', detail: 'Send iMessage'}],
      ['confirm', {id: 'demo', title: 'Send iMessage', detail: 'To: Sam\n\nSee you at noon!'}],
      ['confirm_done', {id: 'demo'}],
      ['state', {state: 'idle'}],
    ];
    let i = 0;
    setInterval(() => {
      if (state === 'listening' || state === 'speaking') {
        levelTarget = 0.3 + Math.random() * 0.7;
      }
    }, 90);
    setInterval(() => {
      const [type, msg] = script[i % script.length];
      receive(Object.assign({type: type}, msg));
      i += 1;
    }, 1800);
  }
})();
