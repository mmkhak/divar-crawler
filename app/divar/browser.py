"""Playwright Chromium session: human-like list browse + phone reveal."""
from __future__ import annotations

import asyncio
import os
import random
import time
from pathlib import Path
from typing import Any

from app.divar.parse import canonical_phones, phones_from_contact
from app.divar.traffic import TrafficBuffer


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def clear_profile_locks(profile_dir: Path) -> None:
    """Remove stale Chromium singleton locks left after container restart."""
    profile_dir = Path(profile_dir)
    if not profile_dir.exists():
        return
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        path = profile_dir / name
        try:
            if path.is_symlink() or path.exists():
                path.unlink()
        except OSError:
            pass

LOGIN_URL = "https://divar.ir/my-divar"
POST_URL = "https://divar.ir/v/{token}"
CONTACT_HINT = ("contact_info", "postcontact")
# Empty = local desktop Chromium (no noVNC). Docker/compose sets VNC_URL.
DEFAULT_VNC_URL = ""
LOGIN_MARKERS = (
    "ورود به دیوار",
    "کد تأیید",
    "شماره موبایل خود را وارد کنید",
    "وارد حساب کاربری خود شوید",
    "برای دریافت اطلاعات تماس",
    "LOGIN_REQUIRED",
)
CAPTCHA_MARKERS = (
    "captcha",
    "recaptcha",
    "hcaptcha",
    "cf-challenge",
    "challenge-platform",
    "من ربات نیستم",
    "ربات نیستید",
    "تأیید کنید که ربات",
    "لطفاً تأیید کنید",
    "تأیید امنیتی",
    "تایید امنیتی",
    "هویت خود را تأیید",
    "هویت خود را تایید",
    "تصاویر را انتخاب",
    "دسترسی شما محدود",
    "درخواست مشکوک",
    "برای ادامه تأیید",
    "برای ادامه تایید",
)


