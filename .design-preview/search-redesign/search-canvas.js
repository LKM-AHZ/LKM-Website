/* LKM Search redesign — an isolated, static design preview. No app code is imported. */
(() => {
    "use strict";

    const HISTORY_KEY = "lkm-search-preview:history:v1";
    const REC_HIDDEN_KEY = "lkm-search-preview:rec-hidden:v1";
    const MAX_HISTORY = 7;

    const DEFAULT_HISTORY = [
        "AI 智能体",
        "线性代数 期末",
        "考研英语经验",
        "傅里叶变换",
        "开源项目推荐",
        "大学通识课",
    ];

    const SLIDES = [
        {
            id: "hot",
            tab: "本周热议",
            theme: "heat",
            kickerIcon: "i-flame",
            kicker: "TRENDING NOW",
            number: "01",
            title: "本周热议",
            summary: "大家这一周都在聊什么",
            footer: "本周 10 条热榜 · 来自 12 个板块",
            updated: "12 分钟前更新",
            items: [
                {
                    title: "如果 AI 能替你读论文，你还会怎么读？",
                    meta: "计算机科学 · 128 条讨论",
                    query: "AI 读论文",
                },
                {
                    title: "大学里最值得保留的一门通识课",
                    meta: "校园 · 86 条讨论",
                    query: "大学通识课",
                },
                {
                    title: "普通人如何开始自己的第一个开源项目",
                    meta: "编程 · 64 条讨论",
                    query: "开源项目",
                },
                {
                    title: "为什么我们越来越难读完一本长书？",
                    meta: "读书 · 58 条讨论",
                    query: "深度阅读",
                },
                {
                    title: "第一份实习，究竟该看重什么？",
                    meta: "职场 · 47 条讨论",
                    query: "第一份实习",
                },
                {
                    title: "用一句话证明你学过线性代数",
                    meta: "数学 · 43 条讨论",
                    query: "线性代数",
                },
                {
                    title: "独立开发一年，我踩过的 5 个坑",
                    meta: "创业 · 39 条讨论",
                    query: "独立开发",
                },
                {
                    title: "怎样把碎片化的知识真正串起来？",
                    meta: "学习方法 · 35 条讨论",
                    query: "知识管理",
                },
                {
                    title: "有没有一门课，改变了你看世界的方式？",
                    meta: "校园 · 31 条讨论",
                    query: "通识教育",
                },
                {
                    title: "每天背单词，为什么还是开不了口？",
                    meta: "语言学习 · 28 条讨论",
                    query: "英语口语",
                },
            ],
        },
        {
            id: "columns",
            tab: "优秀专栏",
            theme: "columns",
            kickerIcon: "i-book",
            kicker: "EDITOR'S PICKS",
            number: "02",
            title: "优秀专栏推荐",
            summary: "被认真写下，也被认真阅读",
            footer: "10 个值得订阅的专栏 · 持续更新",
            updated: "每周三更新",
            items: [
                {
                    title: "从零开始读懂大模型",
                    meta: "林深 · 已更新 12 篇 · 8.6k 订阅",
                    query: "大模型入门",
                },
                {
                    title: "大学之外的设计课",
                    meta: "周见 · 设计思维 · 6.2k 订阅",
                    query: "设计思维",
                },
                {
                    title: "我的独立开发手记",
                    meta: "陈屿 · 每周三更新 · 4.8k 订阅",
                    query: "独立开发",
                },
                {
                    title: "课本没有告诉你的数学史",
                    meta: "顾言 · 已完结 16 篇 · 4.3k 订阅",
                    query: "数学史",
                },
                {
                    title: "认真生活的一百种练习",
                    meta: "阿澈 · 每周日更新 · 3.9k 订阅",
                    query: "生活方式",
                },
                {
                    title: "写给年轻人的法律常识",
                    meta: "许一诺 · 已更新 9 篇 · 3.4k 订阅",
                    query: "法律常识",
                },
                {
                    title: "从细胞到生命：现代生物学入门",
                    meta: "苏禾 · 每周五更新 · 3.1k 订阅",
                    query: "生物学入门",
                },
                {
                    title: "和城市一起散步",
                    meta: "城市观察局 · 2.7k 订阅",
                    query: "城市漫步",
                },
                {
                    title: "用 Python 解决身边的小问题",
                    meta: "代码之外 · 2.5k 订阅",
                    query: "Python 实战",
                },
                {
                    title: "每周一本书，陪你慢慢读",
                    meta: "未晚读书会 · 2.2k 订阅",
                    query: "每周读书",
                },
            ],
        },
        {
            id: "premium",
            tab: "精品榜",
            theme: "premium",
            kickerIcon: "i-sparkle",
            kicker: "BEST OF LKM",
            number: "03",
            title: "精品榜",
            summary: "值得花时间慢慢读的好内容",
            footer: "本周精选的 10 篇优质内容",
            updated: "每周精选",
            items: [
                {
                    title: "从零开始理解 Transformer",
                    meta: "计算机科学 · 编辑精选",
                    query: "Transformer 入门",
                },
                {
                    title: "如何在信息过载的时代保持清醒",
                    meta: "思考 · 9.6 分",
                    query: "信息过载",
                },
                {
                    title: "一个独立开发者的产品方法论",
                    meta: "创业 · 编辑推荐",
                    query: "产品方法论",
                },
                {
                    title: "数学之美：从欧拉到傅里叶",
                    meta: "数学 · 深度长文",
                    query: "数学之美",
                },
                {
                    title: "如何写出让人愿意读完的长文",
                    meta: "写作 · 编辑精选",
                    query: "写作方法",
                },
                {
                    title: "大学四年，怎样建立自己的知识体系",
                    meta: "学习方法 · 9.4 分",
                    query: "知识体系",
                },
                {
                    title: "我们为什么需要慢下来阅读",
                    meta: "读书 · 本周精选",
                    query: "慢阅读",
                },
                {
                    title: "从 0 到 1 做一次用户访谈",
                    meta: "产品 · 实操指南",
                    query: "用户访谈",
                },
                {
                    title: "开源项目如何写出好文档",
                    meta: "编程 · 编辑推荐",
                    query: "开源文档",
                },
                {
                    title: "给年轻研究者的十点建议",
                    meta: "科研 · 9.5 分",
                    query: "科研建议",
                },
            ],
        },
    ];

    const SEARCH_SCOPES = {
        all: { label: "全部", icon: "i-search", placeholder: "搜索板块、帖子、文章、项目…" },
        board: { label: "板块", icon: "i-grid", placeholder: "搜索板块…" },
        post: { label: "帖子", icon: "i-message", placeholder: "搜索帖子…" },
        article: { label: "文章", icon: "i-file", placeholder: "搜索文章…" },
        project: { label: "项目", icon: "i-folder", placeholder: "搜索项目…" },
        column: { label: "专栏", icon: "i-book", placeholder: "搜索专栏…" },
        file: { label: "文件", icon: "i-bookmark", placeholder: "搜索文件…" },
        account: { label: "账号", icon: "i-users", placeholder: "搜索账号…" },
        info: { label: "信息", icon: "i-chat", placeholder: "搜索信息…" },
    };

    const resultTypeMeta = {
        board: { label: "板块", icon: "i-grid", className: "is-board" },
        post: { label: "帖子", icon: "i-message", className: "is-post" },
        article: { label: "文章", icon: "i-file", className: "is-article" },
        project: { label: "项目", icon: "i-folder", className: "is-project" },
        column: { label: "专栏", icon: "i-book", className: "is-column" },
        file: { label: "文件", icon: "i-bookmark", className: "is-file" },
        account: { label: "账号", icon: "i-users", className: "is-account" },
        info: { label: "信息", icon: "i-chat", className: "is-info" },
    };

    const RESULT_TOTALS = {
        all: 128,
        board: 8,
        post: 56,
        article: 24,
        project: 10,
        column: 12,
        file: 8,
        account: 6,
        info: 4,
    };

    const SOURCE_PAGES = {
        dashboard: { title: "仪表盘", scope: "all", hint: "搜索或运行命令…" },
        explore: { title: "探索", scope: "all", hint: "搜索或运行命令…" },
        chat: { title: "聊天", scope: "info", hint: "搜索聊天与私信记录…" },
        projects: { title: "项目", scope: "project", hint: "搜索项目…" },
        columns: { title: "专栏", scope: "column", hint: "搜索专栏…" },
    };

    const state = {
        history: loadHistory(),
        slide: 0,
        isSearching: false,
        query: "",
        scope: "all",
        tagMode: false,
        tagQuery: "",
        currentPage: "search",
        originPage: null,
    };

    const els = {
        app: document.getElementById("app"),
        searchPage: document.getElementById("searchPage"),
        sourcePage: document.getElementById("sourcePage"),
        desktopBack: document.getElementById("desktopBack"),
        crumbRoot: document.getElementById("crumbRoot"),
        crumbCurrent: document.getElementById("crumbCurrent"),
        mobileTitle: document.getElementById("mobileTitle"),
        globalSearchWrap: document.getElementById("globalSearchWrap"),
        globalSearchForm: document.getElementById("globalSearchForm"),
        globalSearchInput: document.getElementById("globalSearchInput"),
        globalScopeLabel: document.getElementById("globalScopeLabel"),
        globalSuggestions: document.getElementById("globalSuggestions"),
        mobileSearchTrigger: document.getElementById("mobileSearchTrigger"),
        mobileSearchOverlay: document.getElementById("mobileSearchOverlay"),
        mobileSearchBackdrop: document.getElementById("mobileSearchBackdrop"),
        mobileSearchClose: document.getElementById("mobileSearchClose"),
        mobileSearchForm: document.getElementById("mobileSearchForm"),
        mobileSearchInput: document.getElementById("mobileSearchInput"),
        mobileScopeLabel: document.getElementById("mobileScopeLabel"),
        mobileSuggestions: document.getElementById("mobileSuggestions"),
        searchForm: document.getElementById("searchForm"),
        searchInput: document.getElementById("searchInput"),
        clearInput: document.getElementById("clearInput"),
        searchBoxWrap: document.getElementById("searchBoxWrap"),
        scopeButton: document.getElementById("scopeButton"),
        scopeMenu: document.getElementById("scopeMenu"),
        scopeLabel: document.getElementById("scopeLabel"),
        scopeIcon: document.getElementById("scopeIcon"),
        interestList: document.getElementById("interestList"),
        discoverView: document.getElementById("discoverView"),
        resultsView: document.getElementById("resultsView"),
        pageHint: document.getElementById("pageHint"),
        historyCount: document.getElementById("historyCount"),
        historyList: document.getElementById("historyList"),
        clearHistory: document.getElementById("clearHistory"),
        carouselTabs: document.getElementById("carouselTabs"),
        carouselViewport: document.getElementById("carouselViewport"),
        carouselCounter: document.getElementById("carouselCounter"),
        carouselDots: document.getElementById("carouselDots"),
        prevSlide: document.getElementById("prevSlide"),
        nextSlide: document.getElementById("nextSlide"),
        backToDiscover: document.getElementById("backToDiscover"),
        backLinkLabel: document.getElementById("backLinkLabel"),
        mobileBack: document.getElementById("mobileBack"),
        resultQuery: document.getElementById("resultQuery"),
        resultCount: document.getElementById("resultCount"),
        resultHeadingLead: document.getElementById("resultHeadingLead"),
        resultHeadingTail: document.getElementById("resultHeadingTail"),
        resultCountNoun: document.getElementById("resultCountNoun"),
        tagSearchHint: document.getElementById("tagSearchHint"),
        resultTabs: document.getElementById("resultTabs"),
        resultList: document.getElementById("resultList"),
        toast: document.getElementById("toast"),
        toastMessage: document.getElementById("toastMessage"),
        toastAction: document.getElementById("toastAction"),
    };

    let toastTimer = null;
    let toastCallback = null;

    function icon(name, className = "icon") {
        return `<svg class="${className}" aria-hidden="true"><use href="#${name}"></use></svg>`;
    }

    function escapeHtml(value) {
        return String(value)
            .replaceAll("&", "&amp;")
            .replaceAll("<", "&lt;")
            .replaceAll(">", "&gt;")
            .replaceAll('"', "&quot;")
            .replaceAll("'", "&#039;");
    }

    function escapeRegExp(value) {
        return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    }

    function highlight(text, query) {
        const trimmed = query.trim();
        if (!trimmed) return escapeHtml(text);
        const parts = String(text).split(new RegExp(`(${escapeRegExp(trimmed)})`, "ig"));
        return parts
            .map((part, index) => (index % 2 === 1 ? `<mark>${escapeHtml(part)}</mark>` : escapeHtml(part)))
            .join("");
    }

    function safeRead(key) {
        try {
            return window.localStorage.getItem(key);
        } catch (_) {
            return null;
        }
    }

    function safeWrite(key, value) {
        try {
            window.localStorage.setItem(key, value);
        } catch (_) {
            /* The preview still works in memory when storage is unavailable. */
        }
    }

    function loadHistory() {
        const stored = safeRead(HISTORY_KEY);
        if (!stored) return [...DEFAULT_HISTORY];
        try {
            const parsed = JSON.parse(stored);
            if (Array.isArray(parsed) && parsed.every((item) => typeof item === "string")) {
                return parsed.slice(0, MAX_HISTORY);
            }
        } catch (_) {
            /* Fall through to the demo history. */
        }
        return [...DEFAULT_HISTORY];
    }

    function persistHistory() {
        safeWrite(HISTORY_KEY, JSON.stringify(state.history));
    }

    /* ---------------------------------------------------- Pages & global search */

    function renderGlobalSuggestions() {
        const hotItems = SLIDES[0].items.slice(0, 5);
        const hotHtml = hotItems
            .map((item, index) => {
                const safeQuery = escapeHtml(item.query);
                return `
                    <button class="suggest-item" type="button" data-suggest-query="${safeQuery}">
                        <span class="suggest-rank" aria-hidden="true">${String(index + 1).padStart(2, "0")}</span>
                        <span class="suggest-copy">
                            <span class="suggest-title">${escapeHtml(item.title)}</span>
                            <span class="suggest-meta">${escapeHtml(item.meta)}</span>
                        </span>
                    </button>
                `;
            })
            .join("");
        const historyHtml = state.history.length
            ? state.history
                  .map(
                      (item) => `
                    <button class="suggest-history-item" type="button" data-suggest-query="${escapeHtml(item)}">
                        ${icon("i-clock")}
                        <span>${escapeHtml(item)}</span>
                    </button>
                `,
                  )
                  .join("")
            : '<div class="suggest-empty">暂无搜索历史</div>';
        const html = `
            <section class="suggest-section">
                <div class="suggest-head"><span>本周热议</span><small>TOP 5</small></div>
                <div class="suggest-hot-list">${hotHtml}</div>
            </section>
            <section class="suggest-section">
                <div class="suggest-head">
                    <span>搜索历史</span>
                    <button class="suggest-clear" type="button" data-suggest-clear ${state.history.length === 0 ? "disabled" : ""}>清空</button>
                </div>
                <div class="suggest-history-list">${historyHtml}</div>
            </section>
        `;
        [els.globalSuggestions, els.mobileSuggestions].forEach((container) => {
            if (container) container.innerHTML = html;
        });
    }

    function openGlobalSuggestions() {
        if (state.currentPage === "search") return;
        renderGlobalSuggestions();
        els.globalSuggestions.hidden = false;
        els.globalSearchWrap.classList.add("is-open");
    }

    function closeGlobalSuggestions() {
        els.globalSuggestions.hidden = true;
        els.globalSearchWrap.classList.remove("is-open");
    }

    function openMobileSearch() {
        if (!SOURCE_PAGES[state.currentPage]) return;
        const source = SOURCE_PAGES[state.currentPage];
        renderGlobalSuggestions();
        els.mobileScopeLabel.textContent = SEARCH_SCOPES[source.scope].label;
        els.mobileSearchInput.placeholder = source.hint;
        els.mobileSearchInput.value = "";
        els.mobileSearchOverlay.hidden = false;
        document.body.classList.add("is-search-overlay-open");
        window.setTimeout(() => els.mobileSearchInput.focus(), 50);
    }

    function closeMobileSearch() {
        els.mobileSearchOverlay.hidden = true;
        document.body.classList.remove("is-search-overlay-open");
    }

    function updateBackLinkLabel() {
        const origin = state.originPage && SOURCE_PAGES[state.originPage] ? SOURCE_PAGES[state.originPage] : null;
        els.backLinkLabel.textContent = origin ? `返回${origin.title}` : "返回发现";
    }

    function updateChrome() {
        const page = state.currentPage;
        const isSearch = page === "search";
        els.app.dataset.pageMode = isSearch ? "search" : "source";
        els.searchPage.hidden = !isSearch;
        els.sourcePage.hidden = isSearch;
        els.sourcePage.querySelectorAll("[data-source-page]").forEach((section) => {
            section.hidden = section.dataset.sourcePage !== page;
        });

        document.querySelectorAll(".rail-button[data-page]").forEach((button) => {
            const active = button.dataset.page === page;
            button.classList.toggle("is-active", active);
            if (active) button.setAttribute("aria-current", "page");
            else button.removeAttribute("aria-current");
        });

        if (isSearch) {
            const origin = state.originPage && SOURCE_PAGES[state.originPage] ? SOURCE_PAGES[state.originPage] : null;
            els.crumbRoot.textContent = origin ? origin.title : "工作台";
            els.crumbCurrent.textContent = origin ? (state.isSearching ? "搜索结果" : "搜索") : "搜索";
            els.mobileTitle.textContent = "搜索";
            els.desktopBack.hidden = !origin;
            els.globalSearchWrap.hidden = true;
            els.globalSearchWrap.classList.remove("is-open");
        } else {
            const source = SOURCE_PAGES[page];
            els.crumbRoot.textContent = "工作台";
            els.crumbCurrent.textContent = source.title;
            els.mobileTitle.textContent = source.title;
            els.desktopBack.hidden = true;
            els.globalSearchWrap.hidden = false;
            els.globalScopeLabel.textContent = SEARCH_SCOPES[source.scope].label;
            els.globalSearchInput.placeholder = source.hint;
            els.globalSearchInput.value = "";
            els.mobileScopeLabel.textContent = SEARCH_SCOPES[source.scope].label;
            els.mobileSearchInput.placeholder = source.hint;
            els.mobileSearchInput.value = "";
        }
        updateBackLinkLabel();
    }

    function notifyParentPage() {
        try {
            if (window.parent && window.parent !== window) {
                window.parent.postMessage({ type: "lkm-preview-page-changed", page: state.currentPage }, "*");
            }
        } catch (_) {
            /* The page also works when it is not embedded. */
        }
    }

    function resetSearchView() {
        state.isSearching = false;
        state.query = "";
        state.tagMode = false;
        state.tagQuery = "";
        closeScopeMenu();
        els.searchPage.classList.remove("is-searching");
        els.discoverView.hidden = false;
        els.resultsView.hidden = true;
        els.resultsView.classList.remove("is-tag-search");
        els.searchInput.value = "";
        updateClearInput();
    }

    function goToPage(page, { notify = true } = {}) {
        if (page !== "search" && !SOURCE_PAGES[page]) return;
        closeGlobalSuggestions();
        closeMobileSearch();
        closeScopeMenu();
        resetSearchView();
        state.originPage = null;
        if (page === "search") {
            state.scope = "all";
            updateScopeUI();
        }
        state.currentPage = page;
        updateChrome();
        window.scrollTo({ top: 0, behavior: "smooth" });
        if (notify) notifyParentPage();
    }

    function searchFromCurrentSource(rawQuery) {
        const page = state.currentPage;
        const source = SOURCE_PAGES[page];
        if (!source) return;
        const query = rawQuery.trim();
        if (!query) {
            showToast("输入一个关键词开始搜索");
            if (window.matchMedia("(max-width: 760px)").matches) els.mobileSearchInput.focus();
            else els.globalSearchInput.focus();
            return;
        }
        if (query.startsWith("#") && !query.replace(/^#+\s*/, "").trim()) {
            showToast("在 # 后输入标签名称");
            if (window.matchMedia("(max-width: 760px)").matches) els.mobileSearchInput.focus();
            else els.globalSearchInput.focus();
            return;
        }

        state.currentPage = "search";
        state.originPage = page;
        state.scope = query.startsWith("#") ? "all" : source.scope;
        closeGlobalSuggestions();
        closeMobileSearch();
        closeScopeMenu();
        updateScopeUI();
        updateChrome();
        executeSearch(query);
        updateChrome();
        notifyParentPage();
    }

    function handleBackFromSearch() {
        if (state.originPage && SOURCE_PAGES[state.originPage]) {
            goToPage(state.originPage);
            return;
        }
        if (state.isSearching) {
            exitSearch();
            updateChrome();
            return;
        }
        showToast("预览模式：这里会返回上一页");
    }

    /* ---------------------------------------------------------------- Search */

    function updateClearInput() {
        els.clearInput.hidden = els.searchInput.value.length === 0;
    }

    function updateScopeUI() {
        const meta = SEARCH_SCOPES[state.scope];
        els.scopeLabel.textContent = meta.label;
        els.scopeIcon.querySelector("use").setAttribute("href", `#${meta.icon}`);
        els.searchInput.placeholder = meta.placeholder;
        els.scopeMenu.querySelectorAll(".scope-option").forEach((option) => {
            const selected = option.dataset.scope === state.scope;
            option.classList.toggle("is-selected", selected);
            option.setAttribute("aria-selected", String(selected));
        });
    }

    function setScope(scope) {
        if (!SEARCH_SCOPES[scope]) return;
        // Picking an explicit category leaves the #tag shortcut and searches
        // the remaining words as an ordinary category query.
        if (state.isSearching && state.tagMode && scope !== "all") {
            const plainQuery = state.query.replace(/^#+\s*/, "");
            state.tagMode = false;
            state.tagQuery = "";
            state.query = plainQuery;
            els.searchInput.value = plainQuery;
            updateClearInput();
        }
        state.scope = scope;
        closeScopeMenu();
        updateScopeUI();
        if (state.isSearching) renderResults();
    }

    function openScopeMenu() {
        els.scopeMenu.hidden = false;
        els.scopeButton.setAttribute("aria-expanded", "true");
        els.searchBoxWrap.classList.add("is-menu-open");
    }

    function closeScopeMenu() {
        els.scopeMenu.hidden = true;
        els.scopeButton.setAttribute("aria-expanded", "false");
        els.searchBoxWrap.classList.remove("is-menu-open");
    }

    function toggleScopeMenu() {
        if (els.scopeMenu.hidden) openScopeMenu();
        else closeScopeMenu();
    }

    function rememberQuery(query) {
        const normalized = query.trim();
        if (!normalized) return;
        state.history = [normalized, ...state.history.filter((item) => item !== normalized)].slice(0, MAX_HISTORY);
        persistHistory();
        renderHistory();
    }

    function executeSearch(rawQuery, { remember = true } = {}) {
        const query = rawQuery.trim();
        if (!query) {
            els.searchInput.focus();
            showToast("输入一个关键词，开始探索");
            return;
        }

        const tagMode = query.startsWith("#");
        const tagText = tagMode ? query.replace(/^#+\s*/, "").trim() : "";
        if (tagMode && !tagText) {
            els.searchInput.focus();
            showToast("在 # 后输入标签名称");
            return;
        }

        if (remember) rememberQuery(query);
        state.isSearching = true;
        state.query = query;
        state.tagMode = tagMode;
        state.tagQuery = tagText;
        if (tagMode) {
            state.scope = "all";
            updateScopeUI();
        }
        els.searchInput.value = query;
        updateClearInput();
        els.searchPage.classList.add("is-searching");
        els.discoverView.hidden = true;
        els.resultsView.hidden = false;
        renderResults();
        window.scrollTo({ top: 0, behavior: "smooth" });
    }

    function exitSearch({ clearInput = true } = {}) {
        state.isSearching = false;
        state.query = "";
        state.tagMode = false;
        state.tagQuery = "";
        closeScopeMenu();
        els.searchPage.classList.remove("is-searching");
        els.discoverView.hidden = false;
        els.resultsView.hidden = true;
        if (clearInput) {
            els.searchInput.value = "";
            updateClearInput();
        }
    }

    /* --------------------------------------------------------------- History */

    function renderHistory() {
        const count = state.history.length;
        els.historyCount.textContent = String(count);
        els.clearHistory.disabled = count === 0;

        if (count === 0) {
            els.historyList.innerHTML = '<span class="history-empty-inline">暂无搜索记录</span>';
            renderGlobalSuggestions();
            return;
        }

        els.historyList.innerHTML = state.history
            .map((item) => {
                const safeItem = escapeHtml(item);
                return `
                    <div class="history-row">
                        <button class="history-query" type="button" data-history-action="search" data-query="${safeItem}" title="搜索「${safeItem}」">
                            ${icon("i-clock")}
                            <span>${safeItem}</span>
                        </button>
                        <button class="history-remove" type="button" data-history-action="remove" data-query="${safeItem}" aria-label="从历史中删除「${safeItem}」" title="删除这条历史">
                            ${icon("i-x")}
                        </button>
                    </div>
                `;
            })
            .join("");
        renderGlobalSuggestions();
    }

    function removeHistoryItem(query) {
        const previous = [...state.history];
        state.history = state.history.filter((item) => item !== query);
        persistHistory();
        renderHistory();
        showToast(`已删除「${query}」`, "撤销", () => {
            state.history = previous;
            persistHistory();
            renderHistory();
        });
    }

    function clearAllHistory() {
        if (state.history.length === 0) return;
        const previous = [...state.history];
        state.history = [];
        persistHistory();
        renderHistory();
        showToast("已清空搜索历史", "撤销", () => {
            state.history = previous;
            persistHistory();
            renderHistory();
        });
    }

    /* -------------------------------------------------------------- Carousel */

    function renderTabs() {
        els.carouselTabs.innerHTML = SLIDES.map(
            (slide, index) => `
                <button
                    class="carousel-tab${index === state.slide ? " is-active" : ""}"
                    type="button"
                    role="tab"
                    aria-selected="${index === state.slide}"
                    tabindex="${index === state.slide ? "0" : "-1"}"
                    data-slide-index="${index}"
                >${escapeHtml(slide.tab)}</button>
            `,
        ).join("");
    }

    function renderDots() {
        els.carouselDots.innerHTML = SLIDES.map(
            (slide, index) => `
                <button
                    class="carousel-dot${index === state.slide ? " is-active" : ""}"
                    type="button"
                    data-slide-index="${index}"
                    aria-label="切换到${escapeHtml(slide.tab)}"
                    aria-current="${index === state.slide ? "true" : "false"}"
                ></button>
            `,
        ).join("");
    }

    function renderSlide(direction = 1, animate = true) {
        const slide = SLIDES[state.slide];
        const directionClass = animate ? (direction < 0 ? " enter-prev" : "") : "";
        const items = slide.items
            .map((item, index) => {
                const safeQuery = escapeHtml(item.query);
                return `
                    <button class="slide-item" type="button" data-query="${safeQuery}" aria-label="搜索「${safeQuery}」">
                        <span class="slide-rank" aria-hidden="true">${String(index + 1).padStart(2, "0")}</span>
                        <span class="slide-item-body">
                            <span class="slide-item-title">${escapeHtml(item.title)}</span>
                            <span class="slide-item-meta">${escapeHtml(item.meta)}</span>
                        </span>
                    </button>
                `;
            })
            .join("");

        els.carouselViewport.innerHTML = `
            <article class="carousel-card theme-${slide.theme}${directionClass}" role="tabpanel" aria-label="${escapeHtml(slide.title)}">
                <span class="slide-big-number" aria-hidden="true">${slide.number}</span>
                <div class="slide-top">
                    <span class="slide-kicker">${icon(slide.kickerIcon)}${escapeHtml(slide.kicker)}</span>
                    <span class="slide-index">NO. ${slide.number} / 03</span>
                </div>
                <h3 class="slide-title">${escapeHtml(slide.title)}</h3>
                <p class="slide-summary">${escapeHtml(slide.summary)}</p>
                <div class="slide-list">${items}</div>
                <div class="slide-footer">
                    <span>${icon("i-sparkle")}${escapeHtml(slide.footer)}</span>
                    <span><strong>${escapeHtml(slide.updated)}</strong></span>
                </div>
            </article>
        `;
        els.carouselCounter.textContent = `${String(state.slide + 1).padStart(2, "0")} / 03`;
        renderTabs();
        renderDots();
    }

    function setSlide(nextIndex, direction) {
        const total = SLIDES.length;
        const normalized = ((nextIndex % total) + total) % total;
        if (normalized === state.slide) return;
        const inferredDirection = direction ?? (normalized < state.slide ? -1 : 1);
        state.slide = normalized;
        renderSlide(inferredDirection, true);
    }

    /* ---------------------------------------------------------------- Results */

    function buildResults(query) {
        const q = query.trim();
        const accountShort = q.length > 12 ? `${q.slice(0, 12)}…` : q;
        return [
            {
                type: "board",
                context: "学科板块",
                time: "2.8k 关注",
                title: `${q} 学习与讨论`,
                excerpt: `聚集了持续讨论「${q}」的同学与创作者，每天都有新的问题、经验和资料在这里交换。`,
                author: "林深",
                avatar: "林",
                role: "板块主理人",
                stats: [
                    { icon: "i-users", text: "2.8k 成员" },
                    { icon: "i-message", text: "128 条讨论" },
                ],
            },
            {
                type: "post",
                context: "社区讨论",
                time: "2 小时前",
                title: `关于「${q}」的 7 个实用思路，一次讲清楚`,
                excerpt: `从概念到实践，社区成员把关于「${q}」的讨论整理成了一份可以马上用起来的清单。`,
                author: "林深",
                avatar: "林",
                role: "社区创作者",
                stats: [
                    { icon: "i-eye", text: "1.2k 阅读" },
                    { icon: "i-message", text: "48 回复" },
                ],
            },
            {
                type: "post",
                context: "经验分享",
                time: "5 小时前",
                title: `我是如何用 ${q} 解决一个真实问题的`,
                excerpt: "没有一步到位的方法，只有一次次试错之后的复盘。记录这段经历，希望能给同样在摸索的你一点参考。",
                author: "陈屿",
                avatar: "陈",
                role: "独立开发者",
                stats: [
                    { icon: "i-eye", text: "642 阅读" },
                    { icon: "i-message", text: "23 回复" },
                ],
            },
            {
                type: "article",
                context: "深度长文",
                time: "昨天",
                title: `读懂 ${q}：从 0 到 1 的学习路径`,
                excerpt: `不堆砌术语，用清晰的章节搭起关于「${q}」的知识框架，适合刚开始了解这个主题的人。`,
                author: "周见",
                avatar: "周",
                role: "专栏作者",
                stats: [
                    { icon: "i-eye", text: "3.2k 阅读" },
                    { icon: "i-clock", text: "12 分钟" },
                ],
            },
            {
                type: "project",
                context: "协作项目",
                time: "进行中",
                title: `${q} 实践计划`,
                excerpt: `一个围绕「${q}」展开的开放协作项目，正在招募愿意一起动手、一起复盘的同伴。`,
                author: "陈屿",
                avatar: "陈",
                role: "项目发起人",
                stats: [
                    { icon: "i-users", text: "6 位成员" },
                    { icon: "i-trend", text: "64% 完成" },
                ],
            },
            {
                type: "column",
                context: "精选专栏",
                time: "昨天更新",
                title: `每周 ${q} 观察：把碎片整理成体系`,
                excerpt: `不追逐每一个热点，只记录真正值得留下的变化。每周一篇，和你一起把关于「${q}」的碎片连成线。`,
                author: "不晚编辑部",
                avatar: "不",
                role: "专栏主理人",
                stats: [
                    { icon: "i-users", text: "3.2k 订阅" },
                    { icon: "i-book", text: "12 篇" },
                ],
            },
            {
                type: "file",
                context: "资料合集",
                time: "3 天前",
                title: `${q} 学习资料合集（持续更新）`,
                excerpt: `精选文章、工具与书单，汇总了社区里关于「${q}」的优质资料，建议收藏后慢慢看。`,
                author: "LKM 编辑部",
                avatar: "L",
                role: "官方整理",
                stats: [
                    { icon: "i-bookmark", text: "892 收藏" },
                    { icon: "i-file", text: "36 份文件" },
                ],
            },
            {
                type: "account",
                context: "知识创作者",
                time: "3.8k 关注",
                title: `林深 · 持续分享「${q}」的创作者`,
                excerpt: `计算机科学与学习方法领域的持续写作者，已更新 126 篇内容。擅长把复杂的 ${accountShort} 话题讲得清楚、有趣。`,
                author: "林深",
                avatar: "林",
                role: "认证创作者",
                stats: [
                    { icon: "i-users", text: "3.8k 关注" },
                    { icon: "i-file", text: "126 篇内容" },
                ],
            },
            {
                type: "info",
                context: "群聊信息",
                time: "昨天",
                title: `学习小组：关于「${q}」的讨论记录`,
                excerpt: `“你上次提到的 ${accountShort} 方法很有启发，我把相关链接和笔记整理在这里了，大家可以接着聊。”`,
                author: "学习小组",
                avatar: "学",
                role: "群聊 · 6 条相关信息",
                stats: [
                    { icon: "i-chat", text: "6 条相关信息" },
                    { icon: "i-clock", text: "昨天" },
                ],
            },
        ];
    }

    function renderResults() {
        if (!state.isSearching) return;
        const isTag = state.tagMode;
        const tagText = state.tagQuery;
        const q = isTag ? `#${tagText}` : state.query;
        const filter = isTag ? "all" : state.scope;
        const results = buildResults(q);
        const allPreviewTypes = ["board", "post", "article", "project"];
        const visible =
            filter === "all"
                ? allPreviewTypes.map((type) => results.find((item) => item.type === type)).filter(Boolean)
                : results.filter((item) => item.type === filter);
        const tagTotal = 96 + Array.from(tagText).length * 12;

        els.resultQuery.textContent = q;
        els.resultHeadingLead.textContent = isTag ? "标签 " : "“";
        els.resultHeadingTail.textContent = isTag ? " 的相关内容" : "” 的搜索结果";
        els.resultCount.textContent = String(isTag ? tagTotal : (RESULT_TOTALS[filter] ?? RESULT_TOTALS.all));
        els.resultCountNoun.textContent = isTag ? "条带有该标签的内容" : "条相关内容";
        els.tagSearchHint.hidden = !isTag;
        els.resultsView.classList.toggle("is-tag-search", isTag);

        Array.from(els.resultTabs.querySelectorAll(".result-tab")).forEach((tab) => {
            const active = tab.dataset.filter === filter;
            tab.classList.toggle("is-active", active);
            tab.setAttribute("aria-selected", String(active));
        });

        els.resultList.innerHTML = visible
            .map((result) => {
                const type = resultTypeMeta[result.type];
                const stats = result.stats
                    .map((stat) => `<span>${icon(stat.icon)}${escapeHtml(stat.text)}</span>`)
                    .join("");
                return `
                    <article class="result-card">
                        <div class="result-meta">
                            <span class="result-type ${type.className}">${icon(type.icon)}${type.label}</span>
                            <span>${escapeHtml(result.context)}</span>
                            <span>·</span>
                            <span>${escapeHtml(result.time)}</span>
                        </div>
                        <h3>${highlight(result.title, q)}</h3>
                        <p>${highlight(result.excerpt, q)}</p>
                        <div class="result-footer">
                            <div class="result-author">
                                <span class="result-avatar">${escapeHtml(result.avatar)}</span>
                                <span><strong>${escapeHtml(result.author)}</strong> · ${escapeHtml(result.role)}</span>
                            </div>
                            <div class="result-stats">${stats}</div>
                        </div>
                    </article>
                `;
            })
            .join("");
    }

    /* ------------------------------------------------------------------ Toast */

    function hideToast() {
        window.clearTimeout(toastTimer);
        els.toast.classList.remove("is-visible");
        els.toastAction.hidden = true;
        toastCallback = null;
    }

    function showToast(message, actionLabel = "", callback = null, duration = 3600) {
        window.clearTimeout(toastTimer);
        els.toastMessage.textContent = message;
        toastCallback = callback;
        if (actionLabel && callback) {
            els.toastAction.textContent = actionLabel;
            els.toastAction.hidden = false;
        } else {
            els.toastAction.hidden = true;
        }
        els.toast.classList.add("is-visible");
        toastTimer = window.setTimeout(hideToast, duration);
    }

    /* ----------------------------------------------------------------- Events */

    function bindCarouselSwipe() {
        let startX = 0;
        let startY = 0;
        let tracking = false;

        els.carouselViewport.addEventListener(
            "touchstart",
            (event) => {
                if (event.touches.length !== 1) return;
                const touch = event.touches[0];
                startX = touch.clientX;
                startY = touch.clientY;
                tracking = true;
            },
            { passive: true },
        );

        els.carouselViewport.addEventListener(
            "touchend",
            (event) => {
                if (!tracking || event.changedTouches.length !== 1) return;
                tracking = false;
                const touch = event.changedTouches[0];
                const dx = touch.clientX - startX;
                const dy = touch.clientY - startY;
                if (Math.abs(dx) < 44 || Math.abs(dx) < Math.abs(dy) * 1.4) return;
                setSlide(state.slide + (dx < 0 ? 1 : -1), dx < 0 ? 1 : -1);
            },
            { passive: true },
        );

        // Mouse/pen drag mirrors the phone swipe, so the preview can also be
        // tested by dragging inside the mobile frame on a desktop browser.
        let pointerStartX = 0;
        let pointerStartY = 0;
        let pointerTracking = false;
        let pointerSwiped = false;

        els.carouselViewport.addEventListener("mousedown", (event) => {
            if (event.button !== 0) return;
            pointerStartX = event.clientX;
            pointerStartY = event.clientY;
            pointerTracking = true;
            pointerSwiped = false;
            event.preventDefault();
        });

        window.addEventListener("mousemove", (event) => {
            if (!pointerTracking || pointerSwiped) return;
            const dx = event.clientX - pointerStartX;
            const dy = event.clientY - pointerStartY;
            if (Math.abs(dx) < 56 || Math.abs(dx) < Math.abs(dy) * 1.4) return;
            pointerSwiped = true;
            setSlide(state.slide + (dx < 0 ? 1 : -1), dx < 0 ? 1 : -1);
        });

        window.addEventListener("mouseup", () => {
            pointerTracking = false;
        });
    }

    function bindEvents() {
        els.searchForm.addEventListener("submit", (event) => {
            event.preventDefault();
            executeSearch(els.searchInput.value);
        });

        els.globalSearchInput.addEventListener("focus", openGlobalSuggestions);
        els.globalSearchInput.addEventListener("click", openGlobalSuggestions);
        els.globalSearchInput.addEventListener("input", () => {
            if (state.currentPage !== "search") openGlobalSuggestions();
        });
        els.globalSearchForm.addEventListener("submit", (event) => {
            event.preventDefault();
            searchFromCurrentSource(els.globalSearchInput.value);
        });

        [els.globalSuggestions, els.mobileSuggestions].forEach((container) => {
            container.addEventListener("click", (event) => {
                const clear = event.target.closest("[data-suggest-clear]");
                if (clear) {
                    event.stopPropagation();
                    clearAllHistory();
                    return;
                }
                const item = event.target.closest("[data-suggest-query]");
                if (item) searchFromCurrentSource(item.dataset.suggestQuery || "");
            });
        });

        els.mobileSearchTrigger.addEventListener("click", openMobileSearch);
        els.mobileSearchClose.addEventListener("click", closeMobileSearch);
        els.mobileSearchBackdrop.addEventListener("click", closeMobileSearch);
        els.mobileSearchForm.addEventListener("submit", (event) => {
            event.preventDefault();
            searchFromCurrentSource(els.mobileSearchInput.value);
        });

        document.querySelectorAll(".rail-button[data-page]").forEach((button) => {
            button.addEventListener("click", () => goToPage(button.dataset.page || ""));
        });

        els.scopeButton.addEventListener("click", toggleScopeMenu);
        els.scopeMenu.addEventListener("click", (event) => {
            const option = event.target.closest(".scope-option");
            if (option) setScope(option.dataset.scope || "all");
        });

        els.searchInput.addEventListener("input", updateClearInput);
        els.searchInput.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && (els.searchInput.value || state.isSearching)) {
                event.preventDefault();
                exitSearch();
                updateChrome();
            }
        });

        els.clearInput.addEventListener("click", () => {
            els.searchInput.value = "";
            updateClearInput();
            if (state.isSearching) exitSearch();
            updateChrome();
            els.searchInput.focus();
        });

        els.interestList.addEventListener("click", (event) => {
            const button = event.target.closest(".interest-chip");
            if (button) executeSearch(button.dataset.query || "");
        });

        els.historyList.addEventListener("click", (event) => {
            const button = event.target.closest("[data-history-action]");
            if (!button) return;
            if (button.dataset.historyAction === "remove") {
                removeHistoryItem(button.dataset.query || "");
            } else {
                executeSearch(button.dataset.query || "");
            }
        });

        els.clearHistory.addEventListener("click", clearAllHistory);

        els.carouselTabs.addEventListener("click", (event) => {
            const tab = event.target.closest(".carousel-tab");
            if (!tab) return;
            const nextIndex = Number(tab.dataset.slideIndex);
            if (!Number.isFinite(nextIndex)) return;
            setSlide(nextIndex);
        });

        els.prevSlide.addEventListener("click", () => setSlide(state.slide - 1, -1));
        els.nextSlide.addEventListener("click", () => setSlide(state.slide + 1, 1));
        els.carouselDots.addEventListener("click", (event) => {
            const dot = event.target.closest(".carousel-dot");
            if (!dot) return;
            const nextIndex = Number(dot.dataset.slideIndex);
            if (Number.isFinite(nextIndex)) setSlide(nextIndex);
        });

        els.carouselViewport.addEventListener("click", (event) => {
            const item = event.target.closest(".slide-item");
            if (item) executeSearch(item.dataset.query || "");
        });

        els.carouselViewport.addEventListener("keydown", (event) => {
            if (event.key === "ArrowLeft") {
                event.preventDefault();
                els.prevSlide.focus();
                setSlide(state.slide - 1, -1);
            } else if (event.key === "ArrowRight") {
                event.preventDefault();
                els.nextSlide.focus();
                setSlide(state.slide + 1, 1);
            }
        });

        bindCarouselSwipe();

        els.backToDiscover.addEventListener("click", handleBackFromSearch);
        els.mobileBack.addEventListener("click", handleBackFromSearch);
        els.desktopBack.addEventListener("click", handleBackFromSearch);

        els.resultTabs.addEventListener("click", (event) => {
            const tab = event.target.closest(".result-tab");
            if (!tab) return;
            setScope(tab.dataset.filter || "all");
        });

        els.resultsView.addEventListener("click", (event) => {
            const related = event.target.closest(".related-term");
            if (related) executeSearch(related.dataset.query || "");
        });

        els.toastAction.addEventListener("click", () => {
            const callback = toastCallback;
            hideToast();
            if (callback) callback();
        });

        document.addEventListener("click", (event) => {
            const target = event.target;
            if (!els.scopeMenu.hidden && !target.closest("#scopeMenu") && !target.closest("#scopeButton")) {
                closeScopeMenu();
            }
            if (!els.globalSuggestions.hidden && !target.closest("#globalSearchWrap")) {
                closeGlobalSuggestions();
            }
        });

        document.addEventListener("keydown", (event) => {
            const target = event.target;
            const isTyping = target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement;
            if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
                event.preventDefault();
                if (state.currentPage === "search") {
                    els.searchInput.focus();
                    els.searchInput.select();
                } else if (window.matchMedia("(max-width: 760px)").matches) {
                    openMobileSearch();
                } else {
                    els.globalSearchInput.focus();
                    els.globalSearchInput.select();
                    openGlobalSuggestions();
                }
                return;
            }
            if (event.key === "Escape" && !els.mobileSearchOverlay.hidden) {
                closeMobileSearch();
                return;
            }
            if (event.key === "Escape" && !els.globalSuggestions.hidden) {
                closeGlobalSuggestions();
                return;
            }
            if (event.key === "Escape" && !els.scopeMenu.hidden) {
                closeScopeMenu();
                els.scopeButton.focus();
                return;
            }
            if (event.key === "Escape" && !isTyping) {
                if (state.isSearching) {
                    exitSearch();
                    updateChrome();
                } else if (els.searchInput.value) {
                    els.searchInput.value = "";
                    updateClearInput();
                }
            }
        });

        window.addEventListener("message", (event) => {
            if (!event.data) return;
            if (event.data.type === "lkm-preview-reset") {
                window.resetSearchPreview();
            } else if (event.data.type === "lkm-preview-page") {
                goToPage(event.data.page, { notify: false });
            }
        });
    }

    function resetSearchPreview() {
        try {
            window.localStorage.removeItem(HISTORY_KEY);
            window.localStorage.removeItem(REC_HIDDEN_KEY);
        } catch (_) {
            /* Ignore unavailable storage. */
        }
        state.history = [...DEFAULT_HISTORY];
        state.slide = 0;
        state.scope = "all";
        state.originPage = null;
        closeScopeMenu();
        closeGlobalSuggestions();
        closeMobileSearch();
        updateScopeUI();
        els.searchInput.value = "";
        updateClearInput();
        goToPage("search");
        renderHistory();
        renderSlide(1, false);
        showToast("演示已重置");
    }

    function init() {
        updateScopeUI();
        closeScopeMenu();
        closeGlobalSuggestions();
        closeMobileSearch();
        updateClearInput();
        renderHistory();
        renderSlide(1, false);
        bindEvents();
        updateChrome();
        window.setPreviewPage = (page) => goToPage(page);
        window.resetSearchPreview = resetSearchPreview;
        const initialPage = new URLSearchParams(window.location.search).get("page");
        if (initialPage && (initialPage === "search" || SOURCE_PAGES[initialPage])) {
            goToPage(initialPage, { notify: false });
        }
    }

    init();
})();
