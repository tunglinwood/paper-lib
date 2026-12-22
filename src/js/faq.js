import { fetchFaq, searchFaq, updateFaq, updateFaqItem, createFaqItem, searchFaqReferences } from './api.js';
import { requireAdmin, logout, fetchCurrentUser, apiFetch } from './auth.js';
import { escapeHtml } from './utils/helpers.js';

// ─────────────────────────────────────────────────────────────
// Constants
// ─────────────────────────────────────────────────────────────
const TOAST_UI_TIMEOUT_MS = 10000;

// 1–5 size presets: each level sets cards per row and base font size.
const SCALE_PRESETS = [
    { columns: 5, fontSize: '0.85rem' },
    { columns: 4, fontSize: '0.92rem' },
    { columns: 3, fontSize: '1rem' },
    { columns: 2, fontSize: '1.08rem' },
    { columns: 1, fontSize: '1.16rem' },
];
const DEFAULT_SCALE_LEVEL = 3;

// ─────────────────────────────────────────────────────────────
// State
// ─────────────────────────────────────────────────────────────
let faqData = { items: [] };
let toastUiReady = false;
let markedReady = false;
let itemEditor = null;
let editingItemIndex = -1;
let itemsChanged = false;
let lastSavedAt = null;
let currentSearchQuery = '';
let searchDebounceTimer = null;
let scaleLevel = DEFAULT_SCALE_LEVEL;
let batchDeleteMode = false;
let selectedForDelete = new Set();

// ─────────────────────────────────────────────────────────────
// DOM refs
// ─────────────────────────────────────────────────────────────
const itemsListEl = document.getElementById('faqItemsList');
const searchResultsEl = document.getElementById('faqSearchResults');
const loaderEl = document.getElementById('faqLoader');
const errorEl = document.getElementById('faqError');
const saveBtn = document.getElementById('saveBtn');
const cancelBtn = document.getElementById('cancelBtn');
const addItemBtn = document.getElementById('addItemBtn');
const saveStatus = document.getElementById('saveStatus');
const lastSavedEl = document.getElementById('lastSaved');
const searchInput = document.getElementById('faqSearchInput');
const searchBtn = document.getElementById('faqSearchBtn');
const cardScaleSlider = document.getElementById('cardScaleSlider');
const cardScaleValue = document.getElementById('cardScaleValue');
const batchDeleteBtn = document.getElementById('batchDeleteBtn');
const cancelBatchBtn = document.getElementById('cancelBatchBtn');

const itemModal = document.getElementById('itemEditorModal');
const itemModalClose = document.getElementById('itemModalClose');
const itemModalCancel = document.getElementById('itemModalCancel');
const itemModalSave = document.getElementById('itemModalSave');
const itemQuestionInput = document.getElementById('itemQuestionInput');
const itemAnswerEditorEl = document.getElementById('itemAnswerEditor');
const itemReferencesInput = document.getElementById('itemReferencesInput');

// ─────────────────────────────────────────────────────────────
// Initialization
// ─────────────────────────────────────────────────────────────
async function init() {
    if (!requireAdmin()) return;
    const user = await fetchCurrentUser();
    const authUserEl = document.getElementById('authUser');
    if (authUserEl && user) authUserEl.textContent = user.username;

    document.getElementById('logoutBtn').addEventListener('click', () => {
        logout();
        window.location.href = '/login';
    });

    saveBtn.addEventListener('click', saveFaq);
    cancelBtn.addEventListener('click', cancelEdit);
    addItemBtn.addEventListener('click', () => openItemModal(-1));
    batchDeleteBtn?.addEventListener('click', onBatchDeleteAction);
    cancelBatchBtn?.addEventListener('click', exitBatchDeleteMode);
    initRefAutocomplete();

    itemModalClose?.addEventListener('click', closeItemModal);
    itemModalCancel?.addEventListener('click', closeItemModal);
    itemModalSave?.addEventListener('click', saveItemModal);
    itemModal?.addEventListener('click', (e) => {
        if (e.target === itemModal) closeItemModal();
    });

    searchBtn.addEventListener('click', doSearch);
    searchInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            clearTimeout(searchDebounceTimer);
            doSearch();
        }
    });
    searchInput.addEventListener('input', () => {
        clearTimeout(searchDebounceTimer);
        const q = searchInput.value.trim();
        if (!q) return;
        searchDebounceTimer = setTimeout(() => doSearch(q), 300);
    });

    cardScaleSlider?.addEventListener('input', (e) => {
        scaleLevel = parseInt(e.target.value, 10);
        applyCardWidth();
    });

    setupBeforeUnloadGuard();

    showLoading(true);
    try {
        await Promise.all([loadToastUI(), loadMarked()]);
        await loadFaq();
        applyCardWidth();
        renderItemsList();
        updateLastSaved();
    } catch (err) {
        console.error('Failed to initialize FAQ:', err);
        showError('Failed to load FAQ.');
    } finally {
        showLoading(false);
    }
}