class BrowserSession:
    def __init__(
        self,
        profile_dir: Path,
        traffic: TrafficBuffer | None = None,
        *,
        proxy: dict[str, str] | None = None,
        fingerprint: dict[str, Any] | None = None,
    ) -> None:
        self.profile_dir = Path(profile_dir)
        self.traffic = traffic or TrafficBuffer()
        self._proxy = proxy
        self._fingerprint = fingerprint
        self._launch_key = self._config_key(proxy, fingerprint)
        self._playwright = None
        self._context = None
        self._page = None
        self._lock = None
        self.captcha_active = False
        self._captcha_gate = None
        self.vnc_url = (os.environ.get("VNC_URL", DEFAULT_VNC_URL) or "").strip()

    @staticmethod
    def _config_key(proxy: dict[str, str] | None, fingerprint: dict[str, Any] | None) -> str:
        import json

        return json.dumps(
            {"proxy": proxy or {}, "fp": (fingerprint or {}).get("user_agent", "")},
            sort_keys=True,
        )

    def update_launch_config(
        self,
        *,
        proxy: dict[str, str] | None,
        fingerprint: dict[str, Any] | None,
    ) -> bool:
        key = self._config_key(proxy, fingerprint)
        if key == self._launch_key and self._page is not None:
            self._proxy = proxy
            self._fingerprint = fingerprint
            return False
        self._proxy = proxy
        self._fingerprint = fingerprint
        self._launch_key = key
        return True

    def _get_lock(self):
        import asyncio

        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def _get_captcha_gate(self):
        import asyncio

        if self._captcha_gate is None:
            self._captcha_gate = asyncio.Event()
        return self._captcha_gate

    def captcha_status(self) -> dict[str, Any]:
        return {"active": self.captcha_active, "vnc_url": self.vnc_url or None}

    def begin_captcha(self) -> dict[str, Any]:
        self.captcha_active = True
        self._get_captcha_gate().clear()
        return self.captcha_status()

    def resolve_captcha(self) -> dict[str, Any]:
        self.captcha_active = False
        self._get_captcha_gate().set()
        return self.captcha_status()

    async def wait_captcha_resolved(self) -> None:
        await self._get_captcha_gate().wait()
        self.captcha_active = False

    async def ensure(self) -> None:
        if self._page is not None:
            return
        from playwright.async_api import async_playwright

        from app.fingerprint import fingerprint_from_row, platform_init_script, playwright_context_options

        fp = self._fingerprint or fingerprint_from_row({"id": 0, "fingerprint_json": None})
        ctx_opts = playwright_context_options(fp)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        clear_profile_locks(self.profile_dir)
        headless = _env_bool("BROWSER_HEADLESS", False)
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                if self._playwright is None:
                    self._playwright = await async_playwright().start()
                launch_kwargs: dict[str, Any] = {
                    "user_data_dir": str(self.profile_dir),
                    "headless": headless,
                    "locale": ctx_opts.get("locale") or "fa-IR",
                    "args": ["--disable-blink-features=AutomationControlled"],
                    "viewport": ctx_opts.get("viewport") or {"width": 1365, "height": 900},
                    "user_agent": ctx_opts.get("user_agent"),
                    "device_scale_factor": ctx_opts.get("device_scale_factor"),
                    "timezone_id": ctx_opts.get("timezone_id"),
                    "is_mobile": ctx_opts.get("is_mobile"),
                    "extra_http_headers": ctx_opts.get("extra_http_headers"),
                }
                if self._proxy:
                    launch_kwargs["proxy"] = dict(self._proxy)
                self._context = await self._playwright.chromium.launch_persistent_context(**launch_kwargs)
                if fp.get("platform"):
                    await self._context.add_init_script(platform_init_script(str(fp.get("platform"))))
                self._page = (
                    self._context.pages[0]
                    if self._context.pages
                    else await self._context.new_page()
                )
                return
            except Exception as exc:
                last_error = exc
                self._context = None
                self._page = None
                # Stale lock from previous container — clear and retry once.
                clear_profile_locks(self.profile_dir)
                if attempt == 0 and "profile appears to be in use" in str(exc).lower():
                    continue
                if self._playwright is not None:
                    try:
                        await self._playwright.stop()
                    except Exception:
                        pass
                    self._playwright = None
                raise
        if last_error:
            raise last_error

    async def close(self) -> None:
        async with self._get_lock():
            if self._context is not None:
                await self._context.close()
            if self._playwright is not None:
                await self._playwright.stop()
            self._context = None
            self._playwright = None
            self._page = None

    async def open_login(self, label: str = "") -> None:
        async with self._get_lock():
            await self.ensure()
            assert self._page is not None
            started = time.monotonic()
            await self._page.goto(LOGIN_URL, wait_until="domcontentloaded")
            await self._mark_account_window(label or self.profile_dir.name)
            self.traffic.record(
                "BROWSER",
                LOGIN_URL,
                200,
                int((time.monotonic() - started) * 1000),
                f"open login profile={self.profile_dir.name}",
            )

    async def verify_login(self) -> dict[str, Any]:
        """Open my-divar and detect whether this profile is logged in."""
        async with self._get_lock():
            await self.ensure()
            assert self._page is not None
            page = self._page
            started = time.monotonic()
            await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
            self.traffic.record(
                "BROWSER",
                LOGIN_URL,
                200,
                int((time.monotonic() - started) * 1000),
                "verify login",
            )
            await self._dismiss_overlays(page)
            if await self._looks_like_captcha(page):
                result = self._captcha_result(LOGIN_URL, started)
                return {
                    "logged_in": False,
                    "phone": None,
                    "needs_captcha": True,
                    "vnc_url": result.get("vnc_url"),
                }
            if await self._looks_like_login(page):
                return {"logged_in": False, "phone": None, "needs_captcha": False}
            text = await self._safe_text(page)
            phones = canonical_phones(text)
            return {
                "logged_in": True,
                "phone": phones[0] if phones else None,
                "needs_captcha": False,
            }

    async def fetch_listing_info(self, token: str) -> dict[str, Any]:
        """Open listing page in Chromium and scrape description — no API token call."""
        async with self._get_lock():
            opened = await self._open_listing(token)
            if opened.get("error") or opened.get("needs_captcha") or opened.get("needs_login"):
                return {
                    "description": "",
                    "subtitle": "",
                    "specs": {},
                    "needs_login": bool(opened.get("needs_login")),
                    "needs_captcha": bool(opened.get("needs_captcha")),
                    "error": opened.get("error"),
                    "vnc_url": opened.get("vnc_url"),
                }
            page = self._page
            assert page is not None
            await self._human_browse_page(page)
            fields = await self._scrape_listing_fields(page)
            self.traffic.record(
                "BROWSER",
                POST_URL.format(token=token),
                200,
                0,
                f"scrape detail {token}",
            )
            return {
                **fields,
                "needs_login": False,
                "needs_captcha": False,
                "error": None if fields.get("description") else "empty",
            }

    async def open_search_list(self, list_url: str) -> dict[str, Any]:
        """Open a Divar /s/... search page like a person would."""
        async with self._get_lock():
            await self.ensure()
            assert self._page is not None
            await self._close_extra_tabs()
            page = self._page
            started = time.monotonic()
            try:
                await page.goto(list_url, wait_until="domcontentloaded", timeout=60000)
            except Exception as exc:
                self.traffic.record(
                    "BROWSER",
                    list_url,
                    0,
                    int((time.monotonic() - started) * 1000),
                    f"open list fail {exc}",
                )
                return {"error": str(exc)[:200]}
            await self._human_pause(0.8, 1.8)
            await self._dismiss_overlays(page)
            self.traffic.record(
                "BROWSER",
                list_url,
                200,
                int((time.monotonic() - started) * 1000),
                "open search list",
            )
            if await self._looks_like_captcha(page):
                return self._captcha_result(list_url, started)
            if await self._looks_like_login(page):
                return {"needs_login": True, "error": "login required"}
            return {}

    async def scroll_search_list(self) -> dict[str, Any]:
        """Scroll the current search list to load more cards."""
        async with self._get_lock():
            await self.ensure()
            assert self._page is not None
            page = self._page
            if await self._looks_like_captcha(page):
                return self._captcha_result(page.url or "", time.monotonic())
            await self._human_browse_page(page, scrolls=random.randint(2, 4))
            await self._dismiss_overlays(page)
            return {}

    async def collect_list_ads(self) -> list[dict[str, str]]:
        """Visible /v/ cards currently on the search page."""
        async with self._get_lock():
            await self.ensure()
            assert self._page is not None
            try:
                rows = await self._page.evaluate(
                    """() => {
                      const seen = new Set();
                      const out = [];
                      for (const a of document.querySelectorAll('a[href*="/v/"]')) {
                        const href = a.href || a.getAttribute('href') || '';
                        const m = href.match(/\\/v\\/([^?#]+)/);
                        if (!m) continue;
                        const parts = m[1].split('/').filter(Boolean);
                        const token = parts[parts.length - 1];
                        if (!token || seen.has(token)) continue;
                        seen.add(token);
                        const title = (a.innerText || a.getAttribute('title') || '')
                          .replace(/\\s+/g, ' ').trim().slice(0, 200);
                        out.push({ token, title, href });
                      }
                      return out;
                    }"""
                )
            except Exception:
                return []
            return [
                {
                    "token": str(row.get("token") or ""),
                    "title": str(row.get("title") or ""),
                    "href": str(row.get("href") or ""),
                }
                for row in (rows or [])
                if row.get("token")
            ]

    async def open_ad_from_list(self, token: str, list_url: str) -> dict[str, Any]:
        """Open a card from the list in a new tab, reveal phone, then close the tab."""
        async with self._get_lock():
            await self.ensure()
            assert self._page is not None
            await self._close_extra_tabs()
            ad_page, opened = await self._open_listing_in_new_tab(token)
            keep_tab = False
            try:
                if opened.get("error") and not opened.get("needs_captcha") and not opened.get("needs_login"):
                    return {
                        "phones": [],
                        "needs_login": False,
                        "needs_captcha": False,
                        "error": opened["error"],
                        "description": "",
                    }
                if opened.get("needs_captcha"):
                    keep_tab = True
                    return {
                        "phones": [],
                        "needs_login": False,
                        "needs_captcha": True,
                        "error": "captcha",
                        "vnc_url": opened.get("vnc_url"),
                        "description": "",
                    }
                if opened.get("needs_login"):
                    return {
                        "phones": [],
                        "needs_login": True,
                        "needs_captcha": False,
                        "error": "login required",
                        "description": "",
                    }
                assert ad_page is not None
                result = await self._reveal_phone_on_page(ad_page, token)
                if result.get("needs_captcha"):
                    keep_tab = True
                return result
            finally:
                if ad_page is not None and not keep_tab:
                    try:
                        await ad_page.close()
                    except Exception:
                        pass
                if not keep_tab and self._page is not None:
                    try:
                        await self._page.bring_to_front()
                    except Exception:
                        pass

    async def reveal_phone(self, token: str) -> dict[str, Any]:
        """Open listing page, browse a bit, click contact, return phones."""
        async with self._get_lock():
            opened = await self._open_listing(token)
            if opened.get("error") and not opened.get("needs_captcha") and not opened.get("needs_login"):
                return {
                    "phones": [],
                    "needs_login": False,
                    "needs_captcha": False,
                    "error": opened["error"],
                    "description": "",
                }
            if opened.get("needs_captcha"):
                return {
                    "phones": [],
                    "needs_login": False,
                    "needs_captcha": True,
                    "error": "captcha",
                    "vnc_url": opened.get("vnc_url"),
                    "description": "",
                }
            if opened.get("needs_login"):
                return {
                    "phones": [],
                    "needs_login": True,
                    "needs_captcha": False,
                    "error": "login required",
                    "description": "",
                }
            assert self._page is not None
            return await self._reveal_phone_on_page(self._page, token)

    async def _reveal_phone_on_page(self, page: Any, token: str) -> dict[str, Any]:
        url = POST_URL.format(token=token)
        await self._human_browse_page(page, scrolls=random.randint(1, 3))
        fields = await self._scrape_listing_fields(page)

        try:
            await page.wait_for_selector("button.post-actions__get-contact", timeout=12000)
        except Exception:
            pass
        await self._human_pause(0.4, 1.2)

        click_started = time.monotonic()
        response_body = ""
        response_status = 0
        clicked = False
        try:
            async with page.expect_response(
                lambda r: any(h in r.url for h in CONTACT_HINT),
                timeout=15000,
            ) as pending:
                clicked = await self._click_contact(page)
                if not clicked:
                    raise RuntimeError("contact button not found")
                response = await pending.value
                response_status = response.status
                response_body = await response.text()
        except Exception as exc:
            if await self._looks_like_captcha(page):
                return {**self._captcha_result(url, click_started), "description": fields.get("description") or ""}
            if not clicked:
                clicked = await self._click_contact(page)
            if not clicked:
                self.traffic.record(
                    "BROWSER",
                    url,
                    404,
                    int((time.monotonic() - click_started) * 1000),
                    "contact button missing",
                )
                if await self._looks_like_captcha(page):
                    return {**self._captcha_result(url, click_started), "description": fields.get("description") or ""}
                if await self._looks_like_login(page):
                    return {
                        "phones": [],
                        "needs_login": True,
                        "needs_captcha": False,
                        "error": "login required",
                        "description": fields.get("description") or "",
                    }
                return {
                    "phones": [],
                    "needs_login": False,
                    "needs_captcha": False,
                    "error": f"contact button not found ({exc})",
                    "description": fields.get("description") or "",
                }
            await page.wait_for_timeout(2000)
            response_body = await self._safe_text(page)

        if await self._looks_like_captcha(page):
            return {**self._captcha_result(url, click_started), "description": fields.get("description") or ""}

        if response_status == 401 or "LOGIN_REQUIRED" in (response_body or ""):
            self.traffic.record(
                "BROWSER",
                url,
                401,
                int((time.monotonic() - click_started) * 1000),
                "reveal needs login",
            )
            return {
                "phones": [],
                "needs_login": True,
                "needs_captcha": False,
                "error": "login required",
                "description": fields.get("description") or "",
            }

        if self._body_looks_like_captcha(response_body):
            return {**self._captcha_result(url, click_started), "description": fields.get("description") or ""}

        phones = phones_from_contact(response_body) if response_body else []
        if not phones:
            await page.wait_for_timeout(1500)
            if await self._looks_like_captcha(page):
                return {**self._captcha_result(url, click_started), "description": fields.get("description") or ""}
            tels = await page.eval_on_selector_all(
                'a[href^="tel:"]',
                "els => els.map(e => e.getAttribute('href') || '')",
            )
            blob = " ".join(tels) + " " + await self._safe_text(page)
            phones = canonical_phones(blob)
            if not phones and await self._looks_like_captcha(page):
                return {**self._captcha_result(url, click_started), "description": fields.get("description") or ""}

        if await self._looks_like_login(page) and not phones:
            self.traffic.record(
                "BROWSER",
                url,
                401,
                int((time.monotonic() - click_started) * 1000),
                "reveal needs login",
            )
            return {
                "phones": [],
                "needs_login": True,
                "needs_captcha": False,
                "error": "login required",
                "description": fields.get("description") or "",
            }

        self.traffic.record(
            "BROWSER",
            url,
            response_status or (200 if phones else 204),
            int((time.monotonic() - click_started) * 1000),
            f"reveal phone {token}: {len(phones)}",
        )
        return {
            "phones": phones,
            "needs_login": False,
            "needs_captcha": False,
            "error": None if phones else "empty",
            "description": fields.get("description") or "",
            "subtitle": fields.get("subtitle") or "",
            "specs": fields.get("specs") or {},
        }

    async def _open_listing(self, token: str) -> dict[str, Any]:
        await self.ensure()
        assert self._page is not None
        page = self._page
        url = POST_URL.format(token=token)
        started = time.monotonic()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as exc:
            self.traffic.record(
                "BROWSER",
                url,
                0,
                int((time.monotonic() - started) * 1000),
                f"open fail {exc}",
            )
            return {"error": str(exc)[:200]}
        self.traffic.record(
            "BROWSER",
            url,
            200,
            int((time.monotonic() - started) * 1000),
            f"open post {token}",
        )
        await self._human_pause(0.6, 1.5)
        await self._dismiss_overlays(page)
        if await self._looks_like_captcha(page):
            return self._captcha_result(url, started)
        if await self._looks_like_login(page):
            return {"needs_login": True, "error": "login required"}
        return {}

    async def _close_extra_tabs(self) -> None:
        if self._context is None:
            return
        for tab in list(self._context.pages):
            if tab is not self._page:
                try:
                    await tab.close()
                except Exception:
                    pass

    async def _open_listing_in_new_tab(self, token: str) -> tuple[Any | None, dict[str, Any]]:
        list_page = self._page
        context = self._context
        assert list_page is not None and context is not None
        url = POST_URL.format(token=token)
        started = time.monotonic()
        ad_page = None
        try:
            locator = list_page.locator(f'a[href*="/v/"][href*="/{token}"]').first
            if await locator.count() > 0:
                await locator.scroll_into_view_if_needed(timeout=3000)
                await self._human_pause(0.3, 0.9)
                async with context.expect_page(timeout=8000) as new_page_info:
                    await locator.click(button="middle", timeout=5000)
                ad_page = await new_page_info.value
                await ad_page.wait_for_load_state("domcontentloaded", timeout=45000)
        except Exception:
            if ad_page is not None:
                try:
                    await ad_page.close()
                except Exception:
                    pass
                ad_page = None
        if ad_page is None:
            try:
                ad_page = await context.new_page()
                await ad_page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception as exc:
                if ad_page is not None:
                    try:
                        await ad_page.close()
                    except Exception:
                        pass
                self.traffic.record(
                    "BROWSER",
                    url,
                    0,
                    int((time.monotonic() - started) * 1000),
                    f"open from list fail {exc}",
                )
                return None, {"error": str(exc)[:200]}
        try:
            await ad_page.bring_to_front()
        except Exception:
            pass
        self.traffic.record(
            "BROWSER",
            url,
            200,
            int((time.monotonic() - started) * 1000),
            f"open post in new tab {token}",
        )
        await self._human_pause(0.7, 1.6)
        await self._dismiss_overlays(ad_page)
        if await self._looks_like_captcha(ad_page):
            return ad_page, self._captcha_result(url, started)
        if await self._looks_like_login(ad_page):
            return ad_page, {"needs_login": True, "error": "login required"}
        return ad_page, {}

    async def _human_pause(self, lo: float = 0.5, hi: float = 1.5) -> None:
        page = self._page
        ms = int(random.uniform(lo, hi) * 1000)
        if page is None:
            await asyncio.sleep(ms / 1000)
            return
        try:
            await page.wait_for_timeout(ms)
        except Exception:
            await asyncio.sleep(ms / 1000)

    async def _human_browse_page(self, page: Any, scrolls: int = 2) -> None:
        """Scroll and pause so the visit looks less like a direct API hop."""
        await self._human_pause(0.4, 1.0)
        for _ in range(max(1, scrolls)):
            delta = random.randint(350, 900)
            try:
                await page.mouse.wheel(0, delta)
            except Exception:
                try:
                    await page.evaluate(f"window.scrollBy(0, {delta})")
                except Exception:
                    pass
            await self._human_pause(0.35, 1.1)
        if random.random() < 0.35:
            try:
                await page.mouse.wheel(0, -random.randint(120, 320))
            except Exception:
                pass
            await self._human_pause(0.2, 0.6)

    async def _scrape_listing_fields(self, page: Any) -> dict[str, Any]:
        description = ""
        selectors = [
            '[class*="description-row"]',
            '[class*="post-description"]',
            'section:has-text("توضیحات")',
            '[data-testid="description"]',
        ]
        for selector in selectors:
            try:
                locator = page.locator(selector).first
                if await locator.count() == 0:
                    continue
                text = (await locator.inner_text(timeout=2000)).strip()
                if text and text not in {"توضیحات", "Description"}:
                    description = text
                    break
            except Exception:
                continue
        if not description:
            try:
                description = (
                    await page.locator("meta[name='description']").get_attribute("content") or ""
                ).strip()
            except Exception:
                description = ""
        return {"description": description, "subtitle": "", "specs": {}}

    def _captcha_result(self, url: str, started: float) -> dict[str, Any]:
        self.begin_captcha()
        self.traffic.record(
            "BROWSER",
            url,
            429,
            int((time.monotonic() - started) * 1000),
            "captcha blocked",
        )
        return {
            "phones": [],
            "needs_login": False,
            "needs_captcha": True,
            "error": "captcha",
            "vnc_url": self.vnc_url or None,
        }

    async def _click_contact(self, page: Any) -> bool:
        await self._dismiss_overlays(page)
        selectors = [
            "button.post-actions__get-contact",
            'button.kt-button--primary:has-text("اطلاعات تماس")',
            'button:has-text("اطلاعات تماس")',
            'button:has-text("برو به اطلاعات تماس")',
        ]
        for selector in selectors:
            try:
                locator = page.locator(selector).first
                await locator.wait_for(state="visible", timeout=4000)
                await locator.scroll_into_view_if_needed(timeout=2000)
                try:
                    await locator.click(timeout=4000)
                except Exception:
                    await locator.click(timeout=4000, force=True)
                return True
            except Exception:
                continue
        return False

    async def _dismiss_overlays(self, page: Any) -> None:
        selectors = [
            'button:has-text("متوجه شدم")',
            'button:has-text("باشه")',
            'button:has-text("بستن")',
            'button:has-text("انصراف")',
            '[aria-label="بستن"]',
            ".kt-new-modal__close",
            ".kt-new-modal button.kt-button--primary",
        ]
        for selector in selectors:
            try:
                locator = page.locator(selector).first
                if await locator.count() == 0:
                    continue
                if await locator.is_visible():
                    await locator.click(timeout=800)
            except Exception:
                continue

    async def _looks_like_login(self, page: Any) -> bool:
        url = (page.url or "").lower()
        if "auth" in url or "login" in url:
            return True
        text = await self._safe_text(page)
        return any(marker in text for marker in LOGIN_MARKERS)

    def _body_looks_like_captcha(self, body: str | None) -> bool:
        text = (body or "").lower()
        if not text:
            return False
        return any(marker.lower() in text for marker in CAPTCHA_MARKERS)

    async def _looks_like_captcha(self, page: Any) -> bool:
        url = (page.url or "").lower()
        if any(marker in url for marker in ("captcha", "challenge", "cdn-cgi")):
            return True
        try:
            frames = " ".join((frame.url or "").lower() for frame in page.frames)
            if any(marker in frames for marker in ("recaptcha", "hcaptcha", "captcha", "challenge-platform")):
                return True
        except Exception:
            pass
        try:
            hit = await page.locator(
                "iframe[src*='recaptcha'], iframe[src*='hcaptcha'], iframe[src*='captcha'], "
                "#challenge-form, .cf-challenge, [class*='captcha'], [id*='captcha'], "
                "[class*='challenge'], [data-testid*='captcha']"
            ).count()
            if hit:
                return True
        except Exception:
            pass
        text = await self._safe_text(page)
        return self._body_looks_like_captcha(text)

    async def _safe_text(self, page: Any) -> str:
        try:
            return await page.locator("body").inner_text(timeout=5000)
        except Exception:
            return ""

    async def _mark_account_window(self, label: str) -> None:
        """Show which profile is on screen so VNC login is not ambiguous."""
        if self._page is None:
            return
        safe = (label or "").replace("\\", "\\\\").replace("'", "\\'")[:80]
        try:
            await self._page.evaluate(
                f"""() => {{
                  document.title = 'اکانت: {safe}';
                  let bar = document.getElementById('divar-crawler-account-bar');
                  if (!bar) {{
                    bar = document.createElement('div');
                    bar.id = 'divar-crawler-account-bar';
                    bar.style.cssText = 'position:fixed;z-index:2147483647;top:0;left:0;right:0;'
                      + 'padding:10px 14px;background:#9b2335;color:#fff;font:16px Tahoma,sans-serif;'
                      + 'text-align:center';
                    document.documentElement.appendChild(bar);
                  }}
                  bar.textContent = 'در حال لاگین اکانت: {safe}';
                }}"""
            )
        except Exception:
            pass


