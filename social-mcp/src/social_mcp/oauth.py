"""Browser logins. Each finish_* returns the accounts found behind the login."""

import base64
import hashlib
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlsplit

from . import config, http
from .errors import SocialError
from .platforms import linkedin, meta, tiktok, x
from .platforms.base import account, expiry

Json = dict[str, Any]


def redirect_uri(name: str) -> str:
    default = "https://localhost:8787/callback" if name == "threads" else "http://localhost:8787/callback"
    return config.get(f"{name.upper()}_REDIRECT_URI", default)


# --- YouTube ---

def start_youtube(state: str, verifier: str) -> str:
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": config.require("GOOGLE_CLIENT_ID"), "redirect_uri": redirect_uri("youtube"), "response_type": "code",
        "access_type": "offline", "prompt": "consent", "state": state, "code_challenge": s256(verifier),
        "code_challenge_method": "S256", "scope": " ".join("https://www.googleapis.com/auth/" + scope for scope in (
            "youtube", "youtube.force-ssl", "youtube.upload", "yt-analytics.readonly"))})


def finish_youtube(code: str, verifier: str) -> list[Json]:
    data = http.json_request("POST", "https://oauth2.googleapis.com/token", data={
        "client_id": config.require("GOOGLE_CLIENT_ID"), "client_secret": config.require("GOOGLE_CLIENT_SECRET"),
        "code": code, "code_verifier": verifier, "grant_type": "authorization_code",
        "redirect_uri": redirect_uri("youtube")})
    token = {"access_token": data["access_token"], "refresh_token": data["refresh_token"], "expires_at": expiry(data)}
    found = http.json_request("GET", "https://www.googleapis.com/youtube/v3/channels",
                              params={"part": "snippet", "mine": "true"}, headers=bearer(token))
    return [account("youtube", item["id"], item["snippet"].get("customUrl") or item["id"], token)
            for item in found.get("items", [])]


# --- Facebook Pages + Instagram ---

META_SCOPES = ("pages_show_list,pages_read_engagement,pages_read_user_content,pages_manage_posts,"
               "pages_manage_engagement,pages_manage_metadata,read_insights,business_management,instagram_basic,"
               "instagram_content_publish,instagram_manage_comments,instagram_manage_insights,instagram_manage_contents")


def start_meta(state: str, verifier: str) -> str:
    return f"https://www.facebook.com/{meta.version()}/dialog/oauth?" + urlencode({
        "client_id": config.require("META_APP_ID"), "redirect_uri": redirect_uri("meta"), "state": state,
        "response_type": "code", "scope": config.get("META_SCOPES", META_SCOPES)})


def finish_meta(code: str, verifier: str) -> list[Json]:
    short = http.json_request("GET", meta.graph("oauth/access_token"), params={
        "client_id": config.require("META_APP_ID"), "client_secret": config.require("META_APP_SECRET"),
        "redirect_uri": redirect_uri("meta"), "code": code})
    user = meta.long_lived(short["access_token"])
    accounts: list[Json] = []
    params: Json = {"fields": "id,name,username,access_token,instagram_business_account{id,username}", "limit": 100}
    while True:
        data = http.json_request("GET", meta.graph("me/accounts"), params=params, headers=bearer(user))
        for page in data.get("data", []):
            if "access_token" not in page:
                continue
            # Page tokens made from a long-lived user token do not expire.
            accounts.append(account("facebook", page["id"], page.get("username") or page["name"],
                                    {"access_token": page["access_token"]}))
            if linked := page.get("instagram_business_account"):
                accounts.append(account("instagram", linked["id"], linked.get("username", ""), user,
                                        page_id=page["id"], page_token=page["access_token"]))
        cursor = meta.page_info(data)
        if not cursor:
            return accounts
        params["after"] = cursor


# --- Threads ---

def start_threads(state: str, verifier: str) -> str:
    return "https://threads.net/oauth/authorize?" + urlencode({
        "client_id": config.require("THREADS_APP_ID"), "redirect_uri": redirect_uri("threads"), "state": state,
        "response_type": "code", "scope": "threads_basic,threads_content_publish,threads_manage_insights,"
                                          "threads_manage_replies,threads_read_replies,threads_delete"})


def finish_threads(code: str, verifier: str) -> list[Json]:
    short = http.json_request("POST", "https://graph.threads.net/oauth/access_token", data={
        "client_id": config.require("THREADS_APP_ID"), "client_secret": config.require("THREADS_APP_SECRET"),
        "redirect_uri": redirect_uri("threads"), "code": code, "grant_type": "authorization_code"})
    data = http.json_request("GET", "https://graph.threads.net/access_token", params={
        "grant_type": "th_exchange_token", "client_secret": config.require("THREADS_APP_SECRET"),
        "access_token": short["access_token"]})
    token = {"access_token": data["access_token"], "expires_at": expiry(data)}
    me = http.json_request("GET", "https://graph.threads.net/v1.0/me", params={"fields": "id,username"}, headers=bearer(token))
    return [account("threads", me["id"], me["username"], token)]


# --- TikTok ---

