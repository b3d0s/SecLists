import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from social_mcp import http, jobs, media, oauth, platforms, server, store
from social_mcp.errors import NotSupported, SocialError
from social_mcp.platforms.bluesky import facets
from social_mcp.platforms.linkedin import escape


def form(request):
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def publish(*accounts, **kwargs):
    return server.publish_post(list(accounts), **kwargs)["results"]


# --- networks ---

def test_youtube_upload_and_schedule(api, connect, video):
    api.on("POST", "upload/youtube/v3/videos", headers={"location": "https://upload.test/session"})
    api.on("PUT", "upload.test/session", {"id": "V1", "status": {"privacyStatus": "private"}})
    name = connect("youtube")
    when = datetime.now(timezone.utc) + timedelta(days=60)
    out = server.schedule_post([name], when.isoformat(), text="desc", media=[video],
                               options={"title": "T", "ai_generated": True})
    assert out["local_queue"] == []
    assert out["held_by_network"][0]["result"]["url"] == "https://youtu.be/V1"
    body = json.loads(api.calls[0].content)
    assert body["status"]["privacyStatus"] == "private" and body["status"]["publishAt"].endswith("Z")
    assert body["status"]["containsSyntheticMedia"] is True
    upload = api.sent("PUT", "session")[0]
    assert upload.content == b"v" * 1000 and upload.headers["content-length"] == "1000"
    assert "transfer-encoding" not in upload.headers


def test_youtube_edit_keeps_other_fields(api, connect):
    api.on("GET", "/videos", {"items": [{"snippet": {"title": "Old", "description": "D", "tags": ["a"], "categoryId": "28"},
                                         "status": {"privacyStatus": "public", "uploadStatus": "processed"}}]})
    api.on("PUT", "/videos", {"id": "V"})
    server.update_post(connect("youtube"), "V", {"title": "New"})
    body = json.loads(api.sent("PUT", "/videos")[0].content)
    assert body["snippet"] == {"title": "New", "description": "D", "tags": ["a"], "categoryId": "28"}
    assert body["status"] == {"privacyStatus": "public"}


def test_instagram_local_reel(api, connect, video):
    states = iter(["IN_PROGRESS", "FINISHED"])
    api.on("POST", "/media_publish", {"id": "P"})
    api.on("POST", "rupload.facebook.com/ig-api-upload/", {"success": True})
    api.on("POST", "/77/media", {"id": "C"})
    api.on("GET", "/C?", lambda r: {"status_code": next(states)})
    api.on("GET", "/P?", {"permalink": "https://instagram.test/p"})
    out = publish(connect("instagram", id="77"), text="hi", media=[video])
    assert out[0]["result"] == {"id": "P", "url": "https://instagram.test/p", "type": "reel"}
    created = form(api.sent("POST", "/77/media")[0])
    assert created["media_type"] == "REELS" and created["upload_type"] == "resumable"
    upload = api.sent("POST", "rupload")[0]
    assert upload.headers["authorization"] == "OAuth T" and upload.headers["file_size"] == "1000"


def test_instagram_local_image_is_hosted_by_the_page(api, connect, image):
    api.on("POST", "/media_publish", {"id": "P"})
    api.on("POST", "/PAGE/photos", {"id": "PH"})
    api.on("GET", "/PH?", {"images": [{"width": 1, "source": "small"}, {"width": 9, "source": "https://cdn/big"}]})
    api.on("POST", "/77/media", {"id": "C"})
    api.on("GET", "/C?", {"status_code": "FINISHED"})
    api.on("GET", "/P?", {"permalink": "u"})
    out = publish(connect("instagram", id="77", page_id="PAGE", page_token="PT"), media=[image])
    assert out[0]["status"] == "done"
    assert form(api.sent("POST", "/77/media")[0])["image_url"] == "https://cdn/big"
    assert api.sent("POST", "/PAGE/photos")[0].headers["authorization"] == "Bearer PT"