// ─────────────────────────────────────────────────────────────
// Script loaders
// ─────────────────────────────────────────────────────────────
function loadMarked() {
    return new Promise((resolve, reject) => {
        if (typeof marked !== 'undefined') {
            markedReady = true;
            resolve();
            return;
        }

        const script = document.querySelector('script[src*="marked.min.js"]');
        if (!script) {
            reject(new Error('marked script tag not found'));
            return;
        }

        const onLoad = () => {
            cleanup();
            if (typeof marked !== 'undefined') {
                markedReady = true;
                resolve();
            } else {
                reject(new Error('marked global not available after load'));
            }
        };

        const onError = () => {
            cleanup();
            reject(new Error('Failed to load marked from CDN'));
        };

        const timer = setTimeout(() => {
            cleanup();
            reject(new Error('marked load timed out'));
        }, TOAST_UI_TIMEOUT_MS);

        function cleanup() {
            clearTimeout(timer);
            script.removeEventListener('load', onLoad);
            script.removeEventListener('error', onError);
        }

        script.addEventListener('load', onLoad);
        script.addEventListener('error', onError);

        const poll = setInterval(() => {
            if (typeof marked !== 'undefined') {
                clearInterval(poll);
                cleanup();
                markedReady = true;
                resolve();
            }
        }, 50);
        setTimeout(() => clearInterval(poll), TOAST_UI_TIMEOUT_MS + 100);
    });
}

function loadToastUI() {
    return new Promise((resolve, reject) => {
        if (typeof toastui !== 'undefined' && toastui.Editor) {
            toastUiReady = true;
            resolve();
            return;
        }

        const script = document.querySelector('script[src*="toastui-editor-all.min.js"]');
        if (!script) {
            reject(new Error('Toast UI Editor script tag not found'));
            return;
        }

        const onLoad = () => {
            cleanup();
            if (typeof toastui !== 'undefined' && toastui.Editor) {
                toastUiReady = true;
                resolve();
            } else {
                reject(new Error('Toast UI Editor global not available after load'));
            }
        };

        const onError = () => {
            cleanup();
            reject(new Error('Failed to load Toast UI Editor from CDN'));
        };

        const timer = setTimeout(() => {
            cleanup();
            reject(new Error(`Toast UI Editor load timed out after ${TOAST_UI_TIMEOUT_MS}ms`));
        }, TOAST_UI_TIMEOUT_MS);

        function cleanup() {
            clearTimeout(timer);
            script.removeEventListener('load', onLoad);
            script.removeEventListener('error', onError);
        }

        script.addEventListener('load', onLoad);
        script.addEventListener('error', onError);

        const poll = setInterval(() => {
            if (typeof toastui !== 'undefined' && toastui.Editor) {
                clearInterval(poll);
                cleanup();
                toastUiReady = true;
                resolve();
            }
        }, 50);
        setTimeout(() => clearInterval(poll), TOAST_UI_TIMEOUT_MS + 100);
    });
}

// ─────────────────────────────────────────────────────────────
// Data loading
// ─────────────────────────────────────────────────────────────
async function loadFaq() {
    const data = await fetchFaq();
    faqData = data;
    lastSavedAt = new Date();
}

