// i18n: English/Chinese translations for the Paper Library UI
// Usage: import { t, setLang, getCurrentLang } from './i18n.js';

const translations = {
    en: {
        // Header
        appTitle: 'Paper Library',
        appSubtitle: 'Research Archive - Search, Browse & Export',

        // Search
        searchPlaceholder: 'Search by title, author, venue, or keywords...',
        searchBtn: 'Search',

        // Sidebar
        yearFilter: 'Year',
        topicsFilter: 'Topics',

        // Papers list
        papersCountFmt: '{count} papers found (page {current}/{total})',
        noPapers: 'No papers found. Try adjusting your search.',
        loading: 'Loading...',
        searching: 'Searching with AI...',
        loadingPapers: 'Loading papers...',

        // Sort
        sortByRelevance: 'Sort by Relevance',
        sortByYear: 'Sort by Year',
        sortByTitle: 'Sort by Title',

        // Trending
        trending: 'Trending',
        trending7d: '7d',
        trending30d: '30d',
        trendingAll: 'All',
        trendingEmpty: 'No views yet. Start browsing!',
        trendingUnavailable: 'Trending unavailable',

        // Paper card
        untitled: 'Untitled',
        unknownAuthors: 'Unknown authors',
        relevance: 'Relevance',
        viewHtml: 'View HTML',

        // Pagination
        prev: 'Prev',
        next: 'Next',
        pageOf: 'Page {current} of {total}',

        // Modal
        year: 'Year',
        venue: 'Venue',
        doi: 'DOI',
        abstract: 'Abstract',
        relatedPapers: 'Related Papers',
        noRelatedPapers: 'No related papers found.',

        // Auth header buttons
        adminLink: 'Admin',
        loginBtn: 'Login',
        logoutBtn: 'Logout',

        // Language toggle
        langToggle: '中文',

        // Unknown year
        unknownYear: '? ({count})',

        // Loading state
        errorLoading: 'Error loading papers:',

        // Paper reader toolbar / panel
        paperAgent: 'Paper Agent',
        tools: 'Tools',
        ask: 'Ask',
        insights: 'Insights',
        conversations: 'Conversations',
        toggleConversations: 'Toggle conversations',
        newConversation: 'New conversation',
        newConversationShort: '+ New',
        delete: 'Delete',
        deleteSelected: 'Delete selected',
        send: 'Send',
        close: 'Close',
        askPlaceholder: 'Ask about this paper...',
        downloadPdf: 'Download PDF',
        pdf: 'PDF',
        original: 'Original',
        showOriginal: 'Show original language',
        translateToChinese: 'Translate to Chinese',
        translateToEnglish: 'Translate to English',
        language: 'Language',
        loadingInsights: 'Loading insights…',
        noInsights: 'No insights returned.',
        loadInsightsError: 'Failed to load insights:',
        noSavedConversations: 'No saved conversations',
        deleteConversationConfirm: 'Delete {count} selected conversation(s)?',
        loginToSave: 'Please log in to save conversations.',
        saveConversationFailed: 'Failed to save conversation.',
        loadConversationFailed: 'Failed to load conversation.',
        deleteConversationsFailed: 'Failed to delete conversations.',
        pdfDownloaded: 'PDF downloaded',
        downloadFailed: 'Download failed:',
        translatedSpans: 'Translated {count} text spans',
        showingOriginal: 'Showing original',
        showingLanguage: 'Showing {lang}',
        showingLanguageSpans: 'Showing {lang} ({count} spans)',
        generatingInsights: 'Generating {lang} insights…',
        agentReading: 'Agent is reading the paper...',
        preparingDownload: 'Preparing PDF download…',
        translationError: 'Translation error:',
    },
    zh: {
        // Header
        appTitle: '论文库',
        appSubtitle: '研究文献档案 — 搜索、浏览与导出',

        // Search
        searchPlaceholder: '按标题、作者、期刊或关键词搜索...',
        searchBtn: '搜索',

        // Sidebar
        yearFilter: '年份',
        topicsFilter: '主题',

        // Papers list
        papersCountFmt: '找到 {count} 篇论文（第 {current}/{total} 页）',
        noPapers: '未找到论文，请调整搜索条件。',
        loading: '加载中...',
        searching: 'AI 智能搜索...',
        loadingPapers: '正在加载论文...',

        // Sort
        sortByRelevance: '按相关度排序',
        sortByYear: '按年份排序',
        sortByTitle: '按标题排序',

        // Trending
        trending: '热门',
        trending7d: '7天',
        trending30d: '30天',
        trendingAll: '全部',
        trendingEmpty: '暂无浏览记录，快去看看吧！',
        trendingUnavailable: '热门数据暂时不可用',

        // Paper card
        untitled: '无标题',
        unknownAuthors: '未知作者',
        relevance: '相关度',
        viewHtml: '查看 HTML',

        // Pagination
        prev: '上一页',
        next: '下一页',
        pageOf: '第 {current} 页，共 {total} 页',

        // Modal
        year: '年份',
        venue: '期刊',
        doi: 'DOI',
        abstract: '摘要',
        relatedPapers: '相关论文',
        noRelatedPapers: '未找到相关论文。',

        // Auth header buttons
        adminLink: '管理后台',
        loginBtn: '登录',
        logoutBtn: '退出登录',

        // Language toggle
        langToggle: 'English',

        // Unknown year
        unknownYear: '? ({count})',

        // Loading state
        errorLoading: '加载论文时出错：',

        // Paper reader toolbar / panel
        paperAgent: '论文助手',
        tools: '工具',
        ask: '问答',
        insights: '洞察',
        conversations: '会话',
        toggleConversations: '切换会话列表',
        newConversation: '新会话',
        newConversationShort: '+ 新会话',
        delete: '删除',
        deleteSelected: '删除选中',
        send: '发送',
        close: '关闭',
        askPlaceholder: '询问论文内容...',
        downloadPdf: '下载PDF',
        pdf: 'PDF',
        original: '原文',
        showOriginal: '显示原文',
        translateToChinese: '翻译成中文',
        translateToEnglish: '翻译成英文',
        language: '语言',
        loadingInsights: '加载洞察中…',
        noInsights: '未返回洞察。',
        loadInsightsError: '加载洞察失败：',
        noSavedConversations: '暂无保存会话',
        deleteConversationConfirm: '删除选中的 {count} 个会话？',
        loginToSave: '请登录后保存会话。',
        saveConversationFailed: '保存会话失败。',
        loadConversationFailed: '加载会话失败。',
        deleteConversationsFailed: '删除会话失败。',
        pdfDownloaded: 'PDF 已下载',
        downloadFailed: '下载失败：',
        translatedSpans: '已翻译 {count} 个文本片段',
        showingOriginal: '显示原文',
        showingLanguage: '显示{lang}',
        showingLanguageSpans: '显示{lang}（{count}个文本片段）',
        generatingInsights: '正在生成{lang}洞察…',
        agentReading: '助手正在阅读论文…',
        preparingDownload: '准备 PDF 下载中…',
        translationError: '翻译出错：',
    },
};

