import argparse
import getpass
import logging
import sys
import threading

from . import config, jobs, oauth, store
from .errors import SocialError
from .platforms import bluesky


def main() -> None:
    parser = argparse.ArgumentParser(prog="social-mcp", description="Social media MCP server")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="run the MCP server over stdio (default)")
    commands.add_parser("scheduler", help="publish queued posts at their time, without an MCP client")
    commands.add_parser("accounts", help="list connected accounts")
    connect = commands.add_parser("connect", help="connect an account")
    connect.add_argument("platform", choices=[*oauth.FLOWS, "bluesky"])
    connect.add_argument("--paste", action="store_true", help="paste the redirect address by hand, e.g. over SSH")
    args = parser.parse_args()

    # stdout belongs to the MCP protocol, so logs go to stderr. httpx logs full URLs, which can hold secrets.
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        config.load_env()
        if args.command == "connect":
            _connect(args.platform, args.paste)
        elif args.command == "accounts":
            for account in store.accounts():
                print(account["key"])
        elif args.command == "scheduler":
            jobs.scheduler_loop()
        else:
            from .server import server
            threading.Thread(target=jobs.scheduler_loop, daemon=True).start()
            server.run("stdio")
    except SocialError as exc:
        sys.exit(f"Error: {exc}")
    except KeyboardInterrupt:
        pass


def _connect(name: str, paste: bool) -> None:
    if name == "bluesky":
        found = [bluesky.login(input("Handle (name.bsky.social): ").strip().lstrip("@"),
                               getpass.getpass("App password (Settings > Privacy and security > App passwords): "))]
    else:
        found = oauth.connect(name, paste)
    if not found:
        raise SocialError("The login worked, but no account was found behind it.")
    for account in found:
        store.save_account(account)
        print(f"Connected {account['key']}")


if __name__ == "__main__":
    main()
