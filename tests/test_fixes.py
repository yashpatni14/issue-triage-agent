from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from issue_agent.graph import GraphServices, _needs_more_info, build_graph, invoke_config
from test_graph import FakeChat, FakeEmbedder, FakeGitHub, seed_index


def make(tmp_path, chat):
    db = tmp_path / "app.db"
    seed_index(db)
    services = GraphServices(FakeGitHub(), FakeEmbedder(), chat, db, repo="me/sandbox",)
    return build_graph(services, InMemorySaver())


def test_invented_values_are_removed_not_fatal(tmp_path):
    chat = FakeChat(evidence=["#4", "nope.py"])
    result = make(tmp_path, chat).invoke({"issue_number": 1}, invoke_config("t"))
    payload = result["__interrupt__"][0].value

    assert payload["draft"]["evidence"] == ["4"]
    assert "nope.py" in payload["validation_errors"][0]


def test_mentioning_an_error_message_is_not_asking():
    assert not _needs_more_info("The error message shows a KeyError.", "text")
    assert _needs_more_info("Please share the error message.", "text")


def test_new_run_forgets_old_decision(tmp_path):
    graph, config = make(tmp_path, FakeChat()), invoke_config("t")
    graph.invoke({"issue_number": 1}, config)
    graph.invoke(Command(resume={"action": "reject"}), config)
    assert not graph.get_state(config).next

    again = graph.invoke({"issue_number": 1}, config)
    assert again["approval"] is None


def test_long_memories_are_cut_down():
    from issue_agent.prompts import build_user_prompt

    memory = {"issue_number": 9, "issue_title": "t" * 5000, "issue_body": "b" * 5000,
              "final_labels": ["bug"], "final_reply": "r" * 5000}
    prompt = build_user_prompt({"title": "x", "body": ""}, [], [], [], {}, [memory] * 5)

    assert len(prompt) < 2_600


def test_line_references_count_as_the_file():
    from issue_agent.graph import _source_name

    for item in ["login.py:18", "login.py:9-10", "login.py (lines 6, 9–10, 14)", "login.py"]:
        assert _source_name(item) == "login.py"
    assert _source_name("#4") == "4"
    assert _source_name("nope.py:3") == "nope.py"