// ─────────────────────────────────────────────────────────────
// Card width / scale control
// ─────────────────────────────────────────────────────────────
function applyCardWidth() {
    const preset = SCALE_PRESETS[scaleLevel - 1] || SCALE_PRESETS[DEFAULT_SCALE_LEVEL - 1];
    [itemsListEl, searchResultsEl].forEach(el => {
        if (!el) return;
        // Remove any previous scale-* class.
        for (let i = 1; i <= SCALE_PRESETS.length; i++) {
            el.classList.remove(`scale-${i}`);
        }
        el.classList.add(`scale-${scaleLevel}`);
        el.style.setProperty('--faq-card-font-size', preset.fontSize);
    });
    if (cardScaleValue) {
        cardScaleValue.textContent = scaleLevel;
    }
}

// ─────────────────────────────────────────────────────────────
// Items rendering
// ─────────────────────────────────────────────────────────────
function renderItemsList() {
    if (!faqData.items) return;
    itemsListEl.innerHTML = '';
    itemsListEl.style.display = 'block';
    searchResultsEl.style.display = 'none';

    if (faqData.items.length === 0) {
        itemsListEl.innerHTML = '<p class="faq-empty">No FAQ items found.</p>';
        return;
    }

    faqData.items.forEach((item, idx) => {
        itemsListEl.appendChild(renderCard(item, idx));
    });
}

function renderCard(item, idx) {
    const card = document.createElement('div');
    card.className = 'faq-item-card';
    if (batchDeleteMode) {
        card.classList.add('batch-delete-mode');
        if (selectedForDelete.has(idx)) {
            card.classList.add('selected-for-delete');
        }
    }
    card.draggable = !batchDeleteMode;
    card.dataset.index = idx;

    const refs = item.references || [];
    const checkboxHtml = batchDeleteMode
        ? `<label class="faq-batch-checkbox"><input type="checkbox" data-action="toggle-batch-delete" data-index="${idx}" ${selectedForDelete.has(idx) ? 'checked' : ''}></label>`
        : '';

    // Render references as markdown so hyperlinks like [Title](https://...) are clickable.
    const refsHtml = refs.length
        ? `<div class="faq-item-references"><div class="faq-item-references-label">References:</div><ul>${
            refs.map(ref => `<li>${markedReady ? marked.parseInline(escapeHtml(ref)) : escapeHtml(ref)}</li>`).join('')
        }</ul></div>`
        : '';

    card.innerHTML = `
        ${checkboxHtml}
        <div class="faq-item-header">
            <span class="faq-item-number">#${idx + 1}</span>
            <h3 class="faq-item-question">${escapeHtml(item.question || '')}</h3>
        </div>
        <div class="faq-item-answer-full">${markedReady ? marked.parse(item.answer_markdown || '', { breaks: true }) : escapeHtml(item.answer_markdown || '')}</div>
        ${refsHtml}
    `;

    card.addEventListener('click', (e) => onCardClick(e, idx));

    if (!batchDeleteMode) {
        attachDragHandlers(card);
    }
    return card;
}

function onCardClick(e, idx) {
    // Reference links open in a new tab and must not trigger the editor.
    const anchor = e.target.closest('a');
    if (anchor) {
        e.preventDefault();
        e.stopPropagation();
        window.open(anchor.href, '_blank', 'noopener');
        return;
    }
    // Checkbox clicks toggle selection in batch-delete mode; do not open editor.
    const checkbox = e.target.closest('[data-action="toggle-batch-delete"]');
    if (checkbox) {
        toggleBatchSelection(idx, checkbox.checked);
        return;
    }
    if (batchDeleteMode) {
        // Clicking the card body toggles the checkbox.
        const cb = e.currentTarget.querySelector('[data-action="toggle-batch-delete"]');
        if (cb) {
            cb.checked = !cb.checked;
            toggleBatchSelection(idx, cb.checked);
        }
        return;
    }
    openItemModal(idx);
}

function toggleBatchSelection(idx, isSelected) {
    if (isSelected) {
        selectedForDelete.add(idx);
    } else {
        selectedForDelete.delete(idx);
    }
    updateBatchDeleteUI();
    // Re-render just the card styling without rebuilding the whole list.
    const card = itemsListEl.querySelector(`.faq-item-card[data-index="${idx}"]`);
    if (card) {
        card.classList.toggle('selected-for-delete', isSelected);
    }
}

function onBatchDeleteAction() {
    if (batchDeleteMode) {
        doBatchDelete();
    } else {
        enterBatchDeleteMode();
    }
}

