"""ClickUp REST provider adapter; vendor vocabulary stays inside this module."""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime
from os.path import commonprefix
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError

from clickupctl.config import ClickUpctlConfig
from clickupctl.create_state import CreateAttemptStore, CreateIdentity, digest_arguments
from clickupctl.models import (
    CommentsListArgs,
    CreateCommentArgs,
    CreateLeadArgs,
    CreateListArgs,
    CreateTaskArgs,
    HierarchyGetArgs,
    LeadGetArgs,
    LeadsExportArgs,
    LeadsListArgs,
    ListGetArgs,
    TaskGetArgs,
    TasksListArgs,
    TasksSearchArgs,
    UpdateLeadArgs,
    UpdateListArgs,
    UpdateTaskArgs,
)
from clickupctl.results import (
    Comment,
    CommentPage,
    FolderNode,
    Hierarchy,
    Lead,
    LeadMutationResult,
    LeadPage,
    LeadResult,
    ListDetail,
    ListMutationResult,
    ListRef,
    ListResult,
    PipelineExport,
    SpaceNode,
    TagChange,
    Task,
    TaskMutationResult,
    TaskPage,
    TaskResult,
    Workspace,
    WorkspacePage,
)
from zcap.errors import ConfigError, VendorError, VendorUnavailable, ZcapError
from zcap.operation import OperationOutcome, PreparedOperation

API = "https://api.clickup.com/api/v2"
_PRIORITIES = {"urgent": 1, "high": 2, "normal": 3, "low": 4}
_REVERSE_PRIORITIES = {str(value): key for key, value in _PRIORITIES.items()}
_LIST_ID = re.compile(r"^\d+$")
_MAX_SPACES = 50
_MAX_FOLDERS_PER_SPACE = 100
_MAX_COMMENT_PAGES = 200
# "page" or "page:offset"; a plain page number is the older cursor form.
_PAGE_CURSOR = re.compile(r"([0-9]{1,9})(?::([0-9]{1,9}))?")
# "date_ms:comment_id" of the last comment already returned.
_COMMENT_CURSOR = re.compile(r"([0-9]{1,20}):([A-Za-z0-9][A-Za-z0-9_-]{0,63})")


PREVIEW_VALUE_LIMIT = 300
# ClickUp keeps a date without a time at 4 am of the user's time zone.
_DATE_ONLY_HOUR = 4


def _bounded(text: str, start: int = 0) -> str:
    """At most PREVIEW_VALUE_LIMIT characters of `text`, with every cut marked."""
    kept = text[start : start + PREVIEW_VALUE_LIMIT]
    rest = len(text) - start - len(kept)
    return (
        (f"[cut: {start} characters]" if start else "")
        + kept
        + (f"[cut: {rest} more characters]" if rest > 0 else "")
    )


def _bounded_change(old: str | None, new: str) -> dict[str, str | None]:
    """Bound an old and a new value so that their first difference stays visible."""
    if old is None:
        return {"old": None, "new": _bounded(new)}
    common = len(commonprefix([old, new]))
    start = common - 50 if common > PREVIEW_VALUE_LIMIT - 100 else 0
    return {"old": _bounded(old, start), "new": _bounded(new, start)}


def _uncertain_write() -> VendorError:
    return VendorError(
        "ClickUp did not confirm the write; it may or may not have happened",
        code="uncertain_outcome",
        suggestion="read the item in ClickUp before repeating the command",
    )


def _page_position(cursor: str | None) -> tuple[int, int]:
    match = _PAGE_CURSOR.fullmatch(cursor or "0")
    if match is None:
        raise ConfigError("cursor must be a next_cursor value from a previous call")
    return int(match[1]), int(match[2] or 0)


def _page_slice(
    raw: dict[str, Any], rows: list[Any], page: int, offset: int, limit: int
) -> tuple[list[Any], str | None]:
    """Cut one result out of a provider page and name where the next one starts."""
    end = offset + limit
    if end < len(rows):
        return rows[offset:end], f"{page}:{end}"
    # Without a last_page flag, only an empty page proves the end.
    more_pages = not raw.get("last_page", not rows)
    return rows[offset:end], str(page + 1) if more_pages else None


