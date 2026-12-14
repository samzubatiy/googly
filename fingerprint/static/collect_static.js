import { canon, fingerprint } from "./helpers.js";

export async function collect() {
    // static fingerprint: properties of the browser itself (navigator, screen, locale, css media queries, ...)
    // that tell different browsers apart. every feature goes into "out", and the last line hashes all of it.
    //
    // every lookup is wrapped in try/catch: a property that does not exist in one
    // browser must not crash the whole fingerprint.
    //
    // everything here is STATIC and DETERMINISTIC. anything that changes between runs
    // of the same browser (timings, Math.random, Date.now) would give it a new fingerprint every visit.
    
    const out = {};

    // helper: runs fn and saves the result under key, or null if it throws
    const add = (key, fn) => {
        try { out[key] = fn(); } catch { out[key] = null; }
    };

    // same as add but for things that return a promise
    const addAsync = async (key, fn) => {
        try { out[key] = await fn(); } catch { out[key] = null; }
    };

    // navigator: browser engine, OS, hardware, language
    add("userAgent", () => navigator.userAgent);
    add("platform", () => navigator.platform);
    add("vendor", () => navigator.vendor);
    add("appVersion", () => navigator.appVersion);
    add("productSub", () => navigator.productSub);
    add("language", () => navigator.language);
    add("languages", () => Array.from(navigator.languages));
    add("hardwareConcurrency", () => navigator.hardwareConcurrency);
    add("deviceMemory", () => navigator.deviceMemory ?? null);
    add("maxTouchPoints", () => navigator.maxTouchPoints);
    add("cookieEnabled", () => navigator.cookieEnabled);
    add("doNotTrack", () => navigator.doNotTrack ?? null);
    add("pdfViewerEnabled", () => navigator.pdfViewerEnabled ?? null);
    add("onLine", () => navigator.onLine);
    add("webdriver", () => navigator.webdriver);
    add("oscpu", () => navigator.oscpu ?? null);
    add("plugins", () => Array.from(navigator.plugins).map(p => p.name));
    add("mimeTypes", () => Array.from(navigator.mimeTypes).map(m => m.type));

    // userAgentData only exists in chromium and usually isn't changed by a fake user agent
    add("uaData", () => {
        if (!navigator.userAgentData) return null;
        return {
            brands: navigator.userAgentData.brands.map(b => b.brand + "/" + b.version),
            mobile: navigator.userAgentData.mobile,
            platform: navigator.userAgentData.platform
        };
    });

    // screen and window size
    add("screen", () => ({
        width: screen.width,
        height: screen.height,
        availWidth: screen.availWidth,
        availHeight: screen.availHeight,
        colorDepth: screen.colorDepth,
        pixelDepth: screen.pixelDepth
    }));
    add("orientation", () => screen.orientation ? screen.orientation.type : null);
    add("devicePixelRatio", () => window.devicePixelRatio);
    add("innerSize", () => [window.innerWidth, window.innerHeight]);
    add("outerSize", () => [window.outerWidth, window.outerHeight]);

    // locale and timezone
    // use fixed dates so the result never changes between runs (new Date() would be "now")
    add("timezone", () => Intl.DateTimeFormat().resolvedOptions().timeZone);
    add("intlLocale", () => Intl.DateTimeFormat().resolvedOptions().locale);
    add("tzOffsetJan", () => new Date(2026, 0, 1).getTimezoneOffset());
    add("tzOffsetJul", () => new Date(2026, 6, 1).getTimezoneOffset());
    add("numberFormat", () => (1234567.891).toLocaleString());
    add("dateFormat", () => new Date(0).toLocaleString());

    // css media queries: dark mode, reduced motion, touch vs mouse, etc
    // all true or false
    const mq = (q) => window.matchMedia(q).matches;
    add("media", () => ({
        dark: mq("(prefers-color-scheme: dark)"),
        light: mq("(prefers-color-scheme: light)"),
        reducedMotion: mq("(prefers-reduced-motion: reduce)"),
        forcedColors: mq("(forced-colors: active)"),
        moreContrast: mq("(prefers-contrast: more)"),
        reducedTransparency: mq("(prefers-reduced-transparency: reduce)"),
        invertedColors: mq("(inverted-colors: inverted)"),
        coarsePointer: mq("(pointer: coarse)"),
        finePointer: mq("(pointer: fine)"),
        anyCoarsePointer: mq("(any-pointer: coarse)"),
        hover: mq("(hover: hover)"),
        hdr: mq("(dynamic-range: high)")
    }));

    // touch support
    add("touch", () => ({
        ontouchstart: "ontouchstart" in window,
        touchEvent: typeof TouchEvent !== "undefined"
    }));

    // permissions (each browser profile can have different ones granted)
    add("notificationPerm", () => typeof Notification !== "undefined" ? Notification.permission : null);
    const permNames = ["geolocation", "notifications", "camera", "microphone", "clipboard-read"];
    for (const name of permNames) {
        await addAsync("perm_" + name, async () => {
            const result = await navigator.permissions.query({ name: name });
            return result.state;
        });
    }

    // things that only exist in certain engines (chrome vs firefox vs safari)
    add("engineHints", () => ({
        chrome: typeof window.chrome,
        safari: typeof window.safari,
        mozInnerScreenX: "mozInnerScreenX" in window,
        webkitStorage: "webkitTemporaryStorage" in navigator,
        bluetooth: "bluetooth" in navigator,
        share: "share" in navigator,
        gpu: "gpu" in navigator
    }));

    return fingerprint(out);
}
