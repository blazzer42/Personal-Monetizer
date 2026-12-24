/* Phone app logic without any DOM: actions, sync with GitHub Actions, sorting, wording.
   Loaded by index.html as window.Core and by tests/phone/core.test.js in Node.

   How an action travels:
   tap -> op saved on the phone and shown as done at once -> workflow run -> state.json on Pages.
   An op is kept (and replayed over the server state) until a build newer than its run is online,
   so a finished action can never flicker back to its old state. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.Core = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const MIN = 60000, HOUR = 60 * MIN, DAY = 24 * HOUR;
  const QUALITY_BAR = 7.5;            // same as MIN_CRITIC_SCORE in pipeline.yml
  const QUICK = new Set(['status', 'edit', 'metrics', 'config']); // grouped into one "batch" run
  const MAX_ATTEMPTS = 3;
  const MAX_BATCH_BYTES = 45000;      // GitHub caps all workflow inputs at 65,535 characters
  const MAX_BATCH_OPS = 100;

  const ms = iso => { const t = Date.parse(iso || ''); return Number.isNaN(t) ? 0 : t; };

  /* ---------- Text ---------- */
  function esc(v) {
    return String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  // Scraped and model-written links are untrusted: only http(s) is ever rendered.
  function safeUrl(u) {
    try { const url = new URL(String(u)); return /^https?:$/.test(url.protocol) ? url.href : null; }
    catch (e) { return null; }
  }

  // X counts any link as 23 characters, and emoji or CJK characters as 2.
  function xLength(text) {
    const s = String(text || '').normalize('NFC').replace(/https?:\/\/\S+/g, 'x'.repeat(23))
      .replace(/\p{Extended_Pictographic}(\uFE0F|\p{Emoji_Modifier}|\u200D\p{Extended_Pictographic})*/gu, 'xx');
    let n = 0;
    for (const ch of s) {
      const c = ch.codePointAt(0);
      n += (c <= 4351 || (c >= 8192 && c <= 8205) || (c >= 8208 && c <= 8223) || (c >= 8242 && c <= 8247)) ? 1 : 2;
    }
    return n;
  }

  // Numbers as X shows them: "12,345", "12 345", "12.3K", "1,2 M".
  function parseCount(raw) {
    const s = String(raw ?? '').trim().toLowerCase().replace(/[\s\u00a0\u202f]/g, '');
    if (!s) return null;
    const short = s.match(/^(\d+)(?:[.,](\d+))?([km])$/);
    if (short) return Math.round(Number(`${short[1]}.${short[2] || 0}`) * (short[3] === 'k' ? 1e3 : 1e6));
    if (/^\d+$/.test(s) || /^\d{1,3}([.,]\d{3})+$/.test(s)) return Number(s.replace(/[.,]/g, ''));
    return NaN;
  }

  function fmtCount(n) {
    if (n >= 1e6) return `${String(Math.round(n / 1e5) / 10).replace('.', ',')} M`;
    if (n >= 1e4) return `${String(Math.round(n / 100) / 10).replace('.', ',')} k`;
    return String(n);
  }

  function ago(iso, now) {
    const t = ms(iso);
    if (!t) return '';
    const min = Math.max(0, Math.round((now - t) / MIN));
    if (min < 1) return 'à l’instant';
    if (min < 60) return `il y a ${min} min`;
    const h = Math.round(min / 60);
    return h < 48 ? `il y a ${h} h` : `il y a ${Math.round(h / 24)} j`;
  }

  // Pipeline errors come raw from Python or Gemini: say what to do instead.
  function humanError(raw) {
    const s = String(raw || '').trim();
    if (!s) return '';
    if (/RESOURCE_EXHAUSTED|\b429\b|quota/i.test(s)) return 'Quota Gemini atteint. Réessaie plus tard.';
    if (/UNAVAILABLE|\b50[0234]\b|overloaded/i.test(s)) return 'Gemini était indisponible. Réessaie.';
    if (/BudgetExceeded|GEMINI_MAX_CALLS/i.test(s)) return 'Limite d’appels Gemini atteinte pour ce run. Réessaie.';
    if (/Traceback|Error\b|Exception|[{}]|Timeout/i.test(s)) return 'La rédaction a échoué. Réessaie.';
    return s;
  }

  // Why the last search gave nothing: a breakdown must not read as "no good topic".
  function huntOutcome(message) {
    const [, detail] = /^Panne technique\b(.*)/s.exec(message || '') || [];
    if (detail === undefined) return message || 'aucun sujet assez fort.';
    const known = humanError(detail);
    return `panne technique. ${/Gemini/.test(known) && known !== detail.trim() ? known : 'Relance dans quelques minutes.'}`;
  }

  /* ---------- Ideas ---------- */
  const criticScore = i => { const c = i.draft && i.draft.critic_review; return c ? Number(c.overall_score) : null; };

  // Reason a draft needs a second look, or '' when it is good to go.
  function reviewReason(item) {
    if (!item.draft) return '';
    if (item.review_reason) return item.review_reason;
    if (item.status === 'queued') return humanError(item.error_message) || 'Le contrôle qualité a des réserves.';
    const c = item.draft.critic_review;
    if (c && c.verdict !== 'APPROVE' && Number(c.overall_score) < QUALITY_BAR) return c.summary || 'Le contrôle qualité a des réserves.';
    return '';
  }

  const draftDate = i => (i.draft && i.draft.created_at) || i.created_at;

  function groupIdeas(ideas, now) {
    const g = { ready: [], review: [], old: [], ideas: [], working: [], published: [] };
    for (const i of ideas) {
      if (i.status === 'archived') continue;
      if (i.status === 'published' || i.status === 'scheduled') g.published.push(i);
      else if (i.busy === 'generate' || i.status === 'generating') g.working.push(i);
      else if (!i.draft) g.ideas.push(i);
      else if (now - ms(draftDate(i)) > 3 * DAY) g.old.push(i);
      else if (reviewReason(i)) g.review.push(i);
      else g.ready.push(i);
    }
    const newest = (a, b) => ms(draftDate(b)) - ms(draftDate(a));
    [g.ready, g.review, g.old, g.working].forEach(l => l.sort(newest));
    g.ideas.sort((a, b) => (b.origin === 'user') - (a.origin === 'user') || ms(b.created_at) - ms(a.created_at));
    g.published.sort((a, b) => ms(b.published_at || b.created_at) - ms(a.published_at || a.created_at));
    return g;
  }

  // Results are worth typing in after a day, once the post has done most of its views.
  const needsResults = (i, now) => i.status === 'published' && !(i.metrics && i.metrics.impressions) && now - ms(i.published_at) > 20 * HOUR;

  /* ---------- Local actions ---------- */
  const newId = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 8);

  // Same target typed twice before it was sent: keep one op with the latest values.
  function addOp(ops, op) {
    if (op.action === 'edit' || op.action === 'config' || op.action === 'metrics' || op.action === 'status') {
      const last = ops.findIndex(o => o.state === 'waiting' && o.action === op.action && o.account === op.account && o.idea_id === op.idea_id);
      if (last >= 0) {
        const old = ops[last];
        const merged = { ...old, ...op, id: old.id };
        for (const k of ['fields', 'config', 'metrics']) if (op[k]) merged[k] = { ...old[k], ...op[k] };
        if (op.action === 'status' && op.status === 'published' && old.status === 'published') {
          merged.at = old.at; merged.post_url = op.post_url || old.post_url;
        }
        return [...ops.slice(0, last), ...ops.slice(last + 1), merged];
      }
    }
    return [...ops, op];
  }

  function applyOps(state, ops, account) {
    let ideas = state.ideas.map(i => ({ ...i }));
    let config = { ...state.config };
    const submitted = [];
    const by = id => ideas.find(i => i.idea_id === id);
    for (const op of ops) {
      if (op.account !== account) continue;
      if (op.action === 'config') { config = { ...config, ...op.config }; continue; }
      if (op.action === 'submit_idea') { submitted.push(op); continue; }
      for (const id of String(op.idea_id || '').split(',')) {
        const it = by(id);
        if (!it) continue;
        if (op.action === 'status') {
          it.status = op.status; it.error_message = null;
          if (op.status === 'published') { it.published_at = op.at; it.published_x_url = op.post_url || it.published_x_url; }
        } else if (op.action === 'edit') it.draft = { ...it.draft, ...op.fields };
        else if (op.action === 'metrics') it.metrics = { ...it.metrics, ...op.metrics };
        else if (op.action === 'generate' || op.action === 'rewrite') it.busy = op.action;
        else if (op.action === 'delete') ideas = ideas.filter(i => i !== it);
      }
    }
    return { ideas, config, submitted };
  }

  /* ---------- Sending ---------- */
  function batchItem(op) {
    const out = { action: op.action };
    for (const k of ['idea_id', 'status', 'post_url', 'at', 'fields', 'metrics', 'config']) if (op[k] != null) out[k] = op[k];
    return out;
  }

  const bytes = v => new TextEncoder().encode(v).length;

  // Next workflow run to request: neighbouring quick actions share one run, and so do neighbouring drafts.
  function nextDispatch(ops) {
    const waiting = ops.filter(o => o.state === 'waiting');
    const first = waiting[0];
    if (!first) return null;
    const group = [first];
    const quick = QUICK.has(first.action);
    let size = quick ? bytes(JSON.stringify(batchItem(first))) : 0;
    for (const op of waiting.slice(1)) {
      if (op.account !== first.account) break;
      if (quick) {
        size += bytes(JSON.stringify(batchItem(op))) + 1;
        if (!QUICK.has(op.action) || size > MAX_BATCH_BYTES || group.length >= MAX_BATCH_OPS) break;
      } else if (!(first.action === 'generate' && op.action === 'generate' && op.format === first.format && group.length < 5)) break;
      group.push(op);
    }
    const inputs = { account_id: first.account };
    if (quick) Object.assign(inputs, { action: 'batch', payload: JSON.stringify({ ops: group.map(batchItem) }) });
    else {
      inputs.action = first.action;
      if (first.idea_id) inputs.idea_id = [...new Set(group.map(o => o.idea_id))].join(',');
      if (first.format) inputs.content_format = first.format;
      if (first.payload) inputs.payload = JSON.stringify(first.payload);
    }
    return { ids: group.map(o => o.id), inputs };
  }

  const runFor = (runs, rid) => rid && runs.find(r => (r.display_title || '').includes(rid));
  const runActive = r => !!r && r.status !== 'completed'; // queued, pending, waiting, requested, in_progress
  const runStart = r => ms(r.run_started_at || r.created_at);

  /* Compare the phone's ops with GitHub's runs and the build online.
     Returns the ops to keep and the ones that failed for good. */
  function reconcile(ops, runs, builtAt, now) {
    const keep = [], failed = [];
    const retry = (op, why) => {
      if ((op.attempts || 0) + 1 >= MAX_ATTEMPTS) failed.push({ ...op, why });
      else keep.push({ ...op, state: 'waiting', rid: null, attempts: (op.attempts || 0) + 1 });
    };
    for (const op of ops) {
      if (op.state === 'waiting') { keep.push(op); continue; }
      const run = runFor(runs, op.rid);
      const age = now - (op.sentAt || 0);
      if (!run) {
        if (ms(builtAt) - (op.sentAt || 0) > 30 * MIN) continue; // run scrolled off the list long ago
        if (op.state === 'sending' ? age > 45000 : age > 10 * MIN) retry(op, 'lost');
        else keep.push(op);
        continue;
      }
      if (runActive(run)) { keep.push({ ...op, state: 'sent' }); continue; }
      if (run.conclusion === 'cancelled') {
        if (op.cancelled) continue;
        retry(op, 'cancelled');
        continue;
      }
      // State of a finished run is online once a build made during that run is served.
      const online = ms(builtAt) >= runStart(run) || now - ms(run.updated_at) > 10 * MIN;
      if (!online) keep.push({ ...op, state: 'sent' });
      else if (run.conclusion !== 'success') failed.push({ ...op, why: 'failure', url: run.html_url });
    }
    return { ops: keep, failed };
  }

  /* ---------- Progress ---------- */
  const TITLES = {
    hunt: 'Recherche d’idées', hunt_generate: 'Recherche et rédaction', generate: 'Rédaction', rewrite: 'Réécriture',
    submit_idea: 'Recherche sur ton idée', account: 'Enregistrement du compte', weekly_digest: 'Newsletter de la semaine', scheduled: 'Recherche automatique',
  };
  const TYPICAL = { hunt: 90, hunt_generate: 215, generate: 110, rewrite: 50, submit_idea: 200, account: 60, weekly_digest: 150, scheduled: 100 };
  const ONLINE_DELAY = 40; // seconds GitHub Pages takes to publish after a run
  const actionOf = run => (run.display_title || '').split(' ')[0];

  // Seconds from tap to result, learned from this account's own recent runs.
  function typicalSeconds(action, runs) {
    const done = runs.filter(r => actionOf(r) === action && r.conclusion === 'success')
      .map(r => (ms(r.updated_at) - runStart(r)) / 1000).filter(s => s > 5).sort((a, b) => a - b);
    return Math.round((done.length >= 3 ? done[Math.floor(done.length / 2)] : TYPICAL[action] || 90) + ONLINE_DELAY);
  }

  function minutesLabel(sec) { const m = Math.max(1, Math.round(sec / 60)); return `${m} min`; }

  // The one long job to show, or null. Quick actions are not worth a progress bar.
  function activity(ops, runs, builtAt, now) {
    const active = runs.filter(r => runActive(r) && TITLES[actionOf(r)]);
    const current = active.find(r => r.status === 'in_progress') || active[active.length - 1];
    const mine = ops.filter(o => TITLES[o.action]);
    const publishing = !current && runs.find(r => r.status === 'completed' && r.conclusion !== 'cancelled' && TITLES[actionOf(r)]
      && ms(builtAt) < runStart(r) && now - ms(r.updated_at) < 5 * MIN);
    const sentOnly = !current && !publishing && mine.find(o => o.state !== 'waiting' && !runFor(runs, o.rid));
    const run = current || publishing;
    if (!run && !sentOnly) return null;
    const action = run ? actionOf(run) : sentOnly.action;
    const started = run ? runStart(run) : sentOnly.sentAt;
    const total = typicalSeconds(action, runs);
    const elapsed = Math.max(0, (now - started) / 1000);
    const waiting = !run || run.status !== 'in_progress' && run.status !== 'completed';
    const left = Math.max(0, total - elapsed);
    return {
      action, title: TITLES[action], runId: run ? run.id : null, url: run ? run.html_url : null, elapsed, total,
      phase: publishing ? 'online' : waiting ? 'waiting' : 'working',
      // Never claims to be finished: the bar slows down near the end.
      percent: publishing ? 95 : waiting ? 4 : Math.round(Math.min(92, elapsed <= total ? 5 + 80 * elapsed / total : 85 + 7 * (1 - total / elapsed))),
      left: publishing ? 'presque prêt' : waiting ? 'en attente de GitHub' : left > 20 ? `encore ${minutesLabel(left)} environ` : 'plus long que d’habitude',
      queued: active.filter(r => r !== current).length + mine.filter(o => o.state === 'waiting').length,
    };
  }

  /* ---------- Posting ---------- */
  const X_STATUS_RE = /^https:\/\/(?:x|twitter)\.com\/[A-Za-z0-9_]{1,15}\/status\/(\d{5,25})/;
  function parsePostUrl(raw) {
    const m = String(raw || '').trim().match(X_STATUS_RE);
    return m ? { url: m[0], id: m[1] } : null;
  }
  // "/i/status/" links do not name the author.
  const postAuthor = url => { const m = String(url || '').match(/^https:\/\/(?:x|twitter)\.com\/([A-Za-z0-9_]{1,15})\/status\//); return m && m[1] !== 'i' ? m[1] : null; };
  const postIntent = t => 'https://x.com/intent/post?text=' + encodeURIComponent(t);
  const replyIntent = (t, id) => `https://x.com/intent/tweet?in_reply_to=${encodeURIComponent(id)}&text=${encodeURIComponent(t)}`;

  const tweetsOf = i => ((i.draft && i.draft.tweets) || []).map(t => (t || '').trim()).filter(Boolean);
  // Everything that goes under the first post: the rest of the thread, then the source link.
  function repliesOf(i) {
    const list = tweetsOf(i).slice(1).map((text, k, all) => ({ text, label: `Post ${k + 2} sur ${all.length + 1}` }));
    const link = ((i.draft && i.draft.link_reply) || '').trim();
    if (link) list.push({ text: link, label: 'Lien de la source' });
    return list;
  }

  // Best US slots (New York time), same as posting_slots_et in config/strategy.json.
  const SLOTS_ET = [[8, 0], [12, 30], [16, 30]];
  function etToUtc(now, h, m, dayOffset) {
    const p = Object.fromEntries(new Intl.DateTimeFormat('en-US', {
      timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    }).formatToParts(new Date(now)).map(x => [x.type, Number(x.value)]));
    const offset = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute) - Math.floor(now / MIN) * MIN;
    return Date.UTC(p.year, p.month - 1, p.day + dayOffset, h, m) - offset;
  }
  function postingSlot(now, fmt) {
    for (const d of [0, 1]) for (const [h, m] of SLOTS_ET) {
      const t = etToUtc(now, h, m, d);
      if (now >= t && now <= t + 75 * MIN) return 'Bon moment pour publier : heure de pointe aux États-Unis.';
      if (t > now) return `Prochain bon créneau : ${new Date(t).toDateString() === new Date(now).toDateString() ? '' : 'demain '}${fmt(t)}.`;
    }
    return '';
  }

  /* ---------- Substack: no official API, so rich text to paste in its editor ---------- */
  function mdInline(t) {
    return esc(t)
      .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
      .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2">$1</a>');
  }
  function mdToHtml(md) {
    const out = []; let list = null;
    const close = () => { if (list) { out.push(`</${list}>`); list = null; } };
    const item = (tag, t) => { if (list !== tag) { close(); out.push(`<${tag}>`); list = tag; } out.push(`<li>${mdInline(t)}</li>`); };
    for (const raw of String(md || '').split('\n')) {
      const line = raw.trim(); let m;
      if (/^<!--\s*PAYWALL\s*-->$/i.test(line)) { close(); out.push('<hr><p><em>[Paywall ici : insère le bloc « Paywall » de Substack]</em></p><hr>'); }
      else if (!line) close();
      else if ((m = line.match(/^(#{1,4})\s+(.*)$/))) { close(); out.push(`<h${m[1].length}>${mdInline(m[2])}</h${m[1].length}>`); }
      else if (/^---+$/.test(line)) { close(); out.push('<hr>'); }
      else if ((m = line.match(/^[-*]\s+(.*)$/))) item('ul', m[1]);
      else if ((m = line.match(/^\d+[.)]\s+(.*)$/))) item('ol', m[1]);
      else if ((m = line.match(/^>\s?(.*)$/))) { close(); out.push(`<blockquote>${mdInline(m[1])}</blockquote>`); }
      else { close(); out.push(`<p>${mdInline(line)}</p>`); }
    }
    close();
    return out.join('\n');
  }

  /* ---------- Accounts ---------- */
  const words = (v, by) => [...new Set(String(v || '').split(by).map(x => x.trim()).filter(Boolean))];
  // Same rules as src/utils/account_form.py, checked here so that a mistake shows at once.
  function accountForm(v, id) {
    const one = k => String(v[k] || '').trim().replace(/\s+/g, ' ');
    const link = u => /^https:\/\/[^\s/@]+\.[^\s/@]+(\/\S*)?$/.test(u);
    const bad = (field, error) => ({ field, error });
    const out = {
      account_id: id, name: one('name'), handle: one('handle').replace(/^@?/, '@').replace(/^@$/, ''), niche: one('niche'), tone: one('tone'),
      keywords: words(v.keywords, /[,\n]/), feeds: words(v.feeds, /[,\s]+/), subreddits: words(v.subreddits, /[,\s]+/).map(s => s.replace(/^\/?r\//, '')),
      accent_color: v.accent_color, substack_url: one('substack_url'), content_mode: v.content_mode === 'stories' ? 'stories' : 'news',
    };
    if (!out.name) return bad('name', 'Donne un nom au compte.');
    if (out.handle && !/^@[A-Za-z0-9_]{1,15}$/.test(out.handle)) return bad('handle', 'Le compte X s’écrit @nom, avec des lettres, des chiffres ou _ (15 au maximum).');
    if (!out.niche) return bad('niche', 'Décris le thème en une phrase.');
    if (!out.keywords.length && out.content_mode === 'news') return bad('keywords', 'Il faut au moins un mot-clé pour chercher des idées.');
    if (!out.feeds.every(link)) return bad('feeds', 'Chaque adresse doit commencer par https://');
    if (!out.subreddits.every(s => /^[A-Za-z0-9_]{2,21}$/.test(s))) return bad('subreddits', 'Écris seulement les noms, par exemple : space, astronomy');
    for (const k of ['keywords', 'feeds', 'subreddits']) if (out[k].length > 12) return bad(k, '12 au maximum.');
    if (out.substack_url && !link(out.substack_url)) return bad('substack_url', 'L’adresse doit commencer par https://');
    return { payload: out };
  }

  /* ---------- Data saved by the previous version of the app ---------- */
  function migrate(outbox, edits, ideas, account, now) {
    const ops = [];
    for (const req of Array.isArray(outbox) ? outbox : []) {
      if (!req || !req.action || req.action === 'deploy_only') continue;
      let payload = null;
      try { payload = req.payload ? JSON.parse(req.payload) : null; } catch (e) { continue; }
      const op = { id: newId(), account: req.account_id || account, state: 'waiting', at: new Date(now).toISOString(), action: req.action, idea_id: req.idea_id };
      if (req.action === 'status') { op.status = req.target_status; op.post_url = payload && payload.post_url; }
      else if (req.action === 'edit') op.fields = payload;
      else if (req.action === 'config') op.config = payload;
      else if (req.action === 'metrics') op.metrics = payload && payload.metrics;
      else { op.payload = payload; op.format = req.content_format; }
      ops.push(op);
    }
    for (const [id, local] of Object.entries(edits || {})) {
      const it = ideas.find(i => i.idea_id === id);
      if (!it || !it.draft || it.status === 'published' || !local) continue;
      const fields = {};
      if (Array.isArray(local.tweets) && local.tweets.length && JSON.stringify(local.tweets) !== JSON.stringify(it.draft.tweets)) fields.tweets = local.tweets;
      for (const k of ['x_article_markdown', 'substack_article_markdown', 'subscriber_only_bonus']) {
        if (local[k] && local[k] !== it.draft[k]) fields[k] = local[k];
      }
      if (Object.keys(fields).length) ops.push({ id: newId(), account, state: 'waiting', at: new Date(now).toISOString(), action: 'edit', idea_id: id, fields });
    }
    return ops;
  }

  return {
    QUICK, TITLES, esc, safeUrl, xLength, parseCount, fmtCount, ago, humanError, huntOutcome, criticScore, reviewReason, draftDate, groupIdeas,
    needsResults, newId, addOp, applyOps, nextDispatch, runFor, runActive, reconcile, typicalSeconds, minutesLabel, activity,
    parsePostUrl, postAuthor, accountForm, postIntent, replyIntent, tweetsOf, repliesOf, etToUtc, postingSlot, mdToHtml, migrate, ms,
  };
});
