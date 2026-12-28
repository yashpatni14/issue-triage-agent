
import httpx
import pytest

from issue_agent.github_client import GitHubClient, GitHubError


def make_client(handler):
    return GitHubClient(
        "fake-token",
        "me/sandbox",
        httpx.MockTransport(handler),
    )


def test_add_labels_posts_approved_labels():
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "POST"
        assert request.url.path == "/repos/me/sandbox/issues/1/labels"
        assert request.read() == b'{"labels":["bug","priority-high"]}'
        return httpx.Response(
            200,
            json=[{"name": "bug"}, {"name": "priority-high"}],
        )

    client = make_client(handler)

    result = client.add_labels(1, ["bug", "priority-high"])

    assert result == ["bug", "priority-high"]
    assert len(requests) == 1


def test_create_comment_posts_exact_text():
    requests = []
    comment = "Please share the error message and steps to reproduce."

    def handler(request):
        requests.append(request)
        assert request.method == "POST"
        assert request.url.path == "/repos/me/sandbox/issues/1/comments"
        assert request.read() == (
            b'{"body":"Please share the error message and steps to reproduce."}'
        )
        return httpx.Response(
            201,
            json={"id": 123, "body": comment},
        )

    client = make_client(handler)

    result = client.create_comment(1, comment)

    assert result["body"] == comment
    assert len(requests) == 1


@pytest.mark.parametrize("issue_number", [0, -1, True, "1"])
def test_invalid_issue_number_does_not_send_request(issue_number):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=[])

    client = make_client(handler)

    with pytest.raises(ValueError):
        client.add_labels(issue_number, ["bug"])

    assert requests == []


@pytest.mark.parametrize(
    "labels",
    [
        [],
        [""],
        ["bug", "bug"],
        ["bug", 123],
        ["bug"] * 11,
    ],
)
def test_invalid_labels_do_not_send_request(labels):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=[])

    client = make_client(handler)

    with pytest.raises(ValueError):
        client.add_labels(1, labels)

    assert requests == []


@pytest.mark.parametrize("body", ["", "   ", None, "x" * 8001])
def test_invalid_comment_does_not_send_request(body):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(201, json={"id": 1, "body": body})

    client = make_client(handler)

    with pytest.raises(ValueError):
        client.create_comment(1, body)

    assert requests == []


def test_github_write_error_does_not_reveal_token():
    def handler(request):
        return httpx.Response(403, json={"message": "Forbidden"})

    client = make_client(handler)

    with pytest.raises(GitHubError) as error:
        client.create_comment(1, "Approved comment")

    assert "fake-token" not in str(error.value)
    assert "403" in str(error.value)
