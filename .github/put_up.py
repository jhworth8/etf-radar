"""Puts the finished page up on Firebase Hosting. Standard library only: nothing from outside runs where the permission is.

    python put_up.py FOLDER WHERE.json

GitHub vouches for this run. Google checks that it's this repository's own page job, and lends it a pass that can put
pages up and is worth nothing after 20 minutes. So there's no key to steal. (switch_on.py sets that up. If Google won't have
it that way, there's a key among the repository's secrets instead, FIREBASE_KEY.)
Readers see the old page until every file is there, and then all of the new one.
"""
import base64
import gzip
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SCOPE, MAY = "https://www.googleapis.com/auth/cloud-platform", "https://www.googleapis.com/auth/firebase"
PASS_SECONDS, AT_ONCE, PER_LIST = 1200, 12, 1000
NEW_SECONDS = 420                                          # what was set up a moment ago can take Google five minutes to know
api = "https://{}.googleapis.com/".format                  # tests/rehearse.py puts a made-up Google here


def ask(url, body=None, bearer=None, method=None, raw=None, kind="application/octet-stream", tries=5):
    """One call. Answers with what came back as JSON, and tries again when the other end is busy."""
    head = {"Content-Type": kind if raw is not None else "application/json"}
    if bearer:
        head["Authorization"] = f"Bearer {bearer}"
    data = raw if raw is not None else None if body is None else json.dumps(body).encode()
    for n in range(1, tries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, head, method=method), timeout=60) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            why = e.read()[:600].decode("utf-8", "replace")
            if e.code not in (408, 429, 500, 502, 503, 504) or n == tries:
                raise PermissionError(f"{e.code}: {' '.join(why.split())}") if e.code in (400, 401, 403) else SystemExit(f"Google said {e.code} to {url.split('?')[0]}: {why}")
        except OSError as e:
            if n == tries:
                raise SystemExit(f"Couldn't reach {urllib.parse.urlsplit(url).hostname}: {e}")
        time.sleep(2 ** n)


def vouched(where, env):
    """GitHub's word for who this is, exchanged for a short pass."""
    ours = where["provider"]
    word = ask(f"{env['ACTIONS_ID_TOKEN_REQUEST_URL']}&audience={urllib.parse.quote('https:' + ours, safe='')}", bearer=env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"])["value"]
    kind = "urn:ietf:params:oauth:"
    me = ask(api("sts") + "v1/token", {"audience": ours, "grantType": kind + "grant-type:token-exchange", "requestedTokenType": kind + "token-type:access_token",
                                       "scope": SCOPE, "subjectTokenType": kind + "token-type:jwt", "subjectToken": word})["access_token"]
    return ask(f"{api('iamcredentials')}v1/projects/-/serviceAccounts/{where['account']}:generateAccessToken", {"scope": [MAY], "lifetime": f"{PASS_SECONDS}s"}, me)["accessToken"]


def with_key(key):
    """The second-best way: a key that's always good, signed with here."""
    b64 = lambda x: base64.urlsafe_b64encode(x if isinstance(x, bytes) else json.dumps(x).encode()).rstrip(b"=")
    now, to = int(time.time()), api("oauth2") + "token"
    text = b64({"alg": "RS256", "typ": "JWT"}) + b"." + b64({"iss": key["client_email"], "scope": MAY, "aud": to, "iat": now, "exp": now + PASS_SECONDS})
    with tempfile.NamedTemporaryFile("w", suffix=".pem") as f:                # only the owner can read it, and it's gone after this
        f.write(key["private_key"])
        f.flush()
        signed = subprocess.run(["openssl", "dgst", "-sha256", "-sign", f.name], input=text, capture_output=True, check=True).stdout
    form = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": (text + b"." + b64(signed)).decode()})
    return ask(to, raw=form.encode(), kind="application/x-www-form-urlencoded")["access_token"]


def get_pass(where, env, patience=NEW_SECONDS, wait=20):
    until = time.monotonic() + patience
    while True:
        try:
            return with_key(json.loads(env["FIREBASE_KEY"])) if env.get("FIREBASE_KEY") else vouched(where, env)
        except PermissionError as e:
            if time.monotonic() > until:
                raise SystemExit(f"Google didn't let this job in. {e}")
            print("Google doesn't know this job yet. Trying again.", flush=True)
            time.sleep(wait)


def put_up(folder, where, env=os.environ):
    files, packed = {}, {}
    for f in sorted(p for p in folder.rglob("*") if p.is_file()):
        data = gzip.compress(f.read_bytes(), 9, mtime=0)       # no time in it, so a file that didn't change isn't sent again
        files["/" + f.relative_to(folder).as_posix()] = h = hashlib.sha256(data).hexdigest()
        packed[h] = data
    if "/index.html" not in files or "/404.html" not in files:
        raise SystemExit(f"{folder} doesn't hold the page.")
    bearer, base = get_pass(where, env), api("firebasehosting") + "v1beta1/"
    try:
        version = ask(f"{base}sites/{where['site']}/versions", {"config": where["config"]}, bearer)["name"]
        names, need, to = list(files), set(), None
        for i in range(0, len(names), PER_LIST):
            r = ask(f"{base}{version}:populateFiles", {"files": {n: files[n] for n in names[i:i + PER_LIST]}}, bearer)
            need |= set(r.get("uploadRequiredHashes") or [])
            to = r["uploadUrl"]
        with ThreadPoolExecutor(AT_ONCE) as pool:
            list(pool.map(lambda h: ask(f"{to}/{h}", raw=packed[h], bearer=bearer, method="POST"), sorted(need)))
        ask(f"{base}{version}?updateMask=status", {"status": "FINALIZED"}, bearer, "PATCH")
        ask(f"{base}sites/{where['site']}/releases?versionName={urllib.parse.quote(version, safe='')}", {}, bearer)
    except PermissionError as e:
        raise SystemExit(f"Google didn't allow it. {e}")
    print(f"Up: {len(files):,} files, {len(need):,} of them new.")


if __name__ == "__main__":
    put_up(pathlib.Path(sys.argv[1]), json.loads(pathlib.Path(sys.argv[2]).read_text("utf-8")))
