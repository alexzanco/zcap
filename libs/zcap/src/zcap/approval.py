"""Ask a person, on their phone, before an operation runs.

Experimental. It stops a careless agent, not one that works around it: whatever
runs as the same user can read the token and change the files. See
docs/approval.md.
"""

from __future__ import annotations

import dataclasses
import hashlib
import ipaddress
import json
import os
import secrets
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from decimal import Decimal
from enum import Enum
from pathlib import Path, PurePath
from typing import Any
from uuid import UUID

from pydantic import BaseModel, SecretBytes, SecretStr, networks
from pydantic_core import MultiHostUrl, Url

from zcap import envelope, policy, telegram
from zcap.audit import is_secret_key
from zcap.errors import ZcapError

TTL_SECONDS = 15 * 60
MAX_PENDING = 3
MESSAGE_LIMIT = 4096
# Telegram may restart its update numbers after a week without updates.
_OFFSET_SECONDS = 6 * 24 * 3600
_MAX_BATCHES = 50
_REDACTED = "[redacted]"
# Characters that are invisible but not in a "control" or "format" category.
_INVISIBLE = frozenset(
    map(
        chr,
        [0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0]
        + [*range(0x180B, 0x1810), *range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)],
    )
)

PENDING_SUGGESTION = (
    "Stop now and tell the person that a request waits on their phone. Run the "
    "same command again only later, after they have answered. Do not poll and "
    "do not change the command."
)


def visible(text: str) -> str:
    """Write control, bidirectional and invisible characters as escapes."""

    def show(char: str) -> str:
        category = unicodedata.category(char)
        if not (
            category in {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}
            or (category == "Zs" and char != " ")
            or char in _INVISIBLE
        ):
            return char
        point = ord(char)
        return f"\\u{point:04x}" if point <= 0xFFFF else f"\\U{point:08x}"

    return "".join(map(show, text))


def _members(value: object) -> dict[str, Any] | None:
    """Every stored field of a model or dataclass, including unserialized ones."""
    if isinstance(value, BaseModel):
        return {**value.__dict__, **(value.__pydantic_extra__ or {})}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: getattr(value, item.name) for item in dataclasses.fields(value)
        }
    return None


# Types whose text form is the whole value.
_AS_TEXT = (
    PurePath,
    date,
    datetime,
    clock_time,
    timedelta,
    UUID,
    Decimal,
    ipaddress.IPv4Address,
    ipaddress.IPv6Address,
    ipaddress.IPv4Network,
    ipaddress.IPv6Network,
    Url,
    MultiHostUrl,
    *(
        item
        for item in (
            getattr(networks, "_BaseUrl", None),
            getattr(networks, "_BaseMultiHostUrl", None),
        )
        if isinstance(item, type)
    ),
)


def exact(value: object) -> object:
    """Encode an argument so that two different values never look the same.

    Secrets are included: this form is only ever hashed. A type that cannot be
    encoded faithfully raises, and then nothing is approved.
    """
    if value is None or type(value) in (bool, int, str):
        return value
    if isinstance(value, Enum):
        return ["enum", exact(value.value)]
    if isinstance(value, SecretStr | SecretBytes):
        return ["secret", exact(value.get_secret_value())]
    if isinstance(value, bytes):
        return ["bytes", value.hex()]
    if isinstance(value, str | int | float):
        return ["scalar", repr(value)]
    members = _members(value)
    if members is not None:
        return ["model", exact(members)]
    if isinstance(value, Mapping):
        pairs = [[exact(key), exact(item)] for key, item in value.items()]
        return ["map", sorted(pairs, key=json.dumps)]
    if isinstance(value, list | tuple):
        return ["list", [exact(item) for item in value]]
    if isinstance(value, set | frozenset):
        return ["set", sorted((exact(item) for item in value), key=json.dumps)]
    if isinstance(value, _AS_TEXT):
        return [type(value).__name__, str(value)]
    raise TypeError(f"cannot bind an approval to a {type(value).__name__}")


