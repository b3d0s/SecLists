"""Publishing jobs: immediate and scheduled posts share one path."""

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any

from . import config, media, platforms, store
from .errors import SocialError, UnknownOutcome

log = logging.getLogger("social_mcp")


def run(job_id: str) -> None:
    if not store.move_job(job_id, "pending", "running"):
        return  # another worker has it, or it was cancelled
    job = store.get_job(job_id)
    payload = job["payload"]
    try:
        platform = platforms.for_account(job["account"])
        items = [media.parse(source) for source in payload["media"]]
        result = platform.publish(payload["text"], items, payload["options"])
        store.move_job(job_id, "running", "done", result)
    except UnknownOutcome as exc:
        store.move_job(job_id, "running", "unknown", {"error": str(exc)})
    except SocialError as exc:
        store.move_job(job_id, "running", "failed", {"error": str(exc)})
    except Exception as exc:
        log.exception("Job %s failed", job_id)
        store.move_job(job_id, "running", "failed", {"error": f"Internal error: {type(exc).__name__}: {exc}"})


def run_due() -> None:
    late_limit = float(config.get("SOCIAL_MCP_LATE_HOURS", "6")) * 3600
    now = time.time()
    for job in store.list_jobs("pending"):
        if job["run_at"] > now:
            break
        if now - job["run_at"] > late_limit:
            store.move_job(job["id"], "pending", "missed", {"error": "No scheduler was running at the planned time."})
        else:
            threading.Thread(target=run, args=(job["id"],)).start()


def scheduler_loop(interval: float = 20) -> None:
    while True:
        try:
            run_due()
        except Exception:
            log.exception("Scheduler pass failed")
        time.sleep(interval)


def view(job_id: str) -> dict[str, Any]:
    job = store.get_job(job_id)
    out = {
        "job_id": job["id"],
        "account": job["account"],
        "status": job["status"],
        "time": datetime.fromtimestamp(job["run_at"], timezone.utc).isoformat(),
        "text": job["payload"]["text"][:200],
        "media": job["payload"]["media"],
    }
    if job["result"]:
        out["result"] = job["result"]
    if job["status"] == "running" and time.time() - job["updated_at"] > 3600:
        out["warning"] = "Running for over an hour: the process probably stopped. Check the account before reposting."
    return out
