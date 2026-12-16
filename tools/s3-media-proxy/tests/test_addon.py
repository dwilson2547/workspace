"""The addon's decisions, against a store that fails in chosen ways. The same
paths with a real S3 and real responses are in test_e2e.py."""

import asyncio
import threading

import pytest
from mitmproxy.test import taddons, tflow

from s3_media_proxy.addon import MediaCacheAddon
from s3_media_proxy.config import Config
from s3_media_proxy.store import StoreUnavailable

URL = "http://site/a.png"


class FakeStore:
    def __init__(self, meta=None):
        self.meta = meta

    def get_meta(self, key):
        return self.meta

    def get_body(self, key):
        raise StoreUnavailable("went away")

    def ensure_bucket(self):
        raise StoreUnavailable("still away")


def run(scenario, store=None, **config):
    async def main():
        with taddons.context():
            addon = MediaCacheAddon(store or FakeStore(), Config(**config))
            addon._ok = True
            try:
                await scenario(addon)
            finally:
                for task in addon._tasks:
                    task.cancel()

    asyncio.run(main())


def media_flow(size=1000, url="http://site/v.mp4"):
    flow = tflow.tflow(resp=True)
    flow.request.url = url
    flow.request.headers.clear()
    flow.response.headers.clear()
    flow.response.headers["content-type"] = "video/mp4"
    flow.response.headers["content-length"] = str(size)
    flow.server_conn.peername = ("203.0.113.7", 80)
    return flow


class Untouchable(FakeStore):
    def get_meta(self, key):
        raise AssertionError("looked up in the bucket")


def outcome(url, peer="203.0.113.7", via=None, store=None, **config):
    """What becomes of a media file requested from this address."""
    seen = []

    async def scenario(addon):
        flow = media_flow(url=url)
        flow.server_conn.peername = (peer, 80)
        flow.server_conn.via = via
        response, flow.response = flow.response, None
        await addon.request(flow)
        flow.response = response
        addon.responseheaders(flow)
        seen.append(flow.response.headers["x-s3-media-cache"])
        assert bool(addon._partials) == (seen[0] == "miss")

    run(scenario, store, **config)
    return seen[0]


@pytest.mark.parametrize("host", [
    "192.168.0.84:8040", "192.168.255.1", "localhost:3000", "app.localhost",
    "127.0.0.1", "127.0.1.1:8080", "[::1]:8080"])
def test_local_hosts_are_left_alone(host):
    assert outcome(f"http://{host}/v.mp4", store=Untouchable()) == "bypass"


def test_names_that_lead_to_local_addresses():
    assert outcome("http://nas/v.mp4", "192.168.0.5") == "bypass"
    assert outcome("http://nas/v.mp4", "::ffff:192.168.0.5") == "bypass"
    assert outcome("http://site/v.mp4") == "miss"
    # reached through another proxy on the home network: not a local site
    assert outcome("http://site/v.mp4", "192.168.0.5",
                   via=("http", ("192.168.0.5", 8118))) == "miss"


def test_the_list_can_be_changed():
    local = "http://192.168.0.5/v.mp4"
    assert outcome(local, "192.168.0.5", no_cache_hosts=[]) == "miss"
    assert outcome("http://cdn.site/v.mp4", no_cache_hosts=["site"]) == "bypass"


@pytest.mark.parametrize("setting", [0, -1])
def test_no_concurrency_means_no_seeding(setting):
    async def scenario(addon):
        assert not addon.seeding

    run(scenario, seed_concurrency=setting)


def test_big_reads_do_not_hold_up_lookups():
    """Dozens of big files requested at once must not make S3 look down."""
    async def scenario(addon):
        release = threading.Event()
        reads = [asyncio.ensure_future(
            addon._read_body(lambda: release.wait(10) and b"", 50_000_000))
            for _ in range(40)]
        await asyncio.sleep(0.1)
        try:
            assert await addon._lookup(addon.store.get_meta, "k") is None
        finally:
            release.set()
            await asyncio.gather(*reads)

    run(scenario, s3_timeout=0.2)


def test_files_waiting_for_upload_count_as_disk_space():
    async def scenario(addon):
        started, release = threading.Event(), threading.Event()
        addon._upload = lambda partial: (started.set(), release.wait(10), 0)[2]

        async def save(name):
            flow = media_flow(url=f"http://site/{name}.mp4")
            await addon.request(flow)
            addon.responseheaders(flow)
            kept = callable(flow.response.stream)
            if kept:
                flow.response.stream(b"x" * 1000)
                await addon.response(flow)
            return kept

        try:
            assert [await save(n) for n in "abc"] == [True, True, False]
        finally:
            release.set()
        while addon._storing:
            await asyncio.sleep(0.01)
        assert await save("d")

    run(scenario, spool_max_bytes=2500)


def test_a_copy_is_in_hand_before_asking_whether_it_is_current():
    """If the body cannot be read, the browser's own question goes to the
    origin unchanged: a 304 then refers to a copy that exists."""
    async def scenario(addon):
        flow = media_flow(url=URL)
        flow.request.headers["if-none-match"] = '"browsers"'
        await addon.request(flow)
        assert flow.request.headers["if-none-match"] == '"browsers"'
        assert addon._action(flow) is None and not addon._ok

    run(scenario, FakeStore({"etag": '"ours"', "size": 3, "headers": {}}))