def _secret_values(value: object) -> Iterator[str]:
    if isinstance(value, SecretStr | SecretBytes):
        secret = value.get_secret_value()
        yield (
            secret.decode("utf-8", "replace")
            if isinstance(secret, bytes)
            else str(secret)
        )
        return
    members = _members(value)
    if members is None and isinstance(value, Mapping):
        members = value
    if members is not None:
        for key, item in members.items():
            if is_secret_key(key) and isinstance(item, str):
                yield item
            yield from _secret_values(item)
    elif isinstance(value, list | tuple | set | frozenset):
        for item in value:
            yield from _secret_values(item)


def _shown(value: object, secret_values: frozenset[str]) -> object:
    """The readable form of a value, with secrets taken out."""

    def scrub(text: str) -> str:
        for secret in secret_values:
            if text == secret or (len(secret) >= 4 and secret in text):
                text = text.replace(secret, _REDACTED)
        return text

    if isinstance(value, Enum):
        return _shown(value.value, secret_values)
    if isinstance(value, SecretStr | SecretBytes):
        return _REDACTED
    if value is None or isinstance(value, bool | int | float):
        return _REDACTED if str(value) in secret_values else value
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, bytes):
        return scrub(repr(value))
    members = _members(value)
    if members is None and isinstance(value, Mapping):
        members = value
    if members is not None:
        shown: dict[str, object] = {}
        for key, item in members.items():
            name = scrub(str(key))
            if name in shown:
                raise ValueError("two fields would be shown under one name")
            shown[name] = (
                _REDACTED if is_secret_key(key) else _shown(item, secret_values)
            )
        return shown
    if isinstance(value, set | frozenset):
        return sorted((_shown(item, secret_values) for item in value), key=repr)
    if isinstance(value, list | tuple):
        return [_shown(item, secret_values) for item in value]
    return scrub(str(value))


def shown_arguments(args: BaseModel, configuration: BaseModel | None) -> Any:
    """The arguments a caller gave, with secrets taken out."""
    secret_values = frozenset(
        item for item in [*_secret_values(args), *_secret_values(configuration)] if item
    )
    return json.loads(
        json.dumps(_shown(args, secret_values), allow_nan=False, default=str)
    )


@dataclasses.dataclass(frozen=True)
class Batch:
    """The lines of a batch: their arguments, and what to show for each."""

    arguments: Sequence[BaseModel]
    rows: Sequence[Any]


def _line_shown(arguments: Any, preview: Any) -> Any:
    """The preview of a line, and every argument that it does not repeat."""
    if preview is None:
        return arguments
    if not isinstance(preview, dict) or "arguments" in preview:
        return {"arguments": arguments, "preview": preview}
    more = {
        key: value
        for key, value in arguments.items()
        if key not in preview or preview[key] != value
    }
    return {**preview, "arguments": more} if more else preview


def render_batch(
    batch: Batch,
    *,
    short_id: str,
    capability: str,
    operation: str,
    config_name: str,
    configuration: BaseModel | None,
    expires_at: float,
) -> tuple[str, str | None]:
    """The message for a batch, and the full list as a file if it is too long."""
    from zcap.batch import compact

    secret_values = frozenset(
        item
        for source in (*batch.arguments, configuration, *batch.rows)
        for item in _secret_values(source)
        if item
    )
    rows = [
        _line_shown(
            _shown(argument, secret_values),
            None if row is None else _shown(row, secret_values),
        )
        for argument, row in zip(batch.arguments, batch.rows, strict=False)
    ]
    view = compact(rows)

    def line(value: object) -> str:
        return visible(json.dumps(value, ensure_ascii=False, allow_nan=False))

    until = datetime.fromtimestamp(expires_at, UTC).strftime("%H:%M UTC")
    head = [
        f"zcap approval #{short_id}",
        f"tool: {visible(capability)}",
        f"operation: {visible(operation)}",
        f"configuration: {visible(config_name)}",
        f"items: {len(rows)}",
    ]
    if "same_for_all" in view:
        head.append(f"the same for all: {line(view['same_for_all'])}")
    listed = [f"{n}. {line(item)}" for n, item in enumerate(view["items"], start=1)]
    tail = ["One answer counts for all items.", f"expires: {until}"]
    text = "\n".join([*head, *listed, *tail])
    if _fits(text):
        return text, None
    note = f"The full list is in the file zcap-{short_id}.txt above. The first items:"
    short = "\n".join([*head, note, *listed[:5], *tail])
    if not _fits(short):
        short = "\n".join([*head, note.removesuffix(" The first items:"), *tail])
    return short, text


