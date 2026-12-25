import json
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import pytest

from clickupctl.clickup import ClickUpWorkspace
from clickupctl.config import ClickUpctlConfig
from clickupctl.models import (
    CreateTaskArgs,
    LeadsListArgs,
    TasksListArgs,
    UpdateTaskArgs,
)
from zcap.errors import ConfigError, VendorError, VendorUnavailable


def pipeline(transport, **kwargs):
    return ClickUpWorkspace(
        ClickUpctlConfig.model_validate(
            {
                "api_token": "pk_test",
                "lists": {"leads": {"id": "901"}},
                "defaults": {"leads": "leads", "tasks": "leads"},
                "timezone": "UTC",
            }
        ),
        "default",
        transport=transport,
        **kwargs,
    )


def test_list_encodes_cyrillic_filters_and_projects_cursor() -> None:
    requests = []
    result = pipeline(
        lambda request, timeout: (
            requests.append(request)
            or json.dumps(
                {
                    "tasks": [
                        {
                            "id": "1",
                            "name": "Ada",
                            "status": {"status": "NEW"},
                            "priority": {
                                "color": "#f8ae00",
                                "id": "2",
                                "orderindex": "2",
                                "priority": "high",
                            },
                            "due_date": "1785369600000",
                            "date_updated": "1785369600000",
                        }
                    ],
                    "last_page": False,
                }
            ).encode()
        )
    ).list_leads(LeadsListArgs(status=["NEW"], tag=["music"], limit=10, cursor="2"))
    query = parse_qs(urlparse(requests[0].full_url).query)
    assert query["statuses[]"] == ["NEW"]
    assert query["tags[]"] == ["music"]
    assert query["page"] == ["2"]
    assert result["next_cursor"] == "3"
    assert result["leads"][0]["priority"] == "high"
    assert result["leads"][0]["due_date"] == "2026-07-30"


def test_provider_errors_translate_and_only_get_retries() -> None:
    calls = []

    def unavailable(_request, _timeout):
        calls.append(1)
        raise OSError("down")

    with pytest.raises(VendorUnavailable):
        pipeline(unavailable, sleep=lambda _: None).verify_list("leads")
    assert len(calls) == 3
    with pytest.raises(ConfigError, match="re-run: clickupctl setup"):
        pipeline(
            lambda request, timeout: (_ for _ in ()).throw(
                HTTPError(request.full_url, 401, "no", {}, None)
            )
        ).verify_list("leads")
    with pytest.raises(VendorError, match="unknown"):
        pipeline(
            lambda request, timeout: (_ for _ in ()).throw(
                HTTPError(request.full_url, 404, "no", {}, None)
            )
        ).verify_list("leads")
    calls.clear()
    with pytest.raises(VendorError) as write:
        pipeline(unavailable, sleep=lambda _: None)._request("POST", "/task/1")
    assert write.value.code == "uncertain_outcome"
    assert len(calls) == 1
    with pytest.raises(VendorUnavailable, match="rate limit"):
        pipeline(
            lambda request, timeout: (_ for _ in ()).throw(
                HTTPError(request.full_url, 429, "no", {"Retry-After": "3"}, None)
            )
        ).verify_list("leads")


def test_export_paces_comment_fetches() -> None:
    sleeps = []

    def transport(request, _timeout):
        if "/comment" in request.full_url:
            return b'{"comments": []}'
        return b'{"tasks": [{"id":"1"}, {"id":"2"}], "last_page": true}'

    result = pipeline(transport, sleep=sleeps.append).export()
    assert result["lead_count"] == 2
    assert sleeps == [0.7, 0.7]


def test_tasks_resolve_defaults_and_render_bounded_task_models() -> None:
    result = pipeline(
        lambda _request, _timeout: json.dumps(
            {
                "tasks": [
                    {
                        "id": "task-1",
                        "name": "Follow up",
                        "description": "x" * 2001,
                        "status": {"status": "OPEN"},
                    }
                ],
                "last_page": True,
            }
        ).encode()
    ).list_tasks(TasksListArgs())
    assert result["tasks"][0]["title"] == "Follow up"
    assert result["tasks"][0]["list_alias"] == "leads"
    assert result["tasks"][0]["description_truncated"] is True
    with pytest.raises(ValueError, match="at least one task field"):
        UpdateTaskArgs(task_id="task-1")
    assert CreateTaskArgs(request_id="TASK-1", title="Follow up").title == "Follow up"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            {"color": "#f8ae00", "id": "2", "orderindex": "2", "priority": "high"},
            "high",
        ),
        ({"id": "1", "priority": "urgent"}, "urgent"),
        ({"id": "4"}, "low"),
        (None, None),
    ],
)
def test_priority_projects_clickups_priority_object(raw, expected) -> None:
    # ClickUp's live task payload names the priority under "priority" and its
    # number under "id"; reading the name as a number lost every priority.
    assert ClickUpWorkspace._project_priority(raw) == expected