function enterBatchDeleteMode() {
    batchDeleteMode = true;
    selectedForDelete.clear();
    updateBatchDeleteUI();
    renderItemsList();
}

function exitBatchDeleteMode() {
    batchDeleteMode = false;
    selectedForDelete.clear();
    updateBatchDeleteUI();
    renderItemsList();
}

function updateBatchDeleteUI() {
    if (batchDeleteMode) {
        batchDeleteBtn.textContent = `Delete Selected (${selectedForDelete.size})`;
        batchDeleteBtn.classList.add('danger');
        cancelBatchBtn.style.display = '';
    } else {
        batchDeleteBtn.textContent = 'Batch Delete';
        batchDeleteBtn.classList.remove('danger');
        cancelBatchBtn.style.display = 'none';
    }
}

function doBatchDelete() {
    if (selectedForDelete.size === 0) {
        alert('No items selected.');
        return;
    }
    const selectedQuestions = Array.from(selectedForDelete)
        .sort((a, b) => a - b)
        .map(idx => `"${faqData.items[idx]?.question || ''}"`)
        .join('\n');
    const ok = confirm(`Delete ${selectedForDelete.size} selected items?\n\n${selectedQuestions}`);
    if (!ok) return;

    // Delete from highest index to lowest so removals don't shift remaining indices.
    const indices = Array.from(selectedForDelete).sort((a, b) => b - a);
    indices.forEach(idx => {
        if (idx >= 0 && idx < faqData.items.length) {
            faqData.items.splice(idx, 1);
        }
    });
    faqData.items.forEach((it, idx) => { it.id = idx + 1; });

    itemsChanged = true;
    selectedForDelete.clear();
    updateBatchDeleteUI();
    updateDirtyIndicator();
    renderItemsList();
}

function attachDragHandlers(el) {
    el.addEventListener('dragstart', onDragStart);
    el.addEventListener('dragover', onDragOver);
    el.addEventListener('drop', onDrop);
    el.addEventListener('dragend', onDragEnd);
    el.addEventListener('dragenter', onDragEnter);
    el.addEventListener('dragleave', onDragLeave);
}

// ─────────────────────────────────────────────────────────────
// Search
// ─────────────────────────────────────────────────────────────
async function doSearch(query) {
    const q = (typeof query === 'string' ? query : searchInput.value).trim();
    if (!q) {
        renderItemsList();
        return;
    }
    currentSearchQuery = q;
    searchInput.value = q;

    itemsListEl.style.display = 'none';
    searchResultsEl.style.display = 'block';
    searchResultsEl.innerHTML = '<p class="faq-loading">Searching...</p>';

    try {
        const data = await searchFaq(q, 10);
        renderSearchResults(data);
    } catch (err) {
        console.error('Search failed:', err);
        searchResultsEl.innerHTML = '<p class="faq-error">Search failed.</p>';
    }
}

function renderSearchResults(data) {
    searchResultsEl.innerHTML = '';

    if (!data.results || data.results.length === 0) {
        searchResultsEl.innerHTML = '<p class="faq-empty">No results.</p>';
        return;
    }

    data.results.forEach((r) => {
        const resultEl = document.createElement('div');
        resultEl.className = 'faq-result';
        resultEl.innerHTML = `
            <div class="faq-result-scores">
                <span>similarity: ${r.similarity}</span>
                <span>rerank: ${r.rerank_score}</span>
            </div>
            <h3 class="faq-question">${r.id}. ${escapeHtml(r.question)}</h3>
            <div class="faq-item-answer-full">${markedReady ? marked.parse(r.answer_markdown || '', { breaks: true }) : escapeHtml(r.answer_markdown || '')}</div>
        `;
        searchResultsEl.appendChild(resultEl);
    });
}

// ─────────────────────────────────────────────────────────────
// Item editor modal
// ─────────────────────────────────────────────────────────────
// ─────────────────────────────────────────────────────────────
// Reference autocomplete (references textarea in item modal)
// ─────────────────────────────────────────────────────────────
const refAutocomplete = {
    dropdown: null,
    items: [],
    activeIndex: -1,
    open: false,
    debounceTimer: null,
    requestSeq: 0,
};

