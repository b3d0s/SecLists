from datetime import date, datetime, timezone

from .. import config, http
from ..errors import SocialError
from ..media import Media, blocks, parse
from .base import Json, Platform, attempt, expiry, only

API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
REPORTS = "https://youtubeanalytics.googleapis.com/v2/reports"
STATUS_FIELDS = ("privacyStatus", "publishAt", "license", "embeddable", "publicStatsViewable",
                 "selfDeclaredMadeForKids", "containsSyntheticMedia")


class YouTube(Platform):
    name, label = "youtube", "YouTube"
    supports = dict(publish=True, native_schedule=True, edit_posts=True, delete_posts=True, edit_profile=True,
                    comments=True, hide_comments=True, analytics=True)
    notes = "Channel name, handle and avatar can only be changed in YouTube Studio."

    def refresh(self, account: Json) -> Json:
        data = http.json_request("POST", "https://oauth2.googleapis.com/token", data={
            "client_id": config.require("GOOGLE_CLIENT_ID"), "client_secret": config.require("GOOGLE_CLIENT_SECRET"),
            "refresh_token": account["token"]["refresh_token"], "grant_type": "refresh_token"})
        return {"access_token": data["access_token"], "expires_at": expiry(data)}

    def _channel(self, parts: str) -> Json:
        return self.api("GET", f"{API}/channels", params={"part": parts, "id": self.id})["items"][0]

    def profile(self) -> Json:
        return self._channel("snippet,statistics,brandingSettings,status")

    def update_profile(self, fields: Json) -> Json:
        only(fields, {"description", "keywords", "country", "default_language", "trailer_video_id", "banner"}, self.label)
        # The update replaces the whole part, so start from what is there now.
        branding = self._channel("brandingSettings")["brandingSettings"]
        names = {"default_language": "defaultLanguage", "trailer_video_id": "unsubscribedTrailer"}
        for key, value in fields.items():
            if key == "banner":
                item = parse(value)
                with item.file() as path:
                    banner = self.api("POST", f"{UPLOAD}/channelBanners/insert", params={"uploadType": "media"},
                                      headers={"Content-Type": item.mime}, content=path.read_bytes())
                branding["image"] = {"bannerExternalUrl": banner["url"]}
            else:
                branding.setdefault("channel", {})[names.get(key, key)] = value
        return self.api("PUT", f"{API}/channels", params={"part": "brandingSettings"},
                        json={"id": self.id, "brandingSettings": branding})

    def native_schedule(self, when: datetime, media: list[Media], options: Json) -> Json | None:
        return {"publish_at": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}

    def publish(self, text: str, media: list[Media], options: Json) -> Json:
        if len(media) != 1 or media[0].kind != "video":
            raise SocialError("YouTube needs exactly one video.")
        if not options.get("title"):
            raise SocialError("YouTube needs options.title.")
        snippet = {"title": options["title"], "description": text, "tags": options.get("tags", []),
                   "categoryId": str(options.get("category_id", "22"))}
        if options.get("language"):
            snippet["defaultLanguage"] = snippet["defaultAudioLanguage"] = options["language"]
        status = {"privacyStatus": options.get("privacy", "public"),
                  "selfDeclaredMadeForKids": bool(options.get("made_for_kids", False)),
                  "containsSyntheticMedia": bool(options.get("ai_generated", False))}
        if options.get("publish_at"):
            status |= {"privacyStatus": "private", "publishAt": options["publish_at"]}
        with media[0].file() as path:
            size = path.stat().st_size
            session = http.request(
                "POST", f"{UPLOAD}/videos",
                params={"uploadType": "resumable", "part": "snippet,status",
                        "notifySubscribers": str(bool(options.get("notify_subscribers", True))).lower()},
                headers={**self.headers(), "X-Upload-Content-Type": media[0].mime, "X-Upload-Content-Length": str(size)},
                json={"snippet": snippet, "status": status})
            video = self.api("PUT", session.headers["location"], content=blocks(path),
                             headers={"Content-Type": media[0].mime, "Content-Length": str(size)})
        result = {"id": video["id"], "url": f"https://youtu.be/{video['id']}",
                  "privacy": video.get("status", {}).get("privacyStatus")}
        if options.get("publish_at"):
            result["scheduled_for"] = options["publish_at"]
        if options.get("thumbnail"):
            # The video is already up, so a thumbnail problem must not look like a failed post.
            try:
                self._thumbnail(video["id"], options["thumbnail"])
            except SocialError as exc:
                result["thumbnail_error"] = str(exc)
        return result

    def _thumbnail(self, video_id: str, source: str) -> None:
        item = parse(source)
        with item.file() as path:
            self.api("POST", f"{UPLOAD}/thumbnails/set", params={"videoId": video_id, "uploadType": "media"},
                     headers={"Content-Type": item.mime}, content=path.read_bytes())

    def posts(self, limit: int, cursor: str | None) -> Json:
        uploads = self._channel("contentDetails")["contentDetails"]["relatedPlaylists"]["uploads"]
        params = {"part": "contentDetails", "playlistId": uploads, "maxResults": min(limit, 50)}
        if cursor:
            params["pageToken"] = cursor
        page = self.api("GET", f"{API}/playlistItems", params=params)
        ids = [item["contentDetails"]["videoId"] for item in page.get("items", [])]
        videos = self.api("GET", f"{API}/videos", params={
            "part": "snippet,statistics,status,contentDetails", "id": ",".join(ids)}) if ids else {}
        return {"posts": videos.get("items", []), "next_cursor": page.get("nextPageToken")}

    def update_post(self, post_id: str, fields: Json) -> Json:
        only(fields, {"title", "text", "tags", "category_id", "privacy", "publish_at", "made_for_kids",
                      "ai_generated", "thumbnail"}, self.label)
        found = self.api("GET", f"{API}/videos", params={"part": "snippet,status", "id": post_id}).get("items")
        if not found:
            raise SocialError(f"YouTube video {post_id} was not found.")
        old = found[0]["snippet"]
        snippet = {k: old[k] for k in ("title", "description", "tags", "categoryId", "defaultLanguage",
                                       "defaultAudioLanguage") if k in old}
        status = {k: found[0]["status"][k] for k in STATUS_FIELDS if k in found[0]["status"]}
        for key, target in {"title": "title", "text": "description", "tags": "tags", "category_id": "categoryId"}.items():
            if key in fields:
                snippet[target] = fields[key]
        for key, target in {"privacy": "privacyStatus", "made_for_kids": "selfDeclaredMadeForKids",
                            "ai_generated": "containsSyntheticMedia", "publish_at": "publishAt"}.items():
            if key in fields:
                status[target] = fields[key]
        if "publish_at" in fields:
            status["privacyStatus"] = "private"
        elif "privacy" in fields:
            status.pop("publishAt", None)
        result = {}
        if set(fields) != {"thumbnail"}:
            result = self.api("PUT", f"{API}/videos", params={"part": "snippet,status"},
                              json={"id": post_id, "snippet": snippet, "status": status})
        if "thumbnail" in fields:
            self._thumbnail(post_id, fields["thumbnail"])
        return result or {"updated": post_id}

    def delete_post(self, post_id: str) -> Json:
        self.api("DELETE", f"{API}/videos", params={"id": post_id})
        return {"deleted": post_id}

    def comments(self, post_id: str, limit: int, cursor: str | None) -> Json:
        params = {"part": "snippet,replies", "videoId": post_id, "maxResults": min(limit, 100), "order": "time"}
        if cursor:
            params["pageToken"] = cursor
        page = self.api("GET", f"{API}/commentThreads", params=params)
        return {"comments": page.get("items", []), "next_cursor": page.get("nextPageToken")}

    def reply(self, post_id: str, comment_id: str | None, text: str) -> Json:
        if comment_id:
            return self.api("POST", f"{API}/comments", params={"part": "snippet"},
                            json={"snippet": {"parentId": comment_id, "textOriginal": text}})
        return self.api("POST", f"{API}/commentThreads", params={"part": "snippet"}, json={"snippet": {
            "channelId": self.id, "videoId": post_id, "topLevelComment": {"snippet": {"textOriginal": text}}}})

    def hide_comment(self, comment_id: str, hidden: bool) -> Json:
        self.api("POST", f"{API}/comments/setModerationStatus", params={
            "id": comment_id, "moderationStatus": "heldForReview" if hidden else "published"})
        return {"comment": comment_id, "hidden": hidden}

    def delete_comment(self, comment_id: str) -> Json:
        self.api("DELETE", f"{API}/comments", params={"id": comment_id})
        return {"deleted": comment_id}

    def _report(self, start: date, end: date, metrics: str, **extra: str | int) -> Json:
        data = self.api("GET", REPORTS, params={"ids": "channel==MINE", "startDate": str(start), "endDate": str(end),
                                                "metrics": metrics, **extra})
        names = [column["name"] for column in data.get("columnHeaders", [])]
        return {"rows": [dict(zip(names, row)) for row in data.get("rows") or []]}

    MAIN = ("views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments,shares,"
            "subscribersGained,subscribersLost")

    def analytics(self, start: date, end: date) -> Json:
        def report(metrics: str, **extra: str | int) -> Json:
            return attempt(lambda: self._report(start, end, metrics, **extra))
        return {
            "channel": self._channel("statistics")["statistics"],
            "totals": report(self.MAIN),
            "daily": report("views,estimatedMinutesWatched,subscribersGained", dimensions="day", sort="day"),
            "top_videos": report("views,estimatedMinutesWatched,averageViewPercentage,likes,subscribersGained",
                                 dimensions="video", sort="-views", maxResults=25),
            "traffic_sources": report("views,estimatedMinutesWatched", dimensions="insightTrafficSourceType", sort="-views"),
            "countries": report("views,estimatedMinutesWatched", dimensions="country", sort="-views", maxResults=25),
            "devices": report("views,estimatedMinutesWatched", dimensions="deviceType", sort="-views"),
            "demographics": report("viewerPercentage", dimensions="ageGroup,gender"),
        }

    def post_analytics(self, post_id: str) -> Json:
        start, end, only_video = date(2005, 2, 14), datetime.now(timezone.utc).date(), f"video=={post_id}"
        items = self.api("GET", f"{API}/videos", params={"part": "snippet,statistics", "id": post_id}).get("items")
        if not items:
            raise SocialError(f"YouTube video {post_id} was not found.")
        return {
            "title": items[0]["snippet"]["title"], "statistics": items[0]["statistics"],
            "totals": attempt(lambda: self._report(start, end, self.MAIN, filters=only_video)),
            "traffic_sources": attempt(lambda: self._report(start, end, "views", filters=only_video,
                                                            dimensions="insightTrafficSourceType", sort="-views")),
            "retention": attempt(lambda: self._report(start, end, "audienceWatchRatio", filters=only_video,
                                                      dimensions="elapsedVideoTimeRatio")),
        }
