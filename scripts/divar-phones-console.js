/**
 * Paste once into DevTools console on a Divar search list (logged in).
 * Clicks cards + «اطلاعات تماس» — no fetch/XHR from this script.
 *
 * Stop anytime:  window.__DIVAR_STOP = true
 * Results:       window.__DIVAR_PHONES  (+ CSV on clipboard at end)
 * HTML pages → browser Downloads as divar-<token>.html
 */
(async () => {
  const FA = "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩";
  const EN = "01234567890123456789";

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const norm = (s) =>
    String(s || "")
      .split("")
      .map((c) => {
        const i = FA.indexOf(c);
        return i >= 0 ? EN[i % 10] : c;
      })
      .join("");

  function phonesFrom(text) {
    const t = norm(text).replace(/[–—._\s-]+/g, "");
    const out = [];
    const re = /(?:\+98|0098|0)?9\d{9}|0\d{10}/g;
    let m;
    while ((m = re.exec(t))) {
      const d = m[0].replace(/\D/g, "");
      const n = "0" + d.slice(-10);
      if (/^09\d{9}$/.test(n) && !out.includes(n)) out.push(n);
    }
    return out;
  }

  function waitFor(fn, timeoutMs = 15000) {
    const start = Date.now();
    return new Promise(async (resolve, reject) => {
      while (Date.now() - start < timeoutMs) {
        if (window.__DIVAR_STOP) return reject(new Error("stopped"));
        try {
          const v = fn();
          if (v) return resolve(v);
        } catch (_) { }
        await sleep(200);
      }
      reject(new Error("timeout"));
    });
  }

  function tokenFromHref(href) {
    const m = String(href || "").match(/\/v\/([^?#]+)/);
    if (!m) return null;
    const parts = m[1].split("/").filter(Boolean);
    return parts[parts.length - 1] || null;
  }

  function collectAds() {
    const seen = new Set();
    const out = [];
    for (const a of document.querySelectorAll('a[href*="/v/"]')) {
      const href = (a.href || "").split("#")[0];
      const token = tokenFromHref(href);
      if (!token || seen.has(token)) continue;
      seen.add(token);
      out.push({
        token,
        href,
        title: (a.innerText || a.title || "").replace(/\s+/g, " ").trim().slice(0, 120),
        el: a,
      });
    }
    return out;
  }

  function loadMoreButton() {
    return (
      [...document.querySelectorAll("button, a, [role=button]")].find((b) => {
        if (b.offsetParent === null) return false;
        const t = (b.innerText || "").replace(/\u200c/g, " ").replace(/\s+/g, " ").trim();
        return /آگهی ?های بیشتر|مشاهده بیشتر|بارگذاری بیشتر|نمایش بیشتر|نتایج بیشتر/.test(t);
      }) || null
    );
  }

  function downloadPageHtml(token) {
    const html = "<!DOCTYPE html>\n" + document.documentElement.outerHTML;
    const blob = new Blob([html], { type: "text/html;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `divar-${token || "page"}.html`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  async function notifyCaptcha() {
    try {
      if (Notification.permission === "default") await Notification.requestPermission();
      if (Notification.permission === "granted") {
        new Notification("دیوار — کپچا", {
          body: "کپچا آمد. حل کن؛ اسکریپت منتظر می‌ماند.",
          requireInteraction: true,
        });
      }
    } catch (_) { }
    // beep so you notice even without notification permission
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const o = ctx.createOscillator();
      const g = ctx.createGain();
      o.connect(g);
      g.connect(ctx.destination);
      o.frequency.value = 880;
      g.gain.value = 0.2;
      o.start();
      setTimeout(() => {
        o.stop();
        ctx.close();
      }, 400);
    } catch (_) { }
  }

  async function waitOutCaptcha() {
    await notifyCaptcha();
    console.warn("⏸ کپچا — حل کن؛ اسکریپت منتظر می‌ماند… (توقف: window.__DIVAR_STOP = true)");
    while (pageLooksCaptcha()) {
      if (window.__DIVAR_STOP) throw new Error("stopped");
      await sleep(500);
    }
    console.log("✓ کپچا رفت — ادامه");
  }

  async function scrollForMore(done) {
    let stale = 0;
    while (!window.__DIVAR_STOP && stale < 3) {
      dismiss();
      if (pageLooksCaptcha()) await waitOutCaptcha();
      if (pageLooksLogin()) throw new Error("لاگین نیستی");
      const sc = document.scrollingElement || document.documentElement;
      const prevY = sc.scrollTop;
      const prevH = sc.scrollHeight;
      const btn = loadMoreButton();
      if (btn) {
        btn.scrollIntoView({ block: "center" });
        btn.click();
        console.log("↓ کلیک روی «آگهی‌های بیشتر»...");
        await waitFor(() => sc.scrollHeight > prevH + 10 || !btn.isConnected || collectAds().some((a) => !done.has(a.token)), 5000).catch(() => null);
        if (collectAds().some((a) => !done.has(a.token))) return true;
        const grew = sc.scrollHeight > prevH + 10 || !btn.isConnected;
        stale = grew ? 0 : stale + 1;
        continue;
      }
      const cards = document.querySelectorAll('a[href*="/v/"]');
      if (cards.length) cards[cards.length - 1].scrollIntoView({ block: "end" });
      window.scrollBy(0, Math.max(window.innerHeight * 0.85, 700));
      await waitFor(
        () =>
          sc.scrollTop > prevY + 10 ||
          sc.scrollHeight > prevH + 10 ||
          collectAds().some((a) => !done.has(a.token)),
        3000
      ).catch(() => null);
      if (collectAds().some((a) => !done.has(a.token))) return true;
      const moved = sc.scrollTop > prevY + 10 || sc.scrollHeight > prevH + 10;
      stale = moved ? 0 : stale + 1;
    }
    return false;
  }

  function contactButton() {
    return (
      document.querySelector("button.post-actions__get-contact") ||
      [...document.querySelectorAll("button")].find((b) =>
        /اطلاعات تماس|برو به اطلاعات تماس/.test(b.innerText || "")
      ) ||
      null
    );
  }

  function dismiss() {
    for (const b of document.querySelectorAll("button, [role=button], a")) {
      const t = (b.innerText || "").trim();
      if (/^بستن$|^فهمیدم$|^متوجه شدم$|^×$/.test(t)) {
        try {
          b.click();
        } catch (_) { }
      }
    }
  }

  function pageLooksCaptcha() {
    const t = document.body?.innerText || "";
    return /من ربات نیستم|تأیید امنیتی|تایید امنیتی|captcha|recaptcha|cf-challenge/i.test(t);
  }

  function pageLooksLogin() {
    const t = document.body?.innerText || "";
    return /ورود به دیوار|کد تأیید|شماره موبایل خود را وارد کنید/.test(t);
  }

  async function readPhones(timeoutMs = 12000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      if (window.__DIVAR_STOP) throw new Error("stopped");
      if (pageLooksCaptcha()) {
        await waitOutCaptcha();
        continue;
      }
      if (pageLooksLogin()) throw new Error("لاگین نیستی");
      const tels = [...document.querySelectorAll('a[href^="tel:"]')]
        .map((a) => a.getAttribute("href") || "")
        .join(" ");
      const dialog =
        [...document.querySelectorAll('[role="dialog"], [class*="modal"], [class*="Modal"]')]
          .map((n) => n.innerText || "")
          .join(" ") || "";
      const found = phonesFrom(tels + " " + dialog);
      if (found.length) return found;
      await sleep(200);
    }
    return phonesFrom(document.body?.innerText || "");
  }

  async function revealOnOpenAd() {
    dismiss();
    if (pageLooksCaptcha()) await waitOutCaptcha();
    const btn = await waitFor(() => contactButton(), 12000);
    btn.scrollIntoView({ block: "center" });
    btn.click();
    return readPhones();
  }

  async function openAd(ad) {
    // Prefer clicking the card so SPA routing keeps this async loop alive.
    const fresh = [...document.querySelectorAll('a[href*="/v/"]')].find(
      (a) => tokenFromHref(a.href) === ad.token
    );
    if (fresh) {
      fresh.scrollIntoView({ block: "center" });
      fresh.click();
    } else {
      history.pushState({}, "", ad.href);
      window.dispatchEvent(new PopStateEvent("popstate"));
      location.assign(ad.href);
    }
    await waitFor(() => /\/v\//.test(location.pathname) && contactButton(), 20000);
  }

  async function backToList(listUrl) {
    if (location.href.split("#")[0] === listUrl) return;
    history.back();
    try {
      await waitFor(() => location.href.split("#")[0] === listUrl || /\/s\//.test(location.pathname), 10000);
    } catch {
      location.href = listUrl;
      await waitFor(() => /\/s\//.test(location.pathname), 10000).catch(() => null);
    }
    dismiss();
  }

  window.__DIVAR_STOP = false;
  const listUrl = location.href.split("#")[0];
  const results = [];
  window.__DIVAR_PHONES = results;

  // Single ad page → just this one
  if (/\/v\//.test(location.pathname)) {
    const token = tokenFromHref(location.pathname);
    const title = document.querySelector("h1")?.innerText?.trim() || token;
    const phones = await revealOnOpenAd();
    downloadPageHtml(token);
    results.push({ token, title, href: location.href, phones });
    console.log(phones.join(", ") || "(خالی)", title);
    console.table(results);
    return;
  }

  if (!collectAds().length) {
    console.warn("آگهی پیدا نشد. اسکرول کن تا کارت‌ها بیایند، بعد دوباره پیست کن.");
    return;
  }
  console.log("شروع پیمایش پشت‌سرهم — HTML → Downloads — توقف: window.__DIVAR_STOP = true");

  const done = new Set();
  let lastScrollY = window.scrollY;
  while (!window.__DIVAR_STOP) {
    let ad = collectAds().find((a) => !done.has(a.token));
    if (!ad) {
      let loaded = false;
      try {
        loaded = await scrollForMore(done);
      } catch (err) {
        console.error(" →", err.message || err);
        break;
      }
      if (!loaded) break;
      ad = collectAds().find((a) => !done.has(a.token));
      if (!ad) break;
    }
    done.add(ad.token);
    lastScrollY = window.scrollY;
    console.log(`[${done.size}] ${ad.title || ad.token}`);
    try {
      await openAd(ad);
      const phones = await revealOnOpenAd();
      downloadPageHtml(ad.token);
      const title = document.querySelector("h1")?.innerText?.trim() || ad.title;
      results.push({ token: ad.token, title, href: location.href, phones });
      console.log(" →", phones.join(", ") || "(خالی)", "+ HTML");
    } catch (err) {
      console.error(" →", err.message || err);
      results.push({ token: ad.token, title: ad.title, href: ad.href, phones: [], error: String(err.message || err) });
      if (/لاگین|stopped/.test(String(err.message || ""))) break;
    }
    await backToList(listUrl);
    if (window.scrollY < lastScrollY - 200) {
      window.scrollTo(0, lastScrollY);
    }
  }
  if (window.__DIVAR_STOP) console.warn("متوقف شد.");

  window.__DIVAR_PHONES = results;
  const rows = results.flatMap((r) =>
    (r.phones.length ? r.phones : [""]).map((p) => ({
      phone: p,
      title: r.title,
      href: r.href,
      error: r.error || "",
    }))
  );
  const csv = ["phone,title,url,error"]
    .concat(
      rows.map(
        (r) =>
          `${r.phone},"${(r.title || "").replace(/"/g, '""')}",${r.href},"${(r.error || "").replace(/"/g, '""')}"`
      )
    )
    .join("\n");
  try {
    await navigator.clipboard.writeText(csv);
    console.log(`${rows.filter((r) => r.phone).length} شماره → کلیپ‌بورد + window.__DIVAR_PHONES`);
  } catch {
    console.log(csv);
  }
  console.table(rows);
})();