function initRefAutocomplete() {
    if (refAutocomplete.dropdown) return;
    const ta = itemReferencesInput;
    const wrap = ta.parentElement;
    if (!wrap) return;
    wrap.style.position = 'relative';
    const dd = document.createElement('div');
    dd.className = 'faq-ref-suggestions';
    dd.style.display = 'none';
    wrap.appendChild(dd);
    refAutocomplete.dropdown = dd;

    ta.addEventListener('input', onRefInput);
    ta.addEventListener('keydown', onRefKeydown);
    ta.addEventListener('blur', () => setTimeout(closeRefSuggestions, 150));
}

function currentRefLine() {
    const ta = itemReferencesInput;
    const pos = ta.selectionStart ?? ta.value.length;
    const before = ta.value.slice(0, pos);
    const start = before.lastIndexOf('\n') + 1;
    let end = ta.value.indexOf('\n', pos);
    if (end === -1) end = ta.value.length;
    return { start, end, text: ta.value.slice(start, end).trim() };
}

function onRefInput() {
    clearTimeout(refAutocomplete.debounceTimer);
    refAutocomplete.debounceTimer = setTimeout(async () => {
        const { text } = currentRefLine();
        if (text.length < 2) { closeRefSuggestions(); return; }
        const seq = ++refAutocomplete.requestSeq;
        try {
            const data = await searchFaqReferences(text);
            if (seq !== refAutocomplete.requestSeq) return; // stale response
            const current = currentRefLine().text;
            const items = (data.results || []).filter(r => r.ref_text !== current);
            renderRefSuggestions(items);
        } catch (err) {
            console.warn('ref autocomplete:', err);
        }
    }, 200);
}

function renderRefSuggestions(items) {
    const dd = refAutocomplete.dropdown;
    refAutocomplete.items = items;
    refAutocomplete.activeIndex = items.length ? 0 : -1;
    if (!items.length) { closeRefSuggestions(); return; }
    dd.innerHTML = items.map((it, i) => `
        <div class="faq-ref-suggestion${i === 0 ? ' active' : ''}" data-index="${i}">
            <div class="faq-ref-suggestion-text">${escapeHtml(it.ref_text)}</div>
            ${it.url ? `<div class="faq-ref-suggestion-url">${escapeHtml(it.url)}</div>` : ''}
        </div>
    `).join('');
    dd.style.display = 'block';
    refAutocomplete.open = true;
    dd.querySelectorAll('.faq-ref-suggestion').forEach(el => {
        el.addEventListener('mousedown', (e) => {
            e.preventDefault();
            acceptRefSuggestion(parseInt(el.dataset.index, 10));
        });
    });
}

function closeRefSuggestions() {
    if (!refAutocomplete.dropdown) return;
    refAutocomplete.dropdown.style.display = 'none';
    refAutocomplete.open = false;
    refAutocomplete.items = [];
    refAutocomplete.activeIndex = -1;
}

function acceptRefSuggestion(index) {
    const item = refAutocomplete.items[index];
    if (!item) return;
    // Rebuild the stored form: bare text, with markdown link when a URL is known.
    const value = item.url ? `[${item.ref_text}](${item.url})` : item.ref_text;
    const ta = itemReferencesInput;
    const { start, end } = currentRefLine();
    ta.value = ta.value.slice(0, start) + value + ta.value.slice(end);
    const caret = start + value.length;
    ta.setSelectionRange(caret, caret);
    closeRefSuggestions();
    ta.focus();
}

function onRefKeydown(e) {
    if (!refAutocomplete.open) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); moveRefActive(1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); moveRefActive(-1); }
    else if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault();
        acceptRefSuggestion(refAutocomplete.activeIndex);
    } else if (e.key === 'Escape') {
        closeRefSuggestions();
    }
}

function moveRefActive(delta) {
    const n = refAutocomplete.items.length;
    if (!n) return;
    refAutocomplete.activeIndex = (refAutocomplete.activeIndex + delta + n) % n;
    refAutocomplete.dropdown.querySelectorAll('.faq-ref-suggestion').forEach((el, i) => {
        el.classList.toggle('active', i === refAutocomplete.activeIndex);
    });
}

