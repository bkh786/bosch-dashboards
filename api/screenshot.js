import fs from "node:fs";
import { chromium as playwright } from "playwright-core";
import chromium from "@sparticuz/chromium";

const BASE_URL = "https://bosch-dashboards.vercel.app/";
const BASE_ORIGIN = new URL(BASE_URL).origin;

const ALLOWED_PAGES = new Set([
  "index.html",
  "qc.html",
  "heatmap.html",
]);

const DEFAULT_PAGE = "index.html";
const DEFAULT_WIDTH = 1440;
const DEFAULT_HEIGHT = 900;
const DEFAULT_WAIT_MS = 3000;

function firstQueryValue(value) {
  return Array.isArray(value) ? value[0] : value;
}

function parseBoundedInt(rawValue, fallback, min, max) {
  const value = firstQueryValue(rawValue);
  if (value === undefined || value === null || value === "") {
    return fallback;
  }
  const parsed = Number.parseInt(String(value), 10);
  if (!Number.isFinite(parsed)) {
    return fallback;
  }
  return Math.min(max, Math.max(min, parsed));
}

function resolveSafePage(rawPage) {
  const value = firstQueryValue(rawPage);
  if (value === undefined || value === null || String(value).trim() === "") {
    return DEFAULT_PAGE;
  }
  const normalized = String(value).trim().replace(/^\/+/, "");
  if (!ALLOWED_PAGES.has(normalized)) {
    return null;
  }
  return normalized;
}

function findLocalChromeExecutable() {
  const candidates = [
    process.env.CHROME_EXECUTABLE_PATH,
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
  ].filter(Boolean);

  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }
  return null;
}

let cachedExecutablePathPromise = null;

async function getLaunchOptions() {
  // On Vercel / AWS Lambda (Linux), always use @sparticuz/chromium.
  if (process.env.VERCEL || process.platform === "linux") {
    chromium.setGraphicsMode = false;
    if (!cachedExecutablePathPromise) {
      cachedExecutablePathPromise = chromium.executablePath();
    }
    return {
      args: chromium.args,
      executablePath: await cachedExecutablePathPromise,
      headless: true,
    };
  }

  // Local non-Linux fallback (e.g. macOS) for local testing.
  const localExecutable = findLocalChromeExecutable();
  if (!localExecutable) {
    throw new Error(
      "No local Chrome/Chromium executable found. Set CHROME_EXECUTABLE_PATH to test locally on non-Linux platforms."
    );
  }

  return {
    executablePath: localExecutable,
    headless: true,
  };
}

function sendJson(res, statusCode, payload) {
  res.statusCode = statusCode;
  res.setHeader("Content-Type", "application/json; charset=utf-8");
  res.setHeader("Cache-Control", "no-store, max-age=0");
  res.end(JSON.stringify(payload));
}

export default async function handler(req, res) {
  if (req.method !== "GET") {
    res.setHeader("Allow", "GET");
    return sendJson(res, 405, { error: "Method not allowed. Use GET." });
  }

  // Support both Vercel's pre-parsed req.query and plain Node http.IncomingMessage.
  const query =
    req.query ??
    Object.fromEntries(new URL(req.url || "/", "http://localhost").searchParams);

  const safePage = resolveSafePage(query.page);
  if (!safePage) {
    return sendJson(res, 400, {
      error: "Invalid 'page' parameter.",
      allowedPages: Array.from(ALLOWED_PAGES),
    });
  }

  const width = parseBoundedInt(query.width, DEFAULT_WIDTH, 320, 3840);
  const height = parseBoundedInt(query.height, DEFAULT_HEIGHT, 240, 2160);
  const waitMs = parseBoundedInt(query.wait, DEFAULT_WAIT_MS, 0, 15000);

  const targetUrl = new URL(safePage, BASE_URL);
  if (targetUrl.origin !== BASE_ORIGIN) {
    return sendJson(res, 400, { error: "Target URL origin is not allowed." });
  }

  let browser;
  try {
    const launchOptions = await getLaunchOptions();
    browser = await playwright.launch(launchOptions);

    const context = await browser.newContext({
      viewport: { width, height },
      deviceScaleFactor: 1,
    });

    const page = await context.newPage();

    // Load DOM first, then give networkidle and live SharePoint/API hydration a bounded
    // window so slow third-party fetches never push the function past Vercel's timeout.
    const startedAt = Date.now();
    const MAX_BUDGET_MS = 48000;
    const remainingMs = () => Math.max(0, MAX_BUDGET_MS - (Date.now() - startedAt));

    await page.goto(targetUrl.toString(), {
      waitUntil: "domcontentloaded",
      timeout: Math.min(20000, Math.max(5000, remainingMs())),
    });

    // Hide the left navigation sidebar (which auto-expands when headless cursor is at 0,0)
    // and floating right-edge drawers/tabs so automated snapshots are clean and unobstructed.
    await page
      .addStyleTag({
        content: `
          .dashboard-nav-sidebar,
          .filters-sidebar,
          .filters-sidebar-toggle-btn,
          .filters-sidebar-backdrop,
          .ai-copilot-launcher,
          .bosch-ai-launcher,
          .bosch-ai-drawer,
          .bosch-ai-widget,
          .ai-assistant-panel {
            display: none !important;
          }
          body,
          .app-container {
            margin-left: 0 !important;
            padding-left: 0 !important;
            width: 100% !important;
          }
        `,
      })
      .catch(() => {});

    const idleBudget = Math.min(20000, remainingMs());
    if (idleBudget > 1000) {
      await page.waitForLoadState("networkidle", { timeout: idleBudget }).catch(() => {});
    }

    // If the dashboard exposes an in-flight live data promise, wait briefly for it to finish.
    const liveDataBudget = Math.min(12000, remainingMs());
    if (liveDataBudget > 1000) {
      await page
        .evaluate(
          (ms) =>
            new Promise((resolve) => {
              const p = window.LIVE_DATA_PROMISE;
              if (!p || typeof p.then !== "function") return resolve();
              const timer = setTimeout(resolve, ms);
              p.then(
                () => {
                  clearTimeout(timer);
                  resolve();
                },
                () => {
                  clearTimeout(timer);
                  resolve();
                }
              );
            }),
          liveDataBudget
        )
        .catch(() => {});
    }

    const effectiveWait = Math.min(waitMs, remainingMs());
    if (effectiveWait > 0) {
      await page.waitForTimeout(effectiveWait);
    }

    // Trigger resize so Chart.js canvases and Leaflet maps fit the full unobstructed viewport width.
    await page.evaluate(() => window.dispatchEvent(new Event("resize"))).catch(() => {});
    await page.waitForTimeout(200);

    const screenshotBuffer = await page.screenshot({
      type: "png",
      fullPage: false,
    });

    res.statusCode = 200;
    res.setHeader("Content-Type", "image/png");
    res.setHeader("Content-Disposition", 'inline; filename="snapshot.png"');
    res.setHeader("Cache-Control", "no-store, max-age=0");
    res.end(screenshotBuffer);
  } catch (error) {
    console.error("Screenshot capture failed:", error);
    return sendJson(res, 500, {
      error: "Failed to capture screenshot.",
      details: error instanceof Error ? error.message : String(error),
    });
  } finally {
    if (browser) {
      await browser.close().catch(() => {});
    }
  }
}
