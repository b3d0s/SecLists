from datetime import date

from .. import config, http
from ..errors import SocialError
from ..media import Media, blocks
from .base import Json, Platform, epoch, expiry, wait_for

API = "https://open.tiktokapis.com/v2"
VIDEO_FIELDS = "id,title,video_description,create_time,duration,share_url,view_count,like_count,comment_count,share_count"
MB = 1_000_000


def check(data: Json) -> Json:
    """TikTok can report an error in the body of a 200 response."""
    error = data.get("error", {})
    if isinstance(error, dict) and error.get("code", "ok") != "ok":
        raise SocialError(f"TikTok: {error['code']}: {error.get('message', '')}")
    return data.get("data", {})


def token_request(**fields: str) -> Json:
    data = http.json_request("POST", f"{API}/oauth/token/", data={
        "client_key": config.require("TIKTOK_CLIENT_KEY"), "client_secret": config.require("TIKTOK_CLIENT_SECRET"), **fields})
    if "access_token" not in data:
        raise SocialError(f"TikTok login failed: {data.get('error')}: {data.get('error_description')}")
    return {"access_token": data["access_token"], "refresh_token": data["refresh_token"],
            "expires_at": expiry(data), "open_id": data["open_id"]}


class TikTok(Platform):
    name, label = "tiktok", "TikTok"
    supports = dict(publish=True, native_schedule=False, edit_posts=False, delete_posts=False, edit_profile=False,
                    comments=False, hide_comments=False, analytics=True)
    notes = "Its API covers publishing, listing videos and public counters only."

    def refresh(self, account: Json) -> Json:
        return token_request(grant_type="refresh_token", refresh_token=account["token"]["refresh_token"])

    def profile(self) -> Json:
        return check(self.api("GET", f"{API}/user/info/", params={
            "fields": "open_id,display_name,username,bio_description,profile_deep_link,is_verified,avatar_url,"
                      "follower_count,following_count,likes_count,video_count"}))["user"]

    def publish(self, text: str, media: list[Media], options: Json) -> Json:
        videos = [item for item in media if item.kind == "video"]
        if not media or (videos and len(media) != 1):
            raise SocialError("TikTok needs one video, or one or more images.")
        creator = check(self.api("POST", f"{API}/post/publish/creator_info/query/", json={}))
        privacy = options.get("privacy", "PUBLIC_TO_EVERYONE")
        allowed = creator.get("privacy_level_options", [])
        if privacy not in allowed:
            raise SocialError(f"TikTok does not allow privacy '{privacy}' for this account. Choose options.privacy from: {', '.join(allowed)}")
        info = {"title": text, "privacy_level": privacy, "disable_comment": bool(options.get("disable_comments", False)),
                "brand_content_toggle": bool(options.get("paid_partnership", False)),
                "brand_organic_toggle": bool(options.get("own_brand", False))}
        if videos:
            info |= {"disable_duet": bool(options.get("disable_duet", False)),
                     "disable_stitch": bool(options.get("disable_stitch", False)),
                     "is_aigc": bool(options.get("ai_generated", False))}
            if options.get("cover_ms") is not None:
                info["video_cover_timestamp_ms"] = options["cover_ms"]
            publish_id = self._video(videos[0], info)
        else:
            if any(not item.is_url for item in media):
                raise SocialError("TikTok photo posts need public image URLs on a domain verified in your TikTok app.")
            info |= {"title": options.get("title", ""), "description": text,
                     "auto_add_music": bool(options.get("auto_add_music", True))}
            publish_id = check(self.api("POST", f"{API}/post/publish/content/init/", json={
                "post_info": info, "post_mode": "DIRECT_POST", "media_type": "PHOTO",
                "source_info": {"source": "PULL_FROM_URL", "photo_cover_index": 0,
                                "photo_images": [item.source for item in media]}}))["publish_id"]

        def finished() -> Json | None:
            try:
                data = check(self.api("POST", f"{API}/post/publish/status/fetch/", json={"publish_id": publish_id}))
            except SocialError:
                return None  # the post is already with TikTok; a failed status check says nothing about it
            if data.get("status") == "FAILED":
                raise SocialError(f"TikTok rejected the post: {data.get('fail_reason')}")
            return data if data.get("status") == "PUBLISH_COMPLETE" else None
        done = wait_for(finished, "TikTok to process the post")
        # TikTok's field name is really misspelled. It is empty until moderation ends.
        ids = done.get("publicaly_available_post_id") or []
        return {"publish_id": publish_id, "id": str(ids[0]) if ids else None, "privacy": privacy}

    def _video(self, item: Media, info: Json) -> str:
        with item.file() as path:
            size = path.stat().st_size
            chunk = size if size <= 64 * MB else 50 * MB
            count = max(1, size // chunk)
            data = check(self.api("POST", f"{API}/post/publish/video/init/", json={
                "post_info": info, "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                                                   "chunk_size": chunk, "total_chunk_count": count}}))
            for index in range(count):
                start = index * chunk
                stop = size if index == count - 1 else start + chunk  # the last chunk takes the remainder
                http.request("PUT", data["upload_url"], content=blocks(path, start, stop - start), headers={
                    "Content-Type": item.mime, "Content-Length": str(stop - start),
                    "Content-Range": f"bytes {start}-{stop - 1}/{size}"})
        return data["publish_id"]

    def posts(self, limit: int, cursor: str | None) -> Json:
        body: Json = {"max_count": min(limit, 20)}
        if cursor:
            body["cursor"] = int(cursor)
        data = check(self.api("POST", f"{API}/video/list/", params={"fields": VIDEO_FIELDS}, json=body))
        return {"posts": data.get("videos", []), "next_cursor": str(data["cursor"]) if data.get("has_more") else None}

    def analytics(self, start: date, end: date) -> Json:
        videos: list[Json] = []
        cursor = None
        while True:
            page = self.posts(20, cursor)
            videos += [v for v in page["posts"] if epoch(start) <= v["create_time"] < epoch(end) + 86400]
            cursor = page["next_cursor"]
            if not cursor or (page["posts"] and page["posts"][-1]["create_time"] < epoch(start)):
                break
        keys = ("view_count", "like_count", "comment_count", "share_count")
        return {"account": self.profile(), "videos_published_in_range": videos,
                "totals_for_those_videos": {key: sum(v.get(key) or 0 for v in videos) for key in keys},
                "note": "TikTok's API gives lifetime counters only: no daily history, watch time or demographics."}

    def post_analytics(self, post_id: str) -> Json:
        data = check(self.api("POST", f"{API}/video/query/", params={"fields": VIDEO_FIELDS},
                              json={"filters": {"video_ids": [post_id]}}))
        if not data.get("videos"):
            raise SocialError(f"TikTok video {post_id} was not found on this account.")
        return data["videos"][0]
