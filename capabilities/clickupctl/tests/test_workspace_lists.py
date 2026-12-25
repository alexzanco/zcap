"""Workspace hierarchy, raw list IDs, list create/update, search and --close."""

import json
from urllib.parse import parse_qs, urlparse

import pytest

from clickupctl.capability import clickupctl
from clickupctl.clickup import ClickUpWorkspace
from clickupctl.config import ClickUpctlConfig
from clickupctl.models import (
    CreateListArgs,
    HierarchyGetArgs,
    ListGetArgs,
    TasksSearchArgs,
    UpdateTaskArgs,
)
from zcap.errors import ConfigError
from zcap.runtime import CapabilityConfiguration

# Workspace "1" (personal) owns space "s1"; space "s9" belongs to another workspace.
ROUTES = {
    ("GET", "/team"): {"teams": [{"id": "1", "name": "Personal"}]},
    ("GET", "/team/1/space"): {"spaces": [{"id": "s1", "name": "Personal"}]},
    ("GET", "/space/s1/folder"): {
        "folders": [
            {
                "id": "f1",
                "name": "Schools",
                "lists": [{"id": "501", "name": "Relocation", "task_count": "3"}],
            }
        ]
    },
    ("GET", "/space/s1/list"): {"lists": [{"id": "900", "name": "Inbox"}]},
    ("GET", "/list/501"): {
        "id": "501",
        "name": "Relocation",
        "content": "Done when: rooms ready",
        "folder": {"id": "f1", "name": "Schools", "hidden": False},
        "space": {"id": "s1"},
        "statuses": [
            {"status": "to do", "type": "open"},
            {"status": "complete", "type": "closed"},
        ],
    },
    ("GET", "/list/777"): {"id": "777", "name": "Foreign", "space": {"id": "s9"}},
    ("GET", "/list/502"): {
        "id": "502",
        "name": "Inherits",
        "space": {"id": "s1"},
        "statuses": [],
    },
    ("GET", "/space/s1"): {
        "id": "s1",
        "statuses": [{"status": "done", "type": "closed"}],
    },
    ("GET", "/folder/f1"): {
        "id": "f1",
        "name": "Schools",
        "space": {"id": "s1"},
        "lists": [{"id": "501", "name": "Relocation"}],
    },
    ("GET", "/folder/f9"): {"id": "f9", "name": "Theirs", "space": {"id": "s9"}},
    ("POST", "/folder/f1/list"): {"id": "503", "name": "Deep Fundamentals"},
    ("PUT", "/list/501"): {"id": "501", "name": "Relocation"},
    ("GET", "/team/1/task"): {
        "tasks": [
            {
                "id": "t1",
                "name": "Sign lease",
                "status": {"status": "complete"},
                "list": {"id": "501"},
            }
        ],
        "last_page": True,
    },
    ("GET", "/task/t2"): {
        "id": "t2",
        "name": "Paint",
        "status": {"status": "to do"},
        "list": {"id": "502"},
        "date_updated": "1",
    },
    ("PUT", "/task/t2"): {"id": "t2", "name": "Paint", "status": {"status": "done"}},
}


def config(**extra):
    return ClickUpctlConfig.model_validate(
        {
            "api_token": "pk_test",
            "lists": {"inbox": {"id": "900"}},
            "defaults": {"tasks": "inbox"},
            **extra,
        }
    )


class Api:
    def __init__(self, routes=None):
        self.routes = {**ROUTES, **(routes or {})}
        self.calls = []

    def __call__(self, request, timeout):
        url = urlparse(request.full_url)
        path = url.path.removeprefix("/api/v2")
        body = json.loads(request.data) if request.data else None
        self.calls.append((request.get_method(), path, parse_qs(url.query), body))
        return json.dumps(self.routes[(request.get_method(), path)]).encode()


def workspace(api, **extra):
    return ClickUpWorkspace(config(**extra), "personal", transport=api)


def test_raw_list_id_resolves_inside_workspace_and_rejects_foreign() -> None:
    api = Api()
    detail = workspace(api).get_list(ListGetArgs(list="501"))["list"]
    assert detail["closed_status"] == "complete"
    assert detail["folder_name"] == "Schools"
    assert detail["description"] == "Done when: rooms ready"
    with pytest.raises(ConfigError, match="not in the configured ClickUp workspace"):
        workspace(Api()).get_list(ListGetArgs(list="777"))


