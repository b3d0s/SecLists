import re
import time
from datetime import date, datetime, timezone

from .. import http
from ..errors import SocialError
from ..media import Media, blocks, parse
from .base import Json, Platform, account, only


def facets(text: str) -> list[Json]:
    """Links and hashtags become clickable only through facets, whose positions are UTF-8 byte offsets."""
    found = []
    for match in re.finditer(r"https?://[^\s<>\"]+|(?<!\w)#(?=\w*[^\W\d])\w+", text):
        value = match[0]
        if value.startswith("#"):
            feature = {"$type": "app.bsky.richtext.facet#tag", "tag": value[1:]}
        else:
            value = value.rstrip(".,;:!?)")
            feature = {"$type": "app.bsky.richtext.facet#link", "uri": value}
        start = len(text[:match.start()].encode())
        found.append({"index": {"byteStart": start, "byteEnd": start + len(value.encode())}, "features": [feature]})
    return found


def login(handle: str, password: str, service: str = "https://bsky.social") -> Json:
    data = http.json_request("POST", f"{service}/xrpc/com.atproto.server.createSession",
                             json={"identifier": handle, "password": password})
    return account("bluesky", data["did"], data["handle"], tokens(data), service=service)


def tokens(data: Json) -> Json:
    return {"access_token": data["accessJwt"], "refresh_token": data["refreshJwt"], "expires_at": time.time() + 3600}


class Bluesky(Platform):
    name, label = "bluesky", "Bluesky"
    supports = dict(publish=True, native_schedule=False, edit_posts=False, delete_posts=True, edit_profile=True,
                    comments=True, hide_comments=False, analytics=True)
    notes = "Bluesky publishes like, repost and reply counts, but no views or demographics."

    def refresh(self, account: Json) -> Json:
        return tokens(http.json_request("POST", f"{account['extra']['service']}/xrpc/com.atproto.server.refreshSession",
                                        headers={"Authorization": f"Bearer {account['token']['refresh_token']}"}))

    def xrpc(self, method: str, name: str, **kwargs) -> Json:
        return self.api(method, f"{self.account['extra']['service']}/xrpc/{name}", **kwargs)

    def profile(self) -> Json:
        return self.xrpc("GET", "app.bsky.actor.getProfile", params={"actor": self.id})

    def _blob(self, item: Media) -> Json:
        with item.file() as path:
            return self.xrpc("POST", "com.atproto.repo.uploadBlob", content=blocks(path), headers={
                "Content-Type": item.mime, "Content-Length": str(path.stat().st_size)})["blob"]

    def update_profile(self, fields: Json) -> Json:
        only(fields, {"name", "description", "avatar", "banner"}, self.label)
        where = {"repo": self.id, "collection": "app.bsky.actor.profile", "rkey": "self"}
        # Replaces the whole record, so read it first; swapRecord fails if it changed meanwhile.
        current = self.xrpc("GET", "com.atproto.repo.getRecord", params=where)
        record = current["value"]
        for key, value in fields.items():
            if key in ("avatar", "banner"):
                record[key] = self._blob(parse(value))
            else:
                record["displayName" if key == "name" else key] = value
        self.xrpc("POST", "com.atproto.repo.putRecord", json={**where, "record": record, "swapRecord": current["cid"]})
        return {"updated": sorted(fields)}

    def publish(self, text: str, media: list[Media], options: Json) -> Json:
        record: Json = {"$type": "app.bsky.feed.post", "text": text,
                        "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
        if marks := facets(text):
            record["facets"] = marks
        if options.get("language"):
            record["langs"] = [options["language"]]
        if any(item.kind == "video" for item in media):
            if len(media) != 1:
                raise SocialError("A Bluesky post takes one video, or several images, not a mix.")
            record["embed"] = {"$type": "app.bsky.embed.video", "video": self._blob(media[0])}
        elif media:
            record["embed"] = {"$type": "app.bsky.embed.images", "images": [
                {"image": self._blob(item), "alt": options.get("alt_text", "")} for item in media]}
        elif options.get("link"):
            record["embed"] = {"$type": "app.bsky.embed.external", "external": {
                "uri": options["link"], "title": options.get("title", options["link"]), "description": ""}}
        if options.get("reply_to_id"):
            found = self.xrpc("GET", "app.bsky.feed.getPosts", params={"uris": options["reply_to_id"]})["posts"]
            if not found:
                raise SocialError("The Bluesky post to reply to was not found.")
            parent = {"uri": found[0]["uri"], "cid": found[0]["cid"]}
            record["reply"] = {"parent": parent, "root": found[0]["record"].get("reply", {}).get("root", parent)}
        data = self.xrpc("POST", "com.atproto.repo.createRecord",
                         json={"repo": self.id, "collection": "app.bsky.feed.post", "record": record})
        return {"id": data["uri"], "url": f"https://bsky.app/profile/{self.id}/post/{data['uri'].rsplit('/', 1)[1]}"}

    def posts(self, limit: int, cursor: str | None) -> Json:
        params = {"actor": self.id, "limit": min(limit, 100), "filter": "posts_no_replies"}
        if cursor:
            params["cursor"] = cursor
        data = self.xrpc("GET", "app.bsky.feed.getAuthorFeed", params=params)
        return {"posts": [item["post"] for item in data["feed"] if "reason" not in item], "next_cursor": data.get("cursor")}

    def delete_post(self, post_id: str) -> Json:
        if not post_id.startswith(f"at://{self.id}/app.bsky.feed.post/"):
            raise SocialError("Only this account's own posts can be deleted; give the full at:// address.")
        self.xrpc("POST", "com.atproto.repo.deleteRecord", json={
            "repo": self.id, "collection": "app.bsky.feed.post", "rkey": post_id.rsplit("/", 1)[1]})
        return {"deleted": post_id}

    def comments(self, post_id: str, limit: int, cursor: str | None) -> Json:
        data = self.xrpc("GET", "app.bsky.feed.getPostThread", params={"uri": post_id, "depth": 10})
        out: list[Json] = []

        def walk(node: Json) -> None:
            for child in node.get("replies", []):
                if "post" in child:
                    out.append(child["post"])
                    walk(child)
        walk(data["thread"])
        return {"comments": out[:limit], "total": len(out), "next_cursor": None}

    def reply(self, post_id: str, comment_id: str | None, text: str) -> Json:
        return self.publish(text, [], {"reply_to_id": comment_id or post_id})

    delete_comment = delete_post

    def analytics(self, start: date, end: date) -> Json:
        profile = self.profile()
        posts: list[Json] = []
        cursor = None
        while True:
            page = self.posts(100, cursor)
            posts += [p for p in page["posts"] if str(start) <= p["record"]["createdAt"][:10] <= str(end)]
            cursor = page["next_cursor"]
            if not cursor or (page["posts"] and page["posts"][-1]["indexedAt"][:10] < str(start)):
                break
        keys = ("likeCount", "repostCount", "replyCount", "quoteCount")
        return {"account": {k: profile.get(k) for k in ("handle", "followersCount", "followsCount", "postsCount")},
                "posts": len(posts), "totals_for_those_posts": {k: sum(p.get(k) or 0 for p in posts) for k in keys},
                "note": self.notes}

    def post_analytics(self, post_id: str) -> Json:
        found = self.xrpc("GET", "app.bsky.feed.getPosts", params={"uris": post_id})["posts"]
        if not found:
            raise SocialError("The Bluesky post was not found.")
        return {k: found[0].get(k) for k in ("uri", "likeCount", "repostCount", "replyCount", "quoteCount", "indexedAt")}