class BrowserPool:
    """One persistent Chromium profile per browser account id."""

    def __init__(self, root: Path, traffic: TrafficBuffer | None = None) -> None:
        self.root = Path(root)
        self.traffic = traffic or TrafficBuffer()
        self._sessions: dict[int, BrowserSession] = {}
        self._captcha_account_id: int | None = None
        self._captcha_label: str | None = None
        self._captcha_phone: str | None = None
        self._account_loader: Any = None
        self.vnc_url = (os.environ.get("VNC_URL", DEFAULT_VNC_URL) or "").strip()

    def set_account_loader(self, loader: Any) -> None:
        self._account_loader = loader

    def _launch_config(self, account_id: int) -> tuple[dict[str, str] | None, dict[str, Any]]:
        from app.fingerprint import fingerprint_from_row
        from app.proxy_util import playwright_proxy

        row = self._account_loader(account_id) if self._account_loader else {}
        proxy = playwright_proxy(row.get("proxy_url") if row else None)
        fp = fingerprint_from_row(row or {"id": account_id, "fingerprint_json": None})
        return proxy, fp

    def profile_dir(self, account_id: int) -> Path:
        return self.root / str(account_id)

    def get(self, account_id: int) -> BrowserSession:
        account_id = int(account_id)
        proxy, fp = self._launch_config(account_id)
        session = self._sessions.get(account_id)
        if session is None:
            session = BrowserSession(self.profile_dir(account_id), self.traffic, proxy=proxy, fingerprint=fp)
            self._sessions[account_id] = session
            return session
        if session.update_launch_config(proxy=proxy, fingerprint=fp) and session._page is not None:
            # Proxy or fingerprint changed — recreate context on next ensure().
            import asyncio

            try:
                loop = asyncio.get_running_loop()
                loop.create_task(session.close())
            except RuntimeError:
                pass
            session._page = None
        return session

    async def focus(self, account_id: int) -> BrowserSession:
        """Close other Chromiums so VNC only shows this account's window."""
        account_id = int(account_id)
        for other_id in list(self._sessions):
            if other_id != account_id:
                await self.close(other_id)
        return self.get(account_id)

    def captcha_status(self) -> dict[str, Any]:
        active = any(session.captcha_active for session in self._sessions.values())
        if not active:
            self._captcha_account_id = None
            self._captcha_label = None
            self._captcha_phone = None
        return {
            "active": active,
            "vnc_url": self.vnc_url or None,
            "account_id": self._captcha_account_id,
            "account_label": self._captcha_label,
            "account_phone": self._captcha_phone,
        }

    def note_captcha(
        self,
        account_id: int,
        label: str | None = None,
        phone: str | None = None,
    ) -> dict[str, Any]:
        self._captcha_account_id = int(account_id)
        self._captcha_label = label
        self._captcha_phone = phone
        return self.captcha_status()

    def resolve_captcha(self) -> dict[str, Any]:
        for session in self._sessions.values():
            if session.captcha_active:
                session.resolve_captcha()
        self._captcha_account_id = None
        self._captcha_label = None
        self._captcha_phone = None
        return self.captcha_status()

    async def wait_captcha_resolved(self) -> None:
        for session in self._sessions.values():
            if session.captcha_active:
                await session.wait_captcha_resolved()
                break
        self._captcha_account_id = None
        self._captcha_label = None
        self._captcha_phone = None

    async def close(self, account_id: int) -> None:
        session = self._sessions.pop(account_id, None)
        if session is not None:
            await session.close()

    async def close_all(self) -> None:
        for account_id in list(self._sessions):
            await self.close(account_id)
