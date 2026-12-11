/* PaperLens frontend. Vanilla JavaScript, no build step. */
'use strict';

const state = {
  user: null,
  status: null,
  mode: 'topic',
  results: [],
  meta: null,
  library: [],
  tagCounts: {},
  activeTag: '',
  libraryQuery: '',
  history: null,
  authMode: 'login',
};

const el = (id) => document.getElementById(id);

/* ------------------------------------------------------------------ */
/* Utilities                                                           */
/* ------------------------------------------------------------------ */
function escapeHtml(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
}

function authorsLine(authors) {
  if (!Array.isArray(authors) || authors.length === 0) return 'Authors unavailable';
  const shown = authors.slice(0, 5).map(escapeHtml).join(', ');
  return shown + (authors.length > 5 ? ` et al. (${authors.length} authors)` : '');
}

function formatDate(value) {
  if (!value) return '';
  const date = new Date(String(value).replace(' ', 'T') + 'Z');
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString();
}

function scoreClass(score) {
  if (score >= 70) return 'score-high';
  if (score >= 45) return 'score-mid';
  if (score >= 25) return 'score-low';
  return 'score-tiny';
}

function toast(message, type = 'success') {
  const node = document.createElement('div');
  node.className = `toast toast-${type}`;
  node.textContent = message;
  el('toast-container').appendChild(node);
  setTimeout(() => node.remove(), 3800);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
  });
  let payload = {};
  try { payload = await response.json(); } catch (_) { /* empty body */ }
  if (!response.ok) throw new Error(payload.error || `Request failed (${response.status})`);
  return payload;
}

/* ------------------------------------------------------------------ */
/* Status, auth and profile                                            */
/* ------------------------------------------------------------------ */
async function loadStatus() {
  state.status = await api('/api/status');
  el('engine-badge').classList.remove('hidden');
  el('engine-label').textContent = state.status.backend === 'fastembed'
    ? `FastEmbed: ${String(state.status.model).split('/').pop()}`
    : 'TF-IDF fallback engine';
  el('engine-badge').title = `${state.status.model}, ${state.status.dimensions} dimensions`;
}

function renderAuth() {
  const user = state.user;
  el('btn-signin').classList.toggle('hidden', Boolean(user));
  el('user-chip').classList.toggle('hidden', !user);
  if (user) {
    el('user-name').textContent = user.is_guest ? `${user.username} (guest)` : user.username;
    el('user-avatar').textContent = user.username.slice(0, 1).toUpperCase();
    el('profile-topic').value = user.research_topic || '';
  }
}

async function ensureGuest() {
  const data = await api('/api/auth/me');
  if (data.user) { state.user = data.user; return; }
  const guest = await api('/api/auth/guest', { method: 'POST' });
  state.user = guest.user;
}

function openAuth() {
  el('auth-modal').classList.remove('hidden');
  el('auth-error').classList.add('hidden');
}

function closeAuth() {
  el('auth-modal').classList.add('hidden');
}

async function submitAuth(event) {
  event.preventDefault();
  const errorNode = el('auth-error');
  errorNode.classList.add('hidden');
  const endpoint = state.authMode === 'login' ? '/api/auth/login' : '/api/auth/register';
  try {
    const data = await api(endpoint, {
      method: 'POST',
      body: JSON.stringify({
        username: el('auth-username').value.trim(),
        password: el('auth-password').value,
      }),
    });
    state.user = data.user;
    closeAuth();
    renderAuth();
    await Promise.all([loadLibrary(), loadHistory()]);
    renderLibrary();
    renderHistory();
    toast(`Signed in as ${data.user.username}.`);
  } catch (error) {
    errorNode.textContent = error.message;
    errorNode.classList.remove('hidden');
  }
}

/* ------------------------------------------------------------------ */
/* Search and results                                                  */
/* ------------------------------------------------------------------ */
function setMode(mode, focus = true) {
  state.mode = mode;
  document.querySelectorAll('.mode-btn').forEach((button) => {
    button.classList.toggle('active', button.dataset.mode === mode);
  });
  const input = el('search-input');
  input.placeholder = mode === 'abstract'
    ? 'Paste the abstract of a paper you want to build on'
    : 'Search by topic, for example: graph neural networks for drug discovery';
  if (focus) input.focus();
}