def test_facebook_carousel_and_native_schedule(api, connect, image):
    api.on("POST", "/photos", {"id": "PH"})
    api.on("POST", "/feed", {"id": "POST"})
    name = connect("facebook")
    soon = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    out = server.schedule_post([name], soon, text="t", media=[image, image])
    assert out["held_by_network"][0]["status"] == "done"
    body = form(api.sent("POST", "/feed")[0])
    assert body["published"] == "false" and int(body["scheduled_publish_time"]) > time.time()
    assert json.loads(body["attached_media[1]"]) == {"media_fbid": "PH"}
    far = (datetime.now(timezone.utc) + timedelta(days=90)).isoformat()
    assert len(server.schedule_post([name], far, text="t")["local_queue"]) == 1


def test_tiktok_chunks_and_privacy(api, connect, tmp_path):
    big = tmp_path / "big.mp4"
    with big.open("wb") as handle:
        handle.truncate(120_000_005)
    api.on("POST", "creator_info", {"data": {"privacy_level_options": ["SELF_ONLY"]}, "error": {"code": "ok"}})
    api.on("POST", "video/init", {"data": {"publish_id": "PID", "upload_url": "https://up.test/x"}, "error": {"code": "ok"}})
    api.on("PUT", "up.test", status=201)
    api.on("POST", "status/fetch", {"data": {"status": "PUBLISH_COMPLETE"}, "error": {"code": "ok"}})
    name = connect("tiktok")
    assert "SELF_ONLY" in publish(name, media=[str(big)])[0]["result"]["error"]
    out = publish(name, media=[str(big)], options={"privacy": "SELF_ONLY"})
    assert out[0]["status"] == "done"
    source = json.loads(api.sent("POST", "video/init")[0].content)["source_info"]
    assert (source["chunk_size"], source["total_chunk_count"]) == (50_000_000, 2)
    assert [c.headers["content-range"] for c in api.sent("PUT", "up.test")] == [
        "bytes 0-49999999/120000005", "bytes 50000000-120000004/120000005"]


def test_tiktok_error_inside_ok_response(api, connect):
    api.on("GET", "user/info", {"error": {"code": "scope_not_authorized", "message": "no"}})
    with pytest.raises(SocialError, match="scope_not_authorized"):
        server.get_profile(connect("tiktok"))


def test_x_video_upload(api, connect, video):
    api.on("POST", "upload/initialize", {"data": {"id": "M"}})
    api.on("POST", "/M/append")
    api.on("POST", "/M/finalize", {"data": {"id": "M", "processing_info": {"state": "pending"}}})
    api.on("GET", "media/upload", {"data": {"processing_info": {"state": "succeeded"}}})
    api.on("POST", "/2/tweets", {"data": {"id": "9"}})
    out = publish(connect("x"), text="hi", media=[video])
    assert out[0]["result"]["url"] == "https://x.com/me/status/9"
    assert json.loads(api.sent("POST", "/2/tweets")[0].content)["media"] == {"media_ids": ["M"]}


def test_linkedin_post(api, connect):
    api.on("POST", "/rest/posts", status=201, headers={"x-restli-id": "urn:li:share:5"})
    out = publish(connect("linkedin", id="urn:li:person:1"), text="a (b) #tag")
    assert out[0]["result"]["id"] == "urn:li:share:5"
    assert json.loads(api.calls[0].content)["commentary"] == r"a \(b\) #tag"
    assert api.calls[0].headers["linkedin-version"]
    assert escape("a_b") == r"a\_b"


def test_linkedin_urls_stay_encoded(api, connect):
    api.on("GET", "/rest/", {"elements": []})
    server.account_analytics([connect("linkedin", id="urn:li:organization:1", username="org")])
    url = str(api.calls[0].url)
    assert "organizationalEntity=urn%3Ali%3Aorganization%3A1&timeIntervals=(timeRange:(start:" in url


