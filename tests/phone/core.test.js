'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const C = require('../../src/web/phone/core.js');

const NOW = Date.parse('2026-12-22T20:00:00Z');
const iso = min => new Date(NOW + min * 60000).toISOString();
const idea = (id, over) => ({ idea_id: id, status: 'ready', created_at: iso(-60), topic: { title: id }, draft: { created_at: iso(-60), tweets: [id] }, ...over });
const op = (over) => ({ id: C.newId(), account: 'a', state: 'waiting', at: iso(0), ...over });
const run = (rid, over) => ({ id: 1, display_title: `batch ${rid}`, status: 'completed', conclusion: 'success', run_started_at: iso(-2), updated_at: iso(-1), ...over });

test('quick actions share one run, long jobs get their own, order is kept', () => {
  let ops = [
    op({ action: 'status', idea_id: 'i1', status: 'published' }), op({ action: 'edit', idea_id: 'i2', fields: { tweets: ['x'] } }),
    op({ action: 'generate', idea_id: 'i3', format: 'auto' }), op({ action: 'generate', idea_id: 'i4', format: 'auto' }), op({ action: 'hunt_generate' }),
  ];
  const sent = [];
  for (let d = C.nextDispatch(ops); d; d = C.nextDispatch(ops)) { sent.push(d.inputs); ops = ops.map(o => d.ids.includes(o.id) ? { ...o, state: 'sent' } : o); }
  assert.deepEqual(sent.map(s => s.action), ['batch', 'generate', 'hunt_generate']);
  assert.equal(JSON.parse(sent[0].payload).ops.length, 2);
  assert.equal(sent[1].idea_id, 'i3,i4');
});

test('actions of two accounts never share a run', () => {
  const d = C.nextDispatch([op({ action: 'status', idea_id: 'i1', status: 'archived' }), op({ account: 'b', action: 'status', idea_id: 'i2', status: 'archived' })]);
  assert.equal(d.ids.length, 1);
});

test('typing again before sending keeps one edit, with the last text', () => {
  let ops = C.addOp([], op({ action: 'edit', idea_id: 'i1', fields: { tweets: ['a'] } }));
  ops = C.addOp(ops, op({ action: 'edit', idea_id: 'i1', fields: { x_article_markdown: 'long' } }));
  ops = C.addOp(ops, op({ action: 'edit', idea_id: 'i1', fields: { tweets: ['b'] } }));
  assert.equal(ops.length, 1);
  assert.deepEqual(ops[0].fields, { tweets: ['b'], x_article_markdown: 'long' });
});

test('adding the post link keeps the publication time', () => {
  let ops = C.addOp([], op({ action: 'status', idea_id: 'i1', status: 'published', at: iso(-30) }));
  ops = C.addOp(ops, op({ action: 'status', idea_id: 'i1', status: 'published', post_url: 'https://x.com/a/status/12345' }));
  assert.equal(ops.length, 1);
  assert.equal(ops[0].at, iso(-30));
  assert.equal(ops[0].post_url, 'https://x.com/a/status/12345');
});

test('a published post stays published until the build of its run is online', () => {
  const sent = op({ action: 'status', idea_id: 'i1', status: 'published', state: 'sent', rid: 'r1', sentAt: NOW - 3 * 60000 });
  const old = C.reconcile([sent], [run('r1')], iso(-5), NOW);
  assert.equal(old.ops.length, 1);
  assert.equal(C.applyOps({ ideas: [idea('i1')], config: {} }, old.ops, 'a').ideas[0].status, 'published');
  assert.equal(C.reconcile([sent], [run('r1')], iso(-1), NOW).ops.length, 0);
});

test('a run waiting in the queue is not taken for a finished one', () => {
  for (const status of ['queued', 'pending', 'waiting', 'requested', 'in_progress']) {
    const r = C.reconcile([op({ action: 'hunt', state: 'sent', rid: 'r1', sentAt: NOW })], [run('r1', { status, conclusion: null })], iso(0), NOW);
    assert.equal(r.ops[0].state, 'sent', status);
  }
});

