import base64

import httpx
import pytest

from issue_agent.files import is_allowed, is_secret
from issue_agent.github_client import GitHubClient, GitHubError
from issue_agent.index import read_file, search, split_text
from issue_agent.indexer import index_repository


class FakeEmbedder:
    """Counts two words, which is enough to test ranking without a model."""

    def documents(self, texts):
        return [self.query(t) for t in texts]

    def query(self, text):
        return [text.lower().count("login") + 0.01, text.lower().count("colour") + 0.01]


def entry(path, size=10, mode="100644", kind="blob"):
    return {"path": path, "size": size, "mode": mode, "type": kind, "sha": path}


@pytest.mark.parametrize(
    "path", [".env", "config/.env.production", "key.pem", "secrets/a.py", "id_rsa"]
)
def test_secret_files_are_blocked(path):
    assert is_secret(path)
    assert not is_allowed(entry(path))


def test_links_binaries_and_large_files_are_blocked():
    assert not is_allowed(entry("a.py", mode="120000"))
    assert not is_allowed(entry("a.png"))
    assert not is_allowed(entry("a.py", size=50_001))
    assert is_allowed(entry("src/login.py"))


def test_chunks_overlap():
    chunks = split_text("\n".join(str(n) for n in range(100)))
    assert len(chunks) == 3
    assert chunks[0].splitlines()[-10:] == chunks[1].splitlines()[:10]


def fake_github(requested):
    contents = {"login.py": "def login(): login", "theme.py": "colour = 'colour'"}

    def handler(request):
        path = request.url.path.removeprefix("/repos/me/sandbox")
        requested.append(path)
        if path == "":
            return httpx.Response(200, json={"default_branch": "main"})
        if path == "/git/trees/main":
            tree = [entry(name) for name in [*contents, ".env"]]
            return httpx.Response(200, json={"tree": tree, "truncated": False})
        if path.startswith("/git/blobs/"):
            data = contents[path.rsplit("/", 1)[1]].encode()
            return httpx.Response(200, json={"content": base64.b64encode(data).decode()})
        if path == "/issues":
            return httpx.Response(200, json=[
                {"number": 1, "title": "login crashes", "body": None},
                {"number": 2, "title": "login fails", "body": "again"},
                {"number": 3, "title": "a PR", "body": "", "pull_request": {}},
            ])
        return httpx.Response(404)

    return GitHubClient("tok-123", "me/sandbox", httpx.MockTransport(handler))


def test_index_and_search(tmp_path):
    requested, db = [], tmp_path / "app.db"
    assert index_repository(fake_github(requested), FakeEmbedder(), db)[:2] == (2, 2)

    assert "/git/blobs/.env" not in requested  # never even downloaded
    assert search(db, "code", "login bug", FakeEmbedder())[0]["ref"] == "login.py"
    refs = [h["ref"] for h in search(db, "issue", "login", FakeEmbedder(), exclude="1")]
    assert refs == ["2"]


def test_reindexing_does_not_duplicate(tmp_path):
    db = tmp_path / "app.db"
    index_repository(fake_github([]), FakeEmbedder(), db)
    index_repository(fake_github([]), FakeEmbedder(), db)
    assert len(search(db, "code", "login", FakeEmbedder(), k=10)) == 2


def test_only_indexed_files_can_be_read(tmp_path):
    db = tmp_path / "app.db"
    index_repository(fake_github([]), FakeEmbedder(), db)
    assert read_file(db, "login.py")
    for name in [".env", "../.env", "/etc/passwd"]:
        assert read_file(db, name) is None


def test_errors_do_not_reveal_the_token():
    with pytest.raises(GitHubError) as error:
        fake_github([]).issue(9)
    assert "tok-123" not in str(error.value)