function openItemModal(index) {
    if (!toastUiReady) return;
    closeRefSuggestions();
    editingItemIndex = index;

    const isNew = index < 0 || index >= faqData.items.length;
    const item = isNew
        ? { question: '', answer_markdown: '', references: [] }
        : faqData.items[index];

    itemQuestionInput.value = item.question || '';
    itemReferencesInput.value = (item.references || []).join('\n');

    itemModal.classList.add('active');

    // Always recreate the editor to avoid stale state and ProseMirror
    // TextSelection errors when switching between items.
    if (itemEditor) {
        itemEditor.destroy();
        itemEditor = null;
    }
    itemAnswerEditorEl.innerHTML = '';
    itemEditor = new toastui.Editor({
        el: itemAnswerEditorEl,
        height: '400px',
        initialEditType: 'wysiwyg',
        previewStyle: 'tab',
        initialValue: item.answer_markdown || '',
        usageStatistics: false,
        hideModeSwitch: true,
        toolbarItems: [
            ['heading', 'bold', 'italic', 'strike'],
            ['hr', 'quote'],
            ['ul', 'ol', 'task', 'indent', 'outdent'],
            ['table', 'image', 'link'],
            ['code', 'codeblock'],
        ],
        hooks: {
            addImageBlobHook: async (blob, callback) => {
                const url = await uploadImage(blob);
                callback(url, blob.name || 'image');
            },
        },
    });
}

function closeItemModal() {
    closeRefSuggestions();
    itemModal.classList.remove('active');
    editingItemIndex = -1;
}

async function saveItemModal() {
    if (!itemEditor) return;

    const question = itemQuestionInput.value.trim();
    if (!question) {
        alert('Question is required.');
        return;
    }

    const answerMarkdown = itemEditor.getMarkdown();
    const references = itemReferencesInput.value
        .split('\n')
        .map(line => line.trim())
        .filter(line => line.length > 0);

    const payload = {
        question,
        answer_markdown: answerMarkdown,
        references,
    };

    const isNew = editingItemIndex < 0 || editingItemIndex >= faqData.items.length;

    try {
        let savedItem;
        if (isNew) {
            const data = await createFaqItem(payload);
            savedItem = data.item || { ...payload, id: faqData.items.length + 1 };
            faqData.items.push(savedItem);
        } else {
            const itemId = faqData.items[editingItemIndex].id;
            const data = await updateFaqItem(itemId, payload);
            savedItem = data.item || { ...faqData.items[editingItemIndex], ...payload };
            faqData.items[editingItemIndex] = savedItem;
        }

        faqData.items.forEach((it, idx) => { it.id = idx + 1; });

        // The item is persisted server-side immediately; no unsaved-change flag needed.
        renderItemsList();
        closeItemModal();
        lastSavedAt = new Date();
        updateLastSaved();
        showSaveStatus('Item saved.', 'success');
    } catch (err) {
        console.error('Save item failed:', err);
        showSaveStatus(`Save item failed: ${err.message}`, 'error');
    }
}

function deleteItem(index) {
    if (index < 0 || index >= faqData.items.length) return;
    const item = faqData.items[index];
    if (!confirm(`Delete item "${item.question || ''}"?`)) return;

    faqData.items.splice(index, 1);
    faqData.items.forEach((it, idx) => { it.id = idx + 1; });
    itemsChanged = true;
    updateDirtyIndicator();
    renderItemsList();
}

// ─────────────────────────────────────────────────────────────
// Save
// ─────────────────────────────────────────────────────────────
function itemsToMarkdown(items) {
    const title = faqData.title || 'FAQ Collection';
    const sourceFile = faqData.source_file || '多格列艾汀FAQ_20260902.md';
    const now = new Date().toISOString();

    let md = `# ${title}\n\n`;
    md += `> Source: ${sourceFile}\n`;
    md += `> Converted at: ${now}\n\n`;

    items.forEach((item, idx) => {
        md += `## ${idx + 1}. ${item.question || ''}\n\n`;
        md += `${item.answer_markdown || ''}\n\n`;
        const refs = item.references || [];
        if (refs.length > 0) {
            md += `**References:**\n\n`;
            refs.forEach(ref => {
                md += `- ${ref}\n`;
            });
            md += '\n';
        }
    });

    return md.trim() + '\n';
}