def test_alias_still_resolves_without_workspace_calls() -> None:
    api = Api(
        {
            ("GET", "/list/900"): {
                "id": "900",
                "name": "Inbox",
                "space": {"id": "s1"},
                "statuses": [{"status": "x", "type": "closed"}],
            }
        }
    )
    assert (
        workspace(api).get_list(ListGetArgs(list="inbox"))["list"]["alias"] == "inbox"
    )
    assert [c[1] for c in api.calls] == ["/list/900"]


def test_several_workspaces_require_configured_workspace_id() -> None:
    api = Api({("GET", "/team"): {"teams": [{"id": "1"}, {"id": "2"}]}})
    with pytest.raises(ConfigError, match="set workspace_id"):
        workspace(api).get_hierarchy(HierarchyGetArgs())
    tree = workspace(Api(), workspace_id="1").get_hierarchy(HierarchyGetArgs())
    assert tree["workspace_id"] == "1"


def test_hierarchy_lists_spaces_folders_and_lists() -> None:
    tree = workspace(Api()).get_hierarchy(HierarchyGetArgs())
    space = tree["spaces"][0]
    assert space["folders"][0]["lists"][0] == {
        "id": "501",
        "name": "Relocation",
        "task_count": 3,
        "alias": None,
    }
    assert space["lists"][0]["alias"] == "inbox"


def test_list_create_refuses_duplicates_and_foreign_folders() -> None:
    with pytest.raises(ConfigError, match="already exists"):
        workspace(Api()).prepare_list_create(
            CreateListArgs(folder="f1", name="relocation")
        )
    with pytest.raises(ConfigError, match="not in the configured"):
        workspace(Api()).prepare_list_create(CreateListArgs(folder="f9", name="X"))
    with pytest.raises(ValueError, match="exactly one"):
        CreateListArgs(name="X")


def test_list_create_confirmation_then_dispatch(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    api = Api()
    monkeypatch.setattr(
        ClickUpWorkspace,
        "_urlopen",
        staticmethod(lambda request, timeout: api(request, timeout)),
    )
    registry = clickupctl.build_registry(CapabilityConfiguration("personal", config()))
    raw = {
        "folder": "f1",
        "name": "Deep Fundamentals",
        "description": "Done when: replan",
    }
    preview = registry.invoke(
        "lists.create",
        raw_args=raw,
        config_name="personal",
        dry_run=False,
        confirmation_id=None,
    )
    assert preview["error"]["code"] == "confirmation_required"
    assert not [c for c in api.calls if c[0] == "POST"]
    done = registry.invoke(
        "lists.create",
        raw_args=raw,
        config_name="personal",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )
    assert done["result"] == {"id": "503", "name": "Deep Fundamentals"}
    post = [c for c in api.calls if c[0] == "POST"]
    assert post == [
        (
            "POST",
            "/folder/f1/list",
            {},
            {"name": "Deep Fundamentals", "content": "Done when: replan"},
        )
    ]


def test_tasks_search_maps_filters_to_workspace_query() -> None:
    api = Api()
    page = workspace(api, timezone="UTC").search_tasks(
        TasksSearchArgs(
            lists=["501", "inbox"], done_after="2026-12-09", due_before="2026-12-11"
        )
    )
    assert page["tasks"][0]["list_id"] == "501"
    method, path, query, _ = api.calls[-1]
    assert path == "/team/1/task"
    assert query["list_ids[]"] == ["501", "900"]
    assert query["include_closed"] == ["true"]  # implied by --done-after
    assert query["date_done_gt"] == ["1796774400000"]
    assert query["due_date_lt"] == ["1796947200000"]


def test_task_close_resolves_inherited_closed_status() -> None:
    api = Api()
    prepared = workspace(api).prepare_task_update(
        UpdateTaskArgs(task_id="t2", close=True)
    )
    assert prepared.preview["closing_status"] == "done"  # from the space, list inherits
    with pytest.raises(ValueError, match="either --close or --status"):
        UpdateTaskArgs(task_id="t2", close=True, status="done")
