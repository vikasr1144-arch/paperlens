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
  view: 'discover',
  sortMode: 'ranked',
  accessFilter: 'all',
  splitView: false,
  selectedSources: [],
};

const el = (id) => document.getElementById(id);

const SOURCE_ORDER = [
  'arXiv', 'Semantic Scholar', 'OpenAlex', 'Crossref',
  'DBLP', 'Europe PMC', 'DOAJ', 'PubMed',
];

const SOURCE_LABELS = {
  'arXiv': 'label-arxiv',
  'Semantic Scholar': 'label-s2',
  'OpenAlex': 'label-openalex',
  'Crossref': 'label-crossref',
  'DBLP': 'label-dblp',
  'Europe PMC': 'label-europepmc',
  'DOAJ': 'label-doaj',
  'PubMed': 'label-pubmed',
};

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
    state.accessFilter = 'all';
    state.selectedSources = [
      'arXiv',
      ...(el('opt-s2').checked ? ['Semantic Scholar'] : []),
      ...(el('opt-openalex').checked ? ['OpenAlex'] : []),
      ...(el('opt-crossref').checked ? ['Crossref'] : []),
      ...(el('opt-dblp').checked ? ['DBLP'] : []),
      ...(el('opt-europepmc').checked ? ['Europe PMC'] : []),
      ...(el('opt-doaj').checked ? ['DOAJ'] : []),
      ...(el('opt-pubmed').checked ? ['PubMed'] : []),
    ];
    syncAccessTabs();
    el('empty-state').classList.add('hidden');
    el('search-meta').classList.add('hidden');
    el('source-warning').classList.add('hidden');
    el('source-warning').classList.remove('is-ok');
    el('source-warning').innerHTML = '';
    el('graph-summary').classList.add('hidden');
    el('topic-map-panel').classList.add('hidden');
    el('results-toolbar').classList.add('hidden');
    el('results').innerHTML = Array(6).fill(skeletonHtml()).join('');

    const data = await api('/api/search', {
      method: 'POST',
      body: JSON.stringify({
        query,
        mode: state.mode,
        use_semantic_scholar: el('opt-s2').checked,
        use_openalex: el('opt-openalex').checked,
        use_crossref: el('opt-crossref').checked,
        use_dblp: el('opt-dblp').checked,
        use_europepmc: el('opt-europepmc').checked,
        use_doaj: el('opt-doaj').checked,
        use_pubmed: el('opt-pubmed').checked,
        include_skipped: el('opt-skipped').checked,
      }),
    });
    state.results = data.results;
    state.meta = data.meta;
    renderMeta();
    renderSourceCounts();
    renderWarnings();
    renderGraphSummary();
    renderTopicMap();
    renderResults();
    renderReadingPath();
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
    el('graph-summary').classList.add('hidden');
    el('topic-map-panel').classList.add('hidden');
    el('results-toolbar').classList.add('hidden');
    el('reading-path').innerHTML = '';
    el('reading-path-empty').classList.remove('hidden');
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
  const statuses = Array.isArray(meta.source_statuses) ? meta.source_statuses : [];
  if (!warnings.length && !statuses.length) {
    node.innerHTML = '';
    node.classList.add('hidden');
    node.classList.remove('is-ok');
    return;
  }

  const allOk = warnings.length === 0;
  const chips = statuses.map((item) => {
    const warning = item.warning || {};
    const status = item.status || 'Unavailable';
    const stateClass = item.ok ? (item.count ? 'is-ok' : 'is-empty') : 'is-warn';
    const title = warning.message || item.detail || `${item.source}: ${status}`;
    return `<span class="source-status-chip ${stateClass}" title="${escapeHtml(title)}">
      <span class="source-status-dot" aria-hidden="true"></span>
      ${escapeHtml(item.source)} · ${escapeHtml(status)}
    </span>`;
  }).join('');
  const available = Array.isArray(meta.available_sources)
    ? meta.available_sources.filter(Boolean)
    : [];
  const note = allOk
    ? 'All selected sources responded successfully.'
    : available.length
      ? `Still showing ${escapeHtml(joinSourceNames(available))} results.`
      : 'No source returned results for this search.';

  node.classList.toggle('is-ok', allOk);
  node.innerHTML = `<div class="source-warning-icon" aria-hidden="true">${allOk ? '✓' : '!'}</div>
    <div class="source-warning-body">
      <span class="source-status-label">Source status</span>
      ${chips}
      <span class="source-warning-title">${note}</span>
    </div>`;
  node.classList.remove('hidden');
}

