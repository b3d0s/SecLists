"""Facebook Pages and Instagram professional accounts, both through one Facebook login."""

import json
import time
from datetime import date, datetime, timedelta, timezone

from .. import config, http
from ..errors import SocialError
from ..media import Media, blocks, parse
from .base import Json, Platform, attempt, epoch, expiry, only, wait_for, windows


def version() -> str:
    return config.get("META_API_VERSION", "v27.0")


def graph(path: str) -> str:
    return f"https://graph.facebook.com/{version()}/{path}"


def page_info(data: Json) -> str | None:
    paging = data.get("paging", {})
    return paging.get("cursors", {}).get("after") if paging.get("next") else None


def insights(platform: Platform, url: str, metrics: str, **params: str | int) -> Json:
    """Ask for each metric on its own: one invalid metric fails a combined request."""
    def one(metric: str) -> object:
        data = platform.api("GET", url, params={"metric": metric, **params}).get("data", [])
        return [{k: item[k] for k in ("period", "values", "total_value") if k in item} for item in data]
    return {metric: attempt(lambda: one(metric)) for metric in metrics.split(",")}


class Facebook(Platform):
    name, label = "facebook", "Facebook Pages"
    supports = dict(publish=True, native_schedule=True, edit_posts=True, delete_posts=True, edit_profile=True,
                    comments=True, hide_comments=True, analytics=True)
    notes = "Only Pages are supported, not personal profiles or groups."

    def profile(self) -> Json:
        return self.api("GET", graph(self.id), params={
            "fields": "id,name,username,about,description,website,phone,emails,category,link,followers_count,fan_count"})

    def update_profile(self, fields: Json) -> Json:
        only(fields, {"about", "description", "website", "phone", "emails", "avatar"}, self.label)
        fields = dict(fields)
        avatar = fields.pop("avatar", None)
        if fields:
            if "emails" in fields:
                fields["emails"] = json.dumps(fields["emails"])
            self.api("POST", graph(self.id), data=fields)
        if avatar:
            photo = self._photo(parse(avatar), {"published": "false"})
            self.api("POST", graph(f"{self.id}/picture"), data={"photo": photo["id"]})
        return self.profile()

    def _photo(self, item: Media, data: Json) -> Json:
        with item.file() as path, path.open("rb") as handle:
            return self.api("POST", graph(f"{self.id}/photos"), data=data,
                            files={"source": (path.name, handle, item.mime)})

    def native_schedule(self, when: datetime, media: list[Media], options: Json) -> Json | None:
        ahead = when - datetime.now(timezone.utc)
        # Facebook holds posts from 10 minutes to 30 days ahead (kept a little inside); stories cannot be held.
        if options.get("type") == "story" or not timedelta(minutes=15) < ahead < timedelta(days=29):
            return None
        return {"publish_at": when.isoformat()}

    def publish(self, text: str, media: list[Media], options: Json) -> Json:
        kind = options.get("type", "post")
        timing: Json = {}
        if options.get("publish_at"):
            timing = {"published": "false",
                      "scheduled_publish_time": int(datetime.fromisoformat(options["publish_at"]).timestamp())}
        if kind == "story":
            return self._story(media)
        if any(item.kind == "video" for item in media):
            if len(media) != 1:
                raise SocialError("A Facebook post takes one video, or several images, not a mix.")
            if kind == "reel":
                return self._reel(text, media[0], options, timing)
            with media[0].file() as path, path.open("rb") as handle:
                data = self.api("POST", graph(f"{self.id}/videos"), files={"source": (path.name, handle, media[0].mime)},
                                data={"description": text, "title": options.get("title", ""), **timing})
            post_id = data["id"]
        elif len(media) == 1:
            data = self._photo(media[0], {"message": text, **timing})
            post_id = data.get("post_id") or data["id"]
        else:
            if not text and not media and not options.get("link"):
                raise SocialError("The post is empty.")
            temporary = {"published": "false", **({"temporary": "true"} if timing else {})}
            photos = [self._photo(item, temporary)["id"] for item in media]
            body = {"message": text, **timing}
            if options.get("link"):
                body["link"] = options["link"]
            for index, photo in enumerate(photos):
                body[f"attached_media[{index}]"] = json.dumps({"media_fbid": photo})
            post_id = self.api("POST", graph(f"{self.id}/feed"), data=body)["id"]
        result = {"id": post_id, "url": f"https://www.facebook.com/{post_id}"}
        return result | ({"scheduled_for": options["publish_at"]} if timing else {})

    def _upload_hosted(self, edge: str, item: Media) -> str:
        start = self.api("POST", graph(f"{self.id}/{edge}"), data={"upload_phase": "start"})
        with item.file() as path:
            size = str(path.stat().st_size)
            self.api("POST", start["upload_url"], content=blocks(path), headers={
                "Authorization": f"OAuth {self.token()}", "offset": "0", "file_size": size, "Content-Length": size})
        return start["video_id"]

    def _reel(self, text: str, item: Media, options: Json, timing: Json) -> Json:
        video_id = self._upload_hosted("video_reels", item)
        body = {"upload_phase": "finish", "video_id": video_id, "description": text, "title": options.get("title", ""),
                "video_state": "SCHEDULED" if timing else "PUBLISHED"}
        if timing:
            body["scheduled_publish_time"] = timing["scheduled_publish_time"]
        self.api("POST", graph(f"{self.id}/video_reels"), data=body)
        return {"id": video_id, "url": f"https://www.facebook.com/reel/{video_id}", "note": "Facebook is processing it."}

    def _story(self, media: list[Media]) -> Json:
        if len(media) != 1:
            raise SocialError("A Facebook story needs exactly one image or video.")
        if media[0].kind == "image":
            photo = self._photo(media[0], {"published": "false"})
            data = self.api("POST", graph(f"{self.id}/photo_stories"), data={"photo_id": photo["id"]})
        else:
            video_id = self._upload_hosted("video_stories", media[0])
            data = self.api("POST", graph(f"{self.id}/video_stories"),
                            data={"upload_phase": "finish", "video_id": video_id})
        return {"id": data.get("post_id"), "type": "story"}

    def posts(self, limit: int, cursor: str | None) -> Json:
        params = {"limit": min(limit, 100), "fields": "id,message,created_time,permalink_url,is_published,shares,"
                  "comments.summary(true).limit(0),reactions.summary(true).limit(0)"}
        if cursor:
            params["after"] = cursor
        data = self.api("GET", graph(f"{self.id}/posts"), params=params)
        return {"posts": data.get("data", []), "next_cursor": page_info(data)}

    def update_post(self, post_id: str, fields: Json) -> Json:
        only(fields, {"text"}, self.label)
        return self.api("POST", graph(post_id), data={"message": fields["text"]})

    def delete_post(self, post_id: str) -> Json:
        self.api("DELETE", graph(post_id))
        return {"deleted": post_id}

    def comments(self, post_id: str, limit: int, cursor: str | None) -> Json:
        params = {"limit": min(limit, 100), "filter": "stream", "order": "reverse_chronological",
                  "fields": "id,message,from,created_time,like_count,is_hidden,parent{id}"}
        if cursor:
            params["after"] = cursor
        data = self.api("GET", graph(f"{post_id}/comments"), params=params)
        return {"comments": data.get("data", []), "next_cursor": page_info(data)}

    def reply(self, post_id: str, comment_id: str | None, text: str) -> Json:
        return self.api("POST", graph(f"{comment_id or post_id}/comments"), data={"message": text})

    def hide_comment(self, comment_id: str, hidden: bool) -> Json:
        return self.api("POST", graph(comment_id), data={"is_hidden": str(hidden).lower()})

    delete_comment = delete_post

    def analytics(self, start: date, end: date) -> Json:
        return {
            "page": self.api("GET", graph(self.id), params={"fields": "name,followers_count,fan_count"}),
            "insights": [{"from": str(a), "to": str(b), "metrics": insights(
                self, graph(f"{self.id}/insights"),
                "page_media_view,page_total_media_view_unique,page_post_engagements,page_views_total,"
                "page_daily_follows_unique,page_daily_unfollows_unique,page_video_views",
                period="day", since=epoch(a), until=epoch(b + timedelta(days=1)))} for a, b in windows(start, end, 90)],
        }

    def post_analytics(self, post_id: str) -> Json:
        return {"insights": insights(self, graph(f"{post_id}/insights"),
                                     "post_media_view,post_total_media_view_unique,post_clicks,"
                                     "post_reactions_by_type_total,post_video_views,post_video_avg_time_watched"),
                "counts": attempt(lambda: self.api("GET", graph(post_id), params={
                    "fields": "shares,comments.summary(true).limit(0),reactions.summary(true).limit(0)"}))}