def test_threads_text(api, connect):
    api.on("POST", "/threads_publish", {"id": "P"})
    api.on("POST", "/1/threads", {"id": "C"})
    api.on("GET", "/C", {"status": "FINISHED"})
    assert publish(connect("threads"), text="hi")[0]["result"] == {"id": "P"}


def test_bluesky_facets_are_byte_offsets():
    text = "שלום https://a.co/x. #חדשות"
    raw = text.encode()
    found = [raw[f["index"]["byteStart"]:f["index"]["byteEnd"]].decode() for f in facets(text)]
    assert found == ["https://a.co/x", "#חדשות"]


def test_bluesky_profile_update_keeps_other_fields(api, connect):
    api.on("GET", "getRecord", {"cid": "c1", "value": {"displayName": "Old", "avatar": {"x": 1}}})
    api.on("POST", "putRecord")
    server.update_profile(connect("bluesky", service="https://bsky.test"), {"description": "new"})
    body = json.loads(api.sent("POST", "putRecord")[0].content)
    assert body["record"] == {"displayName": "Old", "avatar": {"x": 1}, "description": "new"}
    assert body["swapRecord"] == "c1"


def test_insights_keep_good_metrics_when_one_fails(api, connect):
    api.on("GET", "metric=reach", {"error": "bad"}, status=400)
    api.on("GET", "/insights", {"data": [{"period": "day", "total_value": {"value": 3}}]})
    api.on("GET", "graph.facebook.com", {"username": "me"})
    metrics = server.account_analytics([connect("instagram")], days=45)["accounts"]["instagram:me"]["insights"]
    assert len(metrics) == 2  # Instagram allows 30 days per request
    assert "unavailable" in metrics[0]["metrics"]["reach"]
    assert metrics[0]["metrics"]["views"][0]["total_value"]["value"] == 3


# --- shared behaviour ---

def test_one_account_failing_does_not_stop_the_other(api, connect):
    api.on("POST", "/2/tweets", {"detail": "nope"}, status=403)
    api.on("POST", "/rest/posts", status=201, headers={"x-restli-id": "L"})
    a, b = connect("x"), connect("linkedin", id="urn:li:person:1")
    out = publish(a, b, text="long", per_account={a: {"text": "short"}})
    assert [r["status"] for r in out] == ["failed", "done"]
    assert json.loads(api.sent("POST", "/2/tweets")[0].content)["text"] == "short"


def test_lost_answer_is_unknown_and_not_repeated(connect, monkeypatch):
    calls = []

    def drop(request):
        calls.append(request)
        raise httpx.ReadTimeout("x", request=request)
    name = connect("x")
    monkeypatch.setattr(http, "client", httpx.Client(transport=httpx.MockTransport(drop)))
    assert publish(name, text="hi")[0]["status"] == "unknown"
    assert len(calls) == 1


def test_live_post_is_not_reported_as_failed(api, connect):
    """Once the network has the post, trouble reading its status must not invite a second publish."""
    api.on("POST", "/media_publish", {"id": "P"})
    api.on("POST", "/77/media", {"id": "C"})
    api.on("GET", "/C?", {"status_code": "FINISHED"})
    api.on("GET", "/P?", {"error": "x"}, status=400)
    out = publish(connect("instagram", id="77"), media=["https://cdn.test/a.jpg"])
    assert out[0]["status"] == "done" and out[0]["result"]["id"] == "P"


def test_job_runs_once_with_many_workers(api, connect):
    api.on("POST", "/2/tweets", {"data": {"id": "9"}})
    job = store.add_job(connect("x"), {"text": "t", "media": [], "options": {}}, time.time())
    workers = [threading.Thread(target=jobs.run, args=(job,)) for _ in range(8)]
    [w.start() for w in workers]
    [w.join() for w in workers]
    assert len(api.calls) == 1 and store.get_job(job)["status"] == "done"