function renderMeta() {
  const meta = state.meta;
  if (!meta) return;
  const sources = SOURCE_ORDER
    .map((name) => `${name}: ${Number((meta.sources || {})[name] || 0)}`)
    .join(' · ');
  const backendLabel = meta.backend === 'fastembed' ? 'FastEmbed' : 'TF-IDF';
  const counts = meta.access_counts || {};
  const ranking = meta.ranking || {};
  const formula = Number.isFinite(Number(ranking.citation_weight))
    ? `${Math.round(Number(ranking.citation_weight) * 100)}% citations + ${Math.round(Number(ranking.semantic_weight) * 100)}% relevance`
    : 'citation-weighted';
  const items = [
    `<span class="meta-item">${meta.fetched} fetched, ${meta.returned} ranked</span>`,
    `<span class="meta-item meta-sources">${escapeHtml(sources)}</span>`,
    `<span class="meta-item">${Number(counts.free || 0)} free · ${Number(counts.paid || 0)} paid</span>`,
    `<span class="meta-item">${escapeHtml(formula)}</span>`,
    `<span class="meta-item">${backendLabel} in ${meta.elapsed_ms} ms</span>`,
  ];
  el('search-meta').innerHTML = items.join('');
  el('search-meta').classList.remove('hidden');
}

function renderSourceCounts() {
  const counts = (state.meta && state.meta.sources) || {};
  Object.entries(SOURCE_LABELS).forEach(([name, id]) => {
    const node = el(id);
    if (!node) return;
    const count = Number(counts[name] || 0);
    node.textContent = `${name} · ${count}`;
    node.title = `${name}: ${count} matching result${count === 1 ? '' : 's'} this search`;
  });
}

function sourceClass(source) {
  const slug = String(source || 'unknown')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '');
  return `source-${slug || 'unknown'}`;
}

function sourceBadgesHtml(paper) {
  const badges = Array.isArray(paper.source_badges) && paper.source_badges.length
    ? paper.source_badges
    : [paper.source || 'Unknown'];
  return badges
    .map((source) => `<span class="source-badge ${sourceClass(source)}">${escapeHtml(source)}</span>`)
    .join('');
}

function scholarUrl(paper) {
  const title = String((paper && paper.title) || '').trim();
  return `https://scholar.google.com/scholar?q=${encodeURIComponent(title)}`;
}

function scholarActionHtml(paper) {
  return `<a class="action-btn action-scholar" href="${escapeHtml(scholarUrl(paper))}" target="_blank" rel="noopener noreferrer">Google Scholar ↗</a>`;
}

function metricText(value, formatter) {
  if (value === null || value === undefined || value === '') return 'N/A';
  const number = Number(value);
  return Number.isFinite(number) && number >= 0 ? formatter(number) : 'N/A';
}

function isDirectPdf(value) {
  const path = String(value || '').split('?')[0].split('#')[0].toLowerCase();
  return Boolean(path && (path.endsWith('.pdf') || path.includes('/pdf/')));
}

function isFreePaper(paper) {
  if (paper.source === 'arXiv') return true;
  if (paper.is_free === true) return true;
  if (paper.oa_url) return true;
  return isDirectPdf(paper.pdf_url);
}

function accessBadge(paper) {
  return isFreePaper(paper)
    ? '<span class="access-badge is-free">FREE / PDF</span>'
    : '<span class="access-badge is-paid">PAID / PAYWALL</span>';
}

function freeFullTextUrl(paper) {
  const candidates = [paper.oa_url, paper.pdf_url, paper.url];
  return candidates.map((value) => String(value || '').trim()).find(Boolean) || '';
}

function accessUrl(paper) {
  return isFreePaper(paper) ? freeFullTextUrl(paper) : paperLink(paper);
}

