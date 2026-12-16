"""Scenario tests for the caching policy, derived from the producer notes in
policy.py: no-store never stores, no-cache forces revalidation inside
freshness, unknown freshness means never-fresh. A stored copy may only answer
a request the origin would have answered the same way."""

import time

import pytest

from s3_media_proxy.config import Config
from s3_media_proxy.policy import (
    HostList,
    accept_allows,
    cache_key,
    cors_allows,
    freshness_lifetime,
    is_cacheable_request,
    is_cacheable_response,
    is_fresh,
    looks_like_media,
    must_always_revalidate,
    parse_cache_control,
    parse_content_range,
    parse_range,
    replayable_headers,
    variant_key,
    variant_keys,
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
        url = "https://media.example/clip-mobile.m4s"
        assert cache_key(url) == url

    def test_identity_params_unchanged(self):
        # preview sizes live in the query and ARE the identity
        url = "https://img.example/pic.jpeg?width=1080&crop=smart"
        assert cache_key(url) == url

    def test_token_param_normalized(self):
        url = ("https://cdn.example/storage/media/x.mp4"
               "?token=9b16e2b3f3de&ex=1797383282")
        assert cache_key(url) == "https://cdn.example/storage/media/x.mp4"

    def test_signature_params_normalized(self):
        url = "https://cdn.example/file.mp4?X-Amz-Signature=abc&x-amz-expires=60"
        assert cache_key(url) == "https://cdn.example/file.mp4"

    def test_params_that_name_the_file_survive_signing(self):
        # dropping the whole query here served one image for all of them
        a, b = (cache_key(f"https://x.y/media?id={i}&token=t{i}") for i in (1, 2))
        assert a != b
        assert cache_key("https://x.y/a.jpg?ex=1&is=2&hm=3&width=550") == \
            "https://x.y/a.jpg?width=550"
        assert cache_key("https://x.y/blob?versionId=7&X-Amz-Signature=s") == \
            "https://x.y/blob?versionId=7"

    def test_token_that_is_the_file_id_is_kept(self):
        url = "https://x.y/download?token=FILE-ID"
        assert cache_key(url) == url

    def test_kept_params_are_not_re_encoded(self):
        assert cache_key("https://x.y/a.png?b=%20+c&token=t&flag") == \
            "https://x.y/a.png?b=%20+c&flag"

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
        # generic type, media only visible in the path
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
            "https://cdn.example/storage/x.mp4?token=1",
            "application/octet-stream", MEDIA)

    def test_octet_stream_query_only(self):
        # media extension must come from the path, not the query string
        assert not looks_like_media(
            "https://cdn.example/download?file=x.mp4",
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


class TestReplay:
    def test_one_time_headers_are_dropped(self):
        kept = {"Content-Type": "image/png", "ETag": "x", "Vary": "Origin"}
        assert replayable_headers({
            **kept, "Set-Cookie": "s=1", "content-range": "bytes 5-9/10",
            "Age": "900", "Content-Length": "5", "Transfer-Encoding": "chunked",
        }) == kept

    def test_cors(self):
        site = {"Access-Control-Allow-Origin": "https://a"}
        assert cors_allows(site, "https://a") and cors_allows(site, None)
        assert not cors_allows(site, "https://b")
        assert cors_allows({"access-control-allow-origin": "*"}, "https://b")
        # stored by a plain <img>, now wanted by a script
        assert not cors_allows({}, "https://b")

    def test_negotiated_image_formats(self):
        avif = {"content_type": "image/avif", "headers": {"Vary": "Origin, Accept"}}
        assert accept_allows(avif, "image/avif,image/webp,*/*;q=0.8")
        assert not accept_allows(avif, "*/*")
        assert not accept_allows(avif, None)
        # "accept-encoding" is not "accept"; a fixed .avif file suits anyone
        assert accept_allows({**avif, "headers": {"Vary": "accept-encoding"}}, "*/*")
        assert accept_allows({**avif, "headers": {}}, "*/*")
        assert accept_allows({**avif, "content_type": "image/jpeg"}, "image/png")


def test_variant_keys():
    chrome = "image/avif,image/webp,image/apng,*/*;q=0.8"
    assert variant_key("k", chrome) == "k#avif+webp"
    assert variant_key("k", "image/webp,*/*") == "k#webp"
    assert variant_key("k", "*/*") == variant_key("k", None) == "k#plain"
    assert len(set(variant_keys("k"))) == 8
    assert {"k#avif+webp", "k#webp", "k#plain"} < set(variant_keys("k"))


def test_parse_content_range():
    assert parse_content_range("bytes 5-9/10") == (5, 9, 10)
    for bad in (None, "", "bytes 5-9/*", "bytes */10", "bytes 5-10/10", "5-9/10"):
        assert parse_content_range(bad) is None


class TestHostList:
    def test_default(self):
        hosts = HostList(Config().no_cache_hosts)
        for host in ("localhost", "LOCALHOST.", "127.0.0.1", "::1",
                     "192.168.0.1", "::ffff:192.168.0.1"):
            assert host in hosts, host
        for host in ("192.169.0.1", "192.168.0.1.example.com", "8.8.8.8",
                     "notlocalhost", "192.168.example.com", "", None):
            assert host not in hosts, host

    def test_names_cover_subdomains(self):
        for entry in ("example.com", "*.example.com", ".Example.com"):
            hosts = HostList([entry])
            assert "example.com" in hosts and "a.b.example.com" in hosts
            assert "badexample.com" not in hosts

    @pytest.mark.parametrize("entry", ["192.168.*", "192.168.0.0/99", "*", "nas:8080"])
    def test_mistakes_are_reported(self, entry):
        with pytest.raises(ValueError, match="192.168.0.0/16"):
            HostList([entry])

    def test_from_env(self, monkeypatch):
        monkeypatch.setenv("S3MP_ENV_FILE", "/nonexistent")
        monkeypatch.delenv("S3MP_NO_CACHE_HOSTS", raising=False)
        assert Config.from_env().no_cache_hosts == Config().no_cache_hosts
        monkeypatch.setenv("S3MP_NO_CACHE_HOSTS", " nas.lan, 10.0.0.0/8 ")
        assert Config.from_env().no_cache_hosts == ["nas.lan", "10.0.0.0/8"]
        monkeypatch.setenv("S3MP_NO_CACHE_HOSTS", "")
        assert Config.from_env().no_cache_hosts == []
