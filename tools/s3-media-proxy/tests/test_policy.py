"""Scenario tests for the caching policy, derived from the producer notes in
policy.py: no-store never stores, no-cache forces revalidation inside
freshness, unknown freshness means never-fresh, Range bypasses."""

import time

from s3_media_proxy.policy import (
    freshness_lifetime,
    is_cacheable_request,
    is_cacheable_response,
    is_fresh,
    must_always_revalidate,
    parse_cache_control,
)

MEDIA = ["image/", "video/", "audio/", "font/"]


class TestParseCacheControl:
    def test_flags_and_values(self):
        d = parse_cache_control("public, max-age=3600, no-store")
        assert d == {"public": None, "max-age": "3600", "no-store": None}

    def test_case_insensitive(self):
        assert "no-store" in parse_cache_control("NO-STORE")

    def test_empty(self):
        assert parse_cache_control("") == {}


class TestFreshnessLifetime:
    def test_max_age(self):
        assert freshness_lifetime("max-age=600", None, None) == 600.0

    def test_s_maxage_wins(self):
        assert freshness_lifetime("max-age=600, s-maxage=60", None, None) == 60.0

    def test_expires_minus_date(self):
        lifetime = freshness_lifetime(
            None, "Thu, 01 Jan 2026 12:01:00 GMT", "Thu, 01 Jan 2026 12:00:00 GMT"
        )
        assert abs(lifetime - 60.0) < 1

    def test_no_freshness_info_is_none(self):
        assert freshness_lifetime(None, None, None) is None

    def test_garbage_max_age_falls_through(self):
        assert freshness_lifetime("max-age=abc", None, None) is None

    def test_zero_max_age(self):
        assert freshness_lifetime("max-age=0", None, None) == 0.0


class TestIsFresh:
    def test_fresh_within_window(self):
        now = time.time()
        assert is_fresh(now + 60, now=now) is True

    def test_expired(self):
        now = time.time()
        assert is_fresh(now - 1, now=now) is False

    def test_no_expiry_never_fresh(self):
        # a copy with no explicit freshness info must always be revalidated
        assert is_fresh(None, now=time.time()) is False

    def test_expiry_exactly_now_is_stale(self):
        now = time.time()
        assert is_fresh(now, now=now) is False


class TestCacheableRequest:
    def test_get_ok(self):
        assert is_cacheable_request("GET", False, "https")

    def test_post_rejected(self):
        assert not is_cacheable_request("POST", False, "https")

    def test_range_bypassed(self):
        assert not is_cacheable_request("GET", True, "https")

    def test_other_schemes_bypassed(self):
        assert not is_cacheable_request("GET", False, "ftp")


class TestCacheableResponse:
    def test_media_200(self):
        assert is_cacheable_response(
            200, "image/png", "max-age=3600", MEDIA, 1000, 10_000
        )

    def test_html_rejected(self):
        assert not is_cacheable_response(
            200, "text/html", None, MEDIA, 1000, 10_000
        )

    def test_no_store_rejected(self):
        assert not is_cacheable_response(
            200, "image/png", "max-age=3600, no-store", MEDIA, 1000, 10_000
        )

    def test_304_not_stored(self):
        assert not is_cacheable_response(
            304, "image/png", None, MEDIA, 0, 10_000
        )

    def test_size_cap(self):
        assert not is_cacheable_response(
            200, "video/mp4", None, MEDIA, 20_000, 10_000
        )

    def test_no_cache_is_storable(self):
        # no-cache = store but always revalidate, unlike no-store
        assert is_cacheable_response(
            200, "image/png", "no-cache", MEDIA, 1000, 10_000
        )

    def test_charset_suffix_counts_as_media(self):
        assert is_cacheable_response(
            200, "image/svg+xml; charset=utf-8", None, MEDIA, 100, 10_000
        )


class TestMustAlwaysRevalidate:
    def test_no_cache_forces_revalidation(self):
        assert must_always_revalidate("no-cache") is True

    def test_max_age_does_not(self):
        assert must_always_revalidate("max-age=600") is False

    def test_absent(self):
        assert must_always_revalidate(None) is False
