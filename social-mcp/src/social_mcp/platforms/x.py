import time
from datetime import date, timedelta

from .. import config, http
from ..errors import SocialError
from ..media import Media
from .base import Json, Platform, expiry, wait_for

API = "https://api.x.com/2"
METRICS = "created_at,public_metrics,conversation_id"


def token_request(**fields: str) -> Json:
    client_id, secret = config.require("X_CLIENT_ID"), config.get("X_CLIENT_SECRET")
    extra = {"auth": (client_id, secret)} if secret else {}
    data = http.json_request("POST", f"{API}/oauth2/token", data={"client_id": client_id, **fields}, **extra)
    return {"access_token": data["access_token"], "refresh_token": data["refresh_token"], "expires_at": expiry(data)}


class X(Platform):
    name, label = "x", "X"
    supports = dict(publish=True, native_schedule=False, edit_posts=False, delete_posts=True, edit_profile=False,
                    comments=True, hide_comments=True, analytics=True)
    notes = "X charges for API use."

    def refresh(self, account: Json) -> Json:
        return token_request(grant_type="refresh_token", refresh_token=account["token"]["refresh_token"])

    def profile(self) -> Json:
        return self.api("GET", f"{API}/users/me", params={
            "user.fields": "description,location,url,created_at,public_metrics,profile_image_url,verified"})["data"]

    def publish(self, text: str, media: list[Media], options: Json) -> Json:
        body: Json = {"text": text} if text else {}
        if media:
            body["media"] = {"media_ids": [self._upload(item) for item in media]}
        if options.get("reply_to_id"):
            body["reply"] = {"in_reply_to_tweet_id": options["reply_to_id"]}
        if options.get("quote_id"):
            body["quote_tweet_id"] = options["quote_id"]
        if options.get("reply_settings"):
            body["reply_settings"] = options["reply_settings"]
        if options.get("ai_generated"):
            body["made_with_ai"] = True
        post_id = self.api("POST", f"{API}/tweets", json=body)["data"]["id"]
        return {"id": post_id, "url": f"https://x.com/{self.account['username']}/status/{post_id}"}

    def _upload(self, item: Media) -> str:
        gif = item.mime == "image/gif"
        category = "tweet_video" if item.kind == "video" else "tweet_gif" if gif else "tweet_image"
        with item.file() as path:
            media_id = self.api("POST", f"{API}/media/upload/initialize", json={
                "media_type": item.mime, "total_bytes": path.stat().st_size, "media_category": category})["data"]["id"]
            with path.open("rb") as handle:
                index = 0
                while block := handle.read(4 << 20):
                    self.api("POST", f"{API}/media/upload/{media_id}/append", data={"segment_index": index},
                             files={"media": ("blob", block, "application/octet-stream")})
                    index += 1
        data = self.api("POST", f"{API}/media/upload/{media_id}/finalize")["data"]

        def ready(info: Json | None) -> bool:
            if info and info["state"] == "failed":
                raise SocialError(f"X could not process the media: {info.get('error')}")
            return not info or info["state"] == "succeeded"
        if not ready(data.get("processing_info")):
            time.sleep(2)
            wait_for(lambda: ready(self.api("GET", f"{API}/media/upload", params={
                "command": "STATUS", "media_id": media_id})["data"].get("processing_info")), "X to process the media")
        return media_id

    def _timeline(self, limit: int, cursor: str | None, **extra: str) -> Json:
        params = {"max_results": max(5, min(limit, 100)), "tweet.fields": METRICS, "exclude": "retweets", **extra}
        if cursor:
            params["pagination_token"] = cursor
        return self.api("GET", f"{API}/users/{self.id}/tweets", params=params)

    def posts(self, limit: int, cursor: str | None) -> Json:
        data = self._timeline(limit, cursor)
        return {"posts": data.get("data", []), "next_cursor": data.get("meta", {}).get("next_token")}

    def delete_post(self, post_id: str) -> Json:
        self.api("DELETE", f"{API}/tweets/{post_id}")
        return {"deleted": post_id}

    def comments(self, post_id: str, limit: int, cursor: str | None) -> Json:
        params = {"query": f"conversation_id:{post_id}", "max_results": max(10, min(limit, 100)),
                  "tweet.fields": METRICS + ",author_id,referenced_tweets", "expansions": "author_id"}
        if cursor:
            params["next_token"] = cursor
        data = self.api("GET", f"{API}/tweets/search/recent", params=params)
        return {"comments": data.get("data", []), "users": data.get("includes", {}).get("users", []),
                "next_cursor": data.get("meta", {}).get("next_token"), "note": "X returns replies from the last 7 days only."}

    def reply(self, post_id: str, comment_id: str | None, text: str) -> Json:
        return self.publish(text, [], {"reply_to_id": comment_id or post_id})

    def hide_comment(self, comment_id: str, hidden: bool) -> Json:
        return self.api("PUT", f"{API}/tweets/{comment_id}/hidden", json={"hidden": hidden})

    def analytics(self, start: date, end: date) -> Json:
        # X rejects an end time in the future.
        until = {} if end >= date.today() else {"end_time": f"{end + timedelta(days=1)}T00:00:00Z"}
        posts: list[Json] = []
        cursor = None
        while True:
            page = self._timeline(100, cursor, start_time=f"{start}T00:00:00Z", **until)
            posts += page.get("data", [])
            cursor = page.get("meta", {}).get("next_token")
            if not cursor:
                break
        totals: dict[str, int] = {}
        for post in posts:
            for key, value in post["public_metrics"].items():
                totals[key] = totals.get(key, 0) + value
        return {"account": self.profile()["public_metrics"], "posts": len(posts), "totals_for_those_posts": totals,
                "top_posts": sorted(posts, key=lambda p: p["public_metrics"].get("impression_count", 0), reverse=True)[:10]}

    def post_analytics(self, post_id: str) -> Json:
        # Private metrics exist only for own posts from the last 30 days.
        data = self.api("GET", f"{API}/tweets/{post_id}", params={"tweet.fields": METRICS + ",non_public_metrics"})
        if "data" not in data:
            data = self.api("GET", f"{API}/tweets/{post_id}", params={"tweet.fields": METRICS})
        return data.get("data") or data
