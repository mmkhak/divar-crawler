/**
 * Paste once into DevTools console on a Divar search list (logged in).
 * Clicks cards + «اطلاعات تماس» — no fetch/XHR from this script.
 *
 * Stop anytime:  window.__DIVAR_STOP = true
 * Results:       window.__DIVAR_PHONES  (+ CSV on clipboard at end)
 */
(async () => {
  const DELAY_MS = 25000; // shortcut: under ~20s burns daily cap; raise if limited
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
        } catch (_) {}
        await sleep(300);
      }
      reject(new Error("timeout"));
    });
  }

  function collectAds() {
    const seen = new Set();
    const out = [];
    for (const a of document.querySelectorAll('a[href*="/v/"]')) {
      const href = (a.href || "").split("#")[0];
      const m = href.match(/\/v\/([^/?#]+)/);
      if (!m || seen.has(m[1])) continue;
      seen.add(m[1]);
      out.push({
        token: m[1],
        href,
        title: (a.innerText || a.title || "").replace(/\s+/g, " ").trim().slice(0, 120),
        el: a,
      });
    }
    return out;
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
        } catch (_) {}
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
      if (pageLooksCaptcha()) throw new Error("captcha — حل کن، بعد دوباره اسکریپت را بزن");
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
      await sleep(350);
    }
    return phonesFrom(document.body?.innerText || "");
  }

  async function revealOnOpenAd() {
    dismiss();
    await sleep(500);
    const btn = await waitFor(() => contactButton(), 12000);
    btn.scrollIntoView({ block: "center" });
    await sleep(250);
    btn.click();
    return readPhones();
  }

  async function openAd(ad) {
    // Prefer clicking the card so SPA routing keeps this async loop alive.
    const fresh =
      document.querySelector(`a[href*="/v/${ad.token}"]`) ||
      [...document.querySelectorAll('a[href*="/v/"]')].find((a) => (a.href || "").includes(`/v/${ad.token}`));
    if (fresh) {
      fresh.scrollIntoView({ block: "center" });
      await sleep(200);
      fresh.click();
    } else {
      history.pushState({}, "", ad.href);
      window.dispatchEvent(new PopStateEvent("popstate"));
      location.assign(ad.href);
      await sleep(2000);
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
      await sleep(2000);
    }
    await sleep(800);
    dismiss();
  }

  window.__DIVAR_STOP = false;
  const listUrl = location.href.split("#")[0];
  const results = [];

  // Single ad page → just this one
  if (/\/v\//.test(location.pathname)) {
    const token = (location.pathname.match(/\/v\/([^/?#]+)/) || [])[1];
    const title = document.querySelector("h1")?.innerText?.trim() || token;
    const phones = await revealOnOpenAd();
    results.push({ token, title, href: location.href, phones });
    window.__DIVAR_PHONES = results;
    console.log(phones.join(", ") || "(خالی)", title);
    console.table(results);
    return;
  }

  let ads = collectAds();
  if (!ads.length) {
    console.warn("آگهی پیدا نشد. اسکرول کن تا کارت‌ها بیایند، بعد دوباره پیست کن.");
    return;
  }
  console.log(`${ads.length} آگهی — فاصله ${DELAY_MS / 1000}s — توقف: window.__DIVAR_STOP = true`);

  for (let i = 0; i < ads.length; i++) {
    if (window.__DIVAR_STOP) {
      console.warn("متوقف شد.");
      break;
    }
    const ad = ads[i];
    console.log(`[${i + 1}/${ads.length}] ${ad.title || ad.token}`);
    try {
      await openAd(ad);
      const phones = await revealOnOpenAd();
      const title = document.querySelector("h1")?.innerText?.trim() || ad.title;
      results.push({ token: ad.token, title, href: location.href, phones });
      console.log(" →", phones.join(", ") || "(خالی)");
    } catch (err) {
      console.error(" →", err.message || err);
      results.push({ token: ad.token, title: ad.title, href: ad.href, phones: [], error: String(err.message || err) });
      if (/captcha|لاگین/.test(String(err.message || ""))) break;
    }
    await backToList(listUrl);
    if (i < ads.length - 1) await sleep(DELAY_MS);
    // re-query nodes after back (old el refs are dead)
    ads = collectAds().length ? collectAds() : ads;
  }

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