function setLoading(loading) {
  el('btn-search').disabled = loading;
  el('search-button-label').textContent = loading ? 'Searching...' : 'Search';
  el('search-icon').classList.toggle('is-spinning', loading);
}

function skeletonHtml() {
  return '<div class="skeleton"></div>';
}

async function doSearch() {
  const query = el('search-input').value.trim();
  if (query.length < 3) {
    toast('Enter a topic or abstract of at least 3 characters.', 'warn');
    return;
  }
  setLoading(true);
  try {
    switchView('discover');
    el('empty-state').classList.add('hidden');
    el('search-meta').classList.add('hidden');
    el('source-warning').classList.add('hidden');
    el('source-warning').innerHTML = '';
    el('results').innerHTML = Array(6).fill(skeletonHtml()).join('');

    const data = await api('/api/search', {
      method: 'POST',
      body: JSON.stringify({
        query,
        mode: state.mode,
        use_semantic_scholar: el('opt-s2').checked,
        use_openalex: el('opt-openalex').checked,
        use_crossref: el('opt-crossref').checked,
        include_skipped: el('opt-skipped').checked,
      }),
    });
    state.results = data.results;
    state.meta = data.meta;
    renderMeta();
    renderWarnings();
    renderResults();
    el('count-results').textContent = String(data.results.length);
    await Promise.all([loadLibrary(), loadHistory()]);
    renderLibrary();
    renderHistory();
  } catch (error) {
    state.results = [];
    state.meta = null;
    el('results').innerHTML = '';
    el('source-warning').innerHTML = '';
    el('source-warning').classList.add('hidden');
    el('empty-state').innerHTML = `<span class="empty-kicker">Search error</span>
      <h2>Could not complete the search</h2>
      <p>${escapeHtml(error.message)}</p>`;
    el('empty-state').classList.remove('hidden');
    toast(error.message, 'error');
  } finally {
    setLoading(false);
  }
}

function warningPhrase(warning) {
  if (typeof warning === 'string') return warning;
  if (!warning || typeof warning !== 'object') return 'A source was unavailable';
  const source = warning.source || 'A source';
  if (warning.kind === 'rate_limit' || Number(warning.code) === 429) {
    return `${source} rate-limited (429)`;
  }
  if (warning.kind === 'timeout') return `${source} timed out`;
  if (warning.kind === 'connection') return `${source} could not connect`;
  if (warning.code) return `${source} failed (${warning.code})`;
  return `${source} was unavailable`;
}

function joinSourceNames(names) {
  if (names.length <= 1) return names.join('');
  if (names.length === 2) return `${names[0]} & ${names[1]}`;
  return `${names.slice(0, -1).join(', ')} & ${names[names.length - 1]}`;
}

function renderWarnings() {
  const node = el('source-warning');
  const meta = state.meta || {};
  const warnings = meta.warnings || [];
  if (!warnings.length) {
    node.innerHTML = '';
    node.classList.add('hidden');
    return;
  }

  const failed = new Set(
    warnings
      .map((warning) => (warning && typeof warning === 'object' ? warning.source : ''))
      .filter(Boolean),
  );
  const available = Array.isArray(meta.available_sources)
    ? meta.available_sources.filter(Boolean)
    : ['arXiv', 'Semantic Scholar', 'OpenAlex', 'Crossref']
      .filter((name) => Number((meta.sources || {})[name] || 0) > 0 && !failed.has(name));

  const reasons = warnings.map(warningPhrase).join('; ');
  const outcome = available.length
    ? `showing results from ${joinSourceNames(available)}`
    : 'no results were returned';
  const summary = `${reasons} — ${outcome}`;

  node.innerHTML = `<div class="source-warning-icon" aria-hidden="true">!</div>
    <div class="source-warning-body">
      <p class="source-warning-title">${escapeHtml(summary)}</p>
    </div>`;
  node.classList.remove('hidden');
}