test('a run cancelled by GitHub is sent again, one cancelled by the creator is not', () => {
  const runs = [run('r1', { conclusion: 'cancelled' })];
  const sent = op({ action: 'hunt', state: 'sent', rid: 'r1', sentAt: NOW });
  assert.equal(C.reconcile([sent], runs, iso(-9), NOW).ops[0].state, 'waiting');
  assert.equal(C.reconcile([{ ...sent, cancelled: true }], runs, iso(-9), NOW).ops.length, 0);
  const last = C.reconcile([{ ...sent, attempts: 2 }], runs, iso(-9), NOW);
  assert.equal(last.ops.length, 0);
  assert.equal(last.failed.length, 1);
});

test('a failed run is reported once its state is online', () => {
  const sent = op({ action: 'rewrite', state: 'sent', rid: 'r1', sentAt: NOW });
  const r = C.reconcile([sent], [run('r1', { conclusion: 'failure' })], iso(-1), NOW);
  assert.equal(r.ops.length, 0);
  assert.equal(r.failed[0].action, 'rewrite');
});

test('a request lost while the app was closing is found by its id or sent again', () => {
  const half = op({ action: 'hunt', state: 'sending', rid: 'r1', sentAt: NOW - 60000 });
  assert.equal(C.reconcile([half], [run('r1', { status: 'in_progress' })], iso(-9), NOW).ops[0].state, 'sent');
  assert.equal(C.reconcile([half], [], iso(-9), NOW).ops[0].state, 'waiting');
});

test('weak drafts go to review with their reason, old ones are set apart', () => {
  const critic = (verdict, overall_score) => ({ created_at: iso(-60), tweets: ['t'], critic_review: { verdict, overall_score, summary: 'Graphique trompeur' } });
  const g = C.groupIdeas([
    idea('good', { draft: critic('APPROVE', 9.2) }), idea('fine', { draft: critic('REVISE', 8.1) }), idea('weak', { draft: critic('REVISE', 4.2) }),
    idea('invented', { draft: critic('APPROVE', 9.2), review_reason: 'Chiffres absents des sources.' }),
    idea('held', { status: 'queued', error_message: 'Note de 5,8/10 : le graphique est vide.' }),
    idea('old', { draft: { created_at: iso(-5 * 1440), tweets: ['t'] } }), idea('idea', { status: 'queued', draft: null }), idea('gone', { status: 'archived' }),
  ], NOW);
  assert.deepEqual(g.ready.map(i => i.idea_id), ['good', 'fine']);
  assert.deepEqual(g.review.map(i => i.idea_id).sort(), ['held', 'invented', 'weak']);
  assert.deepEqual(g.old.map(i => i.idea_id), ['old']);
  assert.deepEqual(g.ideas.map(i => i.idea_id), ['idea']);
  assert.equal(C.reviewReason(g.review.find(i => i.idea_id === 'held')), 'Note de 5,8/10 : le graphique est vide.');
});

test('raw pipeline errors become plain French', () => {
  assert.match(C.humanError("429 RESOURCE_EXHAUSTED. {'error': {'code': 429}}"), /Quota Gemini/);
  assert.match(C.humanError('ValueError: x'), /a échoué/);
  assert.equal(C.humanError('Run interrompu avant la fin.'), 'Run interrompu avant la fin.');
});

test('a search that broke down is not shown as "no good topic"', () => {
  const broke = "Panne technique : aucun sujet n'a pu être étudié. Relance dans quelques minutes. Détail : ";
  assert.match(C.huntOutcome(broke + '429 RESOURCE_EXHAUSTED'), /^panne technique\. Quota Gemini/);
  assert.equal(C.huntOutcome(broke + 'no source answered'), 'panne technique. Relance dans quelques minutes.');
  assert.equal(C.huntOutcome(''), 'aucun sujet assez fort.');
});

test('results are read the way X shows them', () => {
  for (const [raw, n] of [['12,345', 12345], ['12 345', 12345], ['12.3K', 12300], ['1,2 M', 1200000], ['0', 0], ['', null]]) assert.equal(C.parseCount(raw), n, raw);
  for (const raw of ['-4', 'abc', '1.2.3']) assert.ok(Number.isNaN(C.parseCount(raw)), raw);
});

