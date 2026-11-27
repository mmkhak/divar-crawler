"""Unit tests for human browse loop helpers (no live Divar)."""
from __future__ import annotations

import time

from fastapi.testclient import TestClient

from app.main import create_app
from app.runner import (
    HUMAN_EMPTY_SCROLL_LIMIT,
    fresh_list_ads,
    human_list_page_cap,
    list_exhausted_after_refresh,
)


def test_human_list_page_cap():
    assert human_list_page_cap(0) is None
    assert human_list_page_cap(None) is None
    assert human_list_page_cap(5) == 5


def test_fresh_list_ads_filters_seen():
    ads = [
        {"token": "a", "title": "1"},
        {"token": "b", "title": "2"},
        {"token": "b", "title": "2-dup"},
    ]
    assert fresh_list_ads(ads, set()) == [{"token": "a", "title": "1"}, {"token": "b", "title": "2"}]
    assert fresh_list_ads(ads, {"a"}) == [{"token": "b", "title": "2"}]


def test_processed_tokens_dedup_across_jobs_and_slug_links(tmp_path):
    app = create_app(tmp_path)
    db = app.state.db
    j1 = db.create_job(
        {
            "name": "j1",
            "category": "beauty-and-haircare",
            "keywords": [],
            "city_id": "1",
            "city_name": "تهران",
            "title_filter": [],
            "desc_filter": [],
            "max_pages": 1,
            "fetch_details": True,
            "fetch_phones": True,
            "loop": False,
        }
    )["id"]
    db.upsert_listing(
        j1,
        {
            "token": "some-persian-slug",
            "title": "قدیمی",
            "phone_status": "done",
            "link": "https://divar.ir/v/some-persian-slug/gaI_MwEv",
        },
    )
    tokens = db.processed_listing_tokens()
    assert "gaI_MwEv" in tokens
    assert "some-persian-slug" in tokens


def test_open_ad_from_list_uses_new_tab_and_keeps_list_page(tmp_path):
    import asyncio
    from contextlib import asynccontextmanager

    from app.divar.browser import BrowserSession

    class FakePage:
        def __init__(self, url: str = "https://divar.ir/s/tehran/beauty"):
            self.url = url
            self.closed = False
            self.brought_to_front = 0
            self.goto_urls: list[str] = []
            self.go_back_calls = 0

        async def goto(self, url: str, **kwargs):
            self.url = url
            self.goto_urls.append(url)

        async def go_back(self, **kwargs):
            self.go_back_calls += 1

        async def close(self):
            self.closed = True

        async def bring_to_front(self):
            self.brought_to_front += 1

        async def wait_for_load_state(self, *args, **kwargs):
            pass

        async def wait_for_timeout(self, ms: int):
            pass

        def locator(self, selector: str):
            class EmptyLoc:
                first = property(lambda self: self)

                async def count(self):
                    return 0

            return EmptyLoc()

    class FakeContext:
        def __init__(self, list_page: FakePage):
            self.pages: list[FakePage] = [list_page]
            self.created: list[FakePage] = []

        async def new_page(self) -> FakePage:
            p = FakePage("about:blank")
            self.pages.append(p)
            self.created.append(p)
            return p

        @asynccontextmanager
        async def expect_page(self, timeout=8000):
            raise RuntimeError("unused")
            yield  # pragma: no cover

    async def run():
        list_page = FakePage()
        ctx = FakeContext(list_page)
        session = BrowserSession(tmp_path / "p1")
        session._page = list_page
        session._context = ctx

        async def fake_dismiss(page):
            pass

        async def fake_false(page):
            return False

        async def fake_reveal(page, token):
            assert page is not list_page
            return {"phones": ["09120000000"], "needs_login": False, "needs_captcha": False, "description": ""}

        session._dismiss_overlays = fake_dismiss  # type: ignore[method-assign]
        session._looks_like_captcha = fake_false  # type: ignore[method-assign]
        session._looks_like_login = fake_false  # type: ignore[method-assign]
        session._reveal_phone_on_page = fake_reveal  # type: ignore[method-assign]

        res = await session.open_ad_from_list("gaI_MwEv", "https://divar.ir/s/tehran/beauty")
        assert res["phones"] == ["09120000000"]
        assert list_page.goto_urls == []
        assert list_page.go_back_calls == 0
        assert list_page.brought_to_front == 1
        assert len(ctx.created) == 1
        assert ctx.created[0].goto_urls == ["https://divar.ir/v/gaI_MwEv"]
        assert ctx.created[0].closed is True

        # On captcha, keep the ad tab open so the user can solve it.
        async def fake_captcha_reveal(page, token):
            return {"phones": [], "needs_login": False, "needs_captcha": True, "error": "captcha", "description": ""}

        session._reveal_phone_on_page = fake_captcha_reveal  # type: ignore[method-assign]
        res2 = await session.open_ad_from_list("gaCap123", "https://divar.ir/s/tehran/beauty")
        assert res2["needs_captcha"] is True
        assert ctx.created[1].closed is False

    asyncio.run(run())


