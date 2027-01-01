import assert from "node:assert/strict";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { openPreview } from "./cdp.mjs";

const root = path.resolve(".design-preview/search-redesign");
const canvasUrl = pathToFileURL(path.join(root, "search-canvas.html")).href;
const boardUrl = pathToFileURL(path.join(root, "index.html")).href;
const shotDir = path.join(root, "screenshots");

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const results = {};

async function click(cdp, expression) {
    const clicked = await cdp.evaluate(`(() => {
        const element = (${expression});
        if (!element) return false;
        element.click();
        return true;
    })()`);
    assert.equal(clicked, true, `Could not click: ${expression}`);
    await sleep(380);
}

async function text(cdp, selector) {
    return cdp.evaluate(`document.querySelector(${JSON.stringify(selector)})?.textContent.trim() ?? ""`);
}

async function layoutReport(cdp) {
    return cdp.evaluate(`(() => {
        const viewport = document.documentElement.clientWidth;
        const offenders = [...document.querySelectorAll("body *")]
            .map((element) => ({ element, rect: element.getBoundingClientRect() }))
            .filter(({ element, rect }) => {
                if (rect.width <= 0 || (rect.right <= viewport + 1 && rect.left >= -1)) return false;
                // Content inside an intentional horizontal scroller (hot terms, tabs)
                // may sit past the viewport edge without making the page overflow.
                let parent = element.parentElement;
                while (parent && parent !== document.body) {
                    const style = getComputedStyle(parent);
                    if (["auto", "scroll", "hidden"].includes(style.overflowX)) return false;
                    parent = parent.parentElement;
                }
                return true;
            })
            .slice(0, 12)
            .map(({ element, rect }) => ({
                tag: element.tagName.toLowerCase(),
                id: element.id || "",
                cls: typeof element.className === "string" ? element.className.slice(0, 70) : "",
                left: Math.round(rect.left),
                right: Math.round(rect.right),
            }));
        return {
            innerWidth: window.innerWidth,
            clientWidth: viewport,
            scrollWidth: document.documentElement.scrollWidth,
            scrollHeight: document.documentElement.scrollHeight,
            offenders,
        };
    })()`);
}

/* ---------------------------------------------------------------- Desktop */

const desktop = await openPreview({
    url: canvasUrl,
    width: 1440,
    height: 900,
    profileTag: "verify-desktop",
});

