"""Previews carry values; results say what ClickUp really did.

The fake follows ClickUp's documented v2 shapes: Update Task has no ``tags``
field, tags change through ``/task/{id}/tag/{name}``, dates are Unix
milliseconds and a date without a time sits at 4 am of the user's time zone.
"""

import json
from datetime import datetime
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlparse
from zoneinfo import ZoneInfo

import pytest

from clickupctl.capability import clickupctl
from clickupctl.clickup import ClickUpWorkspace
from clickupctl.config import ClickUpctlConfig
from zcap import envelope
from zcap.errors import ZcapError
from zcap.runtime import CapabilityConfiguration


def _ms(zone: str, *moment: int) -> str:
    return str(int(datetime(*moment, tzinfo=ZoneInfo(zone)).timestamp() * 1000))


class FakeClickUp:
    def __init__(self, timezone="America/New_York"):
        self.timezone = timezone
        self.task = {
            "id": "t1",
            "name": "Call Ada",
            "description": "Old description",
            "status": {"status": "to do"},
            "priority": None,
            "due_date": None,
            "tags": [{"name": "warm"}],
            "date_updated": "1",
            "url": "https://app.clickup.com/t/t1",
            "list": {"id": "901"},
        }
        self.list = {
            "id": "901",
            "name": "Work",
            "content": "Done when: old",
            "space": {"id": "s1"},
            "statuses": [{"status": "done", "type": "closed"}],
        }
        self.calls = []
        self.queries = []
        self.fail = {}  # (method, path) -> exception raised after recording

    def __call__(self, request, _timeout):
        url = urlparse(request.full_url)
        path = url.path.removeprefix("/api/v2")
        method = request.get_method()
        body = json.loads(request.data) if request.data else {}
        self.calls.append((method, path))
        self.queries.append(parse_qs(url.query))
        if (method, path) in self.fail:
            raise self.fail[(method, path)]
        return json.dumps(self._answer(method, path, body)).encode()

    def _answer(self, method, path, body):
        if path == "/user":
            user = {"id": 1, "username": "Ada"}
            if self.timezone is not None:
                user["timezone"] = self.timezone
            return {"user": user}
        if path.startswith("/task/t1/tag/"):
            name = unquote(path.rsplit("/", 1)[1])
            tags = [tag for tag in self.task["tags"] if tag["name"] != name]
            if method == "POST":
                tags.append({"name": name})
            self.task["tags"] = tags
            return {}
        if path == "/task/t1/comment":
            return {"id": "c1", "hist_id": "h1", "date": 1}
        if path == "/task/t1":
            if method == "PUT":
                for key, value in body.items():
                    if key == "due_date":
                        self.task["due_date"] = str(value)
                    elif key == "status":
                        self.task["status"] = {"status": value}
                    elif key in ("name", "description"):
                        self.task[key] = value
            return self.task
        if path == "/list/901":
            return self.list
        if path == "/list/901/task":
            if method == "POST":
                return {**self.task, "name": body["name"]}
            return {"tasks": [self.task], "last_page": True}
        if path == "/folder/f1":
            return {"id": "f1", "name": "F", "space": {"id": "s1"}, "lists": []}
        if path == "/team":
            return {"teams": [{"id": "1", "name": "Personal"}]}
        if path == "/team/1/space":
            return {"spaces": [{"id": "s1"}]}
        if path == "/team/1/task":
            return {"tasks": [], "last_page": True}
        raise AssertionError((method, path))

    def writes(self):
        return [call for call in self.calls if call[0] != "GET"]


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    value = FakeClickUp()
    monkeypatch.setattr(
        ClickUpWorkspace, "_urlopen", staticmethod(lambda *args: value(*args))
    )
    return value


def _registry(**extra):
    config = ClickUpctlConfig.model_validate(
        {
            "api_token": "pk_test",
            "lists": {"work": {"id": "901"}},
            "defaults": {"leads": "work", "tasks": "work"},
            **extra,
        }
    )
    return clickupctl.build_registry(CapabilityConfiguration("default", config))


def _invoke(registry, operation, raw, confirmation_id=None):
    return registry.invoke(
        operation,
        raw_args=raw,
        config_name="default",
        dry_run=False,
        confirmation_id=confirmation_id,
    )


def _preview(operation, raw, **extra):
    return _invoke(_registry(**extra), operation, raw)["error"]["preview"]


def _confirmed(operation, raw, **extra):
    """Run one mutation; a failure comes back as the CLI would render it."""
    registry = _registry(**extra)
    token = _invoke(registry, operation, raw)["error"]["confirmation_id"]
    try:
        return _invoke(registry, operation, raw, token)
    except ZcapError as error:
        return envelope.fail(operation, error)


def _read(operation, raw, **extra):
    return _invoke(_registry(**extra), operation, raw)["result"]


# ------------------------------------------------------------ previews (REV2-R5-010)


