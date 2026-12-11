import json, os, urllib.request, urllib.error
tok = os.environ["GH_TOKEN"]
body = {"model": "openai/gpt-4.1-mini", "messages": [{"role": "user", "content": 'Reply with JSON {"ok": true}'}], "response_format": {"type": "json_object"}}
tries = [
  ("vnd", "https://models.github.ai/inference/chat/completions", {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}, body),
  ("json", "https://models.github.ai/inference/chat/completions", {"Accept": "application/json"}, body),
  ("nofmt", "https://models.github.ai/inference/chat/completions", {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}, {k: v for k, v in body.items() if k != "response_format"}),
  ("azure", "https://models.inference.ai.azure.com/chat/completions", {"Accept": "application/json"}, {**body, "model": "gpt-4o-mini"}),
]
for name, url, h, b in tries:
    req = urllib.request.Request(url, data=json.dumps(b).encode(), method="POST", headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json", "User-Agent": "sadiq-planner", **h})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            print(name, r.status, r.headers.get("Content-Type"), r.read()[:300], flush=True)
    except urllib.error.HTTPError as e:
        print(name, "HTTP", e.code, e.read()[:300], flush=True)
    except Exception as e:
        print(name, "ERR", repr(e), flush=True)