try {
    const { cdp } = desktop;
    results.desktopLayout = await layoutReport(cdp);
    assert.equal(results.desktopLayout.scrollWidth, 1440, "Desktop page must not scroll horizontally");
    assert.equal(results.desktopLayout.offenders.length, 0, "Desktop must not have clipped elements");
    await desktop.screenshot(path.join(shotDir, "desktop-default.png"));

    // Targeted search scope: nine choices, button label, placeholder, and outside-click close.
    assert.equal(await cdp.evaluate('document.getElementById("app").dataset.pageMode'), "search");
    assert.equal(await cdp.evaluate('document.getElementById("globalSearchWrap").hidden'), true);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".slide-item").length'), 10);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".interest-chip").length'), 6);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".active-person").length'), 5);
    assert.equal(await cdp.evaluate('getComputedStyle(document.querySelector(".interest-strip")).display'), "flex");
    assert.equal(await cdp.evaluate('getComputedStyle(document.getElementById("peoplePanel")).display'), "flex");
    assert.equal(
        await cdp.evaluate('document.querySelectorAll(".slide-item-arrow, .rec-card, .rec-arrow, .rec-actions, #recPanel, #recList, #interestPanel, .interest-panel, .interest-panel-item, #refreshRecs, #hideRecs, #showRecs, #recHidden").length'),
        0,
        "Row-end arrow cards and the old recommendation panels must be removed",
    );
    assert.equal(await cdp.evaluate('document.querySelectorAll(".history-panel").length'), 0);
    await click(cdp, 'document.getElementById("scopeButton")');
    assert.equal(await cdp.evaluate('document.getElementById("scopeMenu").hidden'), false);
    const scopeOptions = await cdp.evaluate('[...document.querySelectorAll(".scope-option strong")].map((item) => item.textContent.trim())');
    assert.deepEqual(scopeOptions, ["全部", "板块", "帖子", "文章", "项目", "专栏", "文件", "账号", "信息"]);
    await click(cdp, 'document.querySelector(".scope-option[data-scope=article]")');
    assert.equal(await text(cdp, "#scopeLabel"), "文章");
    assert.equal(await cdp.evaluate('document.getElementById("searchInput").placeholder'), "搜索文章…");
    assert.equal(await cdp.evaluate('document.getElementById("scopeMenu").hidden'), true);
    await click(cdp, 'document.getElementById("scopeButton")');
    await click(cdp, 'document.querySelector(".hero-copy h1")');
    assert.equal(await cdp.evaluate('document.getElementById("scopeMenu").hidden'), true);
    await click(cdp, 'document.getElementById("scopeButton")');
    await click(cdp, 'document.querySelector(".scope-option[data-scope=all]")');
    assert.equal(await text(cdp, "#scopeLabel"), "全部");
    results.scope = "nine targeted search scopes in the new order, placeholder update and menu dismissal work";

    // Carousel: arrows wrap around, tabs and counter stay in sync.
    assert.equal(await text(cdp, ".slide-title"), "本周热议");
    assert.equal(await text(cdp, "#carouselCounter"), "01 / 03");
    await click(cdp, 'document.getElementById("nextSlide")');
    assert.equal(await text(cdp, ".slide-title"), "优秀专栏推荐");
    assert.equal(await text(cdp, "#carouselCounter"), "02 / 03");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".slide-item").length'), 10);
    await click(cdp, 'document.getElementById("prevSlide")');
    assert.equal(await text(cdp, ".slide-title"), "本周热议");
    const tabLabels = await cdp.evaluate('[...document.querySelectorAll(".carousel-tab")].map((tab) => tab.textContent.trim())');
    assert.deepEqual(tabLabels, ["本周热议", "优秀专栏", "精品榜"]);
    await click(cdp, 'document.querySelectorAll(".carousel-tab")[2]');
    assert.equal(await text(cdp, ".slide-title"), "精品榜");
    assert.equal(await text(cdp, "#carouselCounter"), "03 / 03");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".slide-item").length'), 10);
    results.carousel = "three rankings each show 10 items; arrows, tabs and wrap-around counter work";

    // Mouse drag mirrors the mobile swipe for people testing the board with a mouse.
    await cdp.evaluate(`(() => {
        const el = document.getElementById("carouselViewport");
        const rect = el.getBoundingClientRect();
        const y = Math.min(rect.top + 120, window.innerHeight - 40);
        const x = rect.left + rect.width * 0.7;
        el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, button: 0, clientX: x, clientY: y }));
        window.dispatchEvent(new MouseEvent("mousemove", { bubbles: true, clientX: x - 90, clientY: y }));
        window.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, clientX: x - 90, clientY: y }));
        return true;
    })()`);
    await sleep(420);
    assert.equal(await text(cdp, ".slide-title"), "本周热议");
    assert.equal(await text(cdp, "#carouselCounter"), "01 / 03");
    results.mouseDrag = "horizontal mouse drag wraps to the next ranking";

    // History: delete one, undo, clear all, undo.
    assert.equal(await text(cdp, "#historyCount"), "6");
    await click(cdp, 'document.querySelector(".history-remove")');
    assert.equal(await text(cdp, "#historyCount"), "5");
    assert.match(await text(cdp, "#toastMessage"), /已删除/);
    await click(cdp, 'document.getElementById("toastAction")');
    assert.equal(await text(cdp, "#historyCount"), "6");
    await click(cdp, 'document.getElementById("clearHistory")');
    assert.equal(await text(cdp, "#historyCount"), "0");
    assert.match(await text(cdp, "#historyList"), /暂无搜索记录/);
    await click(cdp, 'document.getElementById("toastAction")');
    assert.equal(await text(cdp, "#historyCount"), "6");
    results.history = "single delete, clear all and both undo actions work";

    // The former recommendation column now showcases active people.
    assert.equal(await text(cdp, ".active-person .person-name"), "林深");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".active-person").length'), 5);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".people-panel").length'), 1);
    results.peoplePanel = "desktop right column shows five active community members";

    // Search + results + history insertion.
    await cdp.evaluate(`(() => {
        const input = document.getElementById("searchInput");
        input.value = "测试关键词";
        input.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await click(cdp, 'document.querySelector(".search-submit")');
    assert.equal(await cdp.evaluate('document.getElementById("resultsView").hidden'), false);
    assert.equal(await cdp.evaluate('document.getElementById("discoverView").hidden'), true);
    assert.equal(await text(cdp, "#resultQuery"), "测试关键词");
    assert.equal(await text(cdp, "#resultCount"), "128");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-card").length'), 4);
    assert.equal(await text(cdp, ".history-query span"), "测试关键词");
    assert.equal(await cdp.evaluate('document.getElementById("historyCount").textContent'), "7");
    results.search = "query submits, shows targeted sample groups, and becomes first history item";

    // Result tabs and the search scope selector stay in sync.
    const resultFilters = await cdp.evaluate('[...document.querySelectorAll(".result-tab")].map((tab) => tab.dataset.filter)');
    assert.deepEqual(resultFilters, ["all", "board", "post", "article", "project", "column", "file", "account", "info"]);
    await click(cdp, 'document.querySelector(".result-tab[data-filter=info]")');
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-card").length'), 1);
    assert.equal(await text(cdp, "#resultCount"), "4");
    assert.equal(await text(cdp, "#scopeLabel"), "信息");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-type.is-info").length'), 1);
    await click(cdp, 'document.getElementById("scopeButton")');
    await click(cdp, 'document.querySelector(".scope-option[data-scope=file]")');
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-card").length'), 1);
    assert.equal(await text(cdp, "#resultCount"), "8");
    assert.equal(await text(cdp, "#scopeLabel"), "文件");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-type.is-file").length'), 1);
    await click(cdp, 'document.querySelector(".result-tab[data-filter=project]")');
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-card").length'), 1);
    assert.equal(await text(cdp, "#resultCount"), "10");
    assert.equal(await text(cdp, "#scopeLabel"), "项目");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-type.is-project").length'), 1);
    await click(cdp, 'document.querySelector(".result-tab[data-filter=board]")');
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-card").length'), 1);
    assert.equal(await text(cdp, "#resultCount"), "8");
    assert.equal(await text(cdp, "#scopeLabel"), "板块");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-type.is-board").length'), 1);
    await click(cdp, 'document.querySelector(".result-tab[data-filter=all]")');
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-card").length'), 4);
    assert.equal(await text(cdp, "#resultCount"), "128");

    // Related search replaces the query, then clearing returns to discovery.
    await click(cdp, 'document.querySelector(".related-term")');
    assert.equal(await cdp.evaluate('document.getElementById("searchInput").value'), "AI 智能体 入门");
    assert.equal(await text(cdp, "#resultQuery"), "AI 智能体 入门");
    await click(cdp, 'document.getElementById("clearInput")');
    assert.equal(await cdp.evaluate('document.getElementById("resultsView").hidden'), true);
    assert.equal(await cdp.evaluate('document.getElementById("discoverView").hidden'), false);
    assert.equal(await cdp.evaluate('document.getElementById("searchInput").value'), "");
    assert.equal(await cdp.evaluate('document.getElementById("searchPage").classList.contains("is-searching")'), false);
    results.resultsState = "nine result tabs, board/project/file/info samples, related search and return to discovery work";
    results.historyAfterSearch = await text(cdp, "#historyCount");

    // The restored compact interest strip runs a search directly.
    await click(cdp, 'document.querySelector(".interest-chip")');
    assert.equal(await text(cdp, "#resultQuery"), "AI 智能体");
    assert.equal(await cdp.evaluate('document.getElementById("resultsView").hidden'), false);
    await click(cdp, 'document.getElementById("clearInput")');
    results.interest = "restored desktop interest strip item searches directly";

    // A leading # switches the results page into tag search mode.
    await cdp.evaluate(`(() => {
        const input = document.getElementById("searchInput");
        input.value = "#AI";
        input.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await click(cdp, 'document.querySelector(".search-submit")');
    assert.equal(await cdp.evaluate('document.getElementById("resultsView").classList.contains("is-tag-search")'), true);
    assert.equal(await cdp.evaluate('document.getElementById("tagSearchHint").hidden'), false);
    assert.equal(await cdp.evaluate('getComputedStyle(document.getElementById("resultTabs")).display'), "none");
    assert.equal((await text(cdp, "#resultHeadingLead")).trim(), "标签");
    assert.equal(await text(cdp, "#resultQuery"), "#AI");
    assert.equal(await text(cdp, "#resultCount"), "120");
    assert.match(await text(cdp, "#resultCountNoun"), /带有该标签/);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-card").length'), 4);
    assert.equal(await text(cdp, "#scopeLabel"), "全部");
    await click(cdp, 'document.getElementById("clearInput")');

    // A bare # asks for a tag name instead of submitting an empty tag search.
    await cdp.evaluate(`(() => {
        const input = document.getElementById("searchInput");
        input.value = "#";
        input.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await click(cdp, 'document.querySelector(".search-submit")');
    assert.equal(await cdp.evaluate('document.getElementById("resultsView").hidden'), true);
    assert.match(await text(cdp, "#toastMessage"), /在 # 后输入标签名称/);
    await cdp.evaluate('document.getElementById("searchInput").value = ""; document.getElementById("clearInput").click();');
    results.tagSearch = "hash prefix enters tag mode; bare hash asks for a tag name";
} finally {
    await desktop.close();
}

/* ---------------------------------------------------- Contextual page search */

const contextDesktop = await openPreview({
    url: canvasUrl,
    width: 1440,
    height: 900,
    profileTag: "verify-context-desktop",
});

try {
    const { cdp } = contextDesktop;

    // Explore: searching from the global topbar defaults to 全部 and returns to 探索.
    await click(cdp, 'document.querySelector(".rail-button[data-page=explore]")');
    assert.equal(await cdp.evaluate('document.getElementById("sourcePage").hidden'), false);
    assert.equal(await cdp.evaluate('document.getElementById("searchPage").hidden'), true);
    assert.equal(await cdp.evaluate('document.getElementById("app").dataset.pageMode'), "source");
    assert.equal(await cdp.evaluate('document.querySelector("[data-source-page=explore]").hidden'), false);
    assert.equal(await cdp.evaluate('document.getElementById("globalSearchWrap").hidden'), false);
    assert.equal(await text(cdp, "#globalScopeLabel"), "全部");
    assert.equal(await cdp.evaluate('document.getElementById("globalSearchInput").placeholder'), "搜索或运行命令…");
    assert.equal(await cdp.evaluate('document.querySelector(".rail-button[data-page=explore]").classList.contains("is-active")'), true);

    // Clicking the desktop search field opens the compact Top 5 + history panel.
    await click(cdp, 'document.getElementById("globalSearchInput")');
    assert.equal(await cdp.evaluate('document.getElementById("globalSuggestions").hidden'), false);
    assert.equal(await cdp.evaluate('document.querySelectorAll("#globalSuggestions .suggest-item").length'), 5);
    const topRanks = await cdp.evaluate('[...document.querySelectorAll("#globalSuggestions .suggest-rank")].map((item) => item.textContent.trim())');
    assert.deepEqual(topRanks, ["01", "02", "03", "04", "05"]);
    assert.equal(await cdp.evaluate('document.querySelectorAll("#globalSuggestions .suggest-history-item").length'), 6);
    const suggestionHeads = await cdp.evaluate('[...document.querySelectorAll("#globalSuggestions .suggest-head > span:first-child")].map((item) => item.textContent.trim())');
    assert.deepEqual(suggestionHeads, ["本周热议", "搜索历史"]);
    await sleep(200);
    await contextDesktop.screenshot(path.join(shotDir, "desktop-explore-search.png"));

    await cdp.evaluate(`(() => {
        const input = document.getElementById("globalSearchInput");
        input.value = "AI 智能体";
        input.dispatchEvent(new Event("input", { bubbles: true }));
        document.getElementById("globalSearchForm").requestSubmit();
    })()`);
    await sleep(520);
    assert.equal(await cdp.evaluate('document.getElementById("searchPage").hidden'), false);
    assert.equal(await cdp.evaluate('document.getElementById("resultsView").hidden'), false);
    assert.equal(await text(cdp, "#scopeLabel"), "全部");
    assert.equal(await text(cdp, "#resultCount"), "128");
    assert.equal(await text(cdp, "#crumbRoot"), "探索");
    assert.equal(await text(cdp, "#crumbCurrent"), "搜索结果");
    assert.equal(await cdp.evaluate('document.getElementById("desktopBack").hidden'), false);
    assert.equal(await text(cdp, "#backLinkLabel"), "返回探索");
    await click(cdp, 'document.getElementById("desktopBack")');
    assert.equal(await cdp.evaluate('document.getElementById("sourcePage").hidden'), false);
    assert.equal(await cdp.evaluate('document.querySelector("[data-source-page=explore]").hidden'), false);
    assert.equal(await cdp.evaluate('document.getElementById("searchPage").hidden'), true);
    assert.equal(await cdp.evaluate('document.getElementById("globalSearchInput").value'), "");
    results.exploreContext = "desktop Explore search opens Top 5 + history, defaults to 全部 and returns to Explore";

    // Chat: topbar scope defaults to 信息; back from results returns to the full chat page.
    await click(cdp, 'document.querySelector(".rail-button[data-page=chat]")');
    assert.equal(await cdp.evaluate('document.querySelector("[data-source-page=chat]").hidden'), false);
    assert.equal(await text(cdp, "#globalScopeLabel"), "信息");
    assert.equal(await cdp.evaluate('document.getElementById("globalSearchInput").placeholder'), "搜索聊天与私信记录…");
    await click(cdp, 'document.getElementById("globalSearchInput")');
    assert.equal(await cdp.evaluate('document.getElementById("globalSuggestions").hidden'), false);
    await sleep(160);
    await contextDesktop.screenshot(path.join(shotDir, "desktop-chat-search.png"));

    await cdp.evaluate(`(() => {
        const input = document.getElementById("globalSearchInput");
        input.value = "学习小组";
        input.dispatchEvent(new Event("input", { bubbles: true }));
        document.getElementById("globalSearchForm").requestSubmit();
    })()`);
    await sleep(520);
    assert.equal(await text(cdp, "#scopeLabel"), "信息");
    assert.equal(await cdp.evaluate('document.querySelector(".result-tab.is-active").dataset.filter'), "info");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-card").length'), 1);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-type.is-info").length'), 1);
    assert.equal(await text(cdp, "#resultCount"), "4");
    assert.equal(await text(cdp, "#crumbRoot"), "聊天");
    assert.equal(await text(cdp, "#crumbCurrent"), "搜索结果");
    assert.equal(await text(cdp, "#backLinkLabel"), "返回聊天");
    await contextDesktop.screenshot(path.join(shotDir, "desktop-chat-results.png"));
    await click(cdp, 'document.getElementById("backToDiscover")');
    assert.equal(await cdp.evaluate('document.getElementById("sourcePage").hidden'), false);
    assert.equal(await cdp.evaluate('document.querySelector("[data-source-page=chat]").hidden'), false);
    assert.equal(await cdp.evaluate('document.getElementById("searchPage").hidden'), true);
    results.chatContext = "desktop Chat search defaults to 信息, shows chat results and goes back to Chat";

    // Projects: scope defaults to 项目.
    await click(cdp, 'document.querySelector(".rail-button[data-page=projects]")');
    assert.equal(await text(cdp, "#globalScopeLabel"), "项目");
    assert.equal(await cdp.evaluate('document.getElementById("globalSearchInput").placeholder'), "搜索项目…");
    await click(cdp, 'document.getElementById("globalSearchInput")');
    await cdp.evaluate(`(() => {
        const input = document.getElementById("globalSearchInput");
        input.value = "知识海图";
        input.dispatchEvent(new Event("input", { bubbles: true }));
        document.getElementById("globalSearchForm").requestSubmit();
    })()`);
    await sleep(520);
    assert.equal(await text(cdp, "#scopeLabel"), "项目");
    assert.equal(await text(cdp, "#resultCount"), "10");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-card").length'), 1);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-type.is-project").length'), 1);
    assert.equal(await text(cdp, "#backLinkLabel"), "返回项目");
    await click(cdp, 'document.getElementById("desktopBack")');
    assert.equal(await cdp.evaluate('document.querySelector("[data-source-page=projects]").hidden'), false);

    // Columns and Dashboard scope labels.
    await click(cdp, 'document.querySelector(".rail-button[data-page=columns]")');
    assert.equal(await text(cdp, "#globalScopeLabel"), "专栏");
    assert.equal(await cdp.evaluate('document.getElementById("globalSearchInput").placeholder'), "搜索专栏…");
    await click(cdp, 'document.querySelector(".rail-button[data-page=dashboard]")');
    assert.equal(await text(cdp, "#globalScopeLabel"), "全部");

    // Page-switch messages from the review board use the same navigation path.
    await cdp.evaluate('window.postMessage({ type: "lkm-preview-page", page: "explore" }, "*")');
    await sleep(450);
    assert.equal(await cdp.evaluate('document.querySelector("[data-source-page=explore]").hidden'), false);
    assert.equal(await cdp.evaluate('document.getElementById("globalSearchWrap").hidden'), false);
    await click(cdp, 'document.querySelector(".rail-button[data-page=search]")');
    assert.equal(await cdp.evaluate('document.getElementById("searchPage").hidden'), false);
    assert.equal(await cdp.evaluate('document.getElementById("globalSearchWrap").hidden'), true);
    assert.equal(await cdp.evaluate('document.getElementById("resultsView").hidden'), true);
    results.contextDesktop = "Explore/Chat/Projects/Columns/Dashboard contexts, page messages and rail navigation work";
} finally {
    await contextDesktop.close();
}

/* ----------------------------------------------------------------- Mobile */

const mobile = await openPreview({
    url: canvasUrl,
    width: 390,
    height: 844,
    profileTag: "verify-mobile",
});

try {
    const { cdp } = mobile;
    await cdp.evaluate("window.scrollTo(0, 0)");
    results.mobileLayout = await layoutReport(cdp);
    assert.equal(results.mobileLayout.scrollWidth, 390, "390px mobile layout must not scroll horizontally");
    assert.equal(results.mobileLayout.offenders.length, 0, "390px mobile layout must not clip elements");
    assert.equal(await cdp.evaluate('getComputedStyle(document.querySelector(".rail")).display'), "none");
    assert.equal(await cdp.evaluate('getComputedStyle(document.getElementById("pageHint")).display'), "none");
    assert.equal(await cdp.evaluate('getComputedStyle(document.getElementById("peoplePanel")).display'), "none");
    assert.equal(await cdp.evaluate('getComputedStyle(document.querySelector(".interest-strip")).display'), "block");
    assert.equal(await cdp.evaluate('getComputedStyle(document.querySelector(".topbar-right")).display'), "none");
    assert.equal(await cdp.evaluate('getComputedStyle(document.querySelector(".mobile-back")).backgroundColor'), "rgba(0, 0, 0, 0)");
    assert.equal(await cdp.evaluate('getComputedStyle(document.querySelector(".mobile-back")).borderTopWidth'), "0px");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".rec-panel, .rec-card").length'), 0);
    assert.equal(await cdp.evaluate('getComputedStyle(document.getElementById("carouselTabs")).display'), "none");
    assert.equal(await cdp.evaluate('getComputedStyle(document.getElementById("interestList")).gridTemplateColumns.split(" ").length'), 2);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".interest-chip").length'), 6);
    assert.equal(await cdp.evaluate('getComputedStyle(document.querySelector(".interest-chip")).backgroundColor'), "rgba(0, 0, 0, 0)");
    assert.equal(await cdp.evaluate('getComputedStyle(document.querySelector(".interest-chip")).borderTopWidth'), "0px");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".slide-item-arrow, .rec-arrow").length'), 0);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".slide-item").length'), 10);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".carousel-dot").length'), 3);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".history-panel").length'), 0);
    assert.equal(await cdp.evaluate('getComputedStyle(document.getElementById("carouselDots")).display'), "flex");
    await mobile.screenshot(path.join(shotDir, "mobile-firstfold.png"));
    await mobile.screenshot(path.join(shotDir, "mobile-full.png"), { fullPage: true });

    // Narrow-phone regression checks.
    for (const width of [360, 320]) {
        await mobile.resize(width, 800);
        await cdp.evaluate("window.scrollTo(0, 0)");
        const report = await layoutReport(cdp);
        assert.equal(report.scrollWidth, width, `${width}px layout must not scroll horizontally`);
        assert.equal(report.offenders.length, 0, `${width}px layout must not clip elements`);
        results[`mobileLayout${width}`] = { scrollWidth: report.scrollWidth, scrollHeight: report.scrollHeight };
    }

    await mobile.resize(390, 844);
    await cdp.evaluate("window.scrollTo(0, 0)");
    const touchSwipe = await cdp.evaluate(`(() => {
        const el = document.getElementById("carouselViewport");
        const rect = el.getBoundingClientRect();
        const y = rect.top + 140;
        const makeTouch = (x) => new Touch({
            identifier: 1,
            target: el,
            clientX: x,
            clientY: y,
            pageX: x,
            pageY: y,
            screenX: x,
            screenY: y,
            radiusX: 2,
            radiusY: 2,
            force: 1,
        });
        const start = makeTouch(rect.left + rect.width * 0.8);
        const end = makeTouch(rect.left + rect.width * 0.2);
        const options = { bubbles: true, cancelable: true };
        el.dispatchEvent(new TouchEvent("touchstart", { ...options, touches: [start], targetTouches: [start], changedTouches: [start] }));
        el.dispatchEvent(new TouchEvent("touchend", { ...options, touches: [], targetTouches: [], changedTouches: [end] }));
        return { touchSupported: typeof Touch === "function", top: Math.round(rect.top) };
    })()`);
    await sleep(420);
    assert.equal(await text(cdp, ".slide-title"), "优秀专栏推荐");
    assert.equal(await text(cdp, "#carouselCounter"), "02 / 03");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".carousel-dot.is-active")[0]?.dataset.slideIndex'), "1");
    await click(cdp, 'document.querySelectorAll(".carousel-dot")[2]');
    assert.equal(await text(cdp, ".slide-title"), "精品榜");
    assert.equal(await text(cdp, "#carouselCounter"), "03 / 03");
    results.mobileCarousel = "touch swipe left switches to the next 10-item ranking; dots also switch";
    results.touchSwipe = touchSwipe;

    // Mobile Chat context: the compact topbar trigger opens a search sheet with scope 信息.
    await cdp.evaluate('window.setPreviewPage("chat")');
    await sleep(450);
    assert.equal(await cdp.evaluate('document.getElementById("sourcePage").hidden'), false);
    assert.equal(await cdp.evaluate('document.querySelector("[data-source-page=chat]").hidden'), false);
    assert.equal(await cdp.evaluate('document.getElementById("searchPage").hidden'), true);
    assert.equal(await cdp.evaluate('getComputedStyle(document.querySelector(".topbar-right")).display'), "flex");
    assert.notEqual(await cdp.evaluate('getComputedStyle(document.getElementById("mobileSearchTrigger")).display'), "none");
    assert.equal(await cdp.evaluate('getComputedStyle(document.getElementById("mobileBack")).display'), "none");
    assert.equal(await text(cdp, "#mobileTitle"), "聊天");
    await click(cdp, 'document.getElementById("mobileSearchTrigger")');
    assert.equal(await cdp.evaluate('document.getElementById("mobileSearchOverlay").hidden'), false);
    assert.equal(await text(cdp, "#mobileScopeLabel"), "信息");
    assert.equal(await cdp.evaluate('document.getElementById("mobileSearchInput").placeholder'), "搜索聊天与私信记录…");
    assert.equal(await cdp.evaluate('document.querySelectorAll("#mobileSuggestions .suggest-item").length'), 5);
    assert.equal(await cdp.evaluate('document.querySelectorAll("#mobileSuggestions .suggest-history-item").length'), 6);
    await sleep(220);
    await mobile.screenshot(path.join(shotDir, "mobile-chat-search.png"));
    await cdp.evaluate(`(() => {
        const input = document.getElementById("mobileSearchInput");
        input.value = "学习小组";
        input.dispatchEvent(new Event("input", { bubbles: true }));
        document.getElementById("mobileSearchForm").requestSubmit();
    })()`);
    await sleep(520);
    assert.equal(await cdp.evaluate('document.getElementById("mobileSearchOverlay").hidden'), true);
    assert.equal(await cdp.evaluate('document.getElementById("searchPage").hidden'), false);
    assert.equal(await cdp.evaluate('document.getElementById("resultsView").hidden'), false);
    assert.equal(await text(cdp, "#scopeLabel"), "信息");
    assert.equal(await cdp.evaluate('document.querySelector(".result-tab.is-active").dataset.filter'), "info");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-card").length'), 1);
    assert.equal(await text(cdp, "#resultCount"), "4");
    assert.equal(await text(cdp, "#mobileTitle"), "搜索");
    await click(cdp, 'document.getElementById("mobileBack")');
    assert.equal(await cdp.evaluate('document.getElementById("sourcePage").hidden'), false);
    assert.equal(await cdp.evaluate('document.querySelector("[data-source-page=chat]").hidden'), false);
    const chatReport = await layoutReport(cdp);
    assert.equal(chatReport.scrollWidth, 390, "Mobile Chat page must not scroll horizontally");
    assert.equal(chatReport.offenders.length, 0, "Mobile Chat page must not clip elements");
    results.mobileChatContext = "topbar search sheet defaults to 信息 and returns to Chat";
} finally {
    await mobile.close();
}

/* -------------------------------------------------- Alternate desktop state */

const statePreview = await openPreview({
    url: canvasUrl,
    width: 1440,
    height: 900,
    profileTag: "verify-state",
});

try {
    const { cdp } = statePreview;
    await click(cdp, 'document.querySelectorAll(".carousel-tab")[1]');
    await statePreview.screenshot(path.join(shotDir, "desktop-columns.png"));
    assert.equal(await text(cdp, ".slide-title"), "优秀专栏推荐");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".slide-item").length'), 10);
} finally {
    await statePreview.close();
}

/* ---------------------------------------------------- Expanded search scope */

const scopePreview = await openPreview({
    url: canvasUrl,
    width: 1440,
    height: 900,
    profileTag: "verify-scope-menu",
});

try {
    const { cdp } = scopePreview;
    await click(cdp, 'document.getElementById("scopeButton")');
    assert.equal(await cdp.evaluate('document.getElementById("scopeMenu").hidden'), false);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".scope-option").length'), 9);
    await scopePreview.screenshot(path.join(shotDir, "desktop-scope-menu.png"));
    results.scopeMenuScreenshot = "captured expanded targeted-search menu";
} finally {
    await scopePreview.close();
}

/* ------------------------------------------------------- Search results pages */

const desktopResults = await openPreview({
    url: canvasUrl,
    width: 1440,
    height: 900,
    profileTag: "verify-results-desktop",
});

try {
    const { cdp } = desktopResults;
    await cdp.evaluate(`(() => {
        const input = document.getElementById("searchInput");
        input.value = "AI 智能体";
        input.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await click(cdp, 'document.querySelector(".search-submit")');
    assert.equal(await cdp.evaluate('document.getElementById("resultsView").hidden'), false);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-card").length'), 4);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-tab").length'), 9);
    await sleep(320);
    await desktopResults.screenshot(path.join(shotDir, "desktop-search-results.png"));
    await click(cdp, 'document.getElementById("clearInput")');
    await cdp.evaluate(`(() => {
        const input = document.getElementById("searchInput");
        input.value = "#AI";
        input.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await click(cdp, 'document.querySelector(".search-submit")');
    assert.equal(await cdp.evaluate('document.getElementById("resultsView").classList.contains("is-tag-search")'), true);
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-tab").length'), 9);
    assert.equal(await cdp.evaluate('getComputedStyle(document.getElementById("resultTabs")).display'), "none");
    await sleep(320);
    await desktopResults.screenshot(path.join(shotDir, "desktop-tag-search.png"));
    results.desktopResults = "captured regular and #tag search results pages for desktop";
} finally {
    await desktopResults.close();
}

const mobileResults = await openPreview({
    url: canvasUrl,
    width: 390,
    height: 844,
    profileTag: "verify-results-mobile",
});

try {
    const { cdp } = mobileResults;
    await cdp.evaluate(`(() => {
        const input = document.getElementById("searchInput");
        input.value = "AI 智能体";
        input.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await click(cdp, 'document.querySelector(".search-submit")');
    const report = await layoutReport(cdp);
    assert.equal(report.scrollWidth, 390, "Mobile results page must not scroll horizontally");
    assert.equal(report.offenders.length, 0, "Mobile results page must not clip elements");
    assert.equal(await cdp.evaluate('document.querySelectorAll(".result-tab").length'), 9);
    const resultTabRows = await cdp.evaluate('new Set([...document.querySelectorAll(".result-tab")].map((tab) => Math.round(tab.getBoundingClientRect().top))).size');
    assert.equal(resultTabRows, 1, "Mobile result tabs should stay on one line and scroll horizontally");
    await cdp.evaluate("window.scrollTo(0, 0)");
    await sleep(320);
    await mobileResults.screenshot(path.join(shotDir, "mobile-search-results.png"));
    await click(cdp, 'document.getElementById("clearInput")');
    await cdp.evaluate(`(() => {
        const input = document.getElementById("searchInput");
        input.value = "#AI";
        input.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await click(cdp, 'document.querySelector(".search-submit")');
    const tagReport = await layoutReport(cdp);
    assert.equal(tagReport.scrollWidth, 390, "Mobile tag search page must not scroll horizontally");
    assert.equal(tagReport.offenders.length, 0, "Mobile tag search page must not clip elements");
    await cdp.evaluate("window.scrollTo(0, 0)");
    await sleep(320);
    await mobileResults.screenshot(path.join(shotDir, "mobile-tag-search.png"));
    results.mobileResults = "captured mobile regular and #tag results pages; tabs stay on one line";
} finally {
    await mobileResults.close();
}

/* --------------------------------------------------------------- Review board */

const board = await openPreview({
    url: boardUrl,
    width: 1440,
    height: 900,
    profileTag: "verify-board",
});

try {
    await sleep(900);
    const report = await layoutReport(board.cdp);
    assert.equal(report.scrollWidth, 1440, "Review board must fit its viewport");
    await board.screenshot(path.join(shotDir, "preview-board.png"));
    assert.equal(await board.cdp.evaluate('document.querySelectorAll("#pageSelect option").length'), 6);
    await board.cdp.evaluate('window.postMessage({ type: "lkm-preview-page-changed", page: "chat" }, "*")');
    await sleep(100);
    assert.equal(await board.cdp.evaluate('document.getElementById("pageSelect").value'), "chat");
    await board.cdp.evaluate('(() => { const select = document.getElementById("pageSelect"); select.value = "explore"; select.dispatchEvent(new Event("change", { bubbles: true })); })()');
    assert.equal(await board.cdp.evaluate('document.getElementById("pageSelect").value'), "explore");
    await click(board.cdp, 'document.querySelector(".device-button[data-view=mobile]")');
    assert.equal(await board.cdp.evaluate('document.getElementById("frameBox").classList.contains("is-mobile")'), true);
    await click(board.cdp, 'document.querySelector(".device-button[data-view=desktop]")');
    assert.equal(await board.cdp.evaluate('document.getElementById("frameBox").classList.contains("is-mobile")'), false);
    results.reviewBoard = "desktop/mobile switch and layout fit work";
} finally {
    await board.close();
}

console.log(JSON.stringify(results, null, 2));
