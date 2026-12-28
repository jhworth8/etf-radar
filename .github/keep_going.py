"""Keeps the page's job running, and tells the owner when something needs a look. Standard library only.

    python keep_going.py ring MINUTES      a timer has rung: start a run if none has started for MINUTES
    python keep_going.py daily STATUS FILE  send the day's summary, once. If it can't be sent, a line about that goes into FILE
    python keep_going.py tell FILE RESULT  what's wrong (one line each, may be empty) and how the run ended

GitHub's own timer is a best effort: in December 2026 it left gaps of up to 26 hours, and most funds take a
file down after 24. So every run sets two timers of its own. GitHub does the waiting (each is an
environment with a "wait timer"), and no machine runs meanwhile. If a run has started by the time one
rings, it does nothing.
"""
import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import sys
import time

TITLE = "The page needs a look"
DAILY, DAILY_DAYS = "Daily summary", 5                    # a summary older than this isn't news any more
AGAIN_HOURS = 24
CAN_WAIT, WAIT_HOURS = "Fees to read again", 30 * 24      # nothing is lost meanwhile, so once a month is enough


def gh(*args, tries=3):
    for n in range(1, tries + 1):
        r = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8")
        if not r.returncode:
            return r.stdout
        if n < tries:
            time.sleep(10 * n)
    raise RuntimeError(f"gh {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()[:300]}")