function accessLinkHtml(paper) {
  const url = accessUrl(paper);
  if (!url) return '<span class="table-muted">Access link unavailable</span>';
  const label = isFreePaper(paper) ? 'Open free full text ↗' : 'Publisher / institutional access ↗';
  return `<a class="access-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
}

function sortedResults() {
  const results = [...state.results];
  if (state.sortMode === 'citations') {
    return results.sort((left, right) => (
      (Number(right.citation_count) || 0) - (Number(left.citation_count) || 0)
      || (Number(right.semantic_score) || 0) - (Number(left.semantic_score) || 0)
      || (Number(right.score) || 0) - (Number(left.score) || 0)
    ));
  }
  if (state.sortMode === 'semantic') {
    return results.sort((left, right) => (
      (Number(right.semantic_score) || 0) - (Number(left.semantic_score) || 0)
      || (Number(left.citation_count) || 0) - (Number(right.citation_count) || 0)
      || (Number(right.score) || 0) - (Number(left.score) || 0)
    ));
  }
  return results.sort((left, right) => (
    (Number(right.final_score) || Number(right.score) / 100 || 0)
    - (Number(left.final_score) || Number(left.score) / 100 || 0)
    || (Number(right.citation_count) || 0) - (Number(left.citation_count) || 0)
    || (Number(right.semantic_score) || 0) - (Number(left.semantic_score) || 0)
  ));
}

function syncAccessTabs() {
  document.querySelectorAll('.access-tab').forEach((button) => {
    button.classList.toggle('active', button.dataset.access === state.accessFilter);
  });
}

function setAccessFilter(filter) {
  state.accessFilter = filter;
  syncAccessTabs();
  renderResults();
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
  const semantic = Number(paper.semantic_score || 0);
  const citationScore = Number(paper.citation_score || 0);
  const influence = paper.influence_score;
  const saved = feedback.action === 'save';
  const skipped = feedback.action === 'skip';
  const citations = metricText(paper.citation_count, (value) => value.toLocaleString());
  const hIndex = metricText(paper.lead_author_h_index, (value) => value.toLocaleString());
  const url = paperLink(paper);
  const free = isFreePaper(paper);
  const freeText = freeFullTextUrl(paper);
  const pdf = free
    ? [paper.pdf_url, paper.oa_url, freeText]
      .map((value) => String(value || '').trim())
      .find(isDirectPdf) || ''
    : '';
  const year = paper.year || 'N/A';
  const venue = paper.category || 'Venue unavailable';
  const title = escapeHtml(paper.title || 'Untitled paper');
  const clusterLabel = paper.cluster_label || '';
  const influenceText = metricText(influence, (value) => `${value.toFixed(0)}/100`);
  const semanticText = metricText(paper.semantic_score, (value) => `${value.toFixed(0)}%`);
  const citationScoreText = metricText(paper.citation_score, (value) => `${value.toFixed(0)}%`);

  const openAction = url
    ? `<a class="action-btn action-open" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">Open Paper ↗</a>`
    : '';
  const pdfAction = pdf
    ? `<a class="action-btn action-pdf" href="${escapeHtml(pdf)}" target="_blank" rel="noopener noreferrer">Free PDF ↗</a>`
    : '';
  const scholarAction = scholarActionHtml(paper);
  const hubBadge = paper.graph_hub
    ? '<span class="influence-badge">Foundational Hub</span>'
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
            <span class="table-score"><span class="score-chip ${scoreClass(score)}">${score.toFixed(0)}</span> rank</span>
          </div>
        </td>
      </tr>
      <tr>
        <th scope="row">Authors</th>
        <td><p class="table-authors">${authorsLine(paper.authors)}</p></td>
      </tr>
      <tr>
        <th scope="row">Source &amp; Access</th>
        <td>
          <div class="badge-row">
            ${sourceBadgesHtml(paper)}
            ${accessBadge(paper)}
            <span class="hindex-badge" title="Lead author h-index">h-index ${escapeHtml(hIndex)}</span>
            ${clusterLabel ? `<span class="cluster-badge">${escapeHtml(clusterLabel)}</span>` : ''}
            ${hubBadge}
          </div>
          <p class="table-metric">${accessLinkHtml(paper)}</p>
        </td>
      </tr>
      <tr>
        <th scope="row">Impact</th>
        <td>
          <div class="impact-grid">
            <div class="impact-metric is-citations">
              <span class="impact-label">Citations</span>
              <span class="impact-value">${escapeHtml(citations)}</span>
              <span class="impact-note">Citation impact ${escapeHtml(citationScoreText)}</span>
            </div>
            <div class="impact-metric is-hindex">
              <span class="impact-label">Lead Author h-index</span>
              <span class="impact-value">${escapeHtml(hIndex)}</span>
              <span class="impact-note">First author</span>
            </div>
            <div class="impact-metric is-influence">
              <span class="impact-label">Graph Influence</span>
              <span class="impact-value">${escapeHtml(influenceText)}</span>
              <span class="impact-note">PageRank 0–100</span>
            </div>
            <div class="impact-metric">
              <span class="impact-label">Semantic Relevance</span>
              <span class="impact-value">${escapeHtml(semanticText)}</span>
              <span class="impact-note">Cosine similarity</span>
            </div>
          </div>
        </td>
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
            ${scholarAction}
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
  const fullUrl = paperLink(paper);
  const free = isFreePaper(paper);
  const pdf = free ? freeFullTextUrl(paper) : '';
  const citations = metricText(paper.citation_count, (value) => value.toLocaleString());
  const hIndex = metricText(paper.lead_author_h_index, (value) => value.toLocaleString());
  const influence = metricText(paper.influence_score, (value) => `${value.toFixed(0)}/100`);
  const cluster = paper.cluster_label || '';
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
        <h3 class="paper-title">${fullUrl ? `<a href="${escapeHtml(fullUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(paper.title)}</a>` : escapeHtml(paper.title)}</h3>
        <div class="paper-score">
          <span class="score-chip ${scoreClass(score)}">${score.toFixed(0)}</span>
          <span class="score-caption">rank</span>
        </div>
      </div>
      <p class="paper-authors">${authorsLine(paper.authors)}</p>
      <p class="paper-meta">
        <span class="source-badge-group">${sourceBadgesHtml(paper)}</span>
        ${accessBadge(paper)}
        ${cluster ? `<span class="cluster-badge">${escapeHtml(cluster)}</span>` : ''}
        <span>${escapeHtml(paper.year || 'Year unavailable')}</span>
        ${paper.category ? `<span>${escapeHtml(paper.category)}</span>` : ''}
        <span class="metric-pill is-citations">Citations <strong>${escapeHtml(citations)}</strong></span>
        <span class="metric-pill is-hindex">Lead Author h-index <strong>${escapeHtml(hIndex)}</strong></span>
        <span class="metric-pill">Influence <strong>${escapeHtml(influence)}</strong></span>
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
        ${pdf ? `<a class="text-link pdf-link" href="${escapeHtml(pdf)}" target="_blank" rel="noopener noreferrer">Free PDF ↗</a>` : ''}
        ${scholarActionHtml(paper)}
      </div>
      ${extras}
    </div>
  </article>`;
}

function updateAccessCounts() {
  const metaCounts = (state.meta && state.meta.access_counts) || {};
  const free = Number.isFinite(Number(metaCounts.free))
    ? Number(metaCounts.free)
    : state.results.filter(isFreePaper).length;
  const paid = Number.isFinite(Number(metaCounts.paid))
    ? Number(metaCounts.paid)
    : state.results.length - free;
  el('count-all').textContent = String(state.results.length);
  el('count-free').textContent = String(free);
  el('count-paid').textContent = String(paid);
}

function resultSectionHtml(title, papers, startIndex, emptyMessage) {
  const tables = papers
    .map((paper, offset) => resultTableHtml(paper, startIndex + offset))
    .join('');
  return `<div class="result-section">
    <div class="result-section-heading">
      <span class="result-section-title">${escapeHtml(title)}</span>
      <span class="result-section-meta">${papers.length} paper${papers.length === 1 ? '' : 's'}</span>
    </div>
    ${tables
      ? `<div class="result-section-list">${tables}</div>`
      : `<div class="empty-state empty-state-compact">${escapeHtml(emptyMessage)}</div>`}
  </div>`;
}

function renderResults() {
  const results = sortedResults();
  updateAccessCounts();
  el('results-toolbar').classList.toggle('hidden', state.results.length === 0);

  if (state.results.length === 0) {
    el('results').innerHTML = '';
    el('empty-state').innerHTML = `<span class="empty-kicker">No matches</span>
      <h2>No papers found for this search</h2>
      <p>Try a broader topic, use different terms, or enable additional sources.</p>`;
    el('empty-state').classList.remove('hidden');
    return;
  }

  if (state.splitView) {
    const free = results.filter(isFreePaper);
    const paid = results.filter((paper) => !isFreePaper(paper));
    el('results').innerHTML = [
      resultSectionHtml('Free / Open Access', free, 0, 'No open-access papers in this result set.'),
      resultSectionHtml('Paid / Paywalled', paid, free.length, 'No paid or publisher-access papers in this result set.'),
    ].join('');
  } else {
    const filtered = state.accessFilter === 'free'
      ? results.filter(isFreePaper)
      : state.accessFilter === 'paid'
        ? results.filter((paper) => !isFreePaper(paper))
        : results;
    const title = state.accessFilter === 'free'
      ? 'Free / Open Access'
      : state.accessFilter === 'paid'
        ? 'Paid / Paywalled'
        : 'All Papers';
    el('results').innerHTML = resultSectionHtml(
      title,
      filtered,
      0,
      state.accessFilter === 'free'
        ? 'No open-access papers in this result set.'
        : 'No paid or publisher-access papers in this result set.',
    );
  }

  const noVisibleResults = !el('results').querySelector('table');
  if (noVisibleResults) {
    el('empty-state').innerHTML = `<span class="empty-kicker">Filtered view</span>
      <h2>No papers match this access filter</h2>
      <p>Choose another tab or switch back to All Papers.</p>`;
    el('empty-state').classList.remove('hidden');
  } else {
    el('empty-state').classList.add('hidden');
  }
}

function renderGraphSummary() {
  const node = el('graph-summary');
  const hubs = (state.meta && state.meta.hubs) || [];
  if (!hubs.length) {
    node.innerHTML = '';
    node.classList.add('hidden');
    return;
  }
  const graph = (state.meta && state.meta.graph) || {};
  const hubHtml = hubs.map((hub) => {
    const paper = state.results.find((item) => item.id === Number(hub.paper_id));
    const url = paper ? paperLink(paper) : '';
    const title = escapeHtml(hub.title);
    const score = `${Number(hub.influence_score || 0).toFixed(0)}/100`;
    const body = `<span class="graph-hub-score" title="Influence score 0–100">${score}</span>
      <span class="graph-hub-title">${title}</span>`;
    return url
      ? `<a class="graph-hub" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" title="${title}">${body}</a>`
      : `<span class="graph-hub" title="${title}">${body}</span>`;
  }).join('');
  const note = graph.mode === 'citation-fallback'
    ? 'Sparse reference graph · citation influence fallback'
    : `PageRank across ${Number(graph.edges || 0)} citation links`;
  node.innerHTML = `<span class="graph-summary-title">Foundational hub papers</span>
    <div class="graph-hub-list">${hubHtml}</div>
    <span class="graph-summary-note">${escapeHtml(note)}</span>`;
  node.classList.remove('hidden');
}

