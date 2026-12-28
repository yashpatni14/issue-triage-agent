"""Read-only GitHub access, limited to one repository."""

import base64

import httpx

API = "https://api.github.com"


class GitHubError(RuntimeError):
    pass


class GitHubClient:
    def __init__(self, token: str, repo: str, transport: httpx.BaseTransport | None = None):
        # Every request is built under /repos/<repo>, so no other repo is reachable.
        self._root = f"/repos/{repo}"
        self._http = httpx.Client(
            base_url=API,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2026-03-10",
            },
            timeout=20,
            transport=transport,
        )

    def _get(self, path: str, **params):
        response = self._http.get(self._root + path, params=params or None)
        if response.status_code != 200:
            # Status and path only: never echo headers, which hold the token.
            raise GitHubError(f"GitHub returned {response.status_code} for {path or '/'}")
        return response.json()

    def _get_all(self, path: str, max_pages: int = 5, **params) -> list:
        items = []
        for page in range(1, max_pages + 1):
            batch = self._get(path, per_page=100, page=page, **params)
            items += batch
            if len(batch) < 100:
                break
        return items

    def tree(self) -> list[dict]:
        branch = self._get("")["default_branch"]
        data = self._get(f"/git/trees/{branch}", recursive=1)
        if data.get("truncated"):
            raise GitHubError("Repository is too large to index completely.")
        return data["tree"]

    def blob(self, sha: str) -> bytes:
        return base64.b64decode(self._get(f"/git/blobs/{sha}")["content"])

    def issues(self) -> list[dict]:
        # The issues endpoint also returns pull requests; leave those out.
        return [i for i in self._get_all("/issues", state="all") if "pull_request" not in i]

    def issue(self, number: int) -> dict:
        data = self._get(f"/issues/{int(number)}")
        return {"number": data["number"], "title": data["title"], "body": data["body"] or ""}

    def labels(self) -> list[str]:
        return [label["name"] for label in self._get_all("/labels")]
