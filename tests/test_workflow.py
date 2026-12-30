import json
import sys
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock

import pytest
from typer.testing import CliRunner

from zymail import ai, cli, manage, openai_adapter
from zymail.config import Problem, Settings, load, write
from zymail.delivery import Uncertain
from zymail.history import History

URL = "https://company.com/about"
TO = "hr@company.com"


def response(obj, items):
    return NS(
        output_parsed=obj,
        output=items,
        status="completed",
        usage=NS(
            input_tokens=100,
            output_tokens=20,
            input_tokens_details=NS(cached_tokens=10),
        ),
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    cv = tmp_path / "Résumé.pdf"
    cv.write_bytes(b"PRIVATE_CV_BYTES")
    profile = Settings(
        name="Tester",
        model="test-model",
        sender="sender@example.com",
        provider="gmail",
        cv=cv,
        signature="Regards",
        instructions="Use UK English",
    )
    write(tmp_path / "config.json", profile.model_dump_json())
    write(tmp_path / "template.txt", "Software developer")
    monkeypatch.setattr(cli, "directory", lambda: tmp_path)
    monkeypatch.setattr(manage, "directory", lambda: tmp_path)
    monkeypatch.setattr(cli, "secret", lambda key, required=True: "secret")
    monkeypatch.setattr(manage, "secret", cli.secret)
    api = MagicMock()
    api.models.list.return_value = [
        NS(model_dump=lambda ident=ident: {"id": ident})
        for ident in ("test-model", "new-model")
    ]
    research = ai.Research(
        company="Example", facts=["Ships packages"], sufficient=True, sources=[URL]
    )
    draft = ai.Draft(
        subject="Engineering",
        body="I could automate dispatch.",
        company="Example",
        sources=[URL],
    )
    search = NS(
        type="web_search_call", status="completed", action=NS(sources=[NS(url=URL)])
    )
    results = [response(research, [search]), response(draft, [])]
    api.responses.parse.side_effect = results * 3
    monkeypatch.setattr(openai_adapter, "client", lambda key: api)
    submit = Mock()
    monkeypatch.setattr(cli, "deliver", submit)
    return NS(root=tmp_path, api=api, submit=submit, results=results, cv=cv)


def run(*args, stdin=""):
    return CliRunner().invoke(cli.app, list(args), input=stdin)


def latest(env):
    repo = History(env.root)
    try:
        return repo.rows(1, "")[0]
    finally:
        repo.db.close()


def test_combined_overrides(env):
    file = env.root / "other.txt"
    file.write_text("designer")
    result = run(
        "send",
        "jobs@example.org",
        "--website",
        URL,
        "--template",
        str(file),
        "--cv",
        str(env.cv),
        "--prompt",
        "emphasise UX",
        "--role",
        "Lead",
        "--yes",
        "--dry-run",
    )
    assert result.exit_code == 0, result.output
    env.submit.assert_not_called()
    research, writing = [c.kwargs for c in env.api.responses.parse.call_args_list]
    assert research["tools"][0]["filters"]["allowed_domains"] == ["company.com"]
    assert json.loads(research["input"]) == {"website": URL}
    assert "tools" not in writing
    data = json.loads(writing["input"])
    assert (data["template"], data["role"], data["prompt"]) == (
        "designer",
        "Lead",
        "emphasise UX",
    )
    assert "PRIVATE_CV_BYTES" not in str(writing)
    assert "Regards" in result.output
    row = latest(env)
    assert (
        row["status"] == "dry-run"
        and row["inputs"] == 200
        and row["cost"] is None
        and row["searches"] == 1
    )


def test_interactive_edit_regenerate(env, monkeypatch):
    monkeypatch.setattr(cli.templates, "edit", lambda value: "Changed\n\nCustom body")
    result = run("send", TO, stdin="regenerate\nedit\nsend\n")
    assert result.exit_code == 0, result.output
    assert env.submit.call_args.args[2].subject == "Changed"
    row = latest(env)
    assert (
        row["status"] == "accepted"
        and row["body"] == "Custom body"
        and row["inputs"] == 400
    )


def test_duplicate(env):
    assert run("send", TO, "--yes").exit_code == 0
    assert run("send", TO.upper(), "--yes").exit_code == 1
    assert run("send", TO, stdin="send\nn\n").exit_code == 0
    env.submit.assert_called_once()
    assert run("send", TO, stdin="send\ny\n").exit_code == 0
    assert env.submit.call_count == 2


def test_cancel_default(env):
    assert run("send", TO, stdin="\n").exit_code == 0
    env.submit.assert_not_called()
    assert latest(env)["status"] == "cancelled"


@pytest.mark.parametrize(
    "issue",
    [
        "no-search",
        "wrong-site",
        "insufficient",
        "no-facts",
        "invented-url",
        "incomplete",
        "rate",
    ],
)
def test_research_fails_closed(env, issue):
    research, draft = env.results
    if issue == "no-search":
        research.output = []
    if issue == "wrong-site":
        research.output[0].action.sources[0].url = "https://fakecompany.com"
        research.output_parsed.sources = ["https://fakecompany.com"]
    if issue == "insufficient":
        research.output_parsed.sufficient = False
    if issue == "no-facts":
        research.output_parsed.facts = []
    if issue == "invented-url":
        draft.output_parsed.sources = ["https://company.com/fake"]
    if issue == "incomplete":
        research.status = "incomplete"
    if issue == "rate":
        err = Exception("SECRET_VALUE")
        err.status_code = 429
        env.api.responses.parse.side_effect = err
    result = run("send", TO, "--yes")
    assert result.exit_code == 1 and "SECRET_VALUE" not in result.output
    assert (
        latest(env)["status"] == "failed" and "SECRET_VALUE" not in latest(env)["error"]
    )
    env.submit.assert_not_called()


@pytest.mark.parametrize(
    "error,state", [(Uncertain("unknown"), "unknown"), (Problem("refused"), "failed")]
)
def test_delivery_failure(env, error, state):
    env.submit.side_effect = error
    result = run("send", TO, "--yes")
    assert result.exit_code == 1 and "Message accepted" not in result.output
    assert latest(env)["status"] == state
    assert latest(env)["error"] == str(error)


def test_missing_cv(env):
    env.cv.unlink()
    assert run("send", TO, "--yes").exit_code == 1
    env.api.responses.parse.assert_not_called()


def test_racing_reservations(env):
    a, b = History(env.root), History(env.root)
    try:
        key = a.start(TO, URL, env.cv, "model")
        other = b.start(TO, URL, env.cv, "model")
        a.reserve(key, TO, None)
        with pytest.raises(Problem):
            b.reserve(other, TO, None)
        a.save(key, "accepted", None, ai.Usage("model"))
        with pytest.raises(Problem):
            b.reserve(other, TO, None)
    finally:
        a.db.close()
        b.db.close()


def test_management(env, monkeypatch):
    new = env.root / "file.txt"
    new.write_text("New template")
    assert run("template", "set", str(new)).exit_code == 0
    assert "New template" in run("template", "show").output
    monkeypatch.setattr(cli.templates, "edit", lambda v: v + " edited")
    assert run("template", "edit").exit_code == 0
    assert "edited" in run("template", "show").output
    assert run("config", "set", "model", "new-model").exit_code == 0
    assert run("config", "set", "cv", str(env.cv)).exit_code == 0
    assert "new-model" in run("config", "list").output
    assert run("config", "set", "password", "VALUE").exit_code == 1
    assert run("send", TO, "--dry-run").exit_code == 0
    assert latest(env)["cost"] is None
    assert (
        "dry-run" in run("history", "--limit", "20", "--search", "company.com").output
    )
    assert "dry-run" not in run("history", "--search", "absent").output
    monkeypatch.setattr(manage, "secret", Mock())
    monkeypatch.setattr(manage.google_auth, "logout", Mock())
    assert run("config", "reset", stdin="y\n").exit_code == 0
    assert not (env.root / "config.json").exists()
    assert latest(env)["status"] == "dry-run"


@pytest.mark.parametrize("style", ["plain", "quoted", "escaped"])
def test_setup(env, monkeypatch, style):
    credential = Mock(return_value="PRIVATE_KEY")
    monkeypatch.setattr(manage, "credential", credential)
    login = Mock(return_value="sender@example.org")
    monkeypatch.setattr(manage.google_auth, "login", login)
    path = env.root / "Google Console" / "zymail_gmail_credential.json"
    path.parent.mkdir()
    entered = str(path)
    if style == "quoted":
        entered = f'"{path}"'
    elif style == "escaped":
        if sys.platform == "win32":
            pytest.skip("Backslash escaping is specific to POSIX terminals")
        entered = entered.replace(" ", r"\ ")
    path.write_text(
        json.dumps(
            {"installed": {"client_id": "id", "client_secret": "PRIVATE_CLIENT"}}
        )
    )
    vault = Mock()
    monkeypatch.setattr(manage, "secret", vault)
    (env.root / "config.json").unlink()
    result = run(
        "setup",
        stdin=f"\n1\nUser\ngmail\n{entered}\n{env.cv}\nimport\n{env.root / 'template.txt'}\nExtra\nCheers\n",
    )
    assert result.exit_code == 0, result.output
    assert load(env.root).signature == "Cheers"
    login.assert_called_once_with(path)
    assert "Sender name" in result.output and "Sender email" not in result.output
    assert load(env.root).name == "User"
    assert load(env.root).google_client_file == path
    assert "PRIVATE_CLIENT" not in (env.root / "config.json").read_text()
    credential.assert_called_once_with("OpenAI API key")
    vault.assert_called_once_with("openai", "PRIVATE_KEY")
    assert load(env.root).sender == "sender@example.org"
    assert "PRIVATE_KEY" not in result.output + (env.root / "config.json").read_text()


def test_shorthand(env, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["zymail", TO, "--yes"])
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 0
    env.submit.assert_called_once()


def test_release_pending(env):
    repo = History(env.root)
    key = repo.start(TO, URL, env.cv, "model")
    repo.reserve(key, TO, None)
    repo.db.close()
    assert run("history", "--release", str(key), stdin="y\n").exit_code == 0
    assert latest(env)["status"] == "unknown"
    assert run("send", TO, "--yes").exit_code == 1
    env.submit.assert_not_called()


def test_cv_changed(env, monkeypatch):
    def change(*args):
        env.cv.write_bytes(b"Different")

    monkeypatch.setattr(cli, "preview", change)
    assert run("send", TO, "--yes").exit_code == 1
    env.submit.assert_not_called()


def test_models_and_stale_selection(env):
    assert "test-model" in run("models", "list").output
    assert run("model", "select", stdin="NEW\n1\n").exit_code == 0
    assert load(env.root).model == "new-model"
    assert env.api.models.list.call_count == 1
    env.api.models.list.return_value = [NS(model_dump=lambda: {"id": "replacement"})]
    assert run("send", TO, "--yes").exit_code == 1
    env.api.responses.parse.assert_not_called()
    assert "unavailable" in latest(env)["error"]
    assert "replacement" in run("models", "refresh").output
    assert env.api.models.list.call_count == 3


def test_switch_and_override(env, monkeypatch):
    from zymail import providers

    vault = {"openai": "old"}

    def secret(name, value=None, required=False):
        if value is not None:
            vault[name] = value
        return vault.get(name, "")

    monkeypatch.setattr(cli, "secret", secret)
    monkeypatch.setattr(manage, "secret", secret)
    monkeypatch.setattr(manage, "credential", lambda label: "PRIVATE_TOKEN")
    adapter = Mock()
    adapter.models.return_value = [ai.Model(id="fresh", name="Fresh")]
    adapter.research.return_value = (env.results[0].output_parsed, {URL})
    adapter.draft.return_value = env.results[1].output_parsed
    factory = Mock(return_value=adapter, label="Anthropic")
    monkeypatch.setitem(providers.ADAPTERS, "anthropic", factory)
    assert run("provider", "select", stdin="anthropic\n1\n").exit_code == 0
    profile = load(env.root)
    assert (
        profile.provider == "gmail"
        and profile.ai_provider == "anthropic"
        and profile.model == "fresh"
    )
    assert vault["anthropic"] == "PRIVATE_TOKEN"
    assert run("provider", "select", stdin="openai\n\n").exit_code == 0
    assert load(env.root).model == "test-model"
    monkeypatch.setattr(
        sys,
        "argv",
        ["zymail", TO, "--provider", "anthropic", "--model", "fresh", "--dry-run"],
    )
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 0 and latest(env)["model"] == "fresh"
    assert load(env.root).ai_provider == "openai"
    factory.assert_called_with("PRIVATE_TOKEN")
    for path in env.root.glob("*.json"):
        assert "PRIVATE_TOKEN" not in path.read_text()
    monkeypatch.setattr(manage.google_auth, "logout", Mock())
    assert run("config", "reset", stdin="y\n").exit_code == 0
    assert not any(vault.values()) and not list(env.root.glob("models-*.json"))


def test_estimate_is_scoped_to_model(env):
    assert run("config", "set", "rates", "1,0.5,2,0.01").exit_code == 0
    assert run("send", TO, "--dry-run").exit_code == 0
    assert latest(env)["cost"] == pytest.approx(0.01027)
    assert run("send", TO, "--dry-run", "--model", "new-model").exit_code == 0
    assert latest(env)["cost"] is None


def mailing_list(env, *lines):
    path = env.root / "contacts.txt"
    path.write_text("\n".join(lines), encoding="utf-8-sig")
    return str(path)


def test_bulk_import_and_log(env):
    path = mailing_list(
        env,
        "# hiring",
        "",
        TO,
        TO.upper(),
        "bad",
        "hr@gmail.com",
        "billing@company.com",
        "jobs@company.com",
    )
    assert run("unsubscribe", "JOBS@company.com").exit_code == 0
    result = run("bulk", path, "--auto")
    assert result.exit_code == 0, result.exception
    assert "[6/6]" in result.output and "5 skipped" in result.output
    env.submit.assert_called_once()
    assert env.submit.call_args.args[1] == TO
    assert "Regards" in env.submit.call_args.args[2].body
    assert "unsubscribe" in env.submit.call_args.args[2].body
    assert env.api.responses.parse.call_count == 2
    assert "Campaign 1" in run("bulk-log").output
    log = run("bulk-log", "1").output
    for text in ("Duplicate", "Invalid", "hiring inbox", "unsubscribed", "accepted"):
        assert text in log
    assert run("bulk", path, "--auto").exit_code == 0
    assert run("send", "jobs@company.com", "--yes").exit_code == 1
    env.submit.assert_called_once()


def test_bulk_preview(env, monkeypatch):
    path = mailing_list(env, TO, "jobs@company.com")
    custom = env.root / "custom.txt"
    custom.write_text("Test template")
    result = run("bulk", path, "--auto", "--dry-run", "--template", str(custom))
    assert result.exit_code == 0, result.exception
    assert "2 previews" in result.output and "unsubscribe" in result.output
    research, writing = env.api.responses.parse.call_args_list[:2]
    assert json.loads(research.kwargs["input"])["website"] == "https://company.com"
    assert json.loads(writing.kwargs["input"])["template"] == "Test template"
    assert run("bulk", "--resume", "1", "--auto").exit_code == 1
    env.submit.assert_not_called()
    env.api.responses.parse.side_effect = env.results * 3
    monkeypatch.setattr(cli.templates, "edit", lambda value: "Revised\n\nHello")
    result = run("bulk", path, stdin="\nregenerate\nedit\nsend\n")
    assert result.exit_code == 0, result.exception
    assert "1 skipped" in result.output
    env.submit.assert_called_once()
    assert env.submit.call_args.args[1] == "jobs@company.com"
    draft = env.submit.call_args.args[2]
    assert draft.subject == "Revised" and "unsubscribe" in draft.body


def test_bulk_resume(env):
    path = mailing_list(env, TO, "jobs@company.com")
    assert run("bulk", path, "--role", "Developer", stdin="send\n").exit_code == 1
    env.submit.assert_called_once()
    assert latest(env)["status"] == "drafting"
    # Campaigns created by earlier versions may contain obsolete pacing settings.
    repo = History(env.root)
    try:
        with repo.db:
            plan = json.loads(
                repo.db.execute("SELECT options FROM campaigns").fetchone()[0]
            )
            plan.update(delay=10, per_minute=5)
            repo.db.execute("UPDATE campaigns SET options=?", (json.dumps(plan),))
    finally:
        repo.db.close()
    assert run("bulk", "--resume", "1", "--auto").exit_code == 0
    assert (
        json.loads(env.api.responses.parse.call_args.kwargs["input"])["role"]
        == "Developer"
    )
    assert [c.args[1] for c in env.submit.call_args_list] == [TO, "jobs@company.com"]
    assert run("bulk", "--resume", "1").exit_code == 0
    assert env.submit.call_count == 2


@pytest.mark.parametrize("exc", [KeyboardInterrupt(), Uncertain("Unknown")])
def test_bulk_uncertain_never_retries(env, exc):
    path = mailing_list(env, TO)
    env.submit.side_effect = exc
    assert run("bulk", path, "--auto").exit_code != 0
    assert latest(env)["status"] in ("sending", "unknown")
    assert run("bulk", "--resume", "1", "--auto").exit_code == 1
    assert run("bulk", path, "--auto").exit_code == 0
    env.submit.assert_called_once()


def test_bulk_sequential_delivery_waits_only_for_retries(env, monkeypatch):
    from zymail.config import Temporary

    clock = Mock()
    monkeypatch.setattr(cli.bulk, "time", clock)
    env.submit.side_effect = [Temporary("busy"), None, Problem("refused")]
    path = mailing_list(env, TO, "jobs@company.com")
    result = run("bulk", path, "--auto")
    assert result.exit_code == 1 and "1 failed" in result.output
    assert "1 sent" in result.output
    clock.sleep.assert_called_once_with(2)
    assert [c.args[1] for c in env.submit.call_args_list] == [
        TO,
        TO,
        "jobs@company.com",
    ]
    assert env.submit.call_args_list[0] == env.submit.call_args_list[1]
    assert env.api.models.list.call_count == 1
    assert latest(env)["error"] == "refused"


def test_bulk_opt_out_during_review(env, monkeypatch):
    def opt_out(*args):
        repo = History(env.root)
        repo.unsubscribe(TO)
        repo.db.close()

    monkeypatch.setattr(cli, "preview", opt_out)
    result = run("bulk", mailing_list(env, TO), stdin="send\n")
    assert result.exit_code == 0 and "unsubscribed" in result.output
    env.submit.assert_not_called()


def test_bulk_ai_retry(env, monkeypatch):
    monkeypatch.setattr(cli.bulk, "backoff", Mock())
    error = Exception("secret")
    error.status_code = 429
    env.api.responses.parse.side_effect = [error, error, *env.results]
    result = run(
        "bulk", mailing_list(env, TO, "jobs@company.com"), "--auto", "--retries", "1"
    )
    assert result.exit_code == 1 and "1 failed" in result.output
    assert "secret" not in result.output
    env.submit.assert_called_once()
    assert env.submit.call_args.args[1] == "jobs@company.com"


def test_bulk_domain_isolation(env):
    path = mailing_list(env, "hr@different.org", TO)
    # The mock provider only has evidence for company.com.
    research, draft = env.results
    env.api.responses.parse.side_effect = [research, research, draft]
    result = run("bulk", path, "--auto")
    assert result.exit_code == 1
    assert "Insufficient verified" in result.output
    searches = env.api.responses.parse.call_args_list[:2]
    assert [
        call.kwargs["tools"][0]["filters"]["allowed_domains"] for call in searches
    ] == [["different.org"], ["company.com"]]
    env.submit.assert_called_once()
    assert env.submit.call_args.args[1] == TO


def test_bulk_exclusive_lock(env):
    path = mailing_list(env, TO)
    with cli.bulk.campaign_lock(env.root):
        result = run("bulk", path, "--auto")
        assert isinstance(result.exception, Problem)
        assert "lock" in str(result.exception)
    env.api.responses.parse.assert_not_called()
    assert run("bulk", path, "--auto").exit_code == 0
    env.submit.assert_called_once()