let currentLang = 'zh';

export function t(key, params = {}) {
    const en = translations.en[key] || key;
    const zh = translations.zh[key] || key;
    let text = currentLang === 'zh' ? zh : en;
    // Replace {key} placeholders
    for (const [k, v] of Object.entries(params)) {
        text = text.replace(`{${k}}`, v);
    }
    return text;
}

export function setLang(lang) {
    currentLang = lang;
    try { localStorage.setItem('paperLibLang', lang); } catch {}
    document.documentElement.lang = lang;
    applyTranslations();
}

export function getCurrentLang() {
    return currentLang;
}

// Load saved preference
try {
    const saved = localStorage.getItem('paperLibLang');
    if (saved && (saved === 'en' || saved === 'zh')) currentLang = saved;
} catch {}

// Re-render UI with current language
export function applyTranslations() {
    // Header
    const h1 = document.querySelector('.header h1');
    if (h1) h1.textContent = t('appTitle');
    const subtitle = document.querySelector('.header p');
    if (subtitle) subtitle.textContent = t('appSubtitle');

    // Search
    const searchInput = document.getElementById('searchInput');
    if (searchInput) searchInput.placeholder = t('searchPlaceholder');
    const searchBtn = document.querySelector('.search-btn');
    if (searchBtn) searchBtn.textContent = t('searchBtn');

    // Sidebar
    updateSidebarLabels();

    // Sort select
    const sortSelect = document.getElementById('sortSelect');
    if (sortSelect) {
        for (const opt of sortSelect.options) {
            if (opt.value === 'relevance') opt.text = t('sortByRelevance');
            else if (opt.value === 'year') opt.text = t('sortByYear');
            else if (opt.value === 'title') opt.text = t('sortByTitle');
        }
    }

    // Trending
    const trendingH3 = document.querySelector('.trending-header h3');
    if (trendingH3) trendingH3.textContent = t('trending');
    const trendingTabs = document.querySelectorAll('.trending-tab');
    if (trendingTabs.length) {
        trendingTabs[0].textContent = t('trending7d');
        trendingTabs[1].textContent = t('trending30d');
        trendingTabs[2].textContent = t('trendingAll');
    }

    // Modal
    const relatedH3 = document.querySelector('#relatedPapers h3');
    if (relatedH3) relatedH3.textContent = t('relatedPapers');

    // Auth header buttons
    const adminLink = document.getElementById('adminLink');
    if (adminLink) adminLink.textContent = t('adminLink');
    const authBtn = document.getElementById('authBtn');
    if (authBtn && !authBtn.dataset.dynamic) authBtn.textContent = t('loginBtn');

    // Language toggle button
    const langBtn = document.getElementById('langToggleBtn');
    if (langBtn) langBtn.textContent = t('langToggle');
}

function updateSidebarLabels() {
    const filterGroups = document.querySelectorAll('.filter-group');
    if (filterGroups.length >= 2) {
        const h3s = filterGroups[0].querySelector('h3');
        const h3s2 = filterGroups[1].querySelector('h3');
        if (h3s) h3s.textContent = t('yearFilter');
        if (h3s2) h3s2.textContent = t('topicsFilter');
    }
}
