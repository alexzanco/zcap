import json
from urllib.parse import parse_qs, urlparse

import pytest

from clickupctl import clickup
from clickupctl.clickup import ClickUpWorkspace
from clickupctl.config import ClickUpctlConfig
from clickupctl.models import (
    CommentsListArgs,
    LeadsListArgs,
    TasksListArgs,
    TasksSearchArgs,
)
from zcap.errors import ConfigError


class Fake:
    """100 tasks a page; 25 comments a page, newest first, older via start/start_id."""

    def __init__(self, tasks=0, comments=0, *, ignore_start=False):
        self.tasks = [{"id": f"t{i}", "name": f"task {i}"} for i in range(tasks)]
        self.comments = [
            {"id": str(i), "comment_text": f"c{i}", "date": str(10_000 - i // 2)}
            for i in range(comments)
        ]
        self.ignore_start = ignore_start

    def __call__(self, request, _timeout):
        url = urlparse(request.full_url)
        query = parse_qs(url.query)
        if url.path.endswith("/comment"):
            first = 0
            if "start_id" in query and not self.ignore_start:
                assert "start" in query
                first = int(query["start_id"][0]) + 1
            return json.dumps({"comments": self.comments[first : first + 25]}).encode()
        page = int(query["page"][0])
        rows = self.tasks[page * 100 : (page + 1) * 100]
        last = (page + 1) * 100 >= len(self.tasks)
        return json.dumps({"tasks": rows, "last_page": last}).encode()


def workspace(fake):
    value = ClickUpctlConfig.model_validate(
        {
            "api_token": "pk_test",
            "workspace_id": "1",
            "lists": {"work": {"id": "901"}},
            "defaults": {"leads": "work", "tasks": "work"},
        }
    )
    return ClickUpWorkspace(value, "default", transport=fake, sleep=lambda _: None)


def follow(call, model, key, **args):
    ids, cursor, results = [], None, []
    while True:
        result = call(model(cursor=cursor, **args))
        results.append(result)
        ids += [row["id"] for row in result[key]]
        cursor = result["next_cursor"]
        assert result["truncated"] is (cursor is not None)
        if cursor is None:
            return ids, results


@pytest.mark.parametrize(
    ("method", "model", "key"),
    [
        ("list_leads", LeadsListArgs, "leads"),
        ("list_tasks", TasksListArgs, "tasks"),
        ("search_tasks", TasksSearchArgs, "tasks"),
    ],
)
@pytest.mark.parametrize(("count", "limit"), [(80, 25), (250, 30), (200, 100)])
def test_following_cursors_returns_every_row_once(method, model, key, count, limit):
    call = getattr(workspace(Fake(tasks=count)), method)
    ids, _ = follow(call, model, key, limit=limit)
    assert ids == [f"t{i}" for i in range(count)]


def test_plain_page_cursor_still_works_and_bad_cursors_are_refused():
    pipeline = workspace(Fake(tasks=150))
    result = pipeline.list_tasks(TasksListArgs(cursor="1"))
    assert result["tasks"][0]["id"] == "t100"
    for cursor in ("-1", "x", "1:", "1:-2", "1:2:3"):
        with pytest.raises(ConfigError, match="cursor"):
            pipeline.list_tasks(TasksListArgs(cursor=cursor))
        with pytest.raises(ConfigError, match="cursor"):
            pipeline.list_comments(CommentsListArgs(task_id="t0", cursor=cursor))


@pytest.mark.parametrize("count", [0, 25, 50, 90])
def test_comments_list_pages_through_every_comment(count):
    pipeline = workspace(Fake(comments=count))
    ids, results = follow(
        pipeline.list_comments, CommentsListArgs, "comments", task_id="t0", limit=50
    )
    assert ids == [str(i) for i in range(count)]
    assert results[0]["truncated"] is (count > 50)


def test_export_reads_every_comment():
    result = workspace(Fake(tasks=1, comments=90)).export()
    assert len(result["leads"][0]["_comments"]) == 90
    assert result["comments_complete"] is True
    assert result["incomplete_comment_task_ids"] == []


@pytest.mark.parametrize("ignore_start", [False, True])
def test_export_and_list_say_when_comments_are_missing(monkeypatch, ignore_start):
    if not ignore_start:
        monkeypatch.setattr(clickup, "_MAX_COMMENT_PAGES", 2)
    pipeline = workspace(Fake(tasks=1, comments=90, ignore_start=ignore_start))
    result = pipeline.export()
    assert result["comments_complete"] is False
    assert result["incomplete_comment_task_ids"] == ["t0"]
    assert result["leads"][0]["_comments_complete"] is False
    monkeypatch.setattr(clickup, "_MAX_COMMENT_PAGES", 1)
    page = pipeline.list_comments(CommentsListArgs(task_id="t0", limit=50))
    assert page["truncated"] is True
    assert page["next_cursor"] is None
    assert page["hint"]
