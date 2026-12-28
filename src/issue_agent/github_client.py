
"""GitHub access limited to one configured repository."""

import base64

import httpx

API = "https://api.github.com"


class GitHubError(RuntimeError):
    pass


class GitHubClient:
    def __init__(
        self,
        token: str,
        repo: str,
        transport: httpx.BaseTransport | None = None,
    ):
        # Every request is built under /repos/<repo>.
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
            raise GitHubError(
                f"GitHub returned {response.status_code} for {path or '/'}"
            )
        return response.json()

    def _post(self, path: str, payload: dict):
        response = self._http.post(self._root + path, json=payload)
        if response.status_code not in (200, 201):
            raise GitHubError(f"GitHub returned {response.status_code} for {path}")
        return response.json()

    def _get_all(self, path: str, max_pages: int = 5, **params) -> list:
        items = []
        for page in range(1, max_pages + 1):
            batch = self._get(path, per_page=100, page=page, **params)
            items += batch
            if len(batch) < 100:
                break
        return items

    @staticmethod
    def _validate_issue_number(issue_number: int) -> int:
        if isinstance(issue_number, bool) or not isinstance(issue_number, int):
            raise ValueError("Issue number must be a positive integer.")
        if issue_number < 1:
            raise ValueError("Issue number must be a positive integer.")
        return issue_number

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
        return [
            i for i in self._get_all("/issues", state="all")
            if "pull_request" not in i
        ]

    def issue(self, number: int) -> dict:
        number = self._validate_issue_number(number)
        data = self._get(f"/issues/{number}")
        return {
            "number": data["number"],
            "title": data["title"],
            "body": data["body"] or "",
        }

    def labels(self) -> list[str]:
        return [label["name"] for label in self._get_all("/labels")]

    def comments(self, issue_number: int) -> list[str]:
        issue_number = self._validate_issue_number(issue_number)
        found = self._get_all(f"/issues/{issue_number}/comments", max_pages=20)
        return [comment["body"] or "" for comment in found]

    def add_labels(self, issue_number: int, labels: list[str]) -> list[str]:
        """Add explicitly approved labels to an issue."""
        issue_number = self._validate_issue_number(issue_number)

        if not isinstance(labels, list) or not labels:
            raise ValueError("At least one label is required.")
        if len(labels) > 10:
            raise ValueError("A maximum of 10 labels can be added at once.")
        if any(not isinstance(label, str) or not label.strip() for label in labels):
            raise ValueError("Labels must be non-empty strings.")
        if len(set(labels)) != len(labels):
            raise ValueError("Labels must be unique.")

        result = self._post(
            f"/issues/{issue_number}/labels",
            {"labels": labels},
        )
        return [label["name"] for label in result]

    def create_comment(self, issue_number: int, body: str) -> dict:
        """Post the exact comment text supplied by the approval workflow."""
        issue_number = self._validate_issue_number(issue_number)

        if not isinstance(body, str) or not body.strip():
            raise ValueError("Comment body must not be empty.")
        if len(body) > 8000:
            raise ValueError("Comment body must not exceed 8000 characters.")

        return self._post(
            f"/issues/{issue_number}/comments",
            {"body": body},
        )