def test_list_exhausted_after_refresh():
    assert list_exhausted_after_refresh(HUMAN_EMPTY_SCROLL_LIMIT, False) is False
    assert list_exhausted_after_refresh(HUMAN_EMPTY_SCROLL_LIMIT, True) is True


def test_processed_tokens_skipped_on_restart(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        account = client.post(
            "/api/browser-accounts",
            json={"label": "A1", "delay_min": 0.01, "delay_max": 0.01},
        ).json()
        app.state.db.update_browser_account(account["id"], status="active", phone="09121111111")
        job_id = client.post(
            "/api/jobs",
            json={"category": "beauty-and-haircare", "fetch_phones": True, "max_pages": 1},
        ).json()["id"]
        app.state.db.upsert_listing(
            job_id,
            {
                "token": "doneTok",
                "title": "قبلی",
                "phone_status": "done",
                "link": "https://divar.ir/v/doneTok",
            },
        )
        opened_ads = []

        async def open_search_list(list_url):
            return {}

        async def collect_list_ads():
            return [
                {"token": "doneTok", "title": "قبلی", "href": "https://divar.ir/v/doneTok"},
                {"token": "newTok", "title": "جدید", "href": "https://divar.ir/v/newTok"},
            ]

        async def scroll_search_list():
            return {}

        async def open_ad_from_list(token, list_url):
            opened_ads.append(token)
            return {
                "phones": ["09120000000"],
                "needs_login": False,
                "needs_captcha": False,
                "description": "",
            }

        session = app.state.browsers.get(account["id"])
        session.open_search_list = open_search_list
        session.collect_list_ads = collect_list_ads
        session.scroll_search_list = scroll_search_list
        session.open_ad_from_list = open_ad_from_list
        app.state.db.update_settings(
            {"delay_min": "0.01", "delay_max": "0.01", "phone_batch_pause_sec": "0"}
        )

        client.post(f"/api/jobs/{job_id}/start")
        for _ in range(80):
            if client.get("/api/jobs").json()[0]["status"] == "done":
                break
            time.sleep(0.05)
        assert opened_ads == ["newTok"]


def test_captcha_switches_account_when_available(tmp_path):
    app = create_app(tmp_path)
    resolve_calls = []

    with TestClient(app) as client:
        a1 = client.post(
            "/api/browser-accounts",
            json={"label": "captcha", "delay_min": 0.01, "delay_max": 0.01},
        ).json()
        a2 = client.post(
            "/api/browser-accounts",
            json={"label": "healthy", "delay_min": 0.01, "delay_max": 0.01},
        ).json()

        async def fake_resolve(job_id, account_id, session=None):
            resolve_calls.append(account_id)
            if account_id == a1["id"]:
                row = app.state.db.get_browser_account(a2["id"])
                from app.accounts import account_view_from_row

                return account_view_from_row(row)
            return None

        app.state.manager._resolve_captcha_or_switch = fake_resolve  # type: ignore[method-assign]
        app.state.db.update_browser_account(a1["id"], status="active", phone="09121111111")
        app.state.db.update_browser_account(
            a2["id"],
            status="active",
            phone="09122222222",
            proxy_url="http://10.0.0.2:3128",
        )
        app.state.manager._account_cursor = 0
        job_id = client.post(
            "/api/jobs",
            json={"category": "beauty-and-haircare", "fetch_phones": True, "max_pages": 1},
        ).json()["id"]

        captcha_once = {"n": 0}

        async def open_ad_from_list(token, list_url):
            if captcha_once["n"] == 0:
                captcha_once["n"] += 1
                return {"needs_captcha": True, "phones": [], "description": ""}
            return {
                "phones": ["09120000000"],
                "needs_login": False,
                "needs_captcha": False,
                "description": "",
            }

        async def open_search_list(list_url):
            return {}

        async def collect_list_ads():
            return [{"token": "t1", "title": "x", "href": "https://divar.ir/v/t1"}]

        async def scroll_search_list():
            return {}

        for acc_id in (a1["id"], a2["id"]):
            session = app.state.browsers.get(acc_id)
            session.open_search_list = open_search_list
            session.collect_list_ads = collect_list_ads
            session.scroll_search_list = scroll_search_list
            session.open_ad_from_list = open_ad_from_list

        app.state.db.update_settings(
            {"delay_min": "0.01", "delay_max": "0.01", "phone_batch_pause_sec": "0"}
        )
        client.post(f"/api/jobs/{job_id}/start")
        for _ in range(120):
            if client.get("/api/jobs").json()[0]["status"] == "done":
                break
            time.sleep(0.05)
        assert a1["id"] in resolve_calls
        rows = client.get("/api/listings").json()
        assert rows and rows[0]["phone_status"] == "done"