test('X length counts links as 23 and emoji as 2', () => {
  assert.equal(C.xLength('a https://example.com/' + 'x'.repeat(90)), 25);
  assert.equal(C.xLength('ok 📉'), 5);
  assert.equal(C.xLength('“prix” — 5 €'), 13);
});

test('only http links are rendered, and markdown is escaped', () => {
  assert.equal(C.safeUrl('javascript:alert(1)'), null);
  assert.equal(C.mdToHtml('<img onerror=x> **b**'), '<p>&lt;img onerror=x&gt; <strong>b</strong></p>');
  assert.equal(C.parsePostUrl('https://evil.com/x.com/a/status/12345'), null);
  assert.deepEqual(C.parsePostUrl(' https://x.com/a/status/12345?s=20 '), { url: 'https://x.com/a/status/12345', id: '12345' });
});

test('posting slots follow New York time', () => {
  assert.equal(new Date(C.etToUtc(NOW, 16, 30, 0)).toISOString(), '2026-12-22T21:30:00.000Z');
  assert.equal(new Date(C.etToUtc(Date.parse('2026-07-01T12:00:00Z'), 16, 30, 0)).toISOString(), '2026-07-01T20:30:00.000Z');
});

test('progress never claims to be finished before the result is online', () => {
  const going = run('r', { display_title: 'hunt_generate r', status: 'in_progress', conclusion: null, run_started_at: iso(-30) });
  assert.ok(C.activity([], [going], iso(-60), NOW).percent <= 92);
  const ended = { ...going, status: 'completed', conclusion: 'success', updated_at: iso(-1) };
  assert.equal(C.activity([], [ended], iso(-60), NOW).phase, 'online');
  assert.equal(C.activity([], [ended], iso(-2), NOW), null);
});

test('actions and edits saved by the previous app version are kept', () => {
  const ops = C.migrate(
    [{ action: 'status', idea_id: 'i1', target_status: 'published', payload: '{"post_url":"https://x.com/a/status/12345"}' }, { action: 'generate', idea_id: 'i2', content_format: 'thread' }],
    { i3: { tweets: ['mine'], x_article_markdown: '' }, i4: { tweets: ['i4'] } }, [idea('i3'), idea('i4')], 'a', NOW);
  assert.deepEqual(ops.map(o => [o.action, o.idea_id]), [['status', 'i1'], ['generate', 'i2'], ['edit', 'i3']]);
  assert.equal(ops[0].status, 'published');
  assert.deepEqual(ops[2].fields, { tweets: ['mine'] });
});

test('the account form is cleaned, and a mistake names its field', () => {
  const ok = { name: ' Space  Lab ', handle: 'SpaceLab', niche: 'Space', keywords: 'NASA, asteroid,\nNASA', feeds: 'https://a.substack.com\nhttps://b.org/rss', subreddits: 'r/space, astronomy', accent_color: '#6D28D9', substack_url: '' };
  const { payload } = C.accountForm(ok, 'compte_1');
  assert.equal(payload.name, 'Space Lab');
  assert.equal(payload.handle, '@SpaceLab');
  assert.deepEqual(payload.keywords, ['NASA', 'asteroid']);
  assert.deepEqual(payload.subreddits, ['space', 'astronomy']);
  assert.equal(payload.feeds.length, 2);
  for (const [field, value] of [['name', ' '], ['handle', '@a b'], ['niche', ''], ['keywords', ' , '], ['feeds', 'example.com'], ['subreddits', 'a-b'], ['substack_url', 'http://x.com']]) {
    assert.equal(C.accountForm({ ...ok, [field]: value }, 'compte_1').field, field);
  }
  assert.equal(C.accountForm({ ...ok, handle: '' }, 'compte_1').payload.handle, '');
});

test('the author of a pasted link is read, except in anonymous links', () => {
  assert.equal(C.postAuthor('https://x.com/EquityOpenLab/status/12345'), 'EquityOpenLab');
  assert.equal(C.postAuthor('https://x.com/i/status/12345'), null);
});
