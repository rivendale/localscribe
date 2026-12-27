/* LocalScribe UI — Strict CSP, DOM-only rendering (zero innerHTML sinks). */
(() => {
  'use strict';

  const state = {
    documents: [],
    activeDoc: null,
    activePageIndex: 0,
    dirty: false,
    busyPages: new Set(),
    pendingSaves: new Set(),
    failedDrafts: new Map(),
    openSeq: 0,
  };

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === undefined || v === null || v === false) continue;
        if (k === 'className') node.className = v;
        else if (k === 'text') node.textContent = String(v);
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
        else if (v === true) node.setAttribute(k, '');
        else node.setAttribute(k, String(v));
      }
    }
    for (const child of children) {
      if (child === undefined || child === null || child === false) continue;
      node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
    }
    return node;
  }

  function clearNode(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function currentPage() { return state.activeDoc && Array.isArray(state.activeDoc.pages) ? (state.activeDoc.pages[state.activePageIndex] || null) : null; }

  function setLinkDisabled(linkEl, disabled, href = '#') {
    if (!linkEl) return;
    if (disabled) {
      linkEl.classList.add('disabled-link');
      linkEl.setAttribute('href', '#');
      linkEl.setAttribute('aria-disabled', 'true');
      linkEl.setAttribute('tabindex', '-1');
    } else {
      linkEl.classList.remove('disabled-link');
      linkEl.setAttribute('href', href);
      linkEl.removeAttribute('aria-disabled');
      linkEl.removeAttribute('tabindex');
    }
  }

  async function api(url, opts) {
    const resp = await fetch(url, opts);
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const j = await resp.json();
        if (typeof j.detail === 'string') detail = j.detail;
        else if (Array.isArray(j.detail)) detail = j.detail.map((i) => (i && i.msg ? String(i.msg) : String(i))).join('; ');
      } catch {}
      throw new Error(detail);
    }
    return resp.json();
  }

  function confirmDiscardIfDirty() {
    if (!state.dirty) return true;
    const ok = window.confirm('You have unsaved transcript edits on this page. Discard them?');
    if (ok) {
      const cur = currentPage();
      if (cur) state.failedDrafts.delete(cur.id);
    }
    return ok;
  }

  function switchTab(name) {
    document.querySelectorAll('.tab').forEach((btn) => {
      const active = btn.dataset.tab === name;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    document.querySelectorAll('.panel').forEach((p) => p.classList.toggle('active', p.id === `panel-${name}`));
  }

  function setBadgeUnknown() {
    const badge = document.getElementById('localBadge');
    if (badge) { badge.textContent = 'LOCAL STATUS UNKNOWN'; badge.className = 'badge-local lan'; }
  }

  function renderHealth(data) {
    const badge = document.getElementById('localBadge');
    const llmPill = document.getElementById('llmPill');
    const ocrPill = document.getElementById('ocrPill');
    const isLoopback = data.llm_is_loopback === true;
    if (badge) {
      badge.textContent = isLoopback ? '100% LOCAL' : 'LOCAL + LAN LLM';
      badge.className = isLoopback ? 'badge-local' : 'badge-local lan';
    }
    if (data.llm && data.llm.available) {
      const n = (data.llm.models || []).length;
      llmPill.textContent = `Local LLM (${isLoopback ? 'Loopback' : 'LAN'}): Online (${n})`;
      llmPill.className = isLoopback ? 'pill ok' : 'pill warn';
    } else {
      llmPill.textContent = 'Local LLM: Offline (fallback)';
      llmPill.className = 'pill warn';
    }
    ocrPill.textContent = data.tesseract_available ? 'Tesseract: Ready' : 'Tesseract: Missing';
    ocrPill.className = data.tesseract_available ? 'pill ok' : 'pill warn';
    document.getElementById('vaultPathHint').textContent = `Local vault: ${data.vault_dir}`;
    if (data.config) {
      document.getElementById('cfgBaseUrl').value = data.config.base_url || '';
      document.getElementById('cfgVisionModel').value = data.config.vision_model || '';
    }
  }

  function updateProgressBadgeOnly() {
    const doc = state.activeDoc;
    const prog = document.getElementById('verifyProgress');
    if (!doc || !Array.isArray(doc.pages) || !prog) return;
    const v = doc.pages.filter((p) => p.verified).length;
    prog.textContent = `${v} / ${doc.pages.length} verified`;
    prog.className = v === doc.pages.length ? 'pill ok' : 'pill warn';
  }

  function applyReturnedPageById(docId, updatedPage) {
    if (!state.activeDoc || state.activeDoc.id !== docId || !Array.isArray(state.activeDoc.pages)) return -1;
    const idx = state.activeDoc.pages.findIndex((p) => p.id === updatedPage.id);
    if (idx !== -1) state.activeDoc.pages[idx] = updatedPage;
    return idx;
  }

  function renderDocuments() {
    const host = document.getElementById('docList');
    clearNode(host);
    if (!state.documents.length) {
      host.appendChild(el('p', { className: 'muted', text: 'No documents yet. Upload a scan or PDF on the left.' }));
      return;
    }
    for (const doc of state.documents) {
      host.appendChild(el('div', { className: 'item-card' },
        el('div', null,
          el('strong', { text: doc.title }),
          el('div', { className: 'muted', text: `${doc.doc_type} · ${doc.verified_pages}/${doc.page_count} verified` })
        ),
        el('div', { className: 'row-gap' },
          el('button', { type: 'button', className: 'btn btn-primary btn-sm', text: 'Verify', onclick: () => openDocument(doc.id).catch((e) => { document.getElementById('uploadStatus').textContent = e.message; }) }),
          el('button', {
            type: 'button', className: 'btn btn-danger btn-sm', text: 'Delete',
            onclick: async () => {
              if (!window.confirm(`Delete "${doc.title}" from your local vault?`)) return;
              try {
                await api(`/api/documents/${doc.id}`, { method: 'DELETE' });
                if (state.activeDoc && state.activeDoc.id === doc.id) {
                  for (const p of state.activeDoc.pages || []) { state.failedDrafts.delete(p.id); state.busyPages.delete(p.id); state.pendingSaves.delete(p.id); }
                  state.activeDoc = null; state.activePageIndex = 0; state.dirty = false; renderActivePage();
                }
                await refreshDocuments();
              } catch (err) {
                document.getElementById('uploadStatus').textContent = `Delete failed: ${err.message}`;
              }
            },
          })
        )
      ));
    }
  }

  async function refreshDocuments() {
    const data = await api('/api/documents');
    state.documents = data.documents || [];
    renderDocuments();
  }

  async function openDocument(docId) {
    if (state.pendingSaves.size > 0) { window.alert('Save in progress; wait before switching documents.'); return; }
    if (!confirmDiscardIfDirty()) return;
    const seq = ++state.openSeq;
    const data = await api(`/api/documents/${docId}`);
    if (seq !== state.openSeq) return;
    if (state.pendingSaves.size > 0 || !confirmDiscardIfDirty()) return;
    state.activeDoc = data.document;
    state.activePageIndex = 0;
    state.dirty = false;
    switchTab('verify');
    renderActivePage();
  }

  function renderActivePage(clearStatus = true) {
    const doc = state.activeDoc;
    const img = document.getElementById('scanImage');
    const empty = document.getElementById('scanEmpty');
    const editor = document.getElementById('transcriptEditor');
    const chk = document.getElementById('verifiedCheckbox');
    const dl = document.getElementById('downloadSearchablePdf');
    if (clearStatus) document.getElementById('savePageStatus').textContent = '';

    if (!doc || !doc.pages || !doc.pages.length) {
      document.getElementById('activeDocTitle').textContent = 'Select a document in Vault & Scan';
      document.getElementById('verifyProgress').textContent = '0 / 0 verified';
      document.getElementById('pageIndicator').textContent = 'Page —';
      document.getElementById('prevPageBtn').disabled = true;
      document.getElementById('nextPageBtn').disabled = true;
      document.getElementById('rerunOcrBtn').disabled = true;
      document.getElementById('savePageBtn').disabled = true;
      setLinkDisabled(dl, true);
      img.removeAttribute('src'); img.classList.add('hidden'); empty.classList.remove('hidden');
      editor.value = ''; editor.disabled = true; chk.checked = false; chk.disabled = true;
      document.getElementById('pageEngineBadge').textContent = '—';
      document.getElementById('ocrNotesLine').textContent = '';
      document.getElementById('uncertainBox').classList.add('hidden');
      return;
    }

    const page = doc.pages[state.activePageIndex];
    const busy = state.busyPages.has(page.id);
    document.getElementById('activeDocTitle').textContent = doc.title;
    updateProgressBadgeOnly();
    document.getElementById('pageIndicator').textContent = `Page ${page.page_number} of ${doc.pages.length}`;
    document.getElementById('prevPageBtn').disabled = busy || state.activePageIndex <= 0;
    document.getElementById('nextPageBtn').disabled = busy || state.activePageIndex >= doc.pages.length - 1;
    document.getElementById('rerunOcrBtn').disabled = busy;
    document.getElementById('savePageBtn').disabled = busy;
    setLinkDisabled(dl, false, `/api/documents/${doc.id}/searchable.pdf`);
    img.src = `/api/pages/${page.id}/image?t=${Date.now()}`; img.classList.remove('hidden'); empty.classList.add('hidden');
    const draft = state.failedDrafts.get(page.id);
    editor.disabled = busy; editor.value = draft ? draft.text : (page.verified_text || '');
    chk.disabled = busy; chk.checked = draft ? Boolean(draft.verified) : Boolean(page.verified);
    if (draft) state.dirty = true;
    document.getElementById('pageEngineBadge').textContent = page.ocr_engine || 'unknown';
    document.getElementById('ocrNotesLine').textContent = page.ocr_notes || '';
    const box = document.getElementById('uncertainBox');
    clearNode(box);
    const spans = Array.isArray(page.uncertain_spans) ? page.uncertain_spans : [];
    if (spans.length) {
      box.classList.remove('hidden');
      box.appendChild(el('strong', { text: `${spans.length} uncertain marker(s): ` }));
      box.appendChild(el('span', { text: spans.slice(0, 12).join(', ') + (spans.length > 12 ? '…' : '') }));
    } else box.classList.add('hidden');
  }

  async function init() {
    window.addEventListener('beforeunload', (ev) => { if (state.dirty) { ev.preventDefault(); ev.returnValue = ''; } });
    document.querySelectorAll('.tab').forEach((btn) => btn.addEventListener('click', () => switchTab(btn.dataset.tab)));
    document.getElementById('transcriptEditor').addEventListener('input', () => { state.dirty = true; });
    document.getElementById('verifiedCheckbox').addEventListener('change', () => { state.dirty = true; });
    document.getElementById('zoomToggleBtn').addEventListener('click', () => document.getElementById('scanFrame').classList.toggle('zoomed'));
    document.getElementById('toggleSettingsBtn').addEventListener('click', () => document.getElementById('settingsDrawer').classList.toggle('hidden'));
    document.getElementById('downloadSearchablePdf').addEventListener('click', (ev) => {
      if (ev.currentTarget.classList.contains('disabled-link')) { ev.preventDefault(); return; }
      if (state.dirty && !window.confirm('Unsaved edits will not appear in the downloaded PDF. Continue?')) ev.preventDefault();
    });

    document.getElementById('saveConfigBtn').addEventListener('click', async () => {
      const st = document.getElementById('cfgStatus');
      st.textContent = 'Checking…';
      try {
        const res = await api('/api/config', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ base_url: document.getElementById('cfgBaseUrl').value, vision_model: document.getElementById('cfgVisionModel').value }),
        });
        st.textContent = res.probe && res.probe.available ? 'Connected!' : 'Saved (offline)';
        await api('/api/health').then(renderHealth).catch(setBadgeUnknown);
      } catch (err) { st.textContent = `Blocked: ${err.message}`; }
    });

    document.getElementById('uploadForm').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const input = document.getElementById('uploadFile');
      const btn = document.getElementById('uploadBtn');
      const st = document.getElementById('uploadStatus');
      if (!input.files || !input.files[0]) return;
      const fd = new FormData();
      fd.append('file', input.files[0]);
      fd.append('title', document.getElementById('uploadTitle').value);
      fd.append('doc_type', document.getElementById('uploadType').value);
      fd.append('ocr_engine', document.getElementById('uploadEngine').value);
      btn.disabled = true; st.textContent = 'Transcribing locally…';
      try {
        const res = await api('/api/documents', { method: 'POST', body: fd });
        st.textContent = `Saved "${res.document.title}".`;
        input.value = ''; document.getElementById('uploadTitle').value = '';
        await refreshDocuments().catch(() => {});
        if (!state.dirty && state.pendingSaves.size === 0) await openDocument(res.document.id).catch(() => {});
      } catch (err) { st.textContent = `Error: ${err.message}`; } finally { btn.disabled = false; }
    });

    document.getElementById('prevPageBtn').addEventListener('click', () => {
      if (state.pendingSaves.size === 0 && state.activePageIndex > 0 && confirmDiscardIfDirty()) {
        state.activePageIndex--; state.dirty = false; renderActivePage();
      }
    });
    document.getElementById('nextPageBtn').addEventListener('click', () => {
      if (state.pendingSaves.size === 0 && state.activeDoc && state.activePageIndex < state.activeDoc.pages.length - 1 && confirmDiscardIfDirty()) {
        state.activePageIndex++; state.dirty = false; renderActivePage();
      }
    });

    document.getElementById('rerunOcrBtn').addEventListener('click', async () => {
      const doc = state.activeDoc; const page = currentPage();
      if (!doc || !page) return;
      const stashed = document.getElementById('transcriptEditor').value;
      const stashedChk = document.getElementById('verifiedCheckbox').checked;
      const wasDirty = state.dirty;
      if (!confirmDiscardIfDirty()) return;
      const isProt = Boolean(page.verified) || Boolean(page.manually_edited);
      const replace = isProt ? window.confirm('Replace verified/edited transcript with new OCR?') : false;
      const tid = doc.id; const pid = page.id;
      const st = document.getElementById('savePageStatus');
      state.busyPages.add(pid); renderActivePage(false); st.textContent = 'Re-running OCR…';
      try {
        const eng = document.getElementById('uploadEngine').value || 'auto';
        const res = await api(`/api/pages/${pid}/ocr?engine=${encodeURIComponent(eng)}&replace_verified=${replace ? 'true' : 'false'}`, { method: 'POST' });
        const idx = applyReturnedPageById(tid, res.page);
        state.busyPages.delete(pid);
        const cur = currentPage();
        if (cur && cur.id === pid) {
          if (res.ocr_ok) { state.failedDrafts.delete(pid); state.dirty = false; }
          else if (wasDirty) { state.failedDrafts.set(pid, { text: stashed, verified: stashedChk }); state.dirty = true; }
          renderActivePage(false);
          st.textContent = res.ocr_ok ? 'OCR updated.' : 'OCR failed — existing transcript kept.';
        } else if (idx !== -1) updateProgressBadgeOnly();
        await refreshDocuments().catch(() => {});
      } catch (err) {
        state.busyPages.delete(pid);
        const cur = currentPage();
        if (cur && cur.id === pid) {
          if (wasDirty) { state.failedDrafts.set(pid, { text: stashed, verified: stashedChk }); state.dirty = true; }
          renderActivePage(false); st.textContent = `Error: ${err.message}`;
        }
      }
    });

    document.getElementById('savePageBtn').addEventListener('click', async () => {
      const doc = state.activeDoc; const page = currentPage();
      if (!doc || !page) return;
      const tid = doc.id; const pid = page.id;
      const text = document.getElementById('transcriptEditor').value;
      const chkVal = document.getElementById('verifiedCheckbox').checked;
      const st = document.getElementById('savePageStatus');
      state.busyPages.add(pid); state.pendingSaves.add(pid); renderActivePage(false);
      document.getElementById('transcriptEditor').value = text;
      document.getElementById('verifiedCheckbox').checked = chkVal;
      st.textContent = 'Saving…';
      try {
        const res = await api(`/api/pages/${pid}`, {
          method: 'PATCH', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ verified_text: text, verified: chkVal }),
        });
        state.failedDrafts.delete(pid);
        const idx = applyReturnedPageById(tid, res.page);
        state.busyPages.delete(pid); state.pendingSaves.delete(pid);
        const cur = currentPage();
        if (cur && cur.id === pid) { state.dirty = false; renderActivePage(false); st.textContent = res.page.verified ? 'Saved & verified!' : 'Draft saved.'; }
        else if (idx !== -1) updateProgressBadgeOnly();
        await refreshDocuments().catch(() => {});
      } catch (err) {
        state.failedDrafts.set(pid, { text, verified: chkVal });
        state.busyPages.delete(pid); state.pendingSaves.delete(pid);
        const cur = currentPage();
        if (cur && cur.id === pid) { state.dirty = true; renderActivePage(false); st.textContent = `Save failed (kept locally): ${err.message}`; }
      }
    });

    await Promise.allSettled([
      api('/api/health').then(renderHealth).catch(setBadgeUnknown),
      refreshDocuments(),
    ]);
  }

  init().catch(setBadgeUnknown);
})();