function renderMeta() {
  const meta = state.meta;
  if (!meta) return;
  const sourceOrder = ['arXiv', 'Semantic Scholar', 'OpenAlex', 'Crossref'];
  const sources = sourceOrder
    .map((name) => `${name}: ${Number((meta.sources || {})[name] || 0)}`)
    .join(' · ');
  const backendLabel = meta.backend === 'fastembed' ? 'FastEmbed' : 'TF-IDF';
  const items = [
    `<span class="meta-item">${meta.fetched} fetched, ${meta.returned} ranked</span>`,
    `<span class="meta-item meta-sources">${escapeHtml(sources)}</span>`,
    `<span class="meta-item">${backendLabel} in ${meta.elapsed_ms} ms</span>`,
  ];
  el('search-meta').innerHTML = items.join('');
  el('search-meta').classList.remove('hidden');
}

function sourceClass(source) {
  const slug = String(source || 'unknown')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '');
  return `source-${slug || 'unknown'}`;
}

function metricText(value, formatter) {
  if (value === null || value === undefined || value === '') return 'N/A';
  const number = Number(value);
  return Number.isFinite(number) && number >= 0 ? formatter(number) : 'N/A';
}

function validationHtml(validation) {
  const verified = validation.valid;
  const checks = validation.checks.map((check) =>
    `<li class="${check.ok ? 'ok' : 'fail'}">
       <span class="check-icon">${check.ok ? '✓' : '×'}</span>
       <span>${escapeHtml(check.label)}: ${escapeHtml(check.detail)}</span>
     </li>`).join('');
  return `<details class="validation">
    <summary class="validation-summary ${verified ? 'verified' : 'review'}">
      ${verified ? '✓ Verified Metadata' : 'Needs Review'} <span class="chevron">›</span>
    </summary>
    <div class="validation-panel">
      <p class="validation-title">${verified ? 'All metadata checks passed' : 'Some checks need attention'}</p>
      <ul class="validation-checks">${checks}</ul>
    </div>
  </details>`;
}

function abstractPreview(text, limit = 340) {
  const clean = String(text || '').replace(/\s+/g, ' ').trim();
  if (!clean) return 'No abstract available.';
  return clean.length > limit ? `${clean.slice(0, limit).trimEnd()}…` : clean;
}

function paperLink(paper) {
  const direct = String(paper.url || '').trim();
  if (direct) return direct;
  const doi = String(paper.doi || '')
    .trim()
    .replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, '');
  if (doi) return `https://doi.org/${doi}`;
  if (paper.arxiv_id) return `https://arxiv.org/abs/${paper.arxiv_id}`;
  const pdf = String(paper.pdf_url || '').trim();
  return pdf;
}