def test_scheduler_due_future_and_missed(api, connect):
    api.on("POST", "/2/tweets", {"data": {"id": "9"}})
    name, payload = connect("x"), {"text": "t", "media": [], "options": {}}
    due, future, old = (store.add_job(name, payload, time.time() + s) for s in (-60, 3600, -86400))
    jobs.run_due()
    server._settle([due], 5)
    assert [store.get_job(j)["status"] for j in (due, future, old)] == ["done", "pending", "missed"]
    server.cancel_scheduled(future)
    with pytest.raises(SocialError, match="cancelled, not pending"):
        server.cancel_scheduled(future)


def test_single_use_refresh_token_is_used_once(api, connect, monkeypatch):
    monkeypatch.setenv("X_CLIENT_ID", "id")
    api.on("POST", "oauth2/token", {"access_token": "NEW", "refresh_token": "R2", "expires_in": 7200})
    name = connect("x", token={"access_token": "OLD", "refresh_token": "R1", "expires_at": time.time() - 1})
    clients = [platforms.for_account(name) for _ in range(5)]
    tokens = []
    workers = [threading.Thread(target=lambda c=c: tokens.append(c.token())) for c in clients]
    [w.start() for w in workers]
    [w.join() for w in workers]
    assert tokens == ["NEW"] * 5 and len(api.calls) == 1
    assert store.get_account(name)["token"]["refresh_token"] == "R2"


def test_guards(api, connect, tmp_path):
    name = connect("tiktok")
    with pytest.raises(SocialError, match="confirm=true"):
        server.delete_post(name, "1")
    with pytest.raises(NotSupported):
        server.delete_post(name, "1", confirm=True)
    secret = tmp_path / "id_rsa"
    secret.write_text("key")
    with pytest.raises(SocialError, match="Not recognised"):
        media.parse(str(secret))
    with pytest.raises(SocialError, match="UTC offset"):
        server.schedule_post([name], "2099-01-01T10:00:00")
    assert api.calls == []


def test_account_lookup(connect):
    connect("x"), connect("youtube", username="@Chan"), connect("youtube", id="2", username="@two")
    assert store.get_account("chan")["key"] == "youtube:@Chan"
    assert store.get_account("x")["key"] == "x:me"
    with pytest.raises(SocialError, match="Ambiguous"):
        store.get_account("youtube")


def test_login_rejects_foreign_state():
    assert oauth.read_code("https://localhost/callback?code=abc&state=s#_", "s") == "abc"
    with pytest.raises(SocialError):
        oauth.read_code("https://localhost/callback?code=abc&state=other", "s")


def test_meta_login_finds_page_and_instagram(api, monkeypatch):
    monkeypatch.setenv("META_APP_ID", "a")
    monkeypatch.setenv("META_APP_SECRET", "SECRET")
    api.on("GET", "oauth/access_token", {"access_token": "U", "expires_in": 5184000})
    api.on("GET", "me/accounts", {"data": [{"id": "5", "name": "Page", "access_token": "PT",
                                            "instagram_business_account": {"id": "7", "username": "ig"}}]})
    assert [a["key"] for a in oauth.finish_meta("c", "v")] == ["facebook:Page", "instagram:ig"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_token_file_is_private(connect, tmp_path):
    connect("x")
    assert (tmp_path / "home" / "social.db").stat().st_mode & 0o077 == 0


def test_real_mcp_client_over_stdio(tmp_path):
    """Start the server as a client would, list tools, and see a readable error."""
    script = """
import asyncio, sys, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
    params = StdioServerParameters(command=sys.executable, args=["-m", "social_mcp"], env=dict(os.environ))
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        print(len((await s.list_tools()).tools))
        ok = await s.call_tool("list_accounts", {})
        print(ok.is_error, "youtube" in ok.content[0].text)
        bad = await s.call_tool("get_profile", {"account": "nobody"})
        print(bad.is_error, "Unknown account" in bad.content[0].text)
asyncio.run(main())
"""
    src = str(Path(__file__).parents[1] / "src")
    env = {**os.environ, "SOCIAL_MCP_HOME": str(tmp_path), "PYTHONPATH": src}
    out = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.split() == ["18", "False", "True", "True", "True"], out.stderr
