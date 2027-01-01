import path from "node:path";
import { pathToFileURL } from "node:url";
import { openPreview } from "./cdp.mjs";

const canvasUrl = pathToFileURL(path.resolve(".design-preview/search-redesign/search-canvas.html")).href;
const shotDir = path.resolve(".design-preview/search-redesign/screenshots");

const preview = await openPreview({
    url: canvasUrl,
    width: 390,
    height: 844,
    scale: 2,
    profileTag: "check-mobile",
});

try {
    const mobile = await preview.cdp.evaluate(`(() => {
        const viewport = document.documentElement.clientWidth;
        const offenders = [...document.querySelectorAll("body *")]
            .map((element) => {
                const rect = element.getBoundingClientRect();
                return { element, rect };
            })
            .filter(({ rect }) => rect.width > 0 && (rect.right > viewport + 1 || rect.left < -1))
            .slice(0, 24)
            .map(({ element, rect }) => ({
                tag: element.tagName.toLowerCase(),
                id: element.id || "",
                cls: typeof element.className === "string" ? element.className.slice(0, 80) : "",
                left: Math.round(rect.left),
                right: Math.round(rect.right),
                width: Math.round(rect.width),
            }));
        return {
            innerWidth: window.innerWidth,
            clientWidth: viewport,
            scrollWidth: document.documentElement.scrollWidth,
            bodyScrollWidth: document.body.scrollWidth,
            scrollHeight: document.documentElement.scrollHeight,
            offenders,
        };
    })()`);
    console.log("MOBILE LAYOUT", JSON.stringify(mobile, null, 2));

    await preview.screenshot(path.join(shotDir, "mobile-firstfold-check.png"));
    await preview.screenshot(path.join(shotDir, "mobile-full-check.png"), { fullPage: true });

    for (const width of [360, 320]) {
        await preview.resize(width, 800);
        const report = await preview.cdp.evaluate(`(() => {
            const viewport = document.documentElement.clientWidth;
            const offenders = [...document.querySelectorAll("body *")]
                .map((element) => ({ element, rect: element.getBoundingClientRect() }))
                .filter(({ element, rect }) => {
                    if (rect.width <= 0 || (rect.right <= viewport + 1 && rect.left >= -1)) return false;
                    let parent = element.parentElement;
                    while (parent && parent !== document.body) {
                        const style = getComputedStyle(parent);
                        if (["auto", "scroll", "hidden"].includes(style.overflowX)) return false;
                        parent = parent.parentElement;
                    }
                    return true;
                })
                .slice(0, 20)
                .map(({ element, rect }) => ({
                    tag: element.tagName.toLowerCase(),
                    id: element.id || "",
                    cls: typeof element.className === "string" ? element.className.slice(0, 90) : "",
                    text: (element.textContent || "").trim().slice(0, 32),
                    left: Math.round(rect.left),
                    right: Math.round(rect.right),
                    width: Math.round(rect.width),
                }));
            return { width: viewport, scrollWidth: document.documentElement.scrollWidth, offenders };
        })()`);
        console.log(`LAYOUT ${width}`, JSON.stringify(report, null, 2));
    }
} finally {
    await preview.close();
}