def start_tiktok(state: str, verifier: str) -> str:
    return "https://www.tiktok.com/v2/auth/authorize/?" + urlencode({
        "client_key": config.require("TIKTOK_CLIENT_KEY"), "redirect_uri": redirect_uri("tiktok"), "state": state,
        "response_type": "code", "scope": "user.info.basic,user.info.profile,user.info.stats,video.list,video.publish",
        # TikTok wants the hash in hex, unlike the PKCE standard.
        "code_challenge": hashlib.sha256(verifier.encode()).hexdigest(), "code_challenge_method": "S256"})


def finish_tiktok(code: str, verifier: str) -> list[Json]:
    token = tiktok.token_request(grant_type="authorization_code", code=code, code_verifier=verifier,
                                 redirect_uri=redirect_uri("tiktok"))
    draft = account("tiktok", token["open_id"], "", token)
    return [account("tiktok", token["open_id"], tiktok.TikTok(draft).profile().get("username", ""), token)]


# --- X ---

def start_x(state: str, verifier: str) -> str:
    return "https://x.com/i/oauth2/authorize?" + urlencode({
        "client_id": config.require("X_CLIENT_ID"), "redirect_uri": redirect_uri("x"), "state": state,
        "response_type": "code", "code_challenge": s256(verifier), "code_challenge_method": "S256",
        "scope": "tweet.read tweet.write tweet.moderate.write users.read media.write offline.access"})


def finish_x(code: str, verifier: str) -> list[Json]:
    token = x.token_request(grant_type="authorization_code", code=code, code_verifier=verifier, redirect_uri=redirect_uri("x"))
    me = http.json_request("GET", f"{x.API}/users/me", headers=bearer(token))["data"]
    return [account("x", me["id"], me["username"], token)]


# --- LinkedIn ---

def start_linkedin(state: str, verifier: str) -> str:
    return "https://www.linkedin.com/oauth/v2/authorization?" + urlencode({
        "client_id": config.require("LINKEDIN_CLIENT_ID"), "redirect_uri": redirect_uri("linkedin"), "state": state,
        "response_type": "code", "scope": config.get("LINKEDIN_SCOPES", "openid profile w_member_social")})


def finish_linkedin(code: str, verifier: str) -> list[Json]:
    data = http.json_request("POST", "https://www.linkedin.com/oauth/v2/accessToken", data={
        "client_id": config.require("LINKEDIN_CLIENT_ID"), "client_secret": config.require("LINKEDIN_CLIENT_SECRET"),
        "redirect_uri": redirect_uri("linkedin"), "code": code, "grant_type": "authorization_code"})
    token = {"access_token": data["access_token"], "expires_at": expiry(data)}
    me = http.json_request("GET", "https://api.linkedin.com/v2/userinfo", headers=bearer(token))
    accounts = [account("linkedin", f"urn:li:person:{me['sub']}", me.get("name", ""), token)]
    if "organization" in config.get("LINKEDIN_SCOPES"):
        client = linkedin.LinkedIn(accounts[0])
        found = client.api("GET", f"{linkedin.API}/organizationAcls?q=roleAssignee&role=ADMINISTRATOR&state=APPROVED")
        for item in found.get("elements", []):
            org = item.get("organization") or item["organizationTarget"]
            page = linkedin.LinkedIn(account("linkedin", org, "", token)).profile()
            accounts.append(account("linkedin", org, page.get("vanityName", ""), token))
    return accounts


FLOWS: dict[str, tuple[Callable[[str, str], str], Callable[[str, str], list[Json]]]] = {
    "youtube": (start_youtube, finish_youtube), "meta": (start_meta, finish_meta),
    "threads": (start_threads, finish_threads), "tiktok": (start_tiktok, finish_tiktok),
    "x": (start_x, finish_x), "linkedin": (start_linkedin, finish_linkedin),
}


def bearer(token: Json) -> dict[str, str]:
    return {"Authorization": f"Bearer {token['access_token']}"}


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def read_code(answer: str, state: str) -> str:
    query = parse_qs(urlsplit(answer.strip()).query)
    if "error" in query:
        raise SocialError(f"The login was refused: {query.get('error_description', query['error'])[0]}")
    if not secrets.compare_digest(query.get("state", [""])[0], state):
        raise SocialError("This address does not belong to the current login attempt. Start again.")
    if "code" not in query:
        raise SocialError("The address has no login code.")
    return query["code"][0]


def wait_for_browser(uri: str) -> str:
    """Serve the loopback redirect once and return the address the browser was sent to."""
    target = urlsplit(uri)
    answers: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            matches = urlsplit(self.path).path == target.path
            if matches:
                answers.append(self.path)
            self.send_response(200 if matches else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Login received. You can close this tab." if matches else b"")

        def log_message(self, *args: Any) -> None:
            pass  # the path holds the login code

    with HTTPServer(("127.0.0.1", target.port or 80), Handler) as server:
        while not answers:
            server.handle_request()
    return answers[0]


def connect(name: str, paste: bool = False) -> list[Json]:
    start, finish = FLOWS[name]
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    url, uri = start(state, verifier), redirect_uri(name)
    print(f"Open this address and approve:\n\n{url}\n")
    webbrowser.open(url)
    local = urlsplit(uri)
    if paste or local.scheme != "http" or local.hostname not in ("localhost", "127.0.0.1"):
        print("After approving, the browser goes to a page that may not load. That is expected.")
        answer = input("Paste its full address here: ")
    else:
        print("Waiting for the browser... (Ctrl+C to stop)")
        answer = wait_for_browser(uri)
    return finish(read_code(answer, state), verifier)