def test_comment_preview_shows_the_text_and_marks_a_cut(fake) -> None:
    short = _preview("comments.create", {"task_id": "t1", "text": "Called, no reply"})
    assert short["text"] == "Called, no reply"
    assert short["current"]["name"] == "Call Ada"
    long = _preview("comments.create", {"task_id": "t1", "text": "x" * 400})
    assert long["text"] == "x" * 300 + "[cut: 100 more characters]"


@pytest.mark.parametrize(
    ("operation", "name_field"), [("tasks.create", "title"), ("leads.create", "name")]
)
def test_create_preview_shows_every_value(fake, operation, name_field) -> None:
    preview = _preview(
        operation,
        {
            "request_id": "R-1",
            name_field: "Follow up",
            "description": "d" * 301,
            "status": "to do",
            "priority": "high",
            "due_date": "2027-03-10",
            "tag": ["hot"],
        },
    )
    assert preview["config"] == "default"
    assert preview["values"] == {
        name_field: "Follow up",
        "description": "d" * 300 + "[cut: 1 more characters]",
        "status": "to do",
        "priority": "high",
        "due_date": "2027-03-10",
        "tags": ["hot"],
    }


@pytest.mark.parametrize(
    ("operation", "id_field", "name_field"),
    [("tasks.update", "task_id", "title"), ("leads.update", "lead_id", "name")],
)
def test_update_preview_shows_old_and_new(
    fake, operation, id_field, name_field
) -> None:
    preview = _preview(
        operation,
        {
            id_field: "t1",
            name_field: "Call Ada today",
            "description": "New description",
            "due_date": "2027-03-10",
            "tag": ["hot"],
            "remove_tag": ["warm"],
        },
    )
    assert preview["changes"] == {
        name_field: {"old": "Call Ada", "new": "Call Ada today"},
        "description": {"old": "Old description", "new": "New description"},
        "due_date": {"old": None, "new": "2027-03-10"},
        "tags": {
            "old": ["warm"],
            "new": ["hot"],
            "add": ["hot"],
            "remove": ["warm"],
        },
    }


def test_list_previews_show_names_and_descriptions(fake) -> None:
    update = _preview(
        "lists.update",
        {"list": "work", "name": "Work 2027", "description": "Done when: new"},
    )
    assert update["changes"] == {
        "name": {"old": "Work", "new": "Work 2027"},
        "description": {"old": "Done when: old", "new": "Done when: new"},
    }
    create = _preview(
        "lists.create", {"folder": "f1", "name": "Ideas", "description": "Parked"}
    )
    assert create["name"] == "Ideas"
    assert create["description"] == "Parked"


# ------------------------------------------------------------ tags (REV2-R5-017)


def test_update_changes_tags_through_the_tag_endpoints(fake) -> None:
    result = _confirmed(
        "tasks.update",
        {"task_id": "t1", "tag": ["hot lead/a"], "remove_tag": ["warm"]},
    )
    assert fake.writes() == [
        ("POST", "/task/t1/tag/hot%20lead%2Fa"),
        ("DELETE", "/task/t1/tag/warm"),
    ]
    assert result["status"] == "ok"
    assert result["result"]["tags"] == ["hot lead/a"]
    assert [item["outcome"] for item in result["result"]["tag_changes"]] == [
        "done",
        "done",
    ]


def test_a_failed_tag_is_partial_success(fake) -> None:
    fake.fail[("POST", "/task/t1/tag/bad")] = HTTPError("u", 400, "no", {}, None)
    result = _confirmed(
        "leads.update", {"lead_id": "t1", "status": "done", "tag": ["bad", "hot"]}
    )
    assert result["ok"] is True
    assert result["status"] == "partial"
    changes = result["result"]["tag_changes"]
    assert [(item["tag"], item["outcome"]) for item in changes] == [
        ("bad", "failed"),
        ("hot", "done"),
    ]
    assert result["result"]["status"] == "done"


def test_a_timed_out_tag_stops_the_rest_and_says_so(fake) -> None:
    fake.fail[("POST", "/task/t1/tag/b")] = TimeoutError()
    result = _confirmed("tasks.update", {"task_id": "t1", "tag": ["a", "b", "c"]})
    assert result["status"] == "partial"
    assert [item["outcome"] for item in result["result"]["tag_changes"]] == [
        "done",
        "uncertain",
        "not_attempted",
    ]


def test_nothing_confirmed_and_a_timeout_is_uncertain(fake) -> None:
    fake.fail[("POST", "/task/t1/tag/a")] = TimeoutError()
    result = _confirmed("tasks.update", {"task_id": "t1", "tag": ["a"]})
    assert result["error"]["code"] == "uncertain_outcome"
    assert result["error"]["retryable"] is False


def test_every_tag_refused_is_an_error(fake) -> None:
    fake.fail[("POST", "/task/t1/tag/a")] = HTTPError("u", 400, "no", {}, None)
    result = _confirmed("tasks.update", {"task_id": "t1", "tag": ["a"]})
    assert result["ok"] is False
    assert result["error"]["code"] == "vendor_error"


