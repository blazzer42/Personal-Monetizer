/* Phone app: screens and taps. The rules (sync, sorting, wording) live in core.js. */
(function () {
  'use strict';
  const C = window.Core, V = window.Vault;
  const { esc } = C;
  const $ = id => document.getElementById(id);

  /* ---------- Storage ---------- */
  const store = {
    get(k, fallback) { try { const v = localStorage.getItem(k); return v == null ? fallback : JSON.parse(v); } catch (e) { return fallback; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode or full */ } },
    text(k) { try { return localStorage.getItem(k) || ''; } catch (e) { return ''; } },
    setText(k, v) { try { if (v) localStorage.setItem(k, v); else localStorage.removeItem(k); } catch (e) { /* same */ } },
    drop(k) { try { localStorage.removeItem(k); } catch (e) { /* same */ } },
  };
  // Keys shared with the previous version, so the token and settings carry over.
  const K = { token: 'pm_github_pat', account: 'pm_active_account_id', theme: 'pm_ui_theme', idea: 'pm_idea_draft',
    ops: 'pm_ops', failed: 'pm_failed', before: 'pm_before_rewrite', replies: 'pm_replies_sent', seen: 'pm_seen', stash: 'pm_stash' };

  let server = null;        // last state.json
  let loadError = false;
  let runs = [];            // latest workflow runs
  let ops = store.get(K.ops, []);
  let failed = store.get(K.failed, []);
  let authError = '';       // why GitHub refuses the token
  let account = store.text(K.account) || 'market_signal_lab';
  const ui = { tab: 'publish', draft: null, seq: [], open: new Set(), scroll: {}, publish: null };
  let vault = null;         // { id, key } once the code has been typed, null while the site is not encrypted
  let locked = null;        // the encrypted state waiting for the code
  const files = {};         // idea id -> File | 'loading' | null, ready before the tap because sharing needs it at once

  const token = () => store.text(K.token).trim();
  const saveOps = () => store.set(K.ops, ops);
  const now = () => Date.now();

  /* ---------- State shown on screen = server state + actions still on their way ---------- */
  function raw() {
    if (!server) return null;
    return (server.accounts_state && server.accounts_state[account]) || server;
  }
  function shown() {
    const s = raw();
    return s && C.applyOps({ ideas: s.ideas || [], config: s.config || {} }, ops, account);
  }
  const find = id => { const s = shown(); return s && s.ideas.find(i => i.idea_id === id); };
  const builtAt = () => (server && (server.built_at || (raw() || {}).updated_at)) || '';
  const runtime = () => (raw() || {}).runtime || {};
  const MAIN = 'market_signal_lab';
  const accounts = () => (server && server.accounts) || [];
  const profile = () => accounts().find(a => a.account_id === account) || {};
  const label = a => a.handle || a.name || '';
  const dot = a => `<i class="dot" style="background:${esc(a.accent_color || 'currentColor')}"></i>`;
  const chartUrl = i => i.media_url ? `${i.media_url}?v=${encodeURIComponent(i.media_version || i.draft.created_at || '')}` : null;

  /* ---------- Charts: decrypted when they come near the screen ---------- */
  const BLANK = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='1080' height='1350'/%3E";
  const charts = {};        // url -> blob: address
  const chartJobs = {};
  const isSealed = url => url.startsWith('./f/');
  const shownSrc = url => isSealed(url) ? charts[url] || BLANK : url;
  const img = (url, attrs) => `<img src="${esc(shownSrc(url))}" ${isSealed(url) ? `data-chart="${esc(url)}"` : ''} ${attrs}>`;
  async function chartBlob(url) {
    const res = await fetch(url, { signal: AbortSignal.timeout ? AbortSignal.timeout(20000) : undefined });
    if (!res.ok) throw new Error('image');
    if (!isSealed(url)) return res.blob();
    const label = url.slice(2).split('?')[0];
    return new Blob([await V.decrypt(vault.key, new Uint8Array(await res.arrayBuffer()), label)], { type: 'image/png' });
  }
  function loadChart(url) {
    if (charts[url] || !vault) return Promise.resolve();
    return chartJobs[url] = chartJobs[url] || chartBlob(url).then(blob => {
      if (!vault) return;
      charts[url] = URL.createObjectURL(blob);
      document.querySelectorAll('img[data-chart]').forEach(el => { if (el.dataset.chart === url) el.src = charts[url]; });
      // Same picture, already on screen: no need to redraw the page for it.
      if (server) drawn.view = viewHtml(ui.draft && find(ui.draft));
    }).catch(() => {}).finally(() => { delete chartJobs[url]; });
  }
  const nearby = new IntersectionObserver(entries => entries.forEach(e => {
    if (e.isIntersecting) { nearby.unobserve(e.target); loadChart(e.target.dataset.chart); }
  }), { rootMargin: '400px' });
  const watchCharts = root => root.querySelectorAll('img[data-chart]').forEach(el => { if (!charts[el.dataset.chart]) nearby.observe(el); });

  /* ---------- GitHub ---------- */
  function gh(path, options) {
    return fetch(`https://api.github.com/repos/${runtime().repo_slug || 'blazzer42/personal-monetizer'}/actions/${path}`, {
      ...options, headers: { Accept: 'application/vnd.github+json', Authorization: `Bearer ${token()}`, ...(options && options.headers) },
    });
  }
  const workflow = () => `workflows/${runtime().workflow_file || 'pipeline.yml'}`;

  let sending = false, sendTimer = null;
  function sendSoon(delay) { clearTimeout(sendTimer); sendTimer = setTimeout(() => { sendTimer = null; send(); }, delay); }

  async function send(leaving) {
    if (sending || !token() || authError || !server || !navigator.onLine) return;
    clearTimeout(sendTimer); sendTimer = null;
    sending = true;
    try {
      for (let d = C.nextDispatch(ops); d; d = C.nextDispatch(ops)) {
        const rid = C.newId();
        const mark = patch => { ops = ops.map(o => d.ids.includes(o.id) ? { ...o, ...patch } : o); saveOps(); };
        // Saved before the request: if the app is closed mid-way, the run is found again by its id.
        mark({ state: 'sending', rid, sentAt: now() });
        let res;
        try {
          // GitHub shows the inputs of a run in its public log.
          if (vault && d.inputs.payload) d.inputs.payload = 'enc:' + await V.encrypt(vault.key, d.inputs.payload, 'payload');
          res = await gh(`${workflow()}/dispatches`, {
            method: 'POST', keepalive: !!leaving, body: JSON.stringify({ ref: 'main', inputs: { ...d.inputs, request_id: rid } }),
          });
        } catch (e) { break; } // unknown outcome: reconcile() looks for the run, then retries
        if (res.ok) { mark({ state: 'sent' }); continue; }
        if (res.status === 401 || res.status === 403 || res.status === 404) {
          mark({ state: 'waiting', rid: null });
          authError = res.status === 401 ? 'Ton token GitHub a expiré.' : 'Ton token GitHub n’a pas le droit « Actions : lecture et écriture » sur ce dépôt.';
          break;
        }
        if (res.status >= 500 || res.status === 429) { mark({ state: 'waiting', rid: null }); break; }
        fail(ops.filter(o => d.ids.includes(o.id)).map(o => ({ ...o, why: 'refused' })));
        ops = ops.filter(o => !d.ids.includes(o.id)); saveOps();
      }
    } finally { sending = false; }
    render();
    schedule(3000);
  }

  function fail(list) {
    if (!list.length) return;
    // One line per run, however many quick actions it carried.
    const byRun = new Map();
    for (const op of list) { const k = op.rid || op.id; byRun.set(k, [...(byRun.get(k) || []), op]); }
    failed = [...failed, ...[...byRun.values()].map(group => ({ id: C.newId(), ops: group }))].slice(-3);
    store.set(K.failed, failed);
  }

  /* ---------- Refresh ---------- */
  let timer = null, lastState = 0, refreshing = false;
  function schedule(delay) { clearTimeout(timer); if (!document.hidden) timer = setTimeout(refresh, delay); }

  async function loadState() {
    const sealed = await fetch(`./state.enc?t=${now()}`, { cache: 'no-store' }).catch(() => null);
    if (sealed && sealed.ok) {
      const buffer = await sealed.arrayBuffer(), id = V.readHeader(buffer).id;
      if (!vault) vault = await V.load();
      // Another code since last time: the key of this device no longer opens anything.
      if (!vault || vault.id !== id) { vault = null; server = null; locked = buffer; return; }
      server = await V.openState(vault.key, buffer);
      locked = null;
    } else {
      const res = await fetch(`./state.json?t=${now()}`, { cache: 'no-store' });
      if (!res.ok) throw new Error(`state ${res.status}`);
      server = await res.json();
    }
    lastState = now();
    if (server.accounts_state && !server.accounts_state[account]) account = server.account_id || Object.keys(server.accounts_state)[0];
  }

  const waitingForBuild = () => ops.some(o => { const r = C.runFor(runs, o.rid); return r && !C.runActive(r); })
    || (C.activity(ops, runs, builtAt(), now()) || {}).phase === 'online';

  /* ---------- Code ---------- */
  async function unlock(code) {
    const buffer = locked, header = V.readHeader(buffer);
    const key = await V.derive(code, header);
    server = await V.openState(key, buffer); // throws when the code is wrong
    vault = { id: header.id, key };
    locked = null;
    await V.save(vault);
    const stash = store.get(K.stash, null);
    if (stash && stash.id === header.id) {
      const kept = JSON.parse(await V.decryptText(key, stash.data, 'stash'));
      Object.entries(kept).forEach(([k, v]) => store.setText(k, v));
      ops = store.get(K.ops, []); failed = store.get(K.failed, []);
      account = store.text(K.account) || account;
    }
    store.drop(K.stash);
  }
  // The token and the texts not sent yet stay on the phone, but encrypted.
  async function lock() {
    const kept = {};
    for (const k of Object.values(K)) if (k !== K.theme && k !== K.stash && store.text(k)) kept[k] = store.text(k);
    store.set(K.stash, { id: vault.id, data: await V.encrypt(vault.key, JSON.stringify(kept), 'stash') });
    Object.keys(kept).forEach(k => store.drop(k));
    await V.forget();
    location.replace(location.pathname);
  }

  async function refresh(full) {
    if (refreshing) return;
    refreshing = true;
    const known = server && accounts().map(a => a.account_id), shownAccount = account;
    const before = server && new Set((raw().ideas || []).filter(i => i.draft).map(i => i.idea_id));
    try {
      if (token()) {
        const res = await gh(`${workflow()}/runs?per_page=30`).catch(() => null);
        if (res && res.ok) runs = (await res.json()).workflow_runs || [];
        else if (res && res.status === 401) authError = 'Ton token GitHub a expiré.';
      }
      if (full === true || !server || waitingForBuild() || now() - lastState > 60000) {
        try { await loadState(); loadError = false; } catch (e) { loadError = !server && !locked; }
      }
      if (server) {
        migrateOnce();
        if (token() && !authError) {
          const result = C.reconcile(ops, runs, builtAt(), now());
          ops = result.ops; saveOps();
          fail(result.failed);
        }
        const created = known && accounts().find(a => !known.includes(a.account_id));
        if (created) toast(`${label(created)} est prêt`, 'Ouvrir', () => switchTo(created.account_id));
        if (before && shownAccount === account) {
          const fresh = (raw().ideas || []).filter(i => i.draft && !before.has(i.idea_id)).length;
          if (fresh) toast(fresh > 1 ? `${fresh} nouveaux posts à relire` : 'Un nouveau post à relire');
        }
      }
    } finally { refreshing = false; }
    if (!sendTimer && ops.some(o => o.state === 'waiting')) send();
    render();
    if (locked) { clearTimeout(timer); return; }
    const busy = ops.length || runs.some(C.runActive) || waitingForBuild();
    schedule(!server ? 8000 : busy ? 5000 : 60000);
  }

  function migrateOnce() {
    const outbox = store.get('pm_outbox', null), edits = store.get('pm_local_draft_edits', null);
    if (outbox || edits) {
      ops = [...ops, ...C.migrate(outbox, edits, raw().ideas || [], account, now())];
      saveOps();
      store.drop('pm_outbox'); store.drop('pm_local_draft_edits');
    }
    // First launch: only posts that arrive from now on are marked as new.
    if (!store.get(K.seen, null)) store.set(K.seen, (raw().ideas || []).map(i => i.idea_id));
  }

  /* ---------- Actions ---------- */
  function act(op, delay = 2500) {
    const full = { id: C.newId(), account, state: 'waiting', at: new Date().toISOString(), ...op };
    ops = C.addOp(ops, full);
    saveOps();
    if (token() && !authError) sendSoon(delay);
    render();
    return full.id;
  }

  // Undo a tap: forget it if it has not left the phone, otherwise send the opposite.
  function undoable(message, op, reverse) {
    const id = act(op, 5000);
    toast(message, 'Annuler', () => {
      const pending = ops.find(o => o.id === id);
      if (pending && pending.state === 'waiting') { ops = ops.filter(o => o.id !== id); saveOps(); render(); }
      else if (reverse) act(reverse);
    });
  }

  function needToken() {
    if (token() && !authError) return false;
    openSettings(); return true;
  }

  const setStatus = (id, status, extra) => ({ action: 'status', idea_id: id, status, ...extra });

  function discard(id) {
    const it = find(id);
    undoable('Écarté', setStatus(id, 'archived'), setStatus(id, it.status));
    if (ui.draft === id) goNext(id);
  }
  function discardOld() {
    const old = groups().old.map(i => [i.idea_id, i.status]);
    old.forEach(([id]) => { ops = C.addOp(ops, { id: C.newId(), account, state: 'waiting', at: new Date().toISOString(), ...setStatus(id, 'archived') }); });
    saveOps(); sendSoon(6000); render();
    toast(`${old.length} posts écartés`, 'Annuler', () => { old.forEach(([id, status]) => act(setStatus(id, status))); });
  }
  function markPublished(id) {
    const it = find(id);
    undoable('Rangé dans Publiés', setStatus(id, 'published'), setStatus(id, it.status));
    goNext(id);
  }

  function rewrite(id, instruction) {
    if (needToken()) return;
    const it = find(id);
    const tweets = it.draft.tweets;
    store.set(K.before, { ...store.get(K.before, {}), [id]: tweets });
    // The rewrite carries the text on screen, so an unsent edit of it is no longer needed.
    ops = ops.filter(o => !(o.state === 'waiting' && o.action === 'edit' && o.idea_id === id && Object.keys(o.fields).join() === 'tweets'));
    act({ action: 'rewrite', idea_id: id, payload: { instruction, tweets } }, 300);
  }

  function editTweet(id, index, value) {
    const tweets = [...find(id).draft.tweets];
    tweets[index] = value;
    act({ action: 'edit', idea_id: id, fields: { tweets } }, 6000);
  }

  async function cancelJob(runId) {
    const run = runs.find(r => r.id === runId);
    const res = await gh(`runs/${runId}/cancel`, { method: 'POST' }).catch(() => null);
    if (!res || !res.ok) { toast('Annulation impossible pour l’instant.'); return; }
    ops = ops.map(o => o.rid && (run.display_title || '').includes(o.rid) ? { ...o, cancelled: true } : o); saveOps();
    toast('Annulation demandée'); schedule(2000);
  }

  function switchTo(id) {
    if (ui.draft) history.back();
    account = id; store.setText(K.account, id);
    ui.scroll = {}; ui.draft = null;
    render(); window.scrollTo(0, 0);
  }

  /* ---------- Posting on X ---------- */
  function prepareFile(it) {
    const id = it.idea_id, src = chartUrl(it);
    if (!src || files[id] !== undefined || !navigator.canShare) return;
    files[id] = 'loading';
    const done = f => { files[id] = f; if (ui.draft === id) renderBar(); };
    chartBlob(src)
      .then(b => done(new File([b], 'chart.png', { type: 'image/png' })))
      .catch(() => done(null));
  }

  async function publish(id) {
    const it = find(id);
    const text = C.tweetsOf(it)[0];
    if (!text) { toast('Écris d’abord le texte du post.'); return; }
    const file = files[id] instanceof File && navigator.canShare({ files: [files[id]] }) ? files[id] : null;
    // Some versions of the X app keep the image but drop the text: it is one paste away.
    if (navigator.clipboard) navigator.clipboard.writeText(text).catch(() => {});
    if (navigator.share && (file || !it.media_url)) {
      try { await navigator.share(file ? { text, files: [file] } : { text }); openPublish(id, 'confirm'); return; }
      catch (e) { if (e && e.name === 'AbortError') return; }
    }
    openPublish(id, 'manual');
  }

  function openPublish(id, step) { ui.publish = { id, step, url: '' }; renderPublish(); }

  function renderPublish() {
    const { id, step, url } = ui.publish;
    const it = find(id);
    if (!it) { $('sheet').close(); return; }
    const text = C.tweetsOf(it)[0] || it.topic.title;
    const replies = C.repliesOf(it);
    const isThread = C.tweetsOf(it).length > 1;
    const from = accounts().length > 1 ? `<p class="row">${dot(profile())}<span>À publier depuis <strong>${esc(label(profile()))}</strong></span></p>` : '';
    if (step !== 'replies') {
      const manual = step === 'manual';
      sheet(manual ? 'Publier sur X' : isThread ? 'Le premier post est parti ?' : 'Le post est parti ?', `${from}
        ${manual ? `
          <p>Le texte est copié.${it.media_url ? ' Enregistre l’image, puis ajoute-le dans X.' : ''}</p>
          ${it.media_url ? `<a class="btn wide" href="${esc(shownSrc(chartUrl(it)))}" download="chart.png">Enregistrer l’image</a>` : ''}
          <a class="btn x wide" href="${esc(C.postIntent(text))}" target="_blank" rel="noopener">Ouvrir X</a>` : `
          <p class="muted">Si X n’a pas repris le texte, colle-le : il est déjà copié.</p>`}
        <button class="btn main wide" data-do="published">Oui, c’est publié</button>
        <button class="btn quiet wide" data-do="close">Pas encore</button>`);
      return;
    }
    const post = C.parsePostUrl(url || it.published_x_url);
    const sent = store.get(K.replies, {})[id] || [];
    const author = post && C.postAuthor(post.url), mine = (profile().handle || '').slice(1);
    const wrong = author && mine && author.toLowerCase() !== mine.toLowerCase();
    sheet(isThread ? 'La suite du thread' : 'Ajouter la source', `
      <p class="done">${icon('check')} Rangé dans Publiés</p>
      ${wrong ? `<p class="tag err">Ce post est sur @${esc(author)}, pas sur @${esc(mine)}.</p>` : ''}
      ${post ? '' : `
        <p>${isThread ? 'Pour enchaîner les posts' : 'Pour répondre avec la source'} : dans X, touche Partager sous ton post, puis « Copier le lien ».</p>
        <label class="label">Lien de ton post<input class="input" id="postUrl" type="url" inputmode="url" autocomplete="off" placeholder="https://x.com/…" value="${esc(url)}"></label>
        ${url ? '<p class="tag err">Ce lien n’est pas celui d’un post X.</p>' : ''}
        ${navigator.clipboard && navigator.clipboard.readText ? '<button class="btn main wide" data-do="paste">Coller le lien</button>' : ''}`}
      ${replies.map((r, n) => `
        <div class="card stackv">
          <div class="small ${sent.includes(n) ? 'done' : 'muted'}">${sent.includes(n) ? icon('check') : ''}${esc(r.label)}</div>
          <p lang="en">${esc(r.text)}</p>
          <div class="row">
            ${post ? `<a class="btn x" href="${esc(C.replyIntent(r.text, post.id))}" target="_blank" rel="noopener" data-do="reply-sent" data-n="${n}">Répondre sur X</a>` : ''}
            <button class="btn" data-do="copy-reply" data-n="${n}">Copier</button>
          </div>
        </div>`).join('')}
      <button class="btn wide" data-do="close">Terminé</button>`);
  }

  function setPostUrl(value) {
    ui.publish.url = value.trim();
    const post = C.parsePostUrl(value);
    if (post) act(setStatus(ui.publish.id, 'published', { post_url: post.url, at: find(ui.publish.id).published_at }));
    renderPublish();
  }

  async function copy(text, message) {
    try { await navigator.clipboard.writeText(text); toast(message || 'Copié'); }
    catch (e) { toast('Copie refusée par le téléphone.'); }
  }

  async function copyForSubstack(id) {
    const md = find(id).draft.substack_article_markdown || '';
    try {
      if (window.ClipboardItem && navigator.clipboard.write) {
        await navigator.clipboard.write([new ClipboardItem({
          'text/html': new Blob([C.mdToHtml(md)], { type: 'text/html' }), 'text/plain': new Blob([md], { type: 'text/plain' }),
        })]);
      } else await navigator.clipboard.writeText(md);
      const acct = profile().credentials || {};
      const base = C.safeUrl(acct.substack_publication_url);
      toast('Article copié avec sa mise en forme', 'Ouvrir Substack', () =>
        window.open(base ? base.replace(/\/+$/, '') + '/publish/post' : 'https://substack.com/home', '_blank', 'noopener'));
    } catch (e) { toast('Copie refusée par le téléphone.'); }
  }

  /* ---------- Navigation ---------- */
  const groups = () => C.groupIdeas(shown().ideas, now());

  function openDraft(id) {
    const g = groups();
    ui.scroll[ui.tab] = window.scrollY;
    ui.seq = ([g.ready, g.review, g.old].find(l => l.some(i => i.idea_id === id)) || []).map(i => i.idea_id);
    history.pushState({ draft: id }, '', '#post');
    showDraft(id);
  }
  function showDraft(id) {
    ui.draft = id;
    const seen = store.get(K.seen, []);
    if (!seen.includes(id)) store.set(K.seen, [...seen, id].slice(-300));
    render();
    window.scrollTo(0, 0);
    $('view').focus({ preventScroll: true });
  }
  function neighbour(id, step) {
    const g = groups();
    const alive = new Set([...g.ready, ...g.review, ...g.old].map(i => i.idea_id));
    for (let k = ui.seq.indexOf(id) + step; k >= 0 && k < ui.seq.length; k += step) if (alive.has(ui.seq[k])) return ui.seq[k];
    return null;
  }
  // Several posts a day: after one is handled, the next is on screen.
  function goNext(id) {
    const next = neighbour(id, 1) || neighbour(id, -1);
    if (next) { history.replaceState({ draft: next }, '', '#post'); showDraft(next); }
    else history.back();
  }
  window.addEventListener('popstate', e => {
    if ($('sheet').open) $('sheet').close();
    if ($('zoom').open) $('zoom').close();
    const id = e.state && e.state.draft;
    if (id && server && find(id)) { showDraft(id); return; }
    ui.draft = null; render();
    window.scrollTo(0, ui.scroll[ui.tab] || 0);
  });
  function setTab(tab) {
    if (ui.tab === tab) { window.scrollTo({ top: 0, behavior: 'smooth' }); return; }
    ui.scroll[ui.tab] = window.scrollY;
    ui.tab = tab; render();
    window.scrollTo(0, ui.scroll[tab] || 0);
  }

  /* ---------- Drawing ---------- */
  const ICONS = {
    send: '<path d="M4 12l16-8-6 16-3-7z"/>', idea: '<path d="M9 18h6M10 21h4M12 3a6.5 6.5 0 0 0-3.8 11.8V16h7.6v-1.2A6.5 6.5 0 0 0 12 3z"/>',
    check: '<path d="M20 6L9 17l-5-5"/>', back: '<path d="M15 5l-7 7 7 7"/>', next: '<path d="M9 5l7 7-7 7"/>', down: '<path d="M6 9l6 6 6-6"/>', plus: '<path d="M12 5v14M5 12h14"/>', close: '<path d="M6 6l12 12M18 6L6 18"/>',
    gear: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>', search: '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.3-4.3"/>',
    warn: '<path d="M12 4L2.5 20h19zM12 10v4M12 17v.2"/>',
  };
  const icon = n => `<svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[n]}</svg>`;
  const xLogo = '<svg class="solid" viewBox="0 0 24 24" aria-hidden="true"><path d="M17.75 3h3.07l-6.7 7.66L22 21h-6.17l-4.83-6.32L5.47 21H2.4l7.17-8.2L2 3h6.33l4.36 5.77zm-1.08 16.18h1.7L7.4 4.73H5.58z"/></svg>';
  const clock = t => new Date(t).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' });
  const fold = (key, title, body, cls) => `<details class="fold ${cls || ''}" data-fold="${key}" ${ui.open.has(key) ? 'open' : ''}><summary>${title}</summary>${body}</details>`;

  // Redraws only what changed, and never the text being typed.
  const drawn = {};
  function put(id, html) {
    if (drawn[id] === html) return false;
    drawn[id] = html; $(id).innerHTML = html; watchCharts($(id)); return true;
  }
  const typing = () => { const el = document.activeElement; return !!el && $('view').contains(el) && el.matches('textarea'); };

  function lockHtml() {
    return `<form class="lock" id="unlock"><h2>Studio verrouillé</h2>
      <p class="muted">Tape ton code pour lire et modifier tes posts.</p>
      <input type="text" name="username" value="studio" autocomplete="username" hidden>
      <input class="input" id="code" type="password" autocomplete="current-password" autocapitalize="none" autocorrect="off" spellcheck="false" aria-label="Code" aria-describedby="codeError">
      <p class="tag err" id="codeError" role="alert"></p>
      <button class="btn main wide">Ouvrir</button></form>`;
  }
  async function submitCode(form) {
    const field = $('code'), button = form.querySelector('button');
    if (!field.value.trim() || button.disabled) return;
    button.disabled = true; button.textContent = 'Ouverture…'; $('codeError').textContent = '';
    try { await unlock(field.value); refresh(true); render(); }
    catch (e) {
      button.disabled = false; button.textContent = 'Ouvrir';
      $('codeError').textContent = 'Code incorrect.'; field.select();
    }
  }

  function render() {
    document.body.classList.toggle('locked', !!locked);
    if (locked) { ui.draft = null; ['top', 'notice', 'tabs', 'bar'].forEach(id => put(id, '')); put('view', lockHtml()); return; }
    const it = ui.draft && server && find(ui.draft);
    if (ui.draft && server && !it) ui.draft = null;
    document.body.classList.toggle('in-draft', !!it);
    renderTop(it); renderNotice(it); renderBar();
    put('tabs', [['publish', 'send', 'À publier'], ['ideas', 'idea', 'Idées'], ['done', 'check', 'Publiés']].map(([k, i, label]) =>
      `<button class="tab" data-do="tab" data-tab="${k}" ${ui.tab === k ? 'aria-current="page"' : ''}>${icon(i)}${label}</button>`).join(''));
    if (!typing()) put('view', viewHtml(it));
  }

  function viewHtml(it) {
    if (!server) {
      return loadError ? `<div class="empty"><h3>Impossible de charger tes posts</h3><p>Vérifie ta connexion. Rien n’est perdu.</p><button class="btn main" data-do="reload">Réessayer</button></div>`
        : '<div class="list" aria-busy="true" aria-label="Chargement"><div class="skel"></div><div class="skel"></div><div class="skel"></div></div>';
    }
    if (it) return draftHtml(it);
    return { publish: publishHtml, ideas: ideasHtml, done: doneHtml }[ui.tab]();
  }

  function renderTop(it) {
    $('top').classList.toggle('back', !!it);
    if (it) {
      const pos = ui.seq.indexOf(it.idea_id);
      put('top', `<button class="icon" data-do="back" aria-label="Retour">${icon('back')}</button><div class="grow acct">${dot(profile())}<span>${esc(label(profile()))}</span></div>
        ${ui.seq.length > 1 && pos >= 0 ? `<button class="icon" data-do="go" data-step="-1" aria-label="Post précédent" ${neighbour(it.idea_id, -1) ? '' : 'disabled'}>${icon('back')}</button>
        <span class="num muted">${pos + 1} / ${ui.seq.length}</span>
        <button class="icon" data-do="go" data-step="1" aria-label="Post suivant" ${neighbour(it.idea_id, 1) ? '' : 'disabled'}>${icon('next')}</button>` : ''}`);
      return;
    }
    const saving = ops.some(o => C.QUICK.has(o.action)) && token() && !authError;
    put('top', `<div class="grow"><h1>${{ publish: 'À publier', ideas: 'Idées', done: 'Publiés' }[ui.tab]}</h1>
      <div class="sub">${server ? `<button class="acct" data-do="accounts" aria-label="Changer de compte, actuel : ${esc(label(profile()))}">${dot(profile())}<span>${esc(label(profile()))}</span>${icon('down')}</button>` : ''}${saving ? ' · enregistrement…' : ''}</div></div>
      <button class="icon" data-do="settings" aria-label="Réglages">${icon('gear')}</button>`);
  }

  const FAILED = { batch: 'Tes dernières actions n’ont pas été enregistrées.', hunt: 'La recherche d’idées a échoué.', hunt_generate: 'La recherche de posts a échoué.',
    generate: 'La rédaction a échoué.', rewrite: 'La réécriture a échoué.', submit_idea: 'La recherche sur ton idée a échoué.', account: 'Le compte n’a pas été enregistré.' };

  function renderNotice(it) {
    const out = [];
    if (server && !navigator.onLine) out.push('<div class="notice"><span>Hors ligne. Tes actions partiront au retour du réseau.</span></div>');
    else if (server && !token()) out.push('<div class="notice"><span>Connecte GitHub pour enregistrer et lancer des actions.</span><button data-do="settings">Connecter</button></div>');
    else if (authError) out.push(`<div class="notice err"><span>${esc(authError)}</span><button data-do="settings">Corriger</button></div>`);
    for (const f of failed) {
      const a = f.ops[0].action;
      out.push(`<div class="notice err"><span>${FAILED[C.QUICK.has(a) ? 'batch' : a] || 'Une action a échoué.'}</span><button data-do="retry" data-id="${f.id}">Réessayer</button><button data-do="dismiss" data-id="${f.id}" aria-label="Fermer">✕</button></div>`);
    }
    const job = server && !it && !authError && C.activity(ops.filter(o => o.account === account), runs, builtAt(), now());
    if (job) {
      out.push(`<div class="card job"><div class="row"><h3 style="flex:1">${esc(job.title)}</h3><span class="small muted num">${esc(job.left)}</span></div>
        <div class="track" role="progressbar" aria-label="${esc(job.title)}" aria-valuenow="${job.percent}" aria-valuemin="0" aria-valuemax="100"><div class="fill" style="width:${job.percent}%"></div></div>
        <div class="row"><span class="small muted" style="flex:1">${job.queued ? `Puis ${job.queued} autre${job.queued > 1 ? 's' : ''} en file. ` : ''}Tu peux fermer l’app.</span>
        ${job.runId && job.phase !== 'online' ? `<button class="btn quiet small fit" data-do="cancel" data-run="${job.runId}">Annuler</button>` : ''}</div></div>`);
    }
    put('notice', out.join(''));
  }

  /* À publier */
  function draftRow(i, seen) {
    const src = chartUrl(i), n = C.tweetsOf(i).length, fc = i.draft.fact_check, long = i.draft.format_type;
    return `<button class="card draft ${src ? '' : 'textonly'}" data-do="open" data-id="${esc(i.idea_id)}">
      ${src ? `${img(src, 'class="thumb" alt="" loading="lazy" decoding="async"')}` : ''}
      <span class="body"><span class="clamp" lang="en">${esc(C.tweetsOf(i)[0] || i.topic.title)}</span>
      <span class="meta">
        ${i.busy ? '<span class="tag">Réécriture…</span>' : seen.includes(i.idea_id) ? '' : '<span class="tag new">Nouveau</span>'}
        <span>${esc(C.ago(C.draftDate(i), now()))}</span>
        ${i.origin === 'digest' ? '<span>Newsletter</span>' : long === 'x_article' ? '<span>Article X</span>' : /article/.test(long) ? '<span>Article Substack</span>' : n > 1 ? `<span>Thread de ${n}</span>` : ''}
        ${src ? '' : '<span>Sans image</span>'}
        ${fc && fc.status === 'WARNING' ? `<span class="tag warn">${icon('warn')} Chiffres à vérifier</span>` : ''}
      </span></span></button>`;
  }

  // What the last search gave, when it gave nothing.
  function lastHuntNote(s) {
    const at = C.ms(s.config.last_hunt_at), all = raw().ideas || [];
    if (!at || all.some(i => i.origin === 'hunt' && Math.abs(at - C.ms(i.created_at)) < 10 * 60000)) return '';
    const log = (raw().activity_log || []).find(l => Math.abs(at - C.ms(l.timestamp)) < 10 * 60000 && /^Panne technique|aucun/i.test(l.message));
    return `Dernière recherche ${C.ago(s.config.last_hunt_at, now())} : ${C.huntOutcome(log && log.message)}`;
  }

  function nextAuto() {
    const d = new Date(), n = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), 10, 30)); // cron in pipeline.yml
    if (n <= d) n.setUTCDate(n.getUTCDate() + 1);
    return `${n.toDateString() === d.toDateString() ? 'aujourd’hui' : 'demain'} vers ${clock(n)}`;
  }

  function publishHtml() {
    const s = shown(), g = C.groupIdeas(s.ideas, now()), seen = store.get(K.seen, []);
    const list = l => `<div class="list">${l.map(i => draftRow(i, seen)).join('')}</div>`;
    const working = [...s.submitted.map(o => (o.payload || {}).text || ''), ...g.working.map(i => i.topic.title)];
    const searching = ops.some(o => o.account === account && o.action === 'hunt_generate') || runs.some(r => C.runActive(r) && /^(hunt|scheduled)/.test(r.display_title || ''));
    const note = lastHuntNote(s);
    const auto = s.config.auto_run === false || s.config.auto_generate_count === 0 ? '' : `Prochains posts automatiques : ${nextAuto()}.`;
    return `
      ${searching ? '' : `<button class="btn wide" data-do="hunt-write">${icon('search')} Trouver de nouveaux posts</button>`}
      ${note ? `<p class="small muted" style="margin-top:8px">${esc(note)}</p>` : ''}
      ${working.length ? `<div class="list" style="margin-top:12px">${working.map(t => `<div class="card row"><span class="spin"></span><span class="clamp two" style="flex:1">${esc(t)}</span><span class="small muted">Rédaction</span></div>`).join('')}</div>` : ''}
      ${g.ready.length ? `<h2>Prêts <span class="muted num">${g.ready.length}</span></h2>
        <p class="small muted" style="margin:-6px 0 10px">${esc(C.postingSlot(now(), clock))}</p>${list(g.ready)}`
        : `<div class="empty"><h3>${g.review.length || g.old.length ? 'Aucun post prêt' : 'Rien à publier pour l’instant'}</h3><p>${esc(auto || 'Lance une recherche ou propose une idée.')}</p></div>`}
      ${g.review.length ? fold('review', `À revoir <span class="muted num">${g.review.length}</span>`, `<p class="small muted">Le contrôle qualité a trouvé un défaut. La raison est dans chaque post.</p>${list(g.review)}`) : ''}
      ${g.old.length ? fold('old', `Plus de 3 jours <span class="muted num">${g.old.length}</span>`, `${list(g.old)}<button class="btn wide" style="margin-top:10px" data-do="discard-old">Tout écarter</button>`) : ''}`;
  }

  /* One post */
  const REWRITES = [['stronger_hook', 'Accroche plus forte'], ['simpler', 'Plus simple'], ['shorter', 'Plus court'], ['question', 'Finir par une question'], ['variant', 'Autre version']];
  const FORMATS = [['single_post', 'Post'], ['thread', 'Thread'], ['x_article', 'Article X'], ['substack_article', 'Article Substack']];
  const LONG = [['x_article_markdown', 'Article X'], ['substack_article_markdown', 'Article Substack'], ['subscriber_only_bonus', 'Bonus abonnés']];

  function countLabel(text) {
    const n = C.xLength(text);
    return n > 280 ? `<span class="over-count num">${n - 280} caractères de trop</span>` : `<span class="num">${n} / 280</span>`;
  }

  function draftHtml(i) {
    const d = i.draft, id = esc(i.idea_id), v = d.visual || {}, src = chartUrl(i), reason = C.reviewReason(i);
    const c = d.critic_review || {}, fc = d.fact_check || {};
    const tweets = d.tweets || [], busy = !!i.busy;
    const before = store.get(K.before, {})[i.idea_id];
    const changed = !busy && before && JSON.stringify(before) !== JSON.stringify(tweets);
    const fixes = [...(c.visual_issues || []), ...(c.copy_improvements || [])].slice(0, 4);
    const checks = (fc.issues_found || []).slice(0, 4);
    const list = l => l.length ? `<ul>${l.map(t => `<li>${esc(t)}</li>`).join('')}</ul>` : '';
    const links = (i.topic.source_urls || []).map((u, n) => [C.safeUrl(u), (i.topic.source_names || [])[n]]).filter(([u]) => u);
    const hooks = (d.hook_variants || []).filter(h => h && h !== tweets[0]);
    return `
      ${reason ? `<div class="advice"><strong>À revoir avant de publier</strong><p>${esc(reason)}</p>${fixes.length ? fold('why', 'Détails', list(fixes), 'sm') : ''}</div>` : ''}
      ${src ? `<button class="chartbtn" data-do="zoom" aria-label="Agrandir l’image">${img(src, `class="chart" alt="${esc(v.title || 'Image du post')}"`)}</button>`
        : `<div class="nochart">${esc(v.no_chart_reason || 'Pas d’image : ce post part en texte seul.')}</div>`}
      ${fc.status === 'WARNING' && checks.length ? `<div class="advice" style="margin:12px 0 0">${fold('facts', '<strong>Chiffres à vérifier</strong>', list(checks), 'sm')}</div>` : ''}
      ${tweets.map((t, n) => `
        <div class="fieldhead"><label for="t${n}">${tweets.length > 1 ? `Post ${n + 1} sur ${tweets.length}` : 'Ton post'}</label><span id="c${n}">${countLabel(t)}</span></div>
        <textarea class="edit ${C.xLength(t) > 280 ? 'over' : ''}" id="t${n}" lang="en" data-tweet="${n}" ${busy ? 'disabled' : ''}>${esc(t)}</textarea>`).join('')}
      ${busy ? '<p class="small muted" style="margin-top:8px" role="status">Réécriture en cours, 1 à 2 min. Tu peux passer à un autre post.</p>' : ''}
      ${changed ? '<button class="btn plain" data-do="restore">Revenir au texte d’avant</button>' : ''}
      <h2>Réécrire</h2>
      <div class="chips">${REWRITES.map(([k, l]) => `<button class="chip" data-do="rewrite" data-how="${k}" ${busy ? 'disabled' : ''}>${l}</button>`).join('')}</div>
      ${hooks.length ? fold('hooks', 'Autres accroches', `<div class="list">${hooks.map((h, n) => `<button class="hook" lang="en" data-do="hook" data-n="${n}" ${busy ? 'disabled' : ''}>${esc(h)}</button>`).join('')}</div>`) : ''}
      ${LONG.filter(([k]) => d[k]).map(([k, l]) => fold(k, l, `<div class="stackv"><textarea class="edit long" lang="en" aria-label="${l}" data-long="${k}">${esc(d[k])}</textarea>
        <button class="btn" data-do="${k === 'substack_article_markdown' ? 'substack' : 'copy-long'}" data-k="${k}">${k === 'substack_article_markdown' ? 'Copier pour Substack' : 'Copier'}</button></div>`)).join('')}
      ${fold('about', 'Sources et angle', `<div class="stackv"><p>${esc(i.judge_rationale || i.topic.angle || '')}</p>
        ${links.length ? `<ul>${links.map(([u, n]) => `<li><a href="${esc(u)}" target="_blank" rel="noopener">${esc(n || new URL(u).hostname)}</a></li>`).join('')}</ul>` : '<p class="muted">Aucune source enregistrée.</p>'}</div>`)}
      ${fold('redo', 'Tout refaire', `<div class="stackv"><p class="small muted">Nouveau texte et nouvelle image, au format choisi. La version actuelle est remplacée.</p>
        <div class="chips">${FORMATS.map(([k, l]) => `<button class="chip" data-do="redo" data-format="${k}" ${busy ? 'disabled' : ''}>${l}</button>`).join('')}</div></div>`)}
      <span hidden data-id="${id}"></span>`;
  }

  function renderBar() {
    const i = ui.draft && server && find(ui.draft);
    if (!i || !i.draft) { put('bar', ''); return; }
    const loading = files[i.idea_id] === 'loading';
    const main = i.origin === 'digest' && i.draft.substack_article_markdown
      ? '<button class="btn main" data-do="substack">Copier pour Substack</button>'
      : `<button class="btn x" data-do="publish" ${loading || i.busy ? 'disabled' : ''}>${i.busy ? '<span class="spin"></span> Réécriture…' : loading ? '<span class="spin"></span> Image…' : `${xLogo} Publier`}</button>`;
    put('bar', `<button class="btn stack" data-do="discard">${icon('trash')}Écarter</button>
      <button class="btn stack" data-do="already">${icon('check')}Déjà publié</button>${main}`);
    prepareFile(i);
    const next = neighbour(i.idea_id, 1);
    if (next) prepareFile(find(next));
  }

  /* Idées */
  function ideasHtml() {
    const s = shown(), g = C.groupIdeas(s.ideas, now());
    const searching = ops.some(o => o.account === account && /^hunt/.test(o.action)) || runs.some(r => C.runActive(r) && /^(hunt|scheduled)/.test(r.display_title || ''));
    return `
      <div class="card stackv"><label class="label" for="idea">Ton idée, en une phrase</label>
        <textarea class="edit" id="idea" maxlength="600" placeholder="${account === MAIN ? 'Ex : pourquoi les loyers baissent alors que les prix montent ?' : 'Ex : une question que tout le monde se pose sur ton thème'}">${esc(store.text(K.idea))}</textarea>
        <button class="btn main" data-do="submit">Rédiger ce post</button></div>
      ${s.submitted.length ? `<div class="list" style="margin-top:12px">${s.submitted.map(o => `<div class="card row"><span class="spin"></span><span class="clamp two" style="flex:1">${esc((o.payload || {}).text)}</span></div>`).join('')}</div>` : ''}
      ${g.ideas.length ? `<h2>Proposées par l’app <span class="muted num">${g.ideas.length}</span></h2><div class="list">${g.ideas.map(i => {
        const u = C.safeUrl((i.topic.source_urls || [])[0]), err = C.humanError(i.error_message);
        return `<article class="card stackv"><h3 lang="en">${esc(i.topic.title)}</h3>
          <p class="small muted clamp">${esc(i.judge_rationale || i.topic.angle || '')}</p>
          <div class="meta"><span>${esc(C.ago(i.created_at, now()))}</span>${i.origin === 'user' ? '<span class="tag new">Ton idée</span>' : ''}${u ? `<a href="${esc(u)}" target="_blank" rel="noopener">${esc((i.topic.source_names || [])[0] || 'Source')}</a>` : ''}</div>
          ${err ? `<p class="small tag err">${esc(err)}</p>` : ''}
          <div class="row"><button class="btn quiet fit" data-do="discard" data-id="${esc(i.idea_id)}">Écarter</button><button class="btn" data-do="write" data-id="${esc(i.idea_id)}">Rédiger</button></div></article>`;
      }).join('')}</div>` : '<div class="empty"><h3>Aucune idée en attente</h3><p>Écris la tienne ci-dessus, ou lance une recherche.</p></div>'}
      ${searching ? '' : `<button class="btn wide" style="margin-top:12px" data-do="hunt">${icon('search')} Chercher d’autres idées</button>`}`;
  }

  /* Publiés */
  function doneHtml() {
    const items = groups().published, t = now();
    if (!items.length) return '<div class="empty"><h3>Rien de publié pour l’instant</h3><p>Tes posts arrivent ici quand tu confirmes leur publication. Note leurs vues le lendemain : l’app s’en sert pour choisir les prochains sujets.</p></div>';
    const week = items.filter(i => t - C.ms(i.published_at) < 7 * 864e5);
    const sum = k => week.reduce((n, i) => n + ((i.metrics || {})[k] || 0), 0);
    const todo = items.filter(i => C.needsResults(i, t)), rest = items.filter(i => !todo.includes(i));
    const row = (i, main) => {
      const m = i.metrics || {}, u = C.safeUrl(i.published_x_url), src = i.draft && chartUrl(i);
      const sent = store.get(K.replies, {})[i.idea_id] || [];
      const open = i.draft && C.repliesOf(i).length > sent.length && t - C.ms(i.published_at) < 2 * 864e5;
      return `<article class="card stackv"><div class="row" style="flex-wrap:nowrap;align-items:flex-start">
          ${src ? `${img(src, 'class="thumb" style="width:64px;height:80px" alt="" loading="lazy"')}` : ''}
          <div style="flex:1;min-width:0"><p class="clamp" style="-webkit-line-clamp:3" lang="en">${esc((i.draft && C.tweetsOf(i)[0]) || i.topic.title)}</p>
          <div class="meta" style="margin-top:6px"><span>${esc(C.ago(i.published_at || i.created_at, t))}</span>${u ? `<a href="${esc(u)}" target="_blank" rel="noopener">Voir sur X</a>` : ''}</div></div></div>
        ${m.impressions ? `<div class="stat num"><span><strong>${C.fmtCount(m.impressions)}</strong> vues</span>${m.likes ? `<span><strong>${C.fmtCount(m.likes)}</strong> j’aime</span>` : ''}${m.bookmarks ? `<span><strong>${C.fmtCount(m.bookmarks)}</strong> signets</span>` : ''}${m.follows ? `<span><strong>+${C.fmtCount(m.follows)}</strong> abonnés</span>` : ''}</div>` : ''}
        <div class="row"><button class="btn ${main ? 'main' : ''}" data-do="results" data-id="${esc(i.idea_id)}">${m.impressions ? 'Modifier' : 'Résultats'}</button>
        ${open ? `<button class="btn" data-do="replies" data-id="${esc(i.idea_id)}">${C.tweetsOf(i).length > 1 ? 'Suite du thread' : 'Lien source'}</button>` : ''}</div></article>`;
    };
    return `<p class="muted">7 derniers jours : ${week.length} post${week.length > 1 ? 's' : ''}${sum('impressions') ? `, ${C.fmtCount(sum('impressions'))} vues` : ''}${sum('follows') ? `, +${C.fmtCount(sum('follows'))} abonnés` : ''}</p>
      ${todo.length ? `<h2>Résultats à noter <span class="muted num">${todo.length}</span></h2><div class="list">${todo.map(i => row(i, true)).join('')}</div>` : ''}
      ${rest.length ? `<h2>${todo.length ? 'Les autres' : 'Tes posts'}</h2><div class="list">${rest.map(i => row(i)).join('')}</div>` : ''}`;
  }

  /* ---------- Sheets ---------- */
  function sheet(title, body) {
    const s = $('sheet');
    s.innerHTML = `<div class="head"><h2 id="sheetTitle">${title}</h2><button class="icon" data-do="close" aria-label="Fermer">${icon('close')}</button></div><div class="in">${body}</div>`;
    if (!s.open) s.showModal();
  }

  const METRICS = [['impressions', 'Vues'], ['likes', 'J’aime'], ['reposts', 'Reposts'], ['replies', 'Réponses'], ['bookmarks', 'Signets'], ['follows', 'Abonnés gagnés']];
  function openResults(id) {
    const i = find(id), m = i.metrics || {}, u = C.safeUrl(i.published_x_url);
    sheet('Résultats du post', `<p class="clamp two" lang="en">${esc((i.draft && C.tweetsOf(i)[0]) || i.topic.title)}</p>
      ${u ? `<a class="btn wide" href="${esc(u)}" target="_blank" rel="noopener">Voir les chiffres sur X</a>` : '<p class="small muted">Dans X, touche les vues sous ton post pour voir ces chiffres. Seules les vues sont obligatoires.</p>'}
      <form id="results" data-id="${esc(id)}" class="stackv" novalidate><div class="metrics">${METRICS.map(([k, l], n) => `<label>${l}<input class="input num" name="${k}" inputmode="decimal" autocomplete="off" enterkeyhint="${n < 5 ? 'next' : 'done'}" value="${m[k] ?? ''}"></label>`).join('')}</div>
      <p class="tag err" id="resultsError" role="alert"></p><button class="btn main wide">Enregistrer</button></form>
      <button class="btn quiet wide" data-do="unpublish" data-id="${esc(id)}">Remettre dans À publier</button>`);
  }
  function saveResults(form) {
    const metrics = {};
    for (const [k, label] of METRICS) {
      const n = C.parseCount(form.elements[k].value);
      if (n === null) continue;
      if (Number.isNaN(n)) { $('resultsError').textContent = `« ${label} » : écris un nombre, par exemple 12400 ou 12,4K.`; form.elements[k].focus(); return; }
      metrics[k] = n;
    }
    if (!metrics.impressions) { $('resultsError').textContent = 'Indique au moins le nombre de vues.'; form.elements.impressions.focus(); return; }
    $('sheet').close();
    act({ action: 'metrics', idea_id: form.dataset.id, metrics });
    toast('Résultats enregistrés');
  }

  const SOURCES = [['last30days', 'Tendances 30 jours'], ['reddit', 'Reddit'], ['hackernews', 'Hacker News'], ['substack', 'Substack et presse']];
  function openSettings() {
    const cfg = (server && shown().config) || {}, sources = cfg.preferred_sources || [], theme = store.text(K.theme) || 'auto';
    const chip = (doing, value, label, on) => `<button class="chip" data-do="${doing}" data-value="${esc(value)}" aria-pressed="${on}">${esc(label)}</button>`;
    sheet('Réglages', `
      ${token() && !authError ? `<div class="card row"><span class="done" style="flex:1">${icon('check')} GitHub connecté</span><button class="btn quiet fit" data-do="disconnect">Déconnecter</button></div>` : `
      <form class="card stackv" id="connect"><h3>Connecter GitHub</h3>${authError ? `<p class="tag err">${esc(authError)}</p>` : ''}
        <p class="small">Les posts sont rédigés par GitHub. <a href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noopener">Crée un token</a> limité au dépôt <strong>${esc(runtime().repo_slug || 'personal-monetizer')}</strong>, avec le droit « Actions : Read and write ». Il reste sur ce téléphone.</p>
        <input class="input" name="token" type="password" autocomplete="off" placeholder="github_pat_…" aria-label="Token GitHub"><button class="btn main">Connecter</button></form>`}
      ${server ? `<button class="card row pick" data-do="accounts">${dot(profile())}<span style="flex:1"><strong>${esc(label(profile()))}</strong><br><span class="small muted">Changer de compte ou en créer un</span></span>${icon('next')}</button>
        <div class="card stackv"><h3>Recherches automatiques</h3><div class="chips">${[[true, 'Activées'], [false, 'Arrêtées']].map(([v, l]) => chip('auto-run', v, l, (cfg.auto_run !== false) === v)).join('')}</div>
        <p class="small muted">Chaque compte activé utilise le même quota Gemini.</p>
        <h3>Posts rédigés chaque matin</h3><div class="chips">${[0, 1, 2, 3, 4].map(n => chip('auto-count', n, n, cfg.auto_generate_count === n)).join('')}</div>
        <h3>Sources des recherches</h3>${profile().content_mode === 'stories' ? '<p class="small muted">Ce compte raconte des histoires vraies, lues sur Wikipedia.</p>'
          : `<div class="chips">${SOURCES.map(([k, l]) => chip('source', k, l, sources.includes(k))).join('')}</div>`}</div>` : ''}
      <div class="card stackv"><h3>Apparence</h3><div class="chips">${[['auto', 'Automatique'], ['light', 'Clair'], ['dark', 'Sombre']].map(([k, l]) => chip('theme', k, l, theme === k)).join('')}</div></div>
      ${vault ? '<button class="btn wide" data-do="lock">Verrouiller sur ce téléphone</button>' : ''}
      <a class="btn plain" href="https://github.com/${esc(runtime().repo_slug || 'blazzer42/personal-monetizer')}/actions" target="_blank" rel="noopener">Historique des runs sur GitHub</a>`);
  }

  /* Accounts */
  const COLORS = [['#1D4ED8', 'Bleu'], ['#0F766E', 'Turquoise'], ['#15803D', 'Vert'], ['#6D28D9', 'Violet'], ['#BE185D', 'Rose'], ['#C2410C', 'Orange']];
  function openAccounts() {
    const list = accounts(), pending = ops.filter(o => o.action === 'account' && !list.some(a => a.account_id === o.payload.account_id));
    sheet('Comptes', `
      ${list.map(a => `<div class="card row"><button class="row pick" style="flex:1" data-do="account" data-value="${esc(a.account_id)}" aria-pressed="${a.account_id === account}">${dot(a)}
        <span style="flex:1;min-width:0"><strong>${esc(label(a))}</strong><br><span class="small muted">${esc(a.niche)}</span></span>${a.account_id === account ? `<span class="done">${icon('check')}</span>` : ''}</button>
        ${a.account_id === MAIN ? '' : `<button class="btn quiet fit" data-do="edit-account" data-value="${esc(a.account_id)}">Modifier</button>`}</div>`).join('')}
      ${pending.map(o => `<div class="card row"><span class="spin"></span><span style="flex:1">${esc(o.payload.handle || o.payload.name)}<br><span class="small muted">Création en cours, 1 à 2 min</span></span></div>`).join('')}
      <button class="btn wide" data-do="edit-account" data-value="">${icon('plus')} Nouveau compte</button>`);
  }
  function openAccountForm(id) {
    const queued = ops.filter(o => o.action === 'account' && o.payload.account_id === id).pop();
    const a = accounts().find(x => x.account_id === id) || {}, src = a.sources || {};
    const v = queued ? queued.payload : { name: a.name, handle: a.handle, niche: a.niche, tone: a.tone, content_mode: a.content_mode, keywords: src.hackernews_queries, subreddits: (src.subreddits || []).map(s => s.name),
      feeds: (src.substacks || []).map(s => s.url), accent_color: a.accent_color, substack_url: (a.credentials || {}).substack_publication_url };
    const free = COLORS.find(([c]) => !accounts().some(x => x.accent_color === c)) || COLORS[1];
    const color = v.accent_color || free[0], colors = COLORS.some(([c]) => c === color) ? COLORS : [[color, 'Actuelle'], ...COLORS];
    const field = (k, title, hint, max, extra) => `<label class="label">${title}<input class="input" name="${k}" maxlength="${max}" autocomplete="off" value="${esc(v[k] || '')}" placeholder="${hint}" ${extra || ''}></label>`;
    const area = (k, title, hint, join) => `<label class="label">${title}<textarea class="edit" name="${k}" autocapitalize="none" placeholder="${hint}">${esc((v[k] || []).join(join))}</textarea></label>`;
    sheet(id ? 'Modifier le compte' : 'Nouveau compte', `<form id="accountForm" data-id="${esc(id)}" class="stackv" novalidate>
      ${field('name', 'Nom', 'Ex : Space Facts Lab', 50)}
      ${field('niche', 'Thème, en anglais', 'Ex : Space, planets and rockets', 160)}
      <fieldset class="stackv"><legend class="label">Type de contenu</legend><div class="chips">${[['news', 'Actualité'], ['stories', 'Histoires vraies']].map(([k, l]) => `<label class="chip swatch"><input type="radio" name="content_mode" value="${k}" ${(v.content_mode || 'news') === k ? 'checked' : ''}> ${l}</label>`).join('')}</div>
        <p class="small muted">Les histoires vraies sont lues sur Wikipedia. Les mots-clés et les sites servent seulement à l’actualité.</p></fieldset>
      ${area('keywords', 'Mots-clés de recherche, en anglais', 'Ex : NASA, asteroid, telescope', ', ')}
      ${field('tone', 'Ton (facultatif)', 'Ex : curieux, un peu d’humour', 300)}
      <fieldset class="stackv"><legend class="label">Couleur des images</legend><div class="chips">${colors.map(([c, l]) => `<label class="chip swatch"><input type="radio" name="accent_color" value="${esc(c)}" ${c === color ? 'checked' : ''}>${dot({ accent_color: c })}${l}</label>`).join('')}</div></fieldset>
      ${field('handle', 'Compte X (facultatif)', '@nom', 16, 'autocapitalize="none"')}
      ${field('substack_url', 'Substack (facultatif)', 'https://nom.substack.com', 200, 'type="url" inputmode="url"')}
      ${area('feeds', 'Sites ou Substack à suivre (facultatif)', 'Une adresse https:// de Substack ou de flux RSS par ligne', '\n')}
      ${area('subreddits', 'Subreddits (facultatif)', 'Ex : space, astronomy', ', ')}
      <p class="tag err" id="accountError" role="alert"></p>
      <button class="btn main wide">${id ? 'Enregistrer' : 'Créer le compte'}</button></form>`);
  }
  function saveAccount(form) {
    const values = Object.fromEntries(new FormData(form));
    // The id is visible in GitHub's public log, so it says nothing about the account.
    const { payload, field, error } = C.accountForm(values, form.dataset.id || 'compte_' + C.newId().slice(-8));
    if (error) { $('accountError').textContent = error; form.elements[field].focus(); return; }
    if (needToken()) return;
    act({ action: 'account', payload }, 200);
    openAccounts();
    if (form.dataset.id) toast('Modification envoyée'); // a new account shows as a line of the list
  }

  const darkQuery = matchMedia('(prefers-color-scheme: dark)');
  function applyTheme() {
    const t = store.text(K.theme) || 'auto', dark = t === 'dark' || (t === 'auto' && darkQuery.matches);
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    document.querySelector('meta[name="theme-color"]').content = dark ? '#0D0E10' : '#F5F5F7';
  }

  function toast(message, action, fn) {
    const box = $('toasts'), el = document.createElement('div');
    el.className = 'toast';
    const span = document.createElement('span'); span.textContent = message; el.append(span);
    const close = () => { el.remove(); if (!box.children.length && box.hidePopover && box.matches(':popover-open')) box.hidePopover(); };
    if (action) { const b = document.createElement('button'); b.textContent = action; b.onclick = () => { close(); fn(); }; el.append(b); }
    box.replaceChildren(el); // one at a time: a pile of messages hides the screen
    // Shown again so it sits above an open sheet.
    if (box.showPopover) { if (box.matches(':popover-open')) box.hidePopover(); box.showPopover(); }
    setTimeout(close, action ? 6000 : 3000);
  }

  /* ---------- Taps ---------- */
  const DO = {
    tab: el => setTab(el.dataset.tab),
    open: el => openDraft(el.dataset.id),
    back: () => history.back(),
    go: el => { const id = neighbour(ui.draft, Number(el.dataset.step)); if (id) { history.replaceState({ draft: id }, '', '#post'); showDraft(id); } },
    settings: openSettings,
    lock,
    close: () => $('sheet').close(),
    reload: () => { loadError = false; render(); refresh(true); },
    'hunt-write': () => { if (!needToken()) act({ action: 'hunt_generate' }, 200); },
    hunt: () => { if (!needToken()) act({ action: 'hunt' }, 200); },
    write: el => { if (!needToken()) { const id = act({ action: 'generate', idea_id: el.dataset.id, format: 'auto' }, 4000); toast('Rédaction lancée. Le post arrivera dans À publier.', 'Annuler', () => dropWaiting(id)); } },
    redo: el => {
      if (needToken()) return;
      const id = act({ action: 'generate', idea_id: ui.draft, format: el.dataset.format }, 5000);
      toast('Nouvelle version en route', 'Annuler', () => dropWaiting(id));
      goNext(ui.draft);
    },
    submit: () => {
      const text = $('idea').value.trim();
      if (text.length < 8) { toast('Décris ton idée en une phrase.'); $('idea').focus(); return; }
      if (needToken()) return;
      store.setText(K.idea, ''); $('idea').value = ''; $('idea').blur();
      act({ action: 'submit_idea', payload: { text, generate: true } }, 200);
    },
    discard: el => discard(el.dataset.id || ui.draft),
    'discard-old': discardOld,
    already: () => markPublished(ui.draft),
    publish: () => publish(ui.draft),
    rewrite: el => rewrite(ui.draft, el.dataset.how),
    restore: () => {
      const all = store.get(K.before, {}), tweets = all[ui.draft];
      delete all[ui.draft]; store.set(K.before, all);
      act({ action: 'edit', idea_id: ui.draft, fields: { tweets } });
    },
    hook: el => {
      const d = find(ui.draft).draft, before = d.tweets[0], id = ui.draft;
      editTweet(id, 0, d.hook_variants.filter(h => h && h !== before)[Number(el.dataset.n)]);
      document.getElementById('t0').scrollIntoView({ block: 'center' });
      toast('Accroche remplacée', 'Annuler', () => editTweet(id, 0, before));
    },
    zoom: () => {
      $('zoom').innerHTML = `<div class="pan">${img(chartUrl(find(ui.draft)), 'alt=""')}</div><button class="icon" data-do="unzoom" aria-label="Fermer">${icon('close')}</button>`;
      $('zoom').showModal();
      watchCharts($('zoom'));
    },
    unzoom: () => $('zoom').close(),
    substack: () => copyForSubstack(ui.draft),
    'copy-long': el => copy(find(ui.draft).draft[el.dataset.k]),
    published: () => {
      const { id } = ui.publish;
      act(setStatus(id, 'published'), 4000);
      if (C.repliesOf(find(id)).length) { ui.publish.step = 'replies'; ui.publish.advance = true; renderPublish(); }
      else { ui.publish.advance = true; $('sheet').close(); toast('Rangé dans Publiés'); }
    },
    paste: async () => { try { setPostUrl(await navigator.clipboard.readText()); } catch (e) { $('postUrl').focus(); toast('Colle le lien dans le champ.'); } },
    'reply-sent': el => {
      const all = store.get(K.replies, {}), id = ui.publish.id;
      all[id] = [...new Set([...(all[id] || []), Number(el.dataset.n)])]; store.set(K.replies, all);
      setTimeout(renderPublish, 400); // after the link has opened
    },
    'copy-reply': el => copy(C.repliesOf(find(ui.publish.id))[Number(el.dataset.n)].text),
    replies: el => openPublish(el.dataset.id, 'replies'),
    results: el => openResults(el.dataset.id),
    unpublish: el => { $('sheet').close(); undoable('Remis dans À publier', setStatus(el.dataset.id, 'ready'), setStatus(el.dataset.id, 'published', { at: find(el.dataset.id).published_at })); },
    retry: el => { const f = failed.find(x => x.id === el.dataset.id); DO.dismiss(el); ops = [...ops, ...f.ops.map(o => ({ ...o, state: 'waiting', rid: null, attempts: 0 }))]; saveOps(); render(); send(); },
    dismiss: el => { failed = failed.filter(x => x.id !== el.dataset.id); store.set(K.failed, failed); render(); },
    cancel: el => { el.disabled = true; cancelJob(Number(el.dataset.run)); },
    disconnect: () => { store.setText(K.token, ''); runs = []; openSettings(); render(); },
    'auto-count': el => { act({ action: 'config', config: { auto_generate_count: Number(el.dataset.value) } }, 4000); openSettings(); },
    source: el => {
      const cur = shown().config.preferred_sources || [], k = el.dataset.value;
      const next = cur.includes(k) ? cur.filter(x => x !== k) : [...cur, k];
      if (!next.length) { toast('Garde au moins une source.'); return; }
      act({ action: 'config', config: { preferred_sources: next } }, 4000); openSettings();
    },
    accounts: openAccounts,
    account: el => { $('sheet').close(); switchTo(el.dataset.value); },
    'edit-account': el => openAccountForm(el.dataset.value),
    'auto-run': el => { act({ action: 'config', config: { auto_run: el.dataset.value === 'true' } }, 4000); openSettings(); },
    theme: el => { store.setText(K.theme, el.dataset.value); applyTheme(); openSettings(); },
  };
  function dropWaiting(id) {
    const o = ops.find(x => x.id === id);
    if (o && o.state === 'waiting') { ops = ops.filter(x => x.id !== id); saveOps(); render(); } else toast('Déjà parti. Tu peux l’annuler en haut de l’écran.');
  }

  document.addEventListener('click', e => {
    if (e.target === $('sheet')) { $('sheet').close(); return; } // tap outside
    const el = e.target.closest('[data-do]');
    if (el && !el.disabled) DO[el.dataset.do](el);
  });
  $('sheet').addEventListener('close', () => {
    const p = ui.publish; ui.publish = null;
    if (p && p.advance && ui.draft === p.id) goNext(p.id);
  });
  document.addEventListener('toggle', e => { const k = e.target.dataset && e.target.dataset.fold; if (k) { if (e.target.open) ui.open.add(k); else ui.open.delete(k); drawn.view = null; drawn.view = viewHtml(ui.draft && server && find(ui.draft)); } }, true);
  document.addEventListener('submit', e => {
    e.preventDefault();
    if (e.target.id === 'unlock') submitCode(e.target);
    if (e.target.id === 'results') saveResults(e.target);
    if (e.target.id === 'accountForm') saveAccount(e.target);
    if (e.target.id === 'connect') {
      const v = e.target.elements.token.value.trim();
      if (!v) return;
      store.setText(K.token, v); authError = ''; $('sheet').close(); toast('GitHub connecté'); refresh(true);
    }
  });
  document.addEventListener('change', e => { if (e.target.id === 'postUrl') setPostUrl(e.target.value); });
  document.addEventListener('input', e => {
    const el = e.target;
    if (el.closest('#results')) { $('resultsError').textContent = ''; return; }
    if (el.closest('#accountForm')) { $('accountError').textContent = ''; return; }
    if (el.id === 'idea') store.setText(K.idea, el.value);
    else if (el.dataset.tweet !== undefined) {
      const n = Number(el.dataset.tweet);
      editTweet(ui.draft, n, el.value);
      $('c' + n).innerHTML = countLabel(el.value);
      el.classList.toggle('over', C.xLength(el.value) > 280);
      grow(el);
    } else if (el.dataset.long) act({ action: 'edit', idea_id: ui.draft, fields: { [el.dataset.long]: el.value } }, 6000);
    else return;
    // The page already shows this text: remember it as drawn, so leaving the field does not
    // rebuild the screen under the finger that is about to tap a button.
    drawn.view = viewHtml(ui.draft && find(ui.draft));
  });
  const growNative = window.CSS && CSS.supports('field-sizing', 'content');
  function grow(el) { if (growNative || el.classList.contains('long')) return; el.style.height = 'auto'; el.style.height = el.scrollHeight + 2 + 'px'; }
  if (!growNative) new MutationObserver(() => $('view').querySelectorAll('textarea').forEach(grow)).observe($('view'), { childList: true });

  document.addEventListener('focusin', e => { if (e.target.matches('#view textarea')) document.body.classList.add('typing'); });
  document.addEventListener('focusout', () => setTimeout(() => { if (!typing()) document.body.classList.remove('typing'); }, 80));

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { clearTimeout(timer); send(true); } else refresh(true);
  });
  window.addEventListener('online', () => refresh(true));
  window.addEventListener('offline', render);
  darkQuery.addEventListener('change', applyTheme);
  setInterval(() => { if (!document.hidden && server) renderNotice(ui.draft && find(ui.draft)); }, 1000);

  history.replaceState(null, '', location.pathname + location.search);
  if ('serviceWorker' in navigator && window.isSecureContext) navigator.serviceWorker.register('sw.js').catch(() => {});
  applyTheme();
  render();
  refresh(true);
})();