def render(
    *,
    short_id: str,
    capability: str,
    operation: str,
    config_name: str,
    args: BaseModel,
    hidden_fields: frozenset[str],
    configuration: BaseModel | None,
    preview: object,
    expires_at: float,
) -> str:
    """The plain text a person reads. Only its own layout has line breaks."""
    hidden = [getattr(args, name, None) for name in hidden_fields]
    secret_values = frozenset(
        item
        for item in [
            *_secret_values(args),
            *_secret_values(configuration),
            *_secret_values(preview),
            *(str(value) for value in hidden if value is not None),
        ]
        if item
    )
    arguments = {
        name: _REDACTED
        if name in hidden_fields or is_secret_key(name)
        else _shown(value, secret_values)
        for name, value in _members(args).items()
    }

    def block(value: object) -> str:
        text = json.dumps(value, ensure_ascii=False, indent=1, allow_nan=False)
        return "\n".join(visible(line) for line in text.split("\n"))

    until = datetime.fromtimestamp(expires_at, UTC).strftime("%H:%M UTC")
    return "\n".join(
        [
            f"zcap approval #{short_id}",
            f"tool: {visible(capability)}",
            f"operation: {visible(operation)}",
            f"configuration: {visible(config_name)}",
            "arguments:",
            block(arguments),
            "preview:",
            "none" if preview is None else block(_shown(preview, secret_values)),
            f"expires: {until}",
        ]
    )


@contextmanager
def _store() -> Iterator[sqlite3.Connection]:
    """The one request database of this account, behind a file lock.

    One lock and one database for every tool: a process may read the answer to
    another tool's request and has to keep it.
    """
    import fcntl

    home = policy.account_home()
    if home is None:
        raise telegram.ChannelError("this account has no home folder")
    folder = home / ".local" / "state" / "zcap"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder.chmod(0o700)
    lock = os.open(folder / "approvals.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path: Path = folder / "approvals.db"
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
        path.chmod(0o600)
        connection = sqlite3.connect(path, timeout=30)
        try:
            with connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, "
                    "digest TEXT NOT NULL, capability TEXT NOT NULL, state TEXT NOT "
                    "NULL, expires_at REAL NOT NULL, chat_id INTEGER NOT NULL, "
                    "message_id INTEGER)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS updates "
                    "(one INTEGER PRIMARY KEY, next INTEGER, at REAL)"
                )
                # Only a dead process can leave this state behind the lock.
                connection.execute(
                    "UPDATE requests SET state='failed' WHERE state='sending'"
                )
                connection.execute(
                    "DELETE FROM requests WHERE expires_at < ?", (time.time() - 86400,)
                )
            yield connection
        finally:
            connection.close()
    finally:
        os.close(lock)


def _apply(
    connection: sqlite3.Connection, update: dict, settings: telegram.Settings
) -> tuple[str, str] | None:
    """Record a button press from the configured person.

    Returns the callback id and what to tell the person, or ``None`` for anything
    that is not their button.
    """
    query = update.get("callback_query")
    if not isinstance(query, dict):
        return None
    try:
        callback_id = query["id"]
        sender = query["from"]["id"]
        chat = query["message"]["chat"]["id"]
        message_id = query["message"]["message_id"]
        answer, _, request_id = query["data"].partition(":")
    except (KeyError, TypeError, AttributeError):
        return None
    if sender != settings.sender_id or chat != settings.chat_id:
        return None
    now = time.time()
    match = (request_id, chat, message_id)
    where = "WHERE id=? AND chat_id=? AND message_id=?"
    if answer == "approve":
        changed = connection.execute(
            f"UPDATE requests SET state='approved' {where} "
            "AND state='pending' AND expires_at>?",
            (*match, now),
        ).rowcount
    elif answer == "refuse":
        # A refusal counts even when it is read late, and takes back an approval
        # that has not been used.
        changed = connection.execute(
            f"UPDATE requests SET state='refused', expires_at=? {where} "
            "AND state IN ('pending', 'approved')",
            (now + TTL_SECONDS, *match),
        ).rowcount
    else:
        return None
    return callback_id, "Recorded" if changed else "Too late or already answered"