def when(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def due(runs, mine, minutes, now):
    """Has no run that fetches started in the last `minutes`? One that was sent a new version doesn't
    fetch, and one that was cancelled or never got going didn't either."""
    times = [when(r["run_started_at"]) for r in runs
             if str(r["id"]) != str(mine) and r["event"] != "push" and r["conclusion"] not in ("cancelled", "startup_failure", "skipped")]
    return not times or now - max(times) >= dt.timedelta(minutes=minutes)


def ring(minutes, env=os.environ, call=gh, now=None):
    repo = env["GITHUB_REPOSITORY"]
    try:
        runs = json.loads(call("api", f"repos/{repo}/actions/workflows/page.yml/runs?per_page=50"))["workflow_runs"]
    except (RuntimeError, ValueError, KeyError) as e:
        print(f"Couldn't see when the last run was ({e}). One too many costs nothing, so starting one.")
        runs = []
    if due(runs, env.get("GITHUB_RUN_ID"), minutes, now or dt.datetime.now(dt.timezone.utc)):
        call("workflow", "run", "page.yml", "--repo", repo, "--ref", "main")
        print("Started a run.")
    else:
        print("A run has started since. Nothing to do.")


def safe(s):
    """Text that may come from a fund's site, as nothing but text: no link, no picture, nobody called by name."""
    s = re.sub(r"([\\`*_\[\]<>#|~!])", r"\\\1", s.replace("&", "&amp;")).replace("@", "(at)")
    return re.sub(r"://", ": //", re.sub(r"(?<![A-Za-z0-9])www\.", "www .", s, flags=re.I))


def tell(lines, result, env=os.environ, call=gh, now=None):
    """One open issue while something's wrong: a comment when there's news or a day has passed, closed when
    all is well. Issues, because GitHub emails about a failed run only to whoever started it, and nobody
    starts these."""
    repo, now = env["GITHUB_REPOSITORY"], now or dt.datetime.now(dt.timezone.utc)
    link = f"https://github.com/{repo}/actions/runs/{env.get('GITHUB_RUN_ID', '')}"
    lines = [safe(x.strip()) for x in lines if x.strip()]
    if result != "success":
        lines.append("The run itself failed partway.")
    found = json.loads(call("issue", "list", "--repo", repo, "--state", "open", "--limit", "100", "--json", "number,title,body,createdAt,author"))
    issue = next((i for i in found if i["title"] == TITLE and i["author"].get("is_bot")), None)      # anybody can open one in a public repository
    if not lines:
        if issue:
            call("issue", "close", str(issue["number"]), "--repo", repo, "--comment", "All is well again.")
        return "closed" if issue else "nothing to say"
    text = "\n".join(f"- {x}" for x in lines) + f"\n\nThe run: {link}\n\n@{repo.split('/')[0]}: the job wrote this so that you hear of it. It closes this by itself once all is well."
    if not issue:
        call("issue", "create", "--repo", repo, "--title", TITLE, "--body", text)
        return "opened"
    since = f"{now - dt.timedelta(hours=WAIT_HOURS):%Y-%m-%dT%H:%M:%SZ}"
    wrote = json.loads(call("api", f"repos/{repo}/issues/{issue['number']}/comments?per_page=100&since={since}"))
    said = [(issue["createdAt"], issue["body"]), *((c["created_at"], c["body"]) for c in wrote if c["user"]["type"] == "Bot")]
    head = lambda x: x.split(":")[0]            # "SEQ: nothing newer than..." is the same news tomorrow
    news = [x for x in lines if not any(f"- {head(x)}" in body for _, body in said)]
    again = WAIT_HOURS if all(head(x) == CAN_WAIT for x in lines) else AGAIN_HOURS
    if news or now - when(max(at for at, _ in said)) >= dt.timedelta(hours=again):
        call("issue", "comment", str(issue["number"]), "--repo", repo, "--body", text)
        return "added"
    return "already said"


def daily(x, env=os.environ, call=gh, now=None):
    """One thread that gets a comment for each day, and GitHub emails it to the owner. What's in the thread says which
    days went out, so nothing is sent twice. Closing the thread stops it, opening it again starts it.
    Anybody can open an issue in a public repository, so only what the job itself wrote counts."""
    repo, now = env["GITHUB_REPOSITORY"], now or dt.datetime.now(dt.timezone.utc)
    if not x or not x["link"].startswith("https://") or now - dt.datetime.fromisoformat(x["day"]).replace(tzinfo=dt.timezone.utc) > dt.timedelta(days=DAILY_DAYS):
        return "nothing to send"
    mark = f"<!-- day {x['day']} -->"
    text = (f"**{safe(x['date'])}: {safe(x['title'])}**\n\n" + "\n".join(f"- {safe(y)}" for y in x["lines"]) + f"\n\n[The whole day]({x['link']})\n\n"
            f"@{repo.split('/')[0]}: the job sends this once for every day somebody made a choice. Close this thread to stop it, open it again to start it.\n\n{mark}")
    found = json.loads(call("issue", "list", "--repo", repo, "--state", "all", "--limit", "200", "--json", "number,title,state,body,author"))
    issue = next((i for i in found if i["title"] == DAILY and i["author"].get("is_bot")), None)
    if not issue:
        call("issue", "create", "--repo", repo, "--title", DAILY, "--body", text)
        return "started"
    if issue["state"].upper() != "OPEN":
        return "switched off"
    since = f"{now - dt.timedelta(days=DAILY_DAYS + 2):%Y-%m-%dT%H:%M:%SZ}"
    said = json.loads(call("api", f"repos/{repo}/issues/{issue['number']}/comments?per_page=100&since={since}"))
    if mark in issue["body"] or any(mark in c["body"] and c["user"]["type"] == "Bot" for c in said):
        return "already sent"
    call("issue", "comment", str(issue["number"]), "--repo", repo, "--body", text)
    return "sent"


if __name__ == "__main__":
    if sys.argv[1] == "ring":
        ring(float(sys.argv[2]))
    elif sys.argv[1] == "daily":
        try:
            print("The day's summary:", daily(json.loads(pathlib.Path(sys.argv[2]).read_text("utf-8")).get("summary")))
        except Exception as e:                                      # the page is up, and the next run tries again
            print(f"The day's summary couldn't be sent: {e}")
            pathlib.Path(sys.argv[3]).parent.mkdir(exist_ok=True)
            with open(sys.argv[3], "a", encoding="utf-8") as f:
                f.write(f"\nThe day's summary couldn't be sent ({type(e).__name__}). The next run tries again.\n")
    else:
        path = pathlib.Path(sys.argv[2])
        print(tell(path.read_text("utf-8").splitlines() if path.exists() else [], sys.argv[3]))
