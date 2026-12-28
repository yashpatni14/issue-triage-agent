"""Send a signed fake 'issue opened' event to the local app."""

import json
import os
import sys
import urllib.request
import uuid

from issue_agent.security import sign

secret = os.environ["GITHUB_WEBHOOK_SECRET"]
delivery_id = sys.argv[1] if len(sys.argv) > 1 else str(uuid.uuid4())
body = json.dumps({
    "action": "opened",
    "repository": {"full_name": os.environ["ALLOWED_REPO"]},
    "sender": {"login": "local-tester"},
    "issue": {"number": 1, "title": "Test issue", "body": "Sent from my laptop"},
}).encode()

request = urllib.request.Request(
    "http://127.0.0.1:8000/webhook",
    data=body,
    headers={
        "Content-Type": "application/json",
        "X-GitHub-Event": "issues",
        "X-GitHub-Delivery": delivery_id,
        "X-Hub-Signature-256": sign(secret, body),
    },
)
with urllib.request.urlopen(request) as response:
    print(response.status, response.read().decode())
