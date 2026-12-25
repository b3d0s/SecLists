import time
from datetime import date, timedelta

from .. import http
from ..errors import SocialError
from ..media import Media
from .base import Json, Platform, epoch, expiry, wait_for
from .meta import insights, page_info

API = "https://graph.threads.net/v1.0"


class Threads(Platform):
    name, label = "threads", "Threads"
    supports = dict(publish=True, native_schedule=False, edit_posts=False, delete_posts=True, edit_profile=False,
                    comments=True, hide_comments=True, analytics=True)
    notes = "Media must be given as public URLs."
    refresh_margin = 10 * 86400

    def refresh(self, account: Json) -> Json:
        if account["token"]["expires_at"] < time.time():
            raise SocialError("The Threads login expired. Run: social-mcp connect threads")
        data = http.json_request("GET", "https://graph.threads.net/refresh_access_token", params={
            "grant_type": "th_refresh_token", "access_token": account["token"]["access_token"]})
        return {"access_token": data["access_token"], "expires_at": expiry(data)}

    def profile(self) -> Json:
        return self.api("GET", f"{API}/me", params={
            "fields": "id,username,name,threads_biography,threads_profile_picture_url,is_verified"})

    def publish(self, text: str, media: list[Media], options: Json) -> Json:
        if any(not item.is_url for item in media):
            raise SocialError("Threads fetches media by URL: give a public https link instead of a local file.")
        base: Json = {"text": text} if text else {}
        for key in ("reply_control", "topic_tag", "reply_to_id"):
            if options.get(key):
                base[key] = options[key]
        if len(media) > 1:
            children = [self._container({**self._media(item), "is_carousel_item": "true"}) for item in media]
            body = {**base, "media_type": "CAROUSEL", "children": ",".join(children)}
        elif media:
            body = {**base, **self._media(media[0])}
        else:
            body = {**base, "media_type": "TEXT"}
            if options.get("link"):
                body["link_attachment"] = options["link"]
        container = self._container(body)
        post_id = self.api("POST", f"{API}/{self.id}/threads_publish", data={"creation_id": container})["id"]
        return {"id": post_id}

    @staticmethod
    def _media(item: Media) -> Json:
        return {"media_type": item.kind.upper(), f"{item.kind}_url": item.source}

    def _container(self, body: Json) -> str:
        container = self.api("POST", f"{API}/{self.id}/threads", data=body)["id"]

        def check() -> bool:
            data = self.api("GET", f"{API}/{container}", params={"fields": "status,error_message"})
            if data.get("status") in ("ERROR", "EXPIRED"):
                raise SocialError(f"Threads could not process the post: {data.get('error_message')}")
            return data.get("status") == "FINISHED"
        wait_for(check, "Threads to process the media")
        return container

    def posts(self, limit: int, cursor: str | None) -> Json:
        params = {"limit": min(limit, 100), "fields": "id,text,media_type,permalink,timestamp,is_quote_post"}
        if cursor:
            params["after"] = cursor
        data = self.api("GET", f"{API}/{self.id}/threads", params=params)
        return {"posts": data.get("data", []), "next_cursor": page_info(data)}

    def delete_post(self, post_id: str) -> Json:
        self.api("DELETE", f"{API}/{post_id}")
        return {"deleted": post_id}

    def comments(self, post_id: str, limit: int, cursor: str | None) -> Json:
        params = {"limit": min(limit, 100), "fields": "id,text,username,timestamp,permalink,hide_status,replied_to"}
        if cursor:
            params["after"] = cursor
        data = self.api("GET", f"{API}/{post_id}/conversation", params=params)
        return {"comments": data.get("data", []), "next_cursor": page_info(data)}

    def reply(self, post_id: str, comment_id: str | None, text: str) -> Json:
        return self.publish(text, [], {"reply_to_id": comment_id or post_id})

    def hide_comment(self, comment_id: str, hidden: bool) -> Json:
        return self.api("POST", f"{API}/{comment_id}/manage_reply", data={"hide": str(hidden).lower()})

    def analytics(self, start: date, end: date) -> Json:
        url = f"{API}/{self.id}/threads_insights"
        return {**insights(self, url, "views,likes,replies,reposts,quotes,clicks",
                           since=epoch(start), until=epoch(end + timedelta(days=1))),
                **insights(self, url, "followers_count")}

    def post_analytics(self, post_id: str) -> Json:
        return insights(self, f"{API}/{post_id}/insights", "views,likes,replies,reposts,quotes,shares")