class Instagram(Platform):
    name, label = "instagram", "Instagram"
    supports = dict(publish=True, native_schedule=False, edit_posts=False, delete_posts=True, edit_profile=False,
                    comments=True, hide_comments=True, analytics=True)
    notes = "Bio, name, photo and captions of published posts can only be edited in the Instagram app."
    refresh_margin = 10 * 86400

    def refresh(self, account: Json) -> Json:
        if account["token"]["expires_at"] < time.time():
            raise SocialError("The Instagram login expired. Run: social-mcp connect meta")
        return long_lived(account["token"]["access_token"])

    def profile(self) -> Json:
        return self.api("GET", graph(self.id), params={
            "fields": "id,username,name,biography,website,followers_count,follows_count,media_count,profile_picture_url"})

    def publish(self, text: str, media: list[Media], options: Json) -> Json:
        if not media:
            raise SocialError("Instagram needs at least one image or video.")
        kind = options.get("type") or ("reel" if media[0].kind == "video" and len(media) == 1 else "post")
        shared: Json = {}
        if options.get("ai_generated"):
            shared["is_ai_generated"] = "true"
        if kind == "story":
            if len(media) != 1:
                raise SocialError("An Instagram story needs exactly one image or video.")
            container = self._container(media[0], {"media_type": "STORIES", **shared})
        elif len(media) == 1:
            body = {"caption": text, **shared}
            if options.get("collaborators"):
                body["collaborators"] = json.dumps(options["collaborators"])
            if media[0].kind == "video":
                body |= {"media_type": "REELS", "share_to_feed": str(options.get("share_to_feed", True)).lower()}
                if options.get("thumbnail"):
                    body["cover_url"] = self._public_url(parse(options["thumbnail"]))
                if options.get("cover_ms") is not None:
                    body["thumb_offset"] = options["cover_ms"]
            container = self._container(media[0], body)
        else:
            children = [self._container(item, {"is_carousel_item": "true",
                                               **({"media_type": "VIDEO"} if item.kind == "video" else {})})
                        for item in media]
            container = self.api("POST", graph(f"{self.id}/media"), data={
                "media_type": "CAROUSEL", "caption": text, "children": ",".join(children), **shared})["id"]
            self._ready(container)
        post_id = self.api("POST", graph(f"{self.id}/media_publish"), data={"creation_id": container})["id"]
        # The post is live by now; failing to read its link must not report a failure.
        try:
            link = self.api("GET", graph(post_id), params={"fields": "permalink"}).get("permalink")
        except SocialError:
            link = None
        return {"id": post_id, "url": link, "type": kind}

    def _container(self, item: Media, body: Json) -> str:
        if item.kind == "image":
            body = {**body, "image_url": self._public_url(item)}
        elif item.is_url:
            body = {**body, "video_url": item.source}
        else:
            body = {**body, "upload_type": "resumable"}
        container = self.api("POST", graph(f"{self.id}/media"), data=body)["id"]
        if "upload_type" in body:
            with item.file() as path:
                size = str(path.stat().st_size)
                self.api("POST", f"https://rupload.facebook.com/ig-api-upload/{version()}/{container}",
                         content=blocks(path), headers={"Authorization": f"OAuth {self.token()}", "offset": "0",
                                                        "file_size": size, "Content-Length": size})
        self._ready(container)
        return container

    def _ready(self, container: str) -> None:
        def check() -> bool:
            data = self.api("GET", graph(container), params={"fields": "status_code,status"})
            if data.get("status_code") in ("ERROR", "EXPIRED"):
                raise SocialError(f"Instagram could not process the media: {data.get('status')}")
            return data.get("status_code") == "FINISHED"
        wait_for(check, "Instagram to process the media")

    def _public_url(self, item: Media) -> str:
        """Instagram fetches images by URL. A local image is hosted as an unpublished photo of the linked Page."""
        if item.is_url:
            return item.source
        extra = self.account["extra"]
        headers = {"Authorization": f"Bearer {extra['page_token']}"}
        with item.file() as path, path.open("rb") as handle:
            photo = http.json_request("POST", graph(f"{extra['page_id']}/photos"), headers=headers,
                                      data={"published": "false"}, files={"source": (path.name, handle, item.mime)})
        images = http.json_request("GET", graph(photo["id"]), headers=headers, params={"fields": "images"})["images"]
        return max(images, key=lambda image: image["width"])["source"]

    def posts(self, limit: int, cursor: str | None) -> Json:
        params = {"limit": min(limit, 100), "fields": "id,caption,media_type,media_product_type,permalink,timestamp,"
                  "like_count,comments_count,is_comment_enabled"}
        if cursor:
            params["after"] = cursor
        data = self.api("GET", graph(f"{self.id}/media"), params=params)
        return {"posts": data.get("data", []), "next_cursor": page_info(data)}

    def update_post(self, post_id: str, fields: Json) -> Json:
        if set(fields) != {"comments_enabled"}:
            raise SocialError("Instagram's API can only change comments_enabled on a published post, not its caption.")
        return self.api("POST", graph(post_id), data={"comment_enabled": str(bool(fields["comments_enabled"])).lower()})

    def delete_post(self, post_id: str) -> Json:
        self.api("DELETE", graph(post_id))
        return {"deleted": post_id}

    delete_comment = delete_post

    def comments(self, post_id: str, limit: int, cursor: str | None) -> Json:
        params = {"limit": min(limit, 50), "fields": "id,text,username,timestamp,like_count,hidden,"
                  "replies{id,text,username,timestamp,hidden}"}
        if cursor:
            params["after"] = cursor
        data = self.api("GET", graph(f"{post_id}/comments"), params=params)
        return {"comments": data.get("data", []), "next_cursor": page_info(data)}

    def reply(self, post_id: str, comment_id: str | None, text: str) -> Json:
        path = f"{comment_id}/replies" if comment_id else f"{post_id}/comments"
        return self.api("POST", graph(path), data={"message": text})

    def hide_comment(self, comment_id: str, hidden: bool) -> Json:
        return self.api("POST", graph(comment_id), data={"hide": str(hidden).lower()})

    def analytics(self, start: date, end: date) -> Json:
        url = graph(f"{self.id}/insights")
        return {
            "account": self.api("GET", graph(self.id), params={"fields": "username,followers_count,follows_count,media_count"}),
            "insights": [{"from": str(a), "to": str(b), "metrics": insights(
                self, url, "views,reach,accounts_engaged,total_interactions,likes,comments,shares,saves,replies,"
                "follows_and_unfollows,profile_links_taps",
                period="day", metric_type="total_value", since=epoch(a), until=epoch(b + timedelta(days=1)))}
                for a, b in windows(start, end, 30)],
            "followers_by": {key: insights(self, url, "follower_demographics", period="lifetime",
                                           metric_type="total_value", breakdown=key)["follower_demographics"]
                             for key in ("country", "city", "age", "gender")},
        }

    def post_analytics(self, post_id: str) -> Json:
        post = self.api("GET", graph(post_id), params={
            "fields": "caption,media_product_type,permalink,timestamp,like_count,comments_count"})
        metrics = "views,reach,likes,comments,shares,saved,total_interactions"
        if post.get("media_product_type") == "REELS":
            metrics += ",ig_reels_avg_watch_time,ig_reels_video_view_total_time"
        elif post.get("media_product_type") == "STORY":
            metrics = "views,reach,shares,replies,total_interactions,follows,profile_visits,navigation"
        else:
            metrics += ",follows,profile_visits"
        return {"post": post, "insights": insights(self, graph(f"{post_id}/insights"), metrics)}


def long_lived(token: str) -> Json:
    data = http.json_request("GET", graph("oauth/access_token"), params={
        "grant_type": "fb_exchange_token", "client_id": config.require("META_APP_ID"),
        "client_secret": config.require("META_APP_SECRET"), "fb_exchange_token": token})
    return {"access_token": data["access_token"], "expires_at": expiry(data)}