async function saveFaq() {
    setSaving(true);
    try {
        const markdown = itemsToMarkdown(faqData.items);
        const data = await updateFaq(markdown);
        itemsChanged = false;
        faqData = await fetchFaq();
        updateDirtyIndicator();
        renderItemsList();
        lastSavedAt = new Date();
        updateLastSaved();
        showSaveStatus(`Saved ${data.total_qa} items.`, 'success');
    } catch (err) {
        console.error('Save failed:', err);
        showSaveStatus('Save failed.', 'error');
    } finally {
        setSaving(false);
    }
}

function setSaving(isSaving) {
    saveBtn.disabled = isSaving;
    if (isSaving) {
        showSaveStatus('Saving...', 'saving');
    }
}

function showSaveStatus(text, type) {
    saveStatus.textContent = text;
    saveStatus.className = 'save-status' + (type ? ` ${type}` : '');
}

function updateLastSaved() {
    if (!lastSavedEl || !lastSavedAt) return;
    const timeStr = lastSavedAt.toLocaleString();
    lastSavedEl.textContent = `Last saved: ${timeStr}`;
}

function updateDirtyIndicator() {
    if (!saveStatus) return;
    if (itemsChanged) {
        saveStatus.textContent = 'Unsaved changes';
        saveStatus.className = 'save-status';
    } else {
        saveStatus.textContent = '';
    }
}

function cancelEdit() {
    if (!itemsChanged) {
        window.location.href = '/admin';
        return;
    }
    const ok = confirm('You have unsaved item changes. Discard them?');
    if (!ok) return;
    itemsChanged = false;
    window.location.href = '/admin';
}

// ─────────────────────────────────────────────────────────────
// Drag and drop
// ─────────────────────────────────────────────────────────────
let dragSrcIndex = -1;

function onDragStart(e) {
    dragSrcIndex = parseInt(this.dataset.index, 10);
    this.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', String(dragSrcIndex));
}

function onDragOver(e) {
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
}

function onDragEnter(e) {
    e.preventDefault();
    this.classList.add('drag-over');
}

function onDragLeave(e) {
    this.classList.remove('drag-over');
}

function onDrop(e) {
    e.preventDefault();
    this.classList.remove('drag-over');
    const srcIndex = dragSrcIndex;
    const targetIndex = parseInt(this.dataset.index, 10);
    if (srcIndex === targetIndex || srcIndex < 0 || targetIndex < 0) return;

    const moved = faqData.items.splice(srcIndex, 1)[0];
    faqData.items.splice(targetIndex, 0, moved);
    faqData.items.forEach((it, idx) => { it.id = idx + 1; });
    itemsChanged = true;
    updateDirtyIndicator();
    renderItemsList();
}

function onDragEnd(e) {
    this.classList.remove('dragging');
    itemsListEl.querySelectorAll('.faq-item-card').forEach(card => card.classList.remove('drag-over'));
    dragSrcIndex = -1;
}

// ─────────────────────────────────────────────────────────────
// Image upload
// ─────────────────────────────────────────────────────────────
async function uploadImage(blob) {
    const form = new FormData();
    form.append('file', blob);
    const resp = await apiFetch('/api/faq/upload-image', {
        method: 'POST',
        body: form,
    });
    if (!resp.ok) throw new Error('Image upload failed');
    const data = await resp.json();
    return data.url;
}

// ─────────────────────────────────────────────────────────────
// Unsaved-changes guard
// ─────────────────────────────────────────────────────────────
function setupBeforeUnloadGuard() {
    window.addEventListener('beforeunload', (e) => {
        if (itemsChanged) {
            e.preventDefault();
            e.returnValue = '';
        }
    });
}

// ─────────────────────────────────────────────────────────────
// Loading / error helpers
// ─────────────────────────────────────────────────────────────
function showLoading(show) {
    loaderEl.style.display = show ? 'block' : 'none';
    if (show) {
        itemsListEl.style.display = 'none';
        searchResultsEl.style.display = 'none';
    }
}

function showError(message) {
    errorEl.textContent = message;
    errorEl.style.display = 'block';
}

// ─────────────────────────────────────────────────────────────
// Start
// ─────────────────────────────────────────────────────────────
init();