def _poll(connection: sqlite3.Connection, settings: telegram.Settings) -> None:
    """Read every waiting update and store each decision before going on."""
    # Update numbers belong to one bot.
    prefix = settings.token.partition(":")[0]
    bot = int(prefix) if prefix.isascii() and prefix.isdigit() else 1
    row = connection.execute(
        "SELECT next, at FROM updates WHERE one=?", (bot,)
    ).fetchone()
    offset = row[0] if row and time.time() - row[1] < _OFFSET_SECONDS else None
    for _ in range(_MAX_BATCHES):
        payload: dict[str, Any] = {
            "timeout": 0,
            "limit": 100,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            payload["offset"] = offset
        updates = telegram.call(settings.api_url, settings.token, "getUpdates", payload)
        if updates == []:
            return
        try:
            offset = max(update["update_id"] for update in updates) + 1
            with connection:
                answered = [_apply(connection, update, settings) for update in updates]
                connection.execute(
                    "INSERT OR REPLACE INTO updates VALUES (?, ?, ?)",
                    (bot, offset, time.time()),
                )
        except (KeyError, TypeError, AttributeError, ValueError):
            raise telegram.ChannelError("Telegram sent an unreadable update") from None
        for callback_id, reply in filter(None, answered):
            try:
                telegram.call(
                    settings.api_url,
                    settings.token,
                    "answerCallbackQuery",
                    {"callback_query_id": callback_id, "text": reply},
                )
            except telegram.ChannelError:
                pass
    raise telegram.ChannelError("too many waiting Telegram updates; try again")


def _send(
    connection: sqlite3.Connection,
    settings: telegram.Settings,
    *,
    request_id: str,
    digest: str,
    capability: str,
    text: str,
    expires_at: float,
    attachment: str | None = None,
) -> None:
    if attachment is not None:
        # First, so that nobody can approve a list that did not arrive.
        telegram.call(
            settings.api_url,
            settings.token,
            "sendDocument",
            {"chat_id": settings.chat_id},
            document=(f"zcap-{request_id[:8]}.txt", attachment.encode()),
            timeout=30,
        )
    with connection:
        connection.execute(
            "INSERT INTO requests VALUES (?, ?, ?, 'sending', ?, ?, NULL)",
            (request_id, digest, capability, expires_at, settings.chat_id),
        )
    sent = telegram.call(
        settings.api_url,
        settings.token,
        "sendMessage",
        {
            "chat_id": settings.chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
            "reply_markup": {
                "inline_keyboard": [
                    [
                        {
                            "text": "Approve once",
                            "callback_data": f"approve:{request_id}",
                        },
                        {"text": "Refuse", "callback_data": f"refuse:{request_id}"},
                    ]
                ]
            },
        },
    )
    message_id = sent.get("message_id") if isinstance(sent, dict) else None
    if type(message_id) is not int:
        raise telegram.ChannelError("Telegram did not confirm the message")
    with connection:
        connection.execute(
            "UPDATE requests SET state='pending', message_id=? WHERE id=?",
            (message_id, request_id),
        )


def _fits(text: str) -> bool:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2 <= MESSAGE_LIMIT


def _claim(
    digest: str,
    capability: str,
    message: Callable[[str, float], str | tuple[str, str | None]],
) -> tuple[str, str | None, str]:
    """Return ``(state, request id, reason)``; ``used`` means: run it now, once."""
    settings = telegram.load_settings()
    with _store() as connection:
        _poll(connection, settings)
        now = time.time()
        row = connection.execute(
            "SELECT id, state FROM requests WHERE digest=? AND capability=? "
            "AND expires_at>? AND state!='failed' ORDER BY rowid DESC LIMIT 1",
            (digest, capability, now),
        ).fetchone()
        if row is not None and row[1] == "approved":
            with connection:
                used = connection.execute(
                    "UPDATE requests SET state='used' "
                    "WHERE id=? AND state='approved' AND expires_at>?",
                    (row[0], time.time()),
                ).rowcount
            if used == 1:
                return "used", row[0], ""
        elif row is not None and row[1] == "refused":
            return "refused", row[0], "the person refused this action"
        elif row is not None and row[1] == "pending":
            return "pending", row[0], "the request is still waiting for an answer"
        (waiting,) = connection.execute(
            "SELECT COUNT(*) FROM requests "
            "WHERE capability=? AND state='pending' AND expires_at>?",
            (capability, now),
        ).fetchone()
        if waiting >= MAX_PENDING:
            return (
                "unavailable",
                None,
                f"{MAX_PENDING} requests of this tool already wait for an answer",
            )
        request_id = secrets.token_hex(16)
        expires_at = now + TTL_SECONDS
        rendered = message(request_id[:8], expires_at)
        text, attachment = rendered if isinstance(rendered, tuple) else (rendered, None)
        if not _fits(text):
            return (
                "unavailable",
                None,
                "the action does not fit into one message; make it smaller",
            )
        _send(
            connection,
            settings,
            request_id=request_id,
            digest=digest,
            capability=capability,
            text=text,
            expires_at=expires_at,
            attachment=attachment,
        )
        return "pending", request_id, "a request was sent to the person's phone"


def authorize(
    rules: policy.Policy,
    *,
    capability: str,
    operation: str,
    mode: str,
    config_name: str,
    args: BaseModel,
    hidden_fields: frozenset[str],
    configuration: BaseModel | None,
    preview: object,
    artifact: Callable[[], str],
    record: Callable[[str, dict[str, Any]], None],
    batch: Batch | None = None,
) -> dict[str, Any]:
    """Apply the rules to one operation that is about to run.

    Returns what the audit log adds when it may run. Otherwise records why not and
    raises. ``artifact`` is the confirmation id of exactly what would run now.
    """

    def refuse(
        code: str,
        message: str,
        detail: dict[str, Any],
        suggestion: str | None = None,
    ) -> ZcapError:
        record(code, detail)
        return ZcapError(message, code=code, suggestion=suggestion)

    if rules.document is None:
        if mode == "read":
            return {}
        raise refuse(
            "policy_denied",
            f"the rules file {rules.path} cannot be used, so no change may run: "
            f"{rules.error}",
            {"reason": "invalid_rules"},
            "tell the person; only they should change the rules file",
        )
    decision, rule = rules.decide(capability, operation, mode)
    if decision in ("allow", "run"):
        return {"decided_by": "rule", "rule": rule}
    if decision == "never":
        raise refuse(
            "policy_denied",
            f"the rules do not allow {operation}",
            {"rule": rule},
            "do not run it another way; tell the person",
        )

    def message(short_id: str, expires_at: float) -> str | tuple[str, str | None]:
        common: dict[str, Any] = {
            "short_id": short_id,
            "capability": capability,
            "operation": operation,
            "config_name": config_name,
            "configuration": configuration,
            "expires_at": expires_at,
        }
        if batch is not None:
            return render_batch(batch, **common)
        return render(args=args, hidden_fields=hidden_fields, preview=preview, **common)

    try:
        bound = [exact(item) for item in batch.arguments] if batch else exact(args)
        # One database serves every tool, so the tool and operation are bound here.
        subject = [capability, operation, config_name, artifact(), bound]
        digest = hashlib.sha256(json.dumps(subject).encode()).hexdigest()
        state, request_id, reason = _claim(
            digest,
            capability,
            message,
        )
    except telegram.ChannelError as error:
        state, request_id, reason = "unavailable", None, str(error)
    except Exception as error:
        envelope.debug_traceback(error)
        state, request_id = "unavailable", None
        reason = f"unexpected {type(error).__name__}"
    detail: dict[str, Any] = {"rule": rule}
    if request_id is not None:
        detail["approval_id"] = request_id[:8]
    if state == "used":
        return {**detail, "decided_by": "phone"}
    if state == "pending":
        raise refuse(
            "approval_pending",
            f"nothing has run: {reason} (#{request_id[:8]})",
            detail,
            PENDING_SUGGESTION,
        )
    if state == "refused":
        raise refuse(
            "approval_denied",
            f"nothing has run: {reason}",
            {**detail, "reason": "refused"},
            "do not ask again and do not do it another way; tell the person",
        )
    raise refuse(
        "approval_unavailable",
        f"nothing has run: {reason}",
        detail,
        "tell the person; do not do it another way",
    )


def setup(
    *,
    api_url: str,
    input_line: Callable[[str], str],
    hidden_input: Callable[[str], str],
    emit: Callable[[str], None],
    wait: float = 180,
) -> None:
    """Ask a person for the bot token and find their chat. Writes the settings."""
    api_url = telegram.check_api_url(api_url)
    if api_url != telegram.API_URL:
        emit(f"Using the API address {visible(api_url)}, not Telegram's own.")
    token = telegram.check_token(hidden_input("Bot token (input is hidden): ").strip())
    bot = telegram.call(api_url, token, "getMe")
    username = bot.get("username") if isinstance(bot, dict) else None
    code = f"zcap-{secrets.token_hex(3)}"
    emit(
        f"From your phone, send this message to the bot "
        f"@{visible(str(username))}: {code}"
    )
    deadline = time.monotonic() + wait
    offset: int | None = None
    found: dict | None = None
    while found is None:
        if time.monotonic() > deadline:
            raise telegram.ChannelError("no such message arrived; run setup again")
        payload: dict[str, Any] = {
            "timeout": 5,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            payload["offset"] = offset
        updates = telegram.call(api_url, token, "getUpdates", payload, timeout=15)
        try:
            for update in updates:
                offset = update["update_id"] + 1
                message = update.get("message")
                if (
                    message
                    and str(message.get("text", "")).strip() == code
                    and message["chat"]["type"] == "private"
                    and type(message["chat"]["id"]) is int
                    and type(message["from"]["id"]) is int
                ):
                    found = message
        except (KeyError, TypeError, AttributeError):
            raise telegram.ChannelError("Telegram sent an unreadable update") from None
        if not updates:
            time.sleep(0.2)
    sender = found["from"]
    name = " ".join(
        str(sender[key]) for key in ("first_name", "last_name") if sender.get(key)
    )
    emit(
        f"The message came from {visible(name)!r} "
        f"(username {visible(str(sender.get('username')))}, user id {sender['id']}, "
        f"chat id {found['chat']['id']})."
    )
    reply = input_line("Only this person may approve. Is that you? [y/N]: ")
    if reply.strip().casefold() not in (
        "y",
        "yes",
    ):
        raise telegram.ChannelError("not confirmed; nothing was written")
    written = telegram.write_settings(
        telegram.Settings(token, found["chat"]["id"], sender["id"], api_url)
    )
    emit(f"wrote {written}")
    emit("Next: zcap approval test")


def send_test(*, emit: Callable[[str], None], wait: float = 120) -> bool:
    """Send one request that runs nothing and wait for the person's answer."""
    rules = policy.load()
    if rules is None:
        emit("rules file: none, so no tool asks for approval yet")
    else:
        emit(f"rules file: {rules.path}")
        if rules.error:
            emit(f"  it cannot be used, so every change is refused: {rules.error}")
        if os.access(rules.path, os.W_OK) or os.access(rules.path.parent, os.W_OK):
            emit("  this user can change it, and so can an agent run by this user")

    def message(short_id: str, expires_at: float) -> str:
        return (
            f"zcap approval #{short_id}\nThis is a test. Nothing runs, whatever "
            "you answer."
        )

    digest = secrets.token_hex(32)
    deadline = time.monotonic() + wait
    emit("sent a test request; answer it on your phone")
    while True:
        state, request_id, reason = _claim(digest, "zcap.test", message)
        if state == "used":
            emit("approved")
            return True
        if state != "pending":
            emit(reason)
            return False
        if time.monotonic() > deadline:
            with _store() as connection, connection:
                connection.execute(
                    "UPDATE requests SET state='failed' WHERE id=?", (request_id,)
                )
            emit("no answer")
            return False
        time.sleep(1)
