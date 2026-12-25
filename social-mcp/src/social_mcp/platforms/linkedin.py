import re
from datetime import date, timedelta
from urllib.parse import quote

from .. import config, http
from ..errors import SocialError
from ..media import Media, blocks
from .base import Json, Platform, attempt, epoch, wait_for

API = "https://api.linkedin.com/rest"


def escape(text: str) -> str:
    """Escape LinkedIn's "little text" characters; '#' stays so hashtags keep working."""
    return re.sub(r"([\\|{}@\[\]()<>*_~])", r"\\\1", text)


def urn(value: str) -> str:
    return quote(value, safe="")


class LinkedIn(Platform):
    """A member (id urn:li:person:...) or a company page (urn:li:organization:...)."""

    name, label = "linkedin", "LinkedIn"
    supports = dict(publish=True, native_schedule=False, edit_posts=True, delete_posts=True, edit_profile=False,
                    comments=True, hide_comments=False, analytics=True)
    notes = "Listing posts, comments and analytics need LinkedIn's Community Management API approval."

    def headers(self) -> dict[str, str]:
        return {**super().headers(), "Linkedin-Version": config.get("LINKEDIN_VERSION", "202611"),
                "X-Restli-Protocol-Version": "2.0.0"}

    @property
    def is_org(self) -> bool:
        return ":organization:" in self.id

    def profile(self) -> Json:
        if self.is_org:
            return self.api("GET", f"{API}/organizations/{self.id.rsplit(':', 1)[1]}")
        return self.api("GET", "https://api.linkedin.com/v2/userinfo")

    def publish(self, text: str, media: list[Media], options: Json) -> Json:
        body: Json = {"author": self.id, "commentary": escape(text), "visibility": options.get("privacy", "PUBLIC"),
                      "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
                      "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}
        if any(item.kind == "video" for item in media):
            if len(media) != 1:
                raise SocialError("A LinkedIn post takes one video, or several images, not a mix.")
            body["content"] = {"media": {"id": self._video(media[0]), "title": options.get("title", "")}}
        elif len(media) == 1:
            body["content"] = {"media": {"id": self._image(media[0]), "altText": options.get("alt_text", "")}}
        elif media:
            body["content"] = {"multiImage": {"images": [{"id": self._image(item)} for item in media]}}
        elif options.get("link"):
            body["content"] = {"article": {"source": options["link"], "title": options.get("title") or options["link"]}}
        response = http.request("POST", f"{API}/posts", headers=self.headers(), json=body)
        post_id = response.headers.get("x-restli-id", "")
        return {"id": post_id, "url": f"https://www.linkedin.com/feed/update/{post_id}"}

    def _image(self, item: Media) -> str:
        value = self.api("POST", f"{API}/images", params={"action": "initializeUpload"},
                         json={"initializeUploadRequest": {"owner": self.id}})["value"]
        with item.file() as path:
            http.request("PUT", value["uploadUrl"], headers=super().headers(), content=path.read_bytes())
        return value["image"]

    def _video(self, item: Media) -> str:
        with item.file() as path:
            value = self.api("POST", f"{API}/videos", params={"action": "initializeUpload"}, json={
                "initializeUploadRequest": {"owner": self.id, "fileSizeBytes": path.stat().st_size,
                                            "uploadCaptions": False, "uploadThumbnail": False}})["value"]
            parts = []
            for part in value["uploadInstructions"]:
                length = part["lastByte"] - part["firstByte"] + 1
                response = http.request("PUT", part["uploadUrl"], content=blocks(path, part["firstByte"], length),
                                        headers={"Content-Type": "application/octet-stream", "Content-Length": str(length)})
                parts.append(response.headers["etag"])
        self.api("POST", f"{API}/videos", params={"action": "finalizeUpload"}, json={"finalizeUploadRequest": {
            "video": value["video"], "uploadToken": value.get("uploadToken", ""), "uploadedPartIds": parts}})

        def ready() -> bool:
            status = self.api("GET", f"{API}/videos/{urn(value['video'])}").get("status")
            if status == "PROCESSING_FAILED":
                raise SocialError("LinkedIn could not process the video.")
            return status == "AVAILABLE"
        wait_for(ready, "LinkedIn to process the video")
        return value["video"]

    def posts(self, limit: int, cursor: str | None) -> Json:
        start, count = int(cursor or 0), min(limit, 100)
        data = self.api("GET", f"{API}/posts?q=author&author={urn(self.id)}&count={count}&start={start}&sortBy=LAST_MODIFIED",
                        headers={"X-RestLi-Method": "FINDER"})
        items = data.get("elements", [])
        return {"posts": items, "next_cursor": str(start + count) if len(items) == count else None}

    def update_post(self, post_id: str, fields: Json) -> Json:
        if set(fields) != {"text"}:
            raise SocialError("LinkedIn can only change the text of a published post.")
        self.api("POST", f"{API}/posts/{urn(post_id)}", headers={"X-RestLi-Method": "PARTIAL_UPDATE"},
                 json={"patch": {"$set": {"commentary": escape(fields["text"])}}})
        return {"updated": post_id}

    def delete_post(self, post_id: str) -> Json:
        self.api("DELETE", f"{API}/posts/{urn(post_id)}", headers={"X-RestLi-Method": "DELETE"})
        return {"deleted": post_id}

    def comments(self, post_id: str, limit: int, cursor: str | None) -> Json:
        start, count = int(cursor or 0), min(limit, 100)
        data = self.api("GET", f"{API}/socialActions/{urn(post_id)}/comments", params={"start": start, "count": count})
        items = data.get("elements", [])
        return {"comments": items, "next_cursor": str(start + count) if len(items) == count else None}

    def reply(self, post_id: str, comment_id: str | None, text: str) -> Json:
        body: Json = {"actor": self.id, "object": post_id, "message": {"text": text}}
        if comment_id:
            body["parentComment"] = comment_id
        return self.api("POST", f"{API}/socialActions/{urn(comment_id or post_id)}/comments", json=body)

    def delete_comment(self, comment_id: str) -> Json:
        # A comment URN looks like urn:li:comment:(urn:li:activity:1,2)
        match = re.fullmatch(r"urn:li:comment:\((.+),(\d+)\)", comment_id)
        if not match:
            raise SocialError("Give the full comment URN, like urn:li:comment:(urn:li:activity:1,2).")
        self.api("DELETE", f"{API}/socialActions/{urn(match[1])}/comments/{match[2]}?actor={urn(self.id)}")
        return {"deleted": comment_id}

    def _member(self, finder: str, extra: str = "") -> Json:
        return {kind: attempt(lambda: self.api(
            "GET", f"{API}/memberCreatorPostAnalytics?{finder}&queryType={kind}&aggregation=TOTAL{extra}").get("elements"))
            for kind in ("IMPRESSION", "MEMBERS_REACHED", "REACTION", "COMMENT", "RESHARE")}

    def analytics(self, start: date, end: date) -> Json:
        after = end + timedelta(days=1)
        if not self.is_org:
            def day(d: date) -> str:
                return f"(day:{d.day},month:{d.month},year:{d.year})"
            return self._member("q=me", f"&dateRange=(start:{day(start)},end:{day(after)})")
        times = (f"timeIntervals=(timeRange:(start:{epoch(start) * 1000},end:{epoch(after) * 1000}),"
                 "timeGranularityType:DAY)")

        def stats(edge: str, finder: str) -> Json:
            return attempt(lambda: self.api("GET", f"{API}/{edge}?q={finder}&{finder}={urn(self.id)}&{times}").get("elements"))
        return {"posts": stats("organizationalEntityShareStatistics", "organizationalEntity"),
                "followers": stats("organizationalEntityFollowerStatistics", "organizationalEntity"),
                "page_views": stats("organizationPageStatistics", "organization")}

    def post_analytics(self, post_id: str) -> Json:
        share = ":share:" in post_id
        if not self.is_org:
            return self._member(f"q=entity&entity=({'share' if share else 'ugc'}:{urn(post_id)})")
        field = "shares" if share else "ugcPosts"
        return self.api("GET", f"{API}/organizationalEntityShareStatistics?q=organizationalEntity&"
                               f"organizationalEntity={urn(self.id)}&{field}=List({urn(post_id)})")