def test_a_failed_read_back_does_not_undo_the_report(fake) -> None:
    registry = _registry()
    raw = {"task_id": "t1", "tag": ["hot"]}
    token = _invoke(registry, "tasks.update", raw)["error"]["confirmation_id"]
    original = fake.__class__._answer

    def answer(method, path, body):
        value = original(fake, method, path, body)
        if method == "POST":
            fake.fail[("GET", "/task/t1")] = HTTPError("u", 429, "no", {}, None)
        return value

    prepared_reads = fake.calls.count(("GET", "/task/t1"))
    fake._answer = answer
    result = _invoke(registry, "tasks.update", raw, token)
    assert fake.calls.count(("GET", "/task/t1")) > prepared_reads
    assert result["ok"] is True
    assert result["result"]["tags"] is None
    assert "could not be read back" in result["result"]["hint"]


@pytest.mark.parametrize("name", [".", ".."])
def test_tag_names_that_change_the_request_path_are_refused(fake, name) -> None:
    with pytest.raises(ZcapError, match="invalid arguments"):
        _invoke(_registry(), "tasks.update", {"task_id": "t1", "remove_tag": [name]})


# ------------------------------------------------------------ dates (REV2-R5-018)

ZONES = ["Asia/Karachi", "Pacific/Auckland", "America/New_York", "Pacific/Honolulu"]


@pytest.mark.parametrize("zone", ZONES)
def test_a_date_set_in_clickup_reads_as_the_same_day(fake, zone) -> None:
    fake.timezone = zone
    fake.task["due_date"] = _ms(zone, 2027, 3, 10, 4)
    assert _read("tasks.get", {"task_id": "t1"})["task"]["due_date"] == "2027-03-10"
    assert _read("leads.get", {"lead_id": "t1"})["lead"]["due_date"] == "2027-03-10"


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("day", ["2027-03-14", "2027-04-04", "2027-11-07"])
def test_a_written_date_is_4am_of_that_day_and_reads_back(fake, zone, day) -> None:
    fake.timezone = zone
    _confirmed("tasks.update", {"task_id": "t1", "due_date": day})
    stored = datetime.fromtimestamp(int(fake.task["due_date"]) / 1000, ZoneInfo(zone))
    assert (stored.date().isoformat(), stored.hour) == (day, 4)
    assert _read("tasks.get", {"task_id": "t1"})["task"]["due_date"] == day


def test_configured_timezone_wins_and_search_bounds_use_it(fake) -> None:
    extra = {"timezone": "Asia/Karachi"}
    _read(
        "tasks.search",
        {"due_after": "2027-03-10", "due_before": "2027-03-12"},
        **extra,
    )
    query = fake.queries[fake.calls.index(("GET", "/team/1/task"))]
    assert query["due_date_gt"] == [_ms("Asia/Karachi", 2027, 3, 10)]
    assert query["due_date_lt"] == [_ms("Asia/Karachi", 2027, 3, 12)]
    assert ("GET", "/user") not in fake.calls


@pytest.mark.parametrize("zone", [None, "Mars/Olympus"])
def test_an_unknown_timezone_is_an_error_not_a_guess(fake, zone) -> None:
    fake.timezone = zone
    with pytest.raises(ZcapError, match="timezone"):
        _preview("tasks.update", {"task_id": "t1", "due_date": "2027-03-10"})
    assert fake.writes() == []


def test_a_task_without_dates_needs_no_timezone(fake) -> None:
    fake.timezone = None
    assert _confirmed("comments.create", {"task_id": "t1", "text": "hi"})["ok"]
    assert ("GET", "/user") not in fake.calls


# ------------------------------------------------------------ timeouts (REV2-R5-019)


@pytest.mark.parametrize(
    "failure",
    [TimeoutError(), OSError("reset"), HTTPError("u", 504, "late", {}, None)],
)
@pytest.mark.parametrize(
    ("operation", "raw", "write"),
    [
        (
            "comments.create",
            {"task_id": "t1", "text": "Called"},
            ("POST", "/task/t1/comment"),
        ),
        ("tasks.update", {"task_id": "t1", "status": "done"}, ("PUT", "/task/t1")),
        (
            "tasks.create",
            {"request_id": "R-1", "title": "x"},
            ("POST", "/list/901/task"),
        ),
        ("lists.update", {"list": "work", "name": "n"}, ("PUT", "/list/901")),
    ],
)
def test_a_write_that_timed_out_is_uncertain(
    fake, operation, raw, write, failure
) -> None:
    registry = _registry()
    token = _invoke(registry, operation, raw)["error"]["confirmation_id"]
    fake.fail[write] = failure
    with pytest.raises(ZcapError) as caught:
        _invoke(registry, operation, raw, token)
    rendered = envelope.fail(operation, caught.value)["error"]
    assert rendered["code"] == "uncertain_outcome"
    assert rendered["retryable"] is False
    assert fake.calls.count(write) == 1