function renderTopicMap() {
  const panel = el('topic-map-panel');
  const map = (state.meta && state.meta.topic_map) || {};
  const points = Array.isArray(map.points) ? map.points : [];
  if (points.length < 2) {
    panel.classList.add('hidden');
    el('topic-map').innerHTML = '';
    return;
  }

  panel.classList.remove('hidden');
  el('topic-map-method').textContent = `${map.method || '2D projection'} · ${points.length} papers · ${Number((map.clusters || []).length)} topics`;
  if (!window.Plotly) {
    el('topic-map').innerHTML = '<div class="topic-map-fallback">Topic map library unavailable. The cluster badges remain visible on each paper.</div>';
    return;
  }

  const palette = ['#1E3A8A', '#047857', '#B45309', '#7C3AED'];
  const labels = new Map((map.clusters || []).map((cluster) => [Number(cluster.id), cluster.label]));
  const groups = new Map();
  points.forEach((point) => {
    const id = Number(point.cluster_id);
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(point);
  });
  const traces = [...groups.entries()].map(([clusterId, clusterPoints], index) => {
    const sizes = clusterPoints.map((point) => 9 + Math.min(7, Math.log10(Number(point.citations || 0) + 1) * 3));
    return {
      type: 'scatter',
      mode: 'markers',
      name: labels.get(clusterId) || `Topic ${clusterId + 1}`,
      x: clusterPoints.map((point) => point.x),
      y: clusterPoints.map((point) => point.y),
      text: clusterPoints.map((point) => escapeHtml(point.title)),
      customdata: clusterPoints.map((point) => [
        Number(point.citations || 0),
        point.h_index === null || point.h_index === undefined ? 'N/A' : point.h_index,
        point.source || 'Unknown',
        point.is_free ? 'Free / Open Access' : 'Paid / Publisher Access',
      ]),
      hovertemplate: '<b>%{text}</b><br>Citations: %{customdata[0]}<br>Lead author h-index: %{customdata[1]}<br>%{customdata[2]} · %{customdata[3]}<extra>%{fullData.name}</extra>',
      marker: {
        size: sizes,
        color: palette[index % palette.length],
        opacity: 0.86,
        line: { color: '#FFFFFF', width: 1 },
      },
    };
  });
  const layout = {
    margin: { l: 24, r: 18, t: 8, b: 34 },
    paper_bgcolor: 'rgba(0,0,0,0)',
    plot_bgcolor: '#FFFFFF',
    font: { family: 'Inter, sans-serif', size: 10, color: '#334155' },
    hovermode: 'closest',
    showlegend: true,
    legend: { orientation: 'h', x: 0, y: 1.08, font: { size: 9.5 } },
    xaxis: { visible: false, fixedrange: true, zeroline: false },
    yaxis: { visible: false, fixedrange: true, zeroline: false },
  };
  window.Plotly.react('topic-map', traces, layout, {
    responsive: true,
    displayModeBar: false,
    displaylogo: false,
  });
}