class ClickUpWorkspace:
    def __init__(
        self,
        config: ClickUpctlConfig,
        config_name: str,
        *,
        transport: Callable[[urllib.request.Request, float], bytes] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        create_state: CreateAttemptStore | None = None,
    ) -> None:
        self.config = config
        self.config_name = config_name
        self.transport = transport or self._urlopen
        self.sleep = sleep
        self.create_state = create_state or CreateAttemptStore()
        self._space_ids: set[str] | None = None
        self._user_zone: ZoneInfo | None = None

    @staticmethod
    def _urlopen(request: urllib.request.Request, timeout: float) -> bytes:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        retries: int = 3,
    ) -> dict[str, Any]:
        url = API + path
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        data = (
            json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        )
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": self.config.api_token,
                "Content-Type": "application/json",
            },
        )
        attempts = retries if method == "GET" else 1
        for attempt in range(attempts):
            try:
                raw = self.transport(request, 30.0)
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise VendorError("ClickUp returned an invalid response")
                return value
            except urllib.error.HTTPError as error:
                if error.code in (401, 403):
                    raise ConfigError(
                        "ClickUp rejected the token — re-run: clickupctl setup"
                    ) from error
                if error.code == 404:
                    raise VendorError(
                        "ClickUp reported an unknown task, list, folder or space ID"
                    ) from error
                if error.code == 429:
                    retry_after = (
                        error.headers.get("Retry-After") if error.headers else None
                    )
                    message = "ClickUp rate limit reached; retry later"
                    if retry_after:
                        message += f" (Retry-After: {retry_after})"
                    raise VendorUnavailable(message) from error
                if error.code >= 500 and method == "GET" and attempt + 1 < attempts:
                    self.sleep(attempt + 1)
                    continue
                if method != "GET" and (error.code >= 500 or error.code == 408):
                    raise _uncertain_write() from error
                raise VendorError(
                    f"ClickUp request failed (HTTP {error.code})"
                ) from error
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                OSError,
                json.JSONDecodeError,
                UnicodeDecodeError,
            ) as error:
                if method != "GET":
                    raise _uncertain_write() from error
                if attempt + 1 < attempts:
                    self.sleep(attempt + 1)
                    continue
                raise VendorUnavailable("ClickUp is unavailable") from error
        raise VendorUnavailable("ClickUp is unavailable")

    @staticmethod
    def _timestamp(value: object) -> str | None:
        if value is None:
            return None
        try:
            return (
                datetime.fromtimestamp(int(str(value)) / 1000, UTC)
                .isoformat()
                .replace("+00:00", "Z")
            )
        except (TypeError, ValueError, OverflowError):
            return None

    def _zone(self) -> ZoneInfo:
        """The time zone ClickUp dates are read and written in."""
        if self._user_zone is None:
            name = self.config.timezone
            if name is None:
                user = self._request("GET", "/user").get("user")
                name = user.get("timezone") if isinstance(user, dict) else None
            try:
                if not isinstance(name, str) or not name:
                    raise ZoneInfoNotFoundError
                self._user_zone = ZoneInfo(name)
            except (ZoneInfoNotFoundError, ValueError, OSError) as error:
                raise ConfigError(
                    "the ClickUp user's time zone is unknown here, so dates cannot "
                    "be converted; set timezone: (for example Europe/Berlin) in the "
                    "clickupctl configuration"
                ) from error
        return self._user_zone

    def _project_due_date(self, value: object) -> str | None:
        if value is None:
            return None
        try:
            seconds = int(str(value)) / 1000
            return datetime.fromtimestamp(seconds, self._zone()).date().isoformat()
        except (TypeError, ValueError, OverflowError):
            return None

    def _local_ms(self, value: str, hour: int = 0) -> int:
        """Unix milliseconds of `hour` o'clock on a day in the user's time zone."""
        try:
            day = date.fromisoformat(value)
        except ValueError as error:
            raise ConfigError(f"not a calendar date: {value}") from error
        moment = datetime(day.year, day.month, day.day, hour, tzinfo=self._zone())
        return int(moment.timestamp() * 1000)

    @staticmethod
    def _render_priority(value: str) -> int:
        return _PRIORITIES[value]

    @staticmethod
    def _project_priority(value: object) -> str | None:
        # ClickUp returns {"id": "2", "priority": "high", ...}: the id is the
        # number, the "priority" key is the name.
        if isinstance(value, dict):
            name = value.get("priority")
            if name in _PRIORITIES:
                return str(name)
            value = value.get("id")
        return _REVERSE_PRIORITIES.get(str(value))

    def _lead(self, raw: Any, *, with_due: bool = True) -> Lead:
        """Project a task. After a write, skip the date: it may need a request."""
        try:
            if not isinstance(raw, dict):
                raise TypeError
            status = raw.get("status")
            if isinstance(status, dict):
                status = status.get("status")
            tags = raw.get("tags") or []
            if not isinstance(tags, list):
                raise TypeError
            description = raw.get("description")
            return Lead(
                id=str(raw.get("id")),
                name=str(raw.get("name", "")),
                status=status,
                priority=self._project_priority(raw.get("priority")),
                due_date=(
                    self._project_due_date(raw.get("due_date")) if with_due else None
                ),
                tags=[
                    str(tag.get("name"))
                    for tag in tags
                    if isinstance(tag, dict) and tag.get("name") is not None
                ],
                date_created=self._timestamp(raw.get("date_created")),
                date_updated=self._timestamp(raw.get("date_updated")),
                url=raw.get("url"),
                description=description,
            )
        except (TypeError, ValidationError) as error:
            raise VendorError("ClickUp returned an invalid lead response") from error

    def _task(
        self, raw: Any, list_alias: str | None = None, *, with_due: bool = True
    ) -> Task:
        try:
            if not isinstance(raw, dict):
                raise TypeError
            status = raw.get("status")
            if isinstance(status, dict):
                status = status.get("status")
            tags = raw.get("tags") or []
            if not isinstance(tags, list):
                raise TypeError
            raw_list = raw.get("list")
            list_id = raw_list.get("id") if isinstance(raw_list, dict) else None
            alias = list_alias or next(
                (
                    name
                    for name, item in self.config.lists.items()
                    if item.id == list_id
                ),
                None,
            )
            return Task(
                id=str(raw.get("id")),
                list_alias=alias,
                list_id=str(list_id) if list_id is not None else None,
                title=str(raw.get("name", "")),
                status=status,
                priority=self._project_priority(raw.get("priority")),
                due_date=(
                    self._project_due_date(raw.get("due_date")) if with_due else None
                ),
                tags=[
                    str(tag.get("name"))
                    for tag in tags
                    if isinstance(tag, dict) and tag.get("name") is not None
                ],
                date_created=self._timestamp(raw.get("date_created")),
                date_updated=self._timestamp(raw.get("date_updated")),
                url=raw.get("url"),
                description=raw.get("description"),
            )
        except (TypeError, ValidationError) as error:
            raise VendorError("ClickUp returned an invalid task response") from error

    @staticmethod
    def _comment(raw: Any) -> Comment:
        try:
            if not isinstance(raw, dict):
                raise TypeError
            author = raw.get("user")
            name = author.get("username") if isinstance(author, dict) else None
            text = raw.get("comment_text")
            return Comment(
                id=str(raw.get("id")),
                author=name,
                date=ClickUpWorkspace._timestamp(raw.get("date")),
                text=text[:2000] if isinstance(text, str) else None,
                text_truncated=isinstance(text, str) and len(text) > 2000,
            )
        except (TypeError, ValidationError) as error:
            raise VendorError("ClickUp returned an invalid comment response") from error

    def _resolve_list(
        self, requested: str | None, family: str
    ) -> tuple[str | None, str]:
        """Resolve a configured alias, or a raw list ID inside the workspace."""
        alias = requested or getattr(self.config.defaults, family)
        if alias is not None and alias in self.config.lists:
            return alias, self.config.lists[alias].id
        if alias is not None and _LIST_ID.fullmatch(alias):
            self._list_in_workspace(alias)
            return self._alias_for(alias), alias
        available = ", ".join(sorted(self.config.lists)) or "none"
        raise ConfigError(
            "select a ClickUp list with --list: a list ID (see: clickupctl hierarchy "
            f"get) or a configured alias; available aliases: {available}"
        )

    def _alias_for(self, list_id: str) -> str | None:
        return next(
            (name for name, item in self.config.lists.items() if item.id == list_id),
            None,
        )

    # ------------------------------------------------------------ workspace scope
    def _teams(self) -> list[dict[str, Any]]:
        teams = self._request("GET", "/team").get("teams") or []
        if not isinstance(teams, list):
            raise VendorError("ClickUp returned an invalid workspace list")
        return [team for team in teams if isinstance(team, dict)]

    def _workspace_id(self) -> str:
        if self.config.workspace_id:
            return self.config.workspace_id
        teams = self._teams()
        if len(teams) == 1:
            return str(teams[0].get("id"))
        raise ConfigError(
            "the token can see several ClickUp workspaces; set workspace_id in the "
            "configuration (see: clickupctl workspaces list)"
        )

    def _spaces(self) -> list[dict[str, Any]]:
        raw = self._request(
            "GET", f"/team/{self._workspace_id()}/space", params={"archived": "false"}
        )
        spaces = raw.get("spaces") or []
        if not isinstance(spaces, list):
            raise VendorError("ClickUp returned an invalid space list")
        return [space for space in spaces if isinstance(space, dict)]

    def _workspace_space_ids(self) -> set[str]:
        if self._space_ids is None:
            self._space_ids = {str(space.get("id")) for space in self._spaces()}
        return self._space_ids

    def _require_space(self, space_id: object, what: str) -> None:
        if space_id is None or str(space_id) not in self._workspace_space_ids():
            raise ConfigError(f"{what} is not in the configured ClickUp workspace")

    def _list_in_workspace(self, list_id: str) -> dict[str, Any]:
        raw = self._request("GET", f"/list/{list_id}")
        space = raw.get("space")
        self._require_space(
            space.get("id") if isinstance(space, dict) else None, f"list {list_id}"
        )
        return raw

    def verify_list(self, alias: str) -> dict[str, str]:
        _, list_id = self._resolve_list(alias, "leads")
        raw = self._list_in_workspace(list_id)
        identifier = raw.get("id")
        name = raw.get("name")
        if not isinstance(identifier, str) or not isinstance(name, str):
            raise VendorError("ClickUp returned an invalid ClickUp list response")
        return {"id": identifier, "name": name}

    def list_leads(self, args: LeadsListArgs) -> dict[str, Any]:
        _, list_id = self._resolve_list(args.list, "leads")
        page, offset = _page_position(args.cursor)
        raw = self._request(
            "GET",
            f"/list/{list_id}/task",
            params={
                "page": page,
                "include_closed": str(args.include_closed).lower(),
                "subtasks": "true",
                "statuses[]": args.status or [],
                "tags[]": args.tag or [],
            },
        )
        rows = raw.get("tasks") or []
        if not isinstance(rows, list):
            raise VendorError("ClickUp returned an invalid lead page")
        rows, next_cursor = _page_slice(raw, rows, page, offset, args.limit)
        leads = [self._lead(row) for row in rows]
        return LeadPage(
            leads=leads,
            total=len(leads),
            truncated=next_cursor is not None,
            next_cursor=next_cursor,
            hint="repeat leads list with --cursor NEXT_CURSOR" if next_cursor else None,
        ).model_dump(mode="json")

    def get_lead(self, args: LeadGetArgs) -> dict[str, Any]:
        return LeadResult(
            lead=self._lead(self._request("GET", f"/task/{args.lead_id}"))
        ).model_dump(mode="json")

    def _comment_rows(
        self,
        task_id: str,
        *,
        after: tuple[str, str] | None = None,
        want: int | None = None,
        pause: float = 0.0,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Read comments newest first, older than ``after`` (date_ms, comment id).

        Stops at ``want`` rows or at the end. The flag is False when older
        comments may exist but could not be read.
        """
        seen = {after[1]} if after else set()
        rows: list[dict[str, Any]] = []
        for _ in range(_MAX_COMMENT_PAGES):
            raw = self._request(
                "GET",
                f"/task/{task_id}/comment",
                params={"start": after[0], "start_id": after[1]} if after else None,
            )
            if pause:
                self.sleep(pause)
            page = raw.get("comments") or []
            if not isinstance(page, list) or not all(
                isinstance(row, dict) and row.get("id") is not None for row in page
            ):
                raise VendorError("ClickUp returned an invalid comment page")
            fresh = 0
            for row in page:
                if str(row["id"]) not in seen:
                    seen.add(str(row["id"]))
                    rows.append(row)
                    fresh += 1
            if not fresh:
                # Repeating anything but the reference comment means ClickUp did
                # not move on to older ones.
                return rows, all(after and str(row["id"]) == after[1] for row in page)
            if want is not None and len(rows) >= want:
                return rows, True
            date = str(page[-1].get("date"))
            if not date.isdigit():
                return rows, False
            after = (date, str(page[-1]["id"]))
        return rows, False

    def list_comments(self, args: CommentsListArgs) -> dict[str, Any]:
        after = None
        if args.cursor is not None:
            match = _COMMENT_CURSOR.fullmatch(args.cursor)
            if match is None:
                raise ConfigError(
                    "cursor must be a next_cursor value from a previous call"
                )
            after = (match[1], match[2])
        rows, complete = self._comment_rows(
            args.task_id, after=after, want=args.limit + 1
        )
        comments = [self._comment(row) for row in rows[: args.limit]]
        truncated = len(rows) > args.limit or not complete
        next_cursor = None
        if truncated and rows:
            last = rows[: args.limit][-1]
            candidate = f"{last.get('date')}:{last['id']}"
            if len(rows) > args.limit and _COMMENT_CURSOR.fullmatch(candidate):
                next_cursor = candidate
        hint = None
        if next_cursor:
            hint = "repeat comments list with --cursor NEXT_CURSOR"
        elif truncated:
            hint = "older comments could not be read; open the task in ClickUp"
        return CommentPage(
            comments=comments,
            total=len(comments),
            truncated=truncated,
            next_cursor=next_cursor,
            hint=hint,
        ).model_dump(mode="json")

    def export(self, args: LeadsExportArgs | None = None) -> dict[str, Any]:
        include_closed = True if args is None else args.include_closed
        _, list_id = self._resolve_list(args.list if args else None, "leads")
        leads: list[dict[str, Any]] = []
        page = 0
        while True:
            raw = self._request(
                "GET",
                f"/list/{list_id}/task",
                params={
                    "page": page,
                    "include_closed": str(include_closed).lower(),
                    "subtasks": "true",
                },
            )
            rows = raw.get("tasks") or []
            if not isinstance(rows, list):
                raise VendorError("ClickUp returned an invalid lead export page")
            leads.extend(row for row in rows if isinstance(row, dict))
            if raw.get("last_page", not rows) or not rows:
                break
            page += 1
        incomplete: list[str] = []
        for lead in leads:
            lead["_comments"], complete = self._comment_rows(
                str(lead.get("id")), pause=0.7
            )
            lead["_comments_complete"] = complete
            if not complete:
                incomplete.append(str(lead.get("id")))
        return PipelineExport(
            date=datetime.now(UTC).date().isoformat(),
            list_id=list_id,
            lead_count=len(leads),
            leads=leads,
            comments_complete=not incomplete,
            incomplete_comment_task_ids=incomplete,
        ).model_dump(mode="json")

    def _body(
        self,
        args: CreateLeadArgs | UpdateLeadArgs | CreateTaskArgs | UpdateTaskArgs,
    ) -> dict[str, Any]:
        """The Create Task or Update Task body; Update Task takes no tags."""
        body: dict[str, Any] = {}
        for field in ("name", "title", "description", "status", "priority", "due_date"):
            value = getattr(args, field, None)
            if value is None or field not in args.model_fields_set:
                continue
            if field == "priority":
                body[field] = self._render_priority(value)
            elif field == "due_date":
                body["due_date"] = self._local_ms(value, _DATE_ONLY_HOUR)
                body["due_date_time"] = False
            elif field == "title":
                body["name"] = value
            else:
                body[field] = value
        if isinstance(args, CreateLeadArgs | CreateTaskArgs) and args.tag:
            body["tags"] = args.tag
        return body

    @staticmethod
    def _create_digest(body: dict[str, Any], due_date: str | None) -> str:
        """Identify a create by its arguments, not by the time zone in use.

        The date enters as UTC midnight, the form earlier releases recorded.
        """
        if due_date is not None:
            midnight = datetime.fromisoformat(due_date).replace(tzinfo=UTC)
            body = {**body, "due_date": int(midnight.timestamp() * 1000)}
        return digest_arguments(body)

    @staticmethod
    def _create_values(
        args: CreateLeadArgs | CreateTaskArgs, name_field: str
    ) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for field in (name_field, "description", "status", "priority", "due_date"):
            value = getattr(args, field)
            if value is not None:
                values[field] = _bounded(value)
        if args.tag:
            values["tags"] = [_bounded(tag) for tag in args.tag]
        return values

    def _changes(
        self,
        args: UpdateLeadArgs | UpdateTaskArgs,
        name_field: str,
        current: Lead | Task,
        raw: dict[str, Any],
        body: dict[str, Any],
    ) -> dict[str, Any]:
        """Old and new value of every field the update writes."""
        old = {
            name_field: str(raw.get("name", "")),
            "description": raw.get("description") or None,
            "status": current.status,
            "priority": current.priority,
            "due_date": current.due_date,
        }
        new = {
            name_field: getattr(args, name_field),
            "description": args.description,
            "status": body.get("status"),
            "priority": args.priority,
            "due_date": args.due_date,
        }
        changes: dict[str, Any] = {
            field: _bounded_change(old[field], value)
            for field, value in new.items()
            if value is not None
        }
        add, remove = args.tag or [], args.remove_tag or []
        if add or remove:
            dropped = {tag.casefold() for tag in remove}
            after = [tag for tag in current.tags if tag.casefold() not in dropped]
            present = {tag.casefold() for tag in after}
            after += [tag for tag in add if tag.casefold() not in present]
            changes["tags"] = {
                key: [_bounded(tag) for tag in tags]
                for key, tags in (
                    ("old", current.tags),
                    ("new", after),
                    ("add", add),
                    ("remove", remove),
                )
            }
        return changes

    def _apply_update(
        self,
        task_id: str,
        body: dict[str, Any],
        args: UpdateLeadArgs | UpdateTaskArgs,
    ) -> tuple[Task, str, dict[str, Any]]:
        """Send the field update, then one request per tag.

        Returns the task, the outcome status and the tag part of the result.
        Nothing is retried. Once something has changed, a later failure is
        reported per tag instead of being raised.
        """
        raw = None
        if body:
            raw = self._request("PUT", f"/task/{task_id}", body=body)
        requested = [("add", "POST", tag) for tag in args.tag or []]
        requested += [("remove", "DELETE", tag) for tag in args.remove_tag or []]
        changes: list[TagChange] = []
        errors: list[ZcapError] = []
        stopped = False
        for action, method, tag in requested:
            outcome, message = "not_attempted", None
            if not stopped:
                path = f"/task/{task_id}/tag/{urllib.parse.quote(tag, safe='')}"
                try:
                    self._request(method, path)
                    outcome = "done"
                except ZcapError as error:
                    errors.append(error)
                    message = str(error)
                    uncertain = error.code == "uncertain_outcome"
                    outcome = "uncertain" if uncertain else "failed"
                    # A refused tag says nothing about the next one; an
                    # unreachable ClickUp does.
                    stopped = uncertain or isinstance(error, VendorUnavailable)
            changes.append(
                TagChange(tag=tag, action=action, outcome=outcome, error=message)
            )
        done = sum(change.outcome == "done" for change in changes)
        if errors and raw is None and not done:
            uncertain_error = next(
                (error for error in errors if error.code == "uncertain_outcome"), None
            )
            raise uncertain_error or errors[0]
        status = "ok" if done == len(changes) else "partial"
        extra: dict[str, Any] = {}
        hint = None
        tags = None
        if requested:
            try:
                fresh = self._request("GET", f"/task/{task_id}")
                tags = self._task(fresh, with_due=False).tags
                raw = fresh
            except ZcapError:
                hint = (
                    "the changes were sent, but the task could not be read back; "
                    "check it with tasks get"
                )
            extra = {
                "tags": tags,
                "tag_changes": [change.model_dump(mode="json") for change in changes],
                "hint": hint,
            }
        if raw is None:
            return Task(id=task_id, title=""), status, extra
        return self._task(raw, with_due=False), status, extra

    def prepare_lead_create(self, args: CreateLeadArgs) -> PreparedOperation:
        alias, list_id = self._resolve_list(args.list, "leads")
        body = self._body(args)
        identity = CreateIdentity(self.config_name, "lead", list_id, args.request_id)
        digest = self._create_digest(body, args.due_date)
        attempt = self.create_state.inspect(identity)
        if attempt.state != "absent" and attempt.argument_digest != digest:
            raise ConfigError(
                "request ID already names a ClickUp create with different content",
                code="idempotency_conflict",
            )
        if attempt.state == "dispatching":
            raise ConfigError(
                "create attempt has an uncertain outcome; inspect ClickUp before "
                "choosing a new request ID",
                code="uncertain_outcome",
            )

        def execute(context) -> OperationOutcome:
            current = self.create_state.inspect(identity)
            if current.state == "completed":
                raw = self._request("GET", f"/task/{current.provider_task_id}")
                lead = self._lead(raw, with_due=False)
                return OperationOutcome(
                    LeadMutationResult(
                        id=lead.id, url=lead.url, status=lead.status, existing=True
                    ).model_dump(mode="json")
                )
            self.create_state.claim(identity, digest)
            context.checkpoint(
                "create_claimed",
                {"list": alias, "list_id": list_id, "request_id": args.request_id},
            )
            lead = self._lead(
                self._request("POST", f"/list/{list_id}/task", body=body),
                with_due=False,
            )
            self.create_state.complete(identity, digest, lead.id)
            context.checkpoint(
                "lead_created", {"lead_id": lead.id, "request_id": args.request_id}
            )
            return OperationOutcome(
                LeadMutationResult(
                    id=lead.id, url=lead.url, status=lead.status
                ).model_dump(mode="json")
            )

        return PreparedOperation(
            preview={
                "operation": "create lead",
                "config": self.config_name,
                "list": alias,
                "list_id": list_id,
                "request_id": args.request_id,
                "values": self._create_values(args, "name"),
                "requested_fields": sorted(body),
            },
            fingerprint={
                "list": alias,
                "list_id": list_id,
                "request_id": args.request_id,
                "argument_digest": digest,
                "ledger_state": attempt.state,
            },
            execute=execute,
        )

    def prepare_update(self, args: UpdateLeadArgs) -> PreparedOperation:
        raw = self._request("GET", f"/task/{args.lead_id}")
        current = self._lead(raw)
        body = self._body(args)
        changes = self._changes(args, "name", current, raw, body)
        fields = sorted([*body, *(["tags"] if "tags" in changes else [])])

        def execute(context) -> OperationOutcome:
            context.checkpoint(
                "lead_update_dispatch",
                {"lead_id": args.lead_id, "requested_fields": fields},
            )
            task, status, extra = self._apply_update(args.lead_id, body, args)
            return OperationOutcome(
                LeadMutationResult(
                    id=task.id, url=task.url or current.url, status=task.status, **extra
                ).model_dump(mode="json"),
                status=status,
            )

        return PreparedOperation(
            preview={
                "operation": "update lead",
                "config": self.config_name,
                "lead_id": current.id,
                "current": {
                    "name": _bounded(current.name),
                    "status": current.status,
                    "due_date": current.due_date,
                },
                "changes": changes,
                "requested_fields": fields,
            },
            fingerprint={
                "lead_id": current.id,
                "date_updated": current.date_updated,
                "requested": body,
                "add_tags": args.tag,
                "remove_tags": args.remove_tag,
            },
            execute=execute,
        )

    def list_tasks(self, args: TasksListArgs) -> dict[str, Any]:
        alias, list_id = self._resolve_list(args.list, "tasks")
        page, offset = _page_position(args.cursor)
        raw = self._request(
            "GET",
            f"/list/{list_id}/task",
            params={
                "page": page,
                "include_closed": str(args.include_closed).lower(),
                "subtasks": "true",
                "statuses[]": args.status or [],
                "tags[]": args.tag or [],
            },
        )
        rows = raw.get("tasks") or []
        if not isinstance(rows, list):
            raise VendorError("ClickUp returned an invalid task page")
        rows, next_cursor = _page_slice(raw, rows, page, offset, args.limit)
        tasks = [self._task(row, alias) for row in rows]
        return TaskPage(
            tasks=tasks,
            total=len(tasks),
            truncated=next_cursor is not None,
            next_cursor=next_cursor,
            hint="repeat tasks list with --cursor NEXT_CURSOR" if next_cursor else None,
        ).model_dump(mode="json")

    def get_task(self, args: TaskGetArgs) -> dict[str, Any]:
        return TaskResult(
            task=self._task(self._request("GET", f"/task/{args.task_id}"))
        ).model_dump(mode="json")

    def prepare_task_create(self, args: CreateTaskArgs) -> PreparedOperation:
        alias, list_id = self._resolve_list(args.list, "tasks")
        body = self._body(args)
        identity = CreateIdentity(self.config_name, "task", list_id, args.request_id)
        digest = self._create_digest(body, args.due_date)
        attempt = self.create_state.inspect(identity)
        if attempt.state != "absent" and attempt.argument_digest != digest:
            raise ConfigError(
                "request ID already names a ClickUp create with different content",
                code="idempotency_conflict",
            )
        if attempt.state == "dispatching":
            raise ConfigError(
                "create attempt has an uncertain outcome; inspect ClickUp before "
                "choosing a new request ID",
                code="uncertain_outcome",
            )

        def execute(context) -> OperationOutcome:
            current = self.create_state.inspect(identity)
            if current.state == "completed":
                task = self._task(
                    self._request("GET", f"/task/{current.provider_task_id}"),
                    alias,
                    with_due=False,
                )
                return OperationOutcome(
                    TaskMutationResult(
                        id=task.id, url=task.url, status=task.status, existing=True
                    ).model_dump(mode="json")
                )
            self.create_state.claim(identity, digest)
            context.checkpoint(
                "create_claimed",
                {"list": alias, "list_id": list_id, "request_id": args.request_id},
            )
            task = self._task(
                self._request("POST", f"/list/{list_id}/task", body=body),
                alias,
                with_due=False,
            )
            self.create_state.complete(identity, digest, task.id)
            context.checkpoint(
                "task_created", {"task_id": task.id, "request_id": args.request_id}
            )
            return OperationOutcome(
                TaskMutationResult(
                    id=task.id, url=task.url, status=task.status
                ).model_dump(mode="json")
            )

        return PreparedOperation(
            preview={
                "operation": "create task",
                "config": self.config_name,
                "list": alias,
                "list_id": list_id,
                "request_id": args.request_id,
                "values": self._create_values(args, "title"),
                "requested_fields": sorted(body),
            },
            fingerprint={
                "list": alias,
                "list_id": list_id,
                "request_id": args.request_id,
                "argument_digest": digest,
                "ledger_state": attempt.state,
            },
            execute=execute,
        )

    def prepare_task_update(self, args: UpdateTaskArgs) -> PreparedOperation:
        raw = self._request("GET", f"/task/{args.task_id}")
        current = self._task(raw)
        body = self._body(args)
        if args.close:
            if current.list_id is None:
                raise VendorError(
                    "ClickUp task has no list; cannot resolve a closed status"
                )
            target = self._list_detail(self._request("GET", f"/list/{current.list_id}"))
            if target.closed_status is None:
                raise ConfigError(
                    "the task's list has no closed-type status; pass --status instead"
                )
            body["status"] = target.closed_status
        changes = self._changes(args, "title", current, raw, body)
        fields = sorted([*body, *(["tags"] if "tags" in changes else [])])
        preview = {
            "operation": "update task",
            "config": self.config_name,
            "task_id": current.id,
            "current": {
                "title": _bounded(current.title),
                "status": current.status,
                "due_date": current.due_date,
            },
            "changes": changes,
            "requested_fields": fields,
        }
        if args.close:
            preview["closing_status"] = body["status"]

        def execute(context) -> OperationOutcome:
            context.checkpoint(
                "task_update_dispatch",
                {"task_id": args.task_id, "requested_fields": fields},
            )
            task, status, extra = self._apply_update(args.task_id, body, args)
            return OperationOutcome(
                TaskMutationResult(
                    id=task.id, url=task.url or current.url, status=task.status, **extra
                ).model_dump(mode="json"),
                status=status,
            )

        return PreparedOperation(
            preview=preview,
            fingerprint={
                "task_id": current.id,
                "date_updated": current.date_updated,
                "requested": body,
                "add_tags": args.tag,
                "remove_tags": args.remove_tag,
            },
            execute=execute,
        )

    def prepare_comment(self, args: CreateCommentArgs) -> PreparedOperation:
        current = self._lead(
            self._request("GET", f"/task/{args.task_id}"), with_due=False
        )

        def execute(context) -> OperationOutcome:
            context.checkpoint("comment_dispatch", {"task_id": args.task_id})
            self._request(
                "POST",
                f"/task/{args.task_id}/comment",
                body={"comment_text": args.text},
            )
            return OperationOutcome(
                LeadMutationResult(
                    id=args.task_id, url=current.url, status=current.status
                ).model_dump(mode="json")
            )

        return PreparedOperation(
            preview={
                "operation": "create comment",
                "config": self.config_name,
                "task_id": current.id,
                "current": {
                    "name": _bounded(current.name),
                    "status": current.status,
                },
                "text": _bounded(args.text),
                "text_length": len(args.text),
            },
            fingerprint={
                "task_id": current.id,
                "date_updated": current.date_updated,
                "text_digest": digest_arguments(args.text),
            },
            execute=execute,
        )

    # ---------------------------------------------------- workspaces and hierarchy
    def list_workspaces(self) -> dict[str, Any]:
        rows = [
            Workspace(id=str(team.get("id")), name=str(team.get("name", "")))
            for team in self._teams()
        ]
        return WorkspacePage(workspaces=rows, total=len(rows)).model_dump(mode="json")

    def _list_ref(self, raw: Any) -> ListRef:
        if not isinstance(raw, dict):
            raise VendorError("ClickUp returned an invalid list")
        count = raw.get("task_count")
        identifier = str(raw.get("id"))
        return ListRef(
            id=identifier,
            name=str(raw.get("name", "")),
            task_count=int(count) if str(count).isdigit() else None,
            alias=self._alias_for(identifier),
        )

    def get_hierarchy(self, args: HierarchyGetArgs) -> dict[str, Any]:
        workspace_id = self._workspace_id()
        spaces = self._spaces()
        if args.space is not None:
            spaces = [space for space in spaces if str(space.get("id")) == args.space]
            if not spaces:
                raise ConfigError(
                    f"space {args.space} is not in the configured ClickUp workspace"
                )
        truncated = len(spaces) > _MAX_SPACES
        nodes: list[SpaceNode] = []
        for space in spaces[:_MAX_SPACES]:
            space_id = str(space.get("id"))
            folders_raw = (
                self._request(
                    "GET", f"/space/{space_id}/folder", params={"archived": "false"}
                ).get("folders")
                or []
            )
            lists_raw = (
                self._request(
                    "GET", f"/space/{space_id}/list", params={"archived": "false"}
                ).get("lists")
                or []
            )
            if not isinstance(folders_raw, list) or not isinstance(lists_raw, list):
                raise VendorError("ClickUp returned an invalid space hierarchy")
            truncated = truncated or len(folders_raw) > _MAX_FOLDERS_PER_SPACE
            folders = [
                FolderNode(
                    id=str(folder.get("id")),
                    name=str(folder.get("name", "")),
                    lists=[self._list_ref(item) for item in folder.get("lists") or []],
                )
                for folder in folders_raw[:_MAX_FOLDERS_PER_SPACE]
                if isinstance(folder, dict)
            ]
            nodes.append(
                SpaceNode(
                    id=space_id,
                    name=str(space.get("name", "")),
                    folders=folders,
                    lists=[self._list_ref(item) for item in lists_raw],
                )
            )
        return Hierarchy(
            workspace_id=workspace_id, spaces=nodes, truncated=truncated
        ).model_dump(mode="json")

    # ------------------------------------------------------------ lists
    def _list_detail(self, raw: dict[str, Any]) -> ListDetail:
        statuses = [
            item for item in raw.get("statuses") or [] if isinstance(item, dict)
        ]
        folder = raw.get("folder") if isinstance(raw.get("folder"), dict) else {}
        space = raw.get("space") if isinstance(raw.get("space"), dict) else {}
        if not statuses and space.get("id"):
            space_raw = self._request("GET", f"/space/{space.get('id')}")
            statuses = [
                item
                for item in space_raw.get("statuses") or []
                if isinstance(item, dict)
            ]
        closed = next(
            (
                str(item.get("status"))
                for item in statuses
                if item.get("type") == "closed"
            ),
            None,
        )
        content = raw.get("content")
        identifier = str(raw.get("id"))
        hidden_folder = bool(folder.get("hidden"))
        return ListDetail(
            id=identifier,
            name=str(raw.get("name", "")),
            alias=self._alias_for(identifier),
            description=content[:2000]
            if isinstance(content, str) and content
            else None,
            folder_id=None
            if hidden_folder or not folder.get("id")
            else str(folder["id"]),
            folder_name=None if hidden_folder else folder.get("name"),
            space_id=str(space["id"]) if space.get("id") else None,
            statuses=[str(item.get("status")) for item in statuses],
            closed_status=closed,
        )

    def get_list(self, args: ListGetArgs) -> dict[str, Any]:
        _, list_id = self._resolve_list(args.list, "tasks")
        raw = self._request("GET", f"/list/{list_id}")
        return ListResult(list=self._list_detail(raw)).model_dump(mode="json")

    def prepare_list_create(self, args: CreateListArgs) -> PreparedOperation:
        if args.folder is not None:
            folder = self._request("GET", f"/folder/{args.folder}")
            space = folder.get("space") if isinstance(folder.get("space"), dict) else {}
            self._require_space(space.get("id"), f"folder {args.folder}")
            parent = {"folder": args.folder, "folder_name": folder.get("name")}
            siblings = folder.get("lists") or []
            path = f"/folder/{args.folder}/list"
        else:
            self._require_space(args.space, f"space {args.space}")
            siblings = (
                self._request(
                    "GET", f"/space/{args.space}/list", params={"archived": "false"}
                ).get("lists")
                or []
            )
            parent = {"space": args.space}
            path = f"/space/{args.space}/list"
        names = sorted(
            str(item.get("name", "")) for item in siblings if isinstance(item, dict)
        )
        if any(name.casefold() == args.name.casefold() for name in names):
            raise ConfigError(
                f"a list named {args.name!r} already exists there; use lists get or "
                "lists update instead",
                code="invalid_input",
            )
        body: dict[str, Any] = {"name": args.name}
        if args.description is not None:
            body["content"] = args.description

        def execute(context) -> OperationOutcome:
            context.checkpoint(
                "list_create_dispatch", {**parent, "name_length": len(args.name)}
            )
            raw = self._request("POST", path, body=body)
            identifier = raw.get("id")
            if not identifier:
                raise VendorError("ClickUp returned an invalid created list")
            context.checkpoint("list_created", {"list_id": str(identifier)})
            return OperationOutcome(
                ListMutationResult(
                    id=str(identifier), name=str(raw.get("name", args.name))
                ).model_dump(mode="json")
            )

        return PreparedOperation(
            preview={
                "operation": "create list",
                "config": self.config_name,
                **parent,
                "name": args.name,
                "description": (
                    None if args.description is None else _bounded(args.description)
                ),
                "existing_sibling_lists": len(names),
            },
            fingerprint={"parent": parent, "body": body, "siblings": names},
            execute=execute,
        )

    def prepare_list_update(self, args: UpdateListArgs) -> PreparedOperation:
        _, list_id = self._resolve_list(args.list, "tasks")
        raw_current = self._request("GET", f"/list/{list_id}")
        current = self._list_detail(raw_current)
        body: dict[str, Any] = {}
        if args.name is not None:
            body["name"] = args.name
        if args.description is not None:
            body["content"] = args.description

        def execute(context) -> OperationOutcome:
            context.checkpoint(
                "list_update_dispatch",
                {"list_id": list_id, "requested_fields": sorted(body)},
            )
            raw = self._request("PUT", f"/list/{list_id}", body=body)
            return OperationOutcome(
                ListMutationResult(
                    id=list_id, name=str(raw.get("name", current.name))
                ).model_dump(mode="json")
            )

        changes = {}
        if args.name is not None:
            changes["name"] = _bounded_change(current.name, args.name)
        if args.description is not None:
            changes["description"] = _bounded_change(
                raw_current.get("content") or None, args.description
            )

        return PreparedOperation(
            preview={
                "operation": "update list",
                "config": self.config_name,
                "list_id": list_id,
                "current_name": current.name,
                "changes": changes,
                "requested_fields": sorted(body),
            },
            fingerprint={
                "list_id": list_id,
                "current": {"name": current.name, "description": current.description},
                "requested": body,
            },
            execute=execute,
        )

    # ------------------------------------------------------------ cross-list search
    def search_tasks(self, args: TasksSearchArgs) -> dict[str, Any]:
        page, offset = _page_position(args.cursor)
        list_ids = [self._resolve_list(ref, "tasks")[1] for ref in args.lists or []]
        include_closed = args.include_closed or args.done_after is not None
        params: dict[str, Any] = {
            "page": page,
            "include_closed": str(include_closed).lower(),
            "subtasks": "true",
            "list_ids[]": list_ids,
            "statuses[]": args.status or [],
        }
        for flag, key in (
            ("due_before", "due_date_lt"),
            ("due_after", "due_date_gt"),
            ("done_after", "date_done_gt"),
            ("updated_after", "date_updated_gt"),
        ):
            value = getattr(args, flag)
            if value is not None:
                params[key] = self._local_ms(value)
        raw = self._request("GET", f"/team/{self._workspace_id()}/task", params=params)
        rows = raw.get("tasks") or []
        if not isinstance(rows, list):
            raise VendorError("ClickUp returned an invalid task page")
        rows, next_cursor = _page_slice(raw, rows, page, offset, args.limit)
        tasks = [self._task(row) for row in rows]
        return TaskPage(
            tasks=tasks,
            total=len(tasks),
            truncated=next_cursor is not None,
            next_cursor=next_cursor,
            hint="repeat tasks search with --cursor NEXT_CURSOR"
            if next_cursor
            else None,
        ).model_dump(mode="json")
