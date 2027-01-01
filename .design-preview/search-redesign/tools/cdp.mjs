import { spawn } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";

const EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";

function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

async function freePort() {
    return new Promise((resolve, reject) => {
        const server = net.createServer();
        server.once("error", reject);
        server.listen(0, "127.0.0.1", () => {
            const address = server.address();
            server.close(() => resolve(address.port));
        });
    });
}

class CDP {
    constructor(ws) {
        this.ws = ws;
        this.nextId = 1;
        this.pending = new Map();
        this.listeners = new Map();
        ws.addEventListener("message", (event) => {
            const message = JSON.parse(event.data);
            if (message.id) {
                const pending = this.pending.get(message.id);
                if (!pending) return;
                this.pending.delete(message.id);
                if (message.error) pending.reject(new Error(`${message.error.message}: ${JSON.stringify(message.error.data ?? "")}`));
                else pending.resolve(message.result);
                return;
            }
            const callbacks = this.listeners.get(message.method) ?? [];
            for (const callback of callbacks) callback(message.params);
        });
        ws.addEventListener("close", () => {
            for (const pending of this.pending.values()) pending.reject(new Error("CDP socket closed"));
            this.pending.clear();
        });
    }

    send(method, params = {}) {
        const id = this.nextId++;
        return new Promise((resolve, reject) => {
            this.pending.set(id, { resolve, reject });
            this.ws.send(JSON.stringify({ id, method, params }));
        });
    }

    once(method) {
        return new Promise((resolve) => {
            const callbacks = this.listeners.get(method) ?? [];
            const wrapped = (params) => {
                const index = callbacks.indexOf(wrapped);
                if (index >= 0) callbacks.splice(index, 1);
                resolve(params);
            };
            callbacks.push(wrapped);
            this.listeners.set(method, callbacks);
        });
    }

    async evaluate(expression) {
        const result = await this.send("Runtime.evaluate", {
            expression,
            returnByValue: true,
            awaitPromise: true,
        });
        if (result.exceptionDetails) {
            throw new Error(`Evaluation failed: ${result.exceptionDetails.text} ${result.exceptionDetails.exception?.description ?? ""}`);
        }
        return result.result.value;
    }
}

async function waitForPage(port, timeoutMs = 20000) {
    const started = Date.now();
    while (Date.now() - started < timeoutMs) {
        try {
            const response = await fetch(`http://127.0.0.1:${port}/json/list`);
            if (response.ok) {
                const targets = await response.json();
                const page = targets.find((target) => target.type === "page" && target.webSocketDebuggerUrl);
                if (page) return page;
            }
        } catch (_) {
            /* Edge is still starting. */
        }
        await sleep(120);
    }
    throw new Error("Timed out waiting for Edge's DevTools endpoint");
}

export async function openPreview({ url, width, height, scale = 2, profileTag = "preview" }) {
    const port = await freePort();
    const profileDir = path.join("C:/lkm-env/Temp", `lkm-search-${profileTag}-${Date.now()}-${Math.floor(Math.random() * 1000)}`);
    fs.mkdirSync(profileDir, { recursive: true });

    const child = spawn(
        EDGE,
        [
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            "--disable-extensions",
            "--disable-background-networking",
            `--remote-debugging-port=${port}`,
            `--user-data-dir=${profileDir}`,
            "about:blank",
        ],
        { stdio: "ignore", windowsHide: true },
    );

    child.once("error", (error) => {
        throw error;
    });

    let page;
    try {
        page = await waitForPage(port);
    } catch (error) {
        child.kill();
        throw error;
    }

    const ws = new WebSocket(page.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
        ws.addEventListener("open", resolve, { once: true });
        ws.addEventListener("error", reject, { once: true });
    });

    const cdp = new CDP(ws);
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", {
        width,
        height,
        screenWidth: width,
        screenHeight: height,
        deviceScaleFactor: scale,
        mobile: false,
    });

    const loaded = cdp.once("Page.loadEventFired");
    await cdp.send("Page.navigate", { url });
    await Promise.race([
        loaded,
        sleep(15000).then(() => {
            throw new Error("Page load timed out");
        }),
    ]);

    // Let initial CSS animations and local font fallback settle.
    await sleep(650);
    await cdp.evaluate("document.fonts && document.fonts.ready ? document.fonts.ready.then(() => true) : true");

    async function resize(nextWidth, nextHeight, nextScale = scale) {
        await cdp.send("Emulation.setDeviceMetricsOverride", {
            width: nextWidth,
            height: nextHeight,
            screenWidth: nextWidth,
            screenHeight: nextHeight,
            deviceScaleFactor: nextScale,
            mobile: false,
        });
        await sleep(300);
    }

    async function screenshot(targetPath, { fullPage = false } = {}) {
        fs.mkdirSync(path.dirname(targetPath), { recursive: true });
        let captureParams = { format: "png", fromSurface: true };
        if (fullPage) {
            const metrics = await cdp.send("Page.getLayoutMetrics");
            const content = metrics.cssContentSize;
            const size = await cdp.evaluate(`(() => {
                const doc = document.documentElement;
                const body = document.body;
                return {
                    width: Math.max(doc.scrollWidth, body.scrollWidth),
                    height: Math.max(doc.scrollHeight, body.scrollHeight),
                };
            })()`);
            captureParams = {
                format: "png",
                fromSurface: true,
                captureBeyondViewport: true,
                clip: {
                    x: 0,
                    y: 0,
                    width: Math.ceil(Math.max(content.width, size.width)),
                    height: Math.ceil(Math.max(content.height, size.height)),
                    scale: 1,
                },
            };
        }
        const result = await cdp.send("Page.captureScreenshot", captureParams);
        fs.writeFileSync(targetPath, Buffer.from(result.data, "base64"));
    }

    async function close() {
        try {
            await cdp.send("Browser.close");
        } catch (_) {
            /* The browser may already have closed. */
        }
        try {
            ws.close();
        } catch (_) {
            /* Ignore socket shutdown errors. */
        }
        await sleep(200);
        if (!child.killed) child.kill();
        try {
            fs.rmSync(profileDir, { recursive: true, force: true });
        } catch (_) {
            /* Profile cleanup is best effort. */
        }
    }

    return { cdp, close, resize, screenshot };
}