function renderReadingPath() {
  const stages = (state.meta && state.meta.reading_path) || [];
  const container = el('reading-path');
  const empty = el('reading-path-empty');
  if (!stages.length) {
    container.innerHTML = '';
    empty.classList.remove('hidden');
    return;
  }

  empty.classList.add('hidden');
  container.innerHTML = stages.map((stage, index) => {
    const papers = Array.isArray(stage.papers) ? stage.papers : [];
    const cards = papers.map((paper) => {
      const result = state.results.find((item) => item.id === Number(paper.paper_id));
      const url = result ? paperLink(result) : '';
      const title = escapeHtml(paper.title || 'Untitled paper');
      const titleHtml = url
        ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${title}</a>`
        : title;
      const hIndex = metricText(paper.h_index, (value) => value.toLocaleString());
      const influence = metricText(paper.influence_score, (value) => `${value.toFixed(0)}/100`);
      const citations = metricText(paper.citations, (value) => value.toLocaleString());
      return `<article class="reading-paper">
        <h4 class="reading-paper-title">${titleHtml}</h4>
        <div class="reading-paper-meta">
          <span>${escapeHtml(paper.year || 'Year unavailable')}</span>
          <span>${escapeHtml(paper.source || 'Unknown')}</span>
          <span>Citations ${escapeHtml(citations)}</span>
          <span>h-index ${escapeHtml(hIndex)}</span>
          <span>Influence ${escapeHtml(influence)}</span>
        </div>
        <p class="reading-paper-reason">${escapeHtml(paper.reason || '')}</p>
      </article>`;
    }).join('');
    return `<section class="reading-stage">
      <div class="reading-stage-header">
        <h3 class="reading-stage-title"><span class="reading-stage-number">${index + 1}</span>${escapeHtml(String(stage.title || '').replace(/^Stage \d+ · /, ''))}</h3>
        <p class="reading-stage-description">${escapeHtml(stage.description || '')}</p>
      </div>
      <div class="reading-stage-list">
        ${cards || '<p class="reading-stage-empty">No papers could be assigned to this stage.</p>'}
      </div>
    </section>`;
  }).join('');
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
  ['discover', 'path', 'library', 'history'].forEach((name) => {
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

  el('access-tabs').addEventListener('click', (event) => {
    const button = event.target.closest('.access-tab');
    if (button) setAccessFilter(button.dataset.access);
  });

  el('sort-mode').addEventListener('change', (event) => {
    state.sortMode = event.target.value;
    renderResults();
  });

  el('opt-split').addEventListener('change', (event) => {
    state.splitView = event.target.checked;
    renderResults();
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
