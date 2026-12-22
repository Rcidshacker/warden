"""W2.8 test worker: the apply service, run as a subprocess so the test can kill -9 it.

  <api_url> <proposal_id> <steps> [pause_before]   steps: comma list of apply, dispatch
Calling /pause blocks until the test kills this process. Database work runs as warden_applier (SET ROLE).
"""
import json
import os
import sys
import urllib.request

import psycopg

from warden.gate import apply, dispatch_outbox

DB_URL = os.environ.get("WARDEN_SPIKE_DB_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")


def main() -> None:
    api, proposal_id, steps = sys.argv[1:4]
    pause_before = sys.argv[4] if len(sys.argv) > 4 else None

    def post(path, body, key=""):
        req = urllib.request.Request(api + path, json.dumps(body).encode(), {"Idempotency-Key": key})
        with urllib.request.urlopen(req) as r:
            return json.load(r)

    def send(key, target, payload):
        return post("/effect", {"target": target, "payload": payload}, key)

    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("set role warden_applier")
        for step in steps.split(","):
            if step == pause_before:
                post("/pause", {})
            if step == "apply":
                apply(conn, proposal_id)
            else:
                print("SENT", dispatch_outbox(conn, send), flush=True)


if __name__ == "__main__":
    main()