function resultTableHtml(paper, index) {
  const feedback = paper.feedback || {};
  const score = Number(paper.score || 0);
  const saved = feedback.action === 'save';
  const skipped = feedback.action === 'skip';
  const citations = metricText(paper.citation_count, (value) => value.toLocaleString());
  const hIndex = metricText(paper.lead_author_h_index, (value) => value.toLocaleString());
  const source = paper.source || 'Unknown';
  const url = paperLink(paper);
  const pdf = paper.pdf_url && paper.pdf_url !== paper.url ? paper.pdf_url : '';
  const year = paper.year || 'N/A';
  const venue = paper.category || 'Venue unavailable';
  const title = escapeHtml(paper.title || 'Untitled paper');

  const openAction = url
    ? `<a class="action-btn action-open" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">Open Paper ↗</a>`
    : '';
  const pdfAction = pdf
    ? `<a class="action-btn action-pdf" href="${escapeHtml(pdf)}" target="_blank" rel="noopener noreferrer">PDF ↗</a>`
    : '';

  return `<table class="paper-table ${skipped ? 'is-skipped' : ''}" data-paper-id="${paper.id}">
    <caption class="sr-only">Paper ${index + 1}: ${title}</caption>
    <tbody>
      <tr>
        <th scope="row">Paper Title</th>
        <td>
          <div class="table-title-row">
            ${url
              ? `<a class="table-title-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${title}</a>`
              : `<span class="table-title-text">${title}</span>`}
            <span class="table-score"><span class="score-chip ${scoreClass(score)}">${score.toFixed(0)}%</span> match</span>
          </div>
        </td>
      </tr>
      <tr>
        <th scope="row">Authors</th>
        <td>
          <p class="table-authors">${authorsLine(paper.authors)}</p>
          <span class="table-metric">Lead Author h-index: ${escapeHtml(hIndex)}</span>
        </td>
      </tr>
      <tr>
        <th scope="row">Source Platform</th>
        <td><span class="source-badge ${sourceClass(source)}">${escapeHtml(source)}</span></td>
      </tr>
      <tr>
        <th scope="row">Year &amp; Venue</th>
        <td class="table-publication">${escapeHtml(year)}<span class="table-separator">·</span>${escapeHtml(venue)}</td>
      </tr>
      <tr>
        <th scope="row">Paper Link</th>
        <td>${url
          ? `<a class="paper-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(url)}</a>`
          : '<span class="table-muted">Link unavailable</span>'}</td>
      </tr>
      <tr>
        <th scope="row">Citations</th>
        <td class="table-citations">${escapeHtml(citations)}</td>
      </tr>
      <tr>
        <th scope="row">Verification</th>
        <td>
          <div class="table-flags">
            ${validationHtml(paper.validation || { valid: false, checks: [] })}
            ${saved ? '<span class="paper-flag">In library</span>' : ''}
            ${skipped ? '<span class="paper-flag">Skipped before</span>' : ''}
          </div>
        </td>
      </tr>
      <tr>
        <th scope="row">Abstract</th>
        <td><p class="abstract-preview">${escapeHtml(abstractPreview(paper.abstract))}</p></td>
      </tr>
      <tr class="paper-table-actions">
        <td colspan="2">
          <div class="table-actions">
            ${openAction}
            ${pdfAction}
            <button type="button" class="action-btn save-action ${saved ? 'is-active' : ''}" data-act="save">${saved ? '★ Saved' : '☆ Save to Library'}</button>
            <button type="button" class="action-btn skip-action ${skipped ? 'is-active' : ''}" data-act="skip">${skipped ? '✕ Skipped' : 'Skip'}</button>
          </div>
        </td>
      </tr>
    </tbody>
  </table>`;
}

function cardHtml(paper, index, options = {}) {
  const isLibrary = Boolean(options.library);
  const feedback = paper.feedback || {};
  const score = Number(paper.score || 0);
  const skipped = feedback.action === 'skip';
  const saved = feedback.action === 'save';
  const pdf = paper.pdf_url || paper.url;
  const fullUrl = paper.url || paper.pdf_url || '';
  const citations = metricText(paper.citation_count, (value) => value.toLocaleString());
  const hIndex = metricText(paper.lead_author_h_index, (value) => value.toLocaleString());
  const actions = isLibrary
    ? '<button type="button" class="action-btn" data-act="remove">Remove from library</button>'
    : `<button type="button" class="action-btn save-action ${saved ? 'is-active' : ''}" data-act="save">${saved ? '★ Saved' : '☆ Save Paper'}</button>
       <button type="button" class="action-btn skip-action ${skipped ? 'is-active' : ''}" data-act="skip">${skipped ? '✕ Skipped' : 'Skip / Not Relevant'}</button>`;

  const extras = isLibrary ? `
    <div class="library-fields">
      <label>Tags
        <input class="field-input" data-field="tags" value="${escapeHtml(feedback.tags || '')}" placeholder="LLM, survey" />
      </label>
      <label>Notes
        <input class="field-input" data-field="notes" value="${escapeHtml(feedback.notes || '')}" placeholder="Read next" />
      </label>
    </div>` : '';

  return `<article class="paper-card ${skipped ? 'is-skipped' : ''}" data-paper-id="${paper.id}">
    <div class="paper-rank">${isLibrary ? '★' : String(index + 1).padStart(2, '0')}</div>
    <div class="paper-main">
      <div class="paper-heading">
        <h3 class="paper-title"><a href="${escapeHtml(paper.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(paper.title)}</a></h3>
        <div class="paper-score">
          <span class="score-chip ${scoreClass(score)}">${score.toFixed(0)}%</span>
          <span class="score-caption">match</span>
        </div>
      </div>
      <p class="paper-authors">${authorsLine(paper.authors)}</p>
      <p class="paper-meta">
        <span class="source-badge ${sourceClass(paper.source)}">Source: ${escapeHtml(paper.source || 'Unknown')}</span>
        <span>${escapeHtml(paper.year || 'Year unavailable')}</span>
        ${paper.category ? `<span>${escapeHtml(paper.category)}</span>` : ''}
        <span class="meta-metric">Citations: ${escapeHtml(citations)}</span>
        <span class="meta-metric">Lead Author h-index: ${escapeHtml(hIndex)}</span>
        ${fullUrl ? `<span class="meta-url"><a class="paper-url" href="${escapeHtml(fullUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(fullUrl)}</a></span>` : ''}
      </p>
      <div class="score-track"><span style="width:${Math.max(2, Math.min(100, score))}%"></span></div>
      <div class="paper-flags">
        ${validationHtml(paper.validation || { valid: false, checks: [] })}
        ${saved ? '<span class="paper-flag">In library</span>' : ''}
        ${skipped ? '<span class="paper-flag">Skipped before</span>' : ''}
      </div>
      <p class="paper-reason">${escapeHtml(paper.reason || '')}</p>
      <details class="abstract">
        <summary>Abstract <span class="chevron">›</span></summary>
        <p>${escapeHtml(paper.abstract || 'No abstract available.')}</p>
      </details>
      <div class="paper-actions">
        ${actions}
        <a class="text-link pdf-link" href="${escapeHtml(pdf)}" target="_blank" rel="noopener noreferrer">PDF / Source ↗</a>
      </div>
      ${extras}
    </div>
  </article>`;
}

function renderResults() {
  el('results').innerHTML = state.results
    .map((paper, index) => resultTableHtml(paper, index))
    .join('');
  if (state.results.length === 0) {
    el('empty-state').innerHTML = `<span class="empty-kicker">No matches</span>
      <h2>No papers found for this search</h2>
      <p>Try a broader topic, use different terms, or enable additional sources.</p>`;
    el('empty-state').classList.remove('hidden');
  }
}

async function handlePaperAction(button, paper) {
  const action = button.dataset.act;
  const current = paper.feedback && paper.feedback.action;
  try {
    if (action === 'remove') {
      await api(`/api/feedback/${paper.id}`, { method: 'DELETE' });
      paper.feedback = null;
      toast('Removed from your library.');
    } else if (current === action) {
      await api(`/api/feedback/${paper.id}`, { method: 'DELETE' });
      paper.feedback = null;
      toast(`Removed from ${action === 'save' ? 'saved library' : 'skip list'}.`);
    } else {
      await api('/api/feedback', {
        method: 'POST',
        body: JSON.stringify({ paper_id: paper.id, action, score: paper.score || 0 }),
      });
      paper.feedback = { action, score: paper.score || 0, tags: '', notes: '' };
      toast(action === 'save' ? 'Saved to your library.' : 'Marked as not relevant.');
    }
    if (state.view === 'discover') renderResults();
    await Promise.all([loadLibrary(), loadHistory()]);
    renderLibrary();
    renderHistory();
  } catch (error) {
    toast(error.message, 'error');
  }
}

/* ------------------------------------------------------------------ */
/* Library and history                                                 */
/* ------------------------------------------------------------------ */
async function loadLibrary() {
  const data = await api('/api/library');
  state.library = data.papers;
  state.tagCounts = data.tag_counts || {};
}

function renderLibrary() {
  const query = state.libraryQuery.trim().toLowerCase();
  const filtered = state.library.filter((paper) => {
    const tags = (paper.feedback && paper.feedback.tags) || '';
    const matchesTag = !state.activeTag || tags.split(',').map((tag) => tag.trim()).includes(state.activeTag);
    const haystack = `${paper.title} ${tags} ${(paper.authors || []).join(' ')}`.toLowerCase();
    return matchesTag && (!query || haystack.includes(query));
  });

  el('count-library').textContent = String(state.library.length);
  el('library-empty').classList.toggle('hidden', filtered.length > 0);
  el('library-empty').textContent = state.library.length === 0
    ? 'No saved papers yet. Use Save Paper on any result to build your library.'
    : 'No saved papers match this filter.';
  el('library-list').innerHTML = filtered.map((paper, index) => cardHtml(paper, index, { library: true })).join('');

  const tags = Object.entries(state.tagCounts).sort((a, b) => b[1] - a[1]);
  el('tag-chips').innerHTML = tags.map(([tag, count]) =>
    `<button type="button" class="example-chip ${state.activeTag === tag ? 'active' : ''}" data-tag="${escapeHtml(tag)}">${escapeHtml(tag)} (${count})</button>`
  ).join('');
}

async function loadHistory() {
  state.history = await api('/api/history');
}

function renderHistory() {
  const history = state.history;
  if (!history) return;
  const searches = history.searches || [];
  el('history-searches').innerHTML = searches.length
    ? searches.map((item) => `<div class="history-row">
        <span class="history-query">${escapeHtml(item.query)}</span>
        <span class="history-meta">${escapeHtml(item.mode)}, ${item.result_count} results, ${formatDate(item.created_at)}</span>
      </div>`).join('')
    : '<p class="history-empty">No searches yet.</p>';

  const savedCount = (history.saved || []).length;
  const skippedCount = (history.skipped || []).length;
  el('history-summary').innerHTML = `
    <div class="stat"><span class="stat-value">${searches.length}</span><span class="stat-label">searches</span></div>
    <div class="stat"><span class="stat-value">${savedCount}</span><span class="stat-label">saved</span></div>
    <div class="stat"><span class="stat-value">${skippedCount}</span><span class="stat-label">skipped</span></div>`;

  const items = [
    ...(history.saved || []).map((paper) => ({ paper, action: 'save' })),
    ...(history.skipped || []).map((paper) => ({ paper, action: 'skip' })),
  ];
  el('history-feedback').innerHTML = items.length
    ? items.map(({ paper, action }) => `<div class="feedback-row">
        <span class="feedback-tag ${action}">${action === 'save' ? 'saved' : 'skipped'}</span>
        <span class="feedback-title">${escapeHtml(paper.title)}</span>
      </div>`).join('')
    : '<p class="history-empty">No feedback recorded yet.</p>';
}

function switchView(view) {
  state.view = view;
  document.querySelectorAll('.view-tab').forEach((button) => {
    button.classList.toggle('active', button.dataset.view === view);
  });
  ['discover', 'library', 'history'].forEach((name) => {
    el(`view-${name}`).classList.toggle('hidden', name !== view);
  });
  if (view === 'library') loadLibrary().then(renderLibrary).catch((error) => toast(error.message, 'error'));
  if (view === 'history') loadHistory().then(renderHistory).catch((error) => toast(error.message, 'error'));
}

/* ------------------------------------------------------------------ */
/* Event wiring                                                        */
/* ------------------------------------------------------------------ */
function bindEvents() {
  el('btn-search').addEventListener('click', doSearch);
  el('search-input').addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      doSearch();
    }
  });
  document.querySelectorAll('.mode-btn').forEach((button) => {
    button.addEventListener('click', () => setMode(button.dataset.mode));
  });
  document.querySelectorAll('.example-chip[data-example]').forEach((button) => {
    button.addEventListener('click', () => {
      el('search-input').value = button.dataset.example;
      setMode(state.mode);
      doSearch();
    });
  });
  document.querySelectorAll('.view-tab').forEach((button) => {
    button.addEventListener('click', () => switchView(button.dataset.view));
  });

  el('results').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-act]');
    if (!button) return;
    const card = button.closest('[data-paper-id]');
    const paper = state.results.find((item) => item.id === Number(card.dataset.paperId));
    if (paper) handlePaperAction(button, paper);
  });

  el('library-list').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-act]');
    if (!button) return;
    const card = button.closest('[data-paper-id]');
    const paper = state.library.find((item) => item.id === Number(card.dataset.paperId));
    if (paper) handlePaperAction(button, paper);
  });

  el('library-list').addEventListener('change', async (event) => {
    const input = event.target.closest('input[data-field]');
    if (!input) return;
    const card = input.closest('[data-paper-id]');
    const paper = state.library.find((item) => item.id === Number(card.dataset.paperId));
    if (!paper) return;
    try {
      await api(`/api/feedback/${paper.id}`, {
        method: 'PATCH',
        body: JSON.stringify({
          tags: input.dataset.field === 'tags' ? input.value : (paper.feedback.tags || ''),
          notes: input.dataset.field === 'notes' ? input.value : (paper.feedback.notes || ''),
        }),
      });
      if (input.dataset.field === 'tags') paper.feedback.tags = input.value;
      else paper.feedback.notes = input.value;
      await loadLibrary();
      renderLibrary();
    } catch (error) {
      toast(error.message, 'error');
    }
  });

  el('library-filter').addEventListener('input', (event) => {
    state.libraryQuery = event.target.value;
    renderLibrary();
  });
  el('tag-chips').addEventListener('click', (event) => {
    const chip = event.target.closest('button[data-tag]');
    if (!chip) return;
    state.activeTag = state.activeTag === chip.dataset.tag ? '' : chip.dataset.tag;
    renderLibrary();
  });

  el('btn-signin').addEventListener('click', openAuth);
  el('btn-close-auth').addEventListener('click', closeAuth);
  el('auth-modal').addEventListener('click', (event) => {
    if (event.target === el('auth-modal')) closeAuth();
  });
  document.querySelectorAll('.auth-mode').forEach((button) => {
    button.addEventListener('click', () => {
      state.authMode = button.dataset.authMode;
      document.querySelectorAll('.auth-mode').forEach((item) => item.classList.toggle('active', item === button));
      const register = state.authMode === 'register';
      el('auth-submit').textContent = register ? 'Create account' : 'Sign in';
      el('auth-password').autocomplete = register ? 'new-password' : 'current-password';
    });
  });
  el('auth-form').addEventListener('submit', submitAuth);
  el('btn-guest').addEventListener('click', async () => {
    try {
      const data = await api('/api/auth/guest', { method: 'POST' });
      state.user = data.user;
      closeAuth();
      renderAuth();
      toast('Guest mode enabled. Your feedback is saved locally.');
    } catch (error) {
      toast(error.message, 'error');
    }
  });
  el('btn-signout').addEventListener('click', async () => {
    try {
      await api('/api/auth/logout', { method: 'POST' });
      await ensureGuest();
      renderAuth();
      await Promise.all([loadLibrary(), loadHistory()]);
      renderLibrary();
      renderHistory();
      toast('Signed out. Guest mode enabled.');
    } catch (error) {
      toast(error.message, 'error');
    }
  });

  el('btn-save-topic').addEventListener('click', async () => {
    try {
      const data = await api('/api/profile', {
        method: 'POST',
        body: JSON.stringify({ research_topic: el('profile-topic').value }),
      });
      state.user = data.user;
      toast('Research topic saved. Future rankings are personalised.');
    } catch (error) {
      toast(error.message, 'error');
    }
  });
}

/* ------------------------------------------------------------------ */
/* Bootstrap                                                          */
/* ------------------------------------------------------------------ */
document.addEventListener('DOMContentLoaded', async () => {
  bindEvents();
  setMode('topic', false);
  try {
    await ensureGuest();
    renderAuth();
    await Promise.all([loadStatus(), loadLibrary(), loadHistory()]);
    renderLibrary();
    renderHistory();
  } catch (error) {
    toast(`Startup error: ${error.message}`, 'error');
  }
});
