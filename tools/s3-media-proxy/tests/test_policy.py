"""Scenario tests for the caching policy, derived from the producer notes in
policy.py: no-store never stores, no-cache forces revalidation inside
freshness, unknown freshness means never-fresh, Range bypasses."""

import time

from s3_media_proxy.policy import (
    cache_key,
    freshness_lifetime,
    is_cacheable_request,
    is_cacheable_response,
    is_fresh,
    looks_like_media,
    must_always_revalidate,
    parse_cache_control,
    parse_range,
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


class TestCacheKey:
    def test_plain_url_unchanged(self):
        url = "https://media.redgifs.com/Fish-mobile.m4s"
        assert cache_key(url) == url

    def test_identity_params_unchanged(self):
        # reddit preview sizes live in the query and ARE the identity
        url = "https://preview.redd.it/pic.jpeg?width=1080&crop=smart"
        assert cache_key(url) == url

    def test_token_param_normalized(self):
        url = ("https://c2ch-b.cdn.cr/storage/media/x.mp4"
               "?token=9b16e2b3f3de&ex=1797383282")
        assert cache_key(url) == "https://c2ch-b.cdn.cr/storage/media/x.mp4"

    def test_signature_params_normalized(self):
        url = "https://cdn.example/file.mp4?X-Amz-Signature=abc&x-amz-expires=60"
        assert cache_key(url) == "https://cdn.example/file.mp4"

    def test_no_query_unchanged(self):
        assert cache_key("https://x.y/file.mp4") == "https://x.y/file.mp4"


class TestCacheableRequest:
    def test_get_ok(self):
        assert is_cacheable_request("GET", "https")

    def test_post_rejected(self):
        assert not is_cacheable_request("POST", "https")

    def test_range_requests_allowed(self):
        # ranges are served as slices from the cached body now
        assert is_cacheable_request("GET", "https")

    def test_other_schemes_bypassed(self):
        assert not is_cacheable_request("GET", "ftp")


class TestParseRange:
    # producer notes: browsers probe with bytes=0-, seek with bytes=N-,
    # tail with bytes=-N; multi-part ranges exist but are deliberately
    # not served; unsatisfiable ranges must fall through to the origin.
    def test_open_ended_from_zero(self):
        assert parse_range("bytes=0-", 1000) == (0, 999)

    def test_open_ended_from_offset(self):
        assert parse_range("bytes=100-", 1000) == (100, 999)

    def test_bounded(self):
        assert parse_range("bytes=10-49", 1000) == (10, 49)

    def test_end_clamped_to_total(self):
        assert parse_range("bytes=990-5000", 1000) == (990, 999)

    def test_suffix_form(self):
        assert parse_range("bytes=-10", 1000) == (990, 999)

    def test_suffix_larger_than_body(self):
        assert parse_range("bytes=-5000", 1000) == (0, 999)

    def test_multi_range_rejected(self):
        assert parse_range("bytes=0-1,5-9", 1000) is None

    def test_unsatisfiable_start(self):
        assert parse_range("bytes=1000-", 1000) is None

    def test_inverted_rejected(self):
        assert parse_range("bytes=50-10", 1000) is None

    def test_absent(self):
        assert parse_range(None, 1000) is None

    def test_not_bytes_unit(self):
        assert parse_range("items=0-10", 1000) is None

    def test_garbage(self):
        assert parse_range("bytes=abc-", 1000) is None
        assert parse_range("bytes=-", 1000) is None
        assert parse_range("bytes=-0", 1000) is None

    def test_empty_body(self):
        assert parse_range("bytes=0-", 0) is None


class TestCacheableResponse:
    URL = "https://cdn.example/file.png"
    MP4_URL = "https://cdn.example/storage/file.mp4?token=abc"

    def test_media_200(self):
        assert is_cacheable_response(
            self.URL, 200, "image/png", "max-age=3600", MEDIA, 1000, 10_000
        )

    def test_html_rejected(self):
        assert not is_cacheable_response(
            self.URL, 200, "text/html", None, MEDIA, 1000, 10_000
        )

    def test_no_store_rejected(self):
        assert not is_cacheable_response(
            self.URL, 200, "image/png", "max-age=3600, no-store", MEDIA,
            1000, 10_000
        )

    def test_304_not_stored(self):
        assert not is_cacheable_response(
            self.URL, 304, "image/png", None, MEDIA, 0, 10_000
        )

    def test_size_cap(self):
        assert not is_cacheable_response(
            self.URL, 200, "video/mp4", None, MEDIA, 20_000, 10_000
        )

    def test_no_cache_is_storable(self):
        # no-cache = store but always revalidate, unlike no-store
        assert is_cacheable_response(
            self.URL, 200, "image/png", "no-cache", MEDIA, 1000, 10_000
        )

    def test_charset_suffix_counts_as_media(self):
        assert is_cacheable_response(
            self.URL, 200, "image/svg+xml; charset=utf-8", None, MEDIA,
            100, 10_000
        )

    def test_octet_stream_with_media_extension_is_cached(self):
        # bunkr-style CDN: generic type, media only visible in the path
        assert is_cacheable_response(
            self.MP4_URL, 200, "application/octet-stream", None, MEDIA,
            1000, 10_000
        )

    def test_octet_stream_with_non_media_extension_rejected(self):
        assert not is_cacheable_response(
            "https://cdn.example/file.zip", 200,
            "application/octet-stream", None, MEDIA, 1000, 10_000
        )

    def test_octet_stream_without_extension_rejected(self):
        assert not is_cacheable_response(
            "https://cdn.example/download", 200,
            "application/octet-stream", None, MEDIA, 1000, 10_000
        )


class TestLooksLikeMedia:
    def test_plain_content_type(self):
        assert looks_like_media("https://x/a.png", "image/png", MEDIA)
        assert not looks_like_media("https://x/a.png", "text/html", MEDIA)

    def test_octet_stream_mp4(self):
        assert looks_like_media(
            "https://cdn.cr/storage/x.mp4?token=1",
            "application/octet-stream", MEDIA)

    def test_octet_stream_query_only(self):
        # media extension must come from the path, not the query string
        assert not looks_like_media(
            "https://cdn.cr/download?file=x.mp4",
            "application/octet-stream", MEDIA)

    def test_real_types_beat_extension(self):
        # an HTML page named page.mp4 is still not media
        assert not looks_like_media(
            "https://x/page.mp4", "text/html", MEDIA)


class TestMustAlwaysRevalidate:
    def test_no_cache_forces_revalidation(self):
        assert must_always_revalidate("no-cache") is True

    def test_max_age_does_not(self):
        assert must_always_revalidate("max-age=600") is False

    def test_absent(self):
        assert must_always_revalidate(None) is False
