"""Derived audited, read-only command surface for WhatsApp Web."""

from __future__ import annotations

import io
import subprocess
import sys
import time
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from wactl.browser import LOGIN_SYNC_SECONDS, SEL, WaBrowser, check_chromium
from wactl.config import WaAccount, WactlConfig
from wactl.parsing import is_phone_query
from wactl.results import (
    Account,
    AccountsResult,
    Chat,
    ChatList,
    Message,
    MessagePage,
    NumberCheck,
    SessionStatus,
)
from zcap import Capability, CapabilityConfiguration, config, doctor
from zcap.errors import ConfigError, VendorUnavailable
from zcap.runtime import OnboardingMode, OperationRequest
from zcap.setup import SetupAbort, SetupContext

_MARKS_READ = "Opening a chat marks it read; the sender may get read receipts."


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AccountsAddArgs(Args):
    name: str
    label: str | None = None


class AccountArgs(Args):
    account: str


class ChatsListArgs(AccountArgs):
    limit: Annotated[int, Field(ge=1, le=50)] = 20
    unread_only: bool = False


class MessagesFetchArgs(AccountArgs):
    chat: str
    limit: Annotated[int, Field(ge=1, le=200)] = 50


class NumbersCheckArgs(AccountArgs):
    number: str


wactl = Capability(
    "wactl",
    config=WactlConfig,
    description=(
        "Audited WhatsApp Web access that sends no messages; opening a chat "
        "marks it read."
    ),
    doctor_checks=(
        lambda: doctor.check_importable("playwright"),
        lambda: doctor.check_importable("segno"),
        check_chromium,
    ),
    onboarding_config=WactlConfig.for_onboarding,
)
wactl.dependency(
    WaBrowser,
    lambda binding: WaBrowser(binding.value, config_name=binding.name),
)


def _account_audit(args: AccountArgs) -> dict[str, object]:
    return {"account": args.account}


def _chats_audit(args: ChatsListArgs) -> dict[str, object]:
    return {
        "account": args.account,
        "limit": args.limit,
        "unread_only": args.unread_only,
    }


def _messages_audit(args: MessagesFetchArgs) -> dict[str, object]:
    return {
        "account": args.account,
        "chat_query_kind": "phone" if is_phone_query(args.chat) else "name",
        "limit": args.limit,
    }


@wactl.read(returns=AccountsResult)
def accounts_list(binding: CapabilityConfiguration[WactlConfig]):
    """List configured WhatsApp account names and labels."""
    return AccountsResult(
        accounts=[
            Account(name=name, label=value.label)
            for name, value in sorted(binding.value.accounts.items())
        ]
    )


@wactl.mutation(
    onboarding=OnboardingMode.IF_CONFIG_MISSING,
    noncanonical_reason="Add binds a local WhatsApp account for guided setup.",
    audit=lambda args: {"account": args.name},
    returns=AccountsResult,
)
def accounts_add(args: AccountsAddArgs, binding: CapabilityConfiguration[WactlConfig]):
    """Add an account after login; normally driven by wactl setup.

    Standalone use is harmless, but the session remains unavailable until a human
    scans WhatsApp's login QR through setup.
    """
    config.validate_local_name(args.name, kind="account")
    if args.name in binding.value.accounts:
        raise ConfigError(f"WhatsApp account already configured: {args.name!r}")
    accounts = dict(binding.value.accounts)
    accounts[args.name] = WaAccount(label=args.label)
    updated = WactlConfig.model_validate({"accounts": accounts})
    config.write_config("wactl", binding.name, updated)
    return AccountsResult(
        accounts=[
            Account(name=name, label=value.label)
            for name, value in sorted(updated.accounts.items())
        ]
    )


@wactl.read(
    audit=_account_audit,
    noncanonical_reason="Status is the conventional session-health query.",
    returns=SessionStatus,
)
def session_status(args: AccountArgs, browser: WaBrowser):
    """Report whether one configured account's persisted session is logged in."""
    state = browser.state(args.account)
    return SessionStatus(account=args.account, logged_in=state == "chats", state=state)


@wactl.read(audit=_chats_audit, returns=ChatList)
def chats_list(args: ChatsListArgs, browser: WaBrowser):
    """List recent chats, optionally only those with unread messages."""
    rows, truncated = browser.list_chats(args.account, args.limit, args.unread_only)
    chats = [Chat.from_raw(item) for item in rows]
    return ChatList(
        account=args.account,
        total=len(chats),
        chats=chats,
        truncated=truncated,
        hint=(
            "not every chat was returned; raise --limit (at most 50) to see more"
            if truncated
            else None
        ),
    )


@wactl.read(
    audit=_messages_audit,
    noncanonical_reason="Fetch denotes bounded provider retrieval into a message page.",
    returns=MessagePage,
)
def messages_fetch(args: MessagesFetchArgs, browser: WaBrowser):
    """Fetch messages by exact chat name or number; this marks the chat read."""
    raw = browser.fetch_messages(args.account, args.chat, args.limit)
    messages = [Message.from_raw(item) for item in raw]
    return MessagePage(
        account=args.account,
        chat=args.chat,
        total=len(messages),
        messages=messages,
        truncated=len(messages) >= args.limit,
        chat_opened=True,
        notice=_MARKS_READ,
    )


@wactl.read(
    audit=_account_audit,
    noncanonical_reason="Check is the vendor's best-effort number lookup term.",
    returns=NumberCheck,
)
def numbers_check(args: NumbersCheckArgs, browser: WaBrowser):
    """Best-effort phone check; a number on WhatsApp has its chat marked read."""
    found = browser.check_number(args.account, args.number)
    return NumberCheck(
        account=args.account,
        number=args.number,
        on_whatsapp=found,
        chat_opened=found,
        notice=_MARKS_READ if found else None,
    )


def _qr_path(config_name: str, account: str) -> Path:
    config_name = config.validate_local_name(config_name, kind="configuration")
    account = config.validate_local_name(account, kind="account")
    state = config.state_dir("wactl")
    raw_parent = state / "qr"
    if raw_parent.is_symlink():
        raise ConfigError(f"QR parent must not be a symlink: {raw_parent}")
    parent = raw_parent.resolve()
    if not parent.is_relative_to(state):
        raise ConfigError(f"QR parent resolves outside state: {parent}")
    parent.mkdir(parents=True, exist_ok=True)
    parent.chmod(0o700)
    raw_configuration = parent / config_name
    if raw_configuration.is_symlink():
        raise ConfigError(
            f"QR configuration must not be a symlink: {raw_configuration}"
        )
    configuration = raw_configuration.resolve()
    if not configuration.is_relative_to(parent):
        raise ConfigError(f"QR configuration resolves outside state: {configuration}")
    configuration.mkdir(parents=True, exist_ok=True)
    configuration.chmod(0o700)
    raw_path = configuration / f"{account}.png"
    if raw_path.is_symlink():
        raise ConfigError(f"QR path must not be a symlink: {raw_path}")
    path = raw_path.resolve()
    if not path.is_relative_to(configuration):
        raise ConfigError(f"QR path resolves outside state: {path}")
    return path


_WARNING = (
    "EXPERIMENTAL: wactl automates WhatsApp Web. WhatsApp's terms restrict "
    "automated access and your account can be banned. Use only your own account. "
    "wactl is read-only: it sends no messages, but opening a chat marks it read."
)


def _setup(context: SetupContext) -> None:
    context.say(_WARNING)
    chromium = check_chromium()
    if not chromium.ok:
        if not context.confirm(
            "Chromium for Playwright is not installed (~170 MB). Install now?"
        ):
            raise SetupAbort("Chromium is required for wactl setup")
        context.say("Installing Chromium for Playwright…")
        completed = subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if completed.returncode != 0:
            raise SetupAbort("Chromium installation failed")

    name = context.ask("Configuration name", default="default")
    account = context.ask("WhatsApp account name", default="default")
    try:
        config.validate_local_name(name, kind="configuration")
        config.validate_local_name(account, kind="account")
    except ConfigError as error:
        raise SetupAbort(str(error)) from error
    configuration = WactlConfig.for_onboarding()
    path = config.config_path("wactl", name)
    if path.exists():
        try:
            loaded = config.load_config("wactl", name, WactlConfig)
            configuration = loaded
        except ConfigError as error:
            raise SetupAbort(str(error)) from error
    if account in configuration.accounts and not context.confirm(
        f"account {account!r} is already configured — re-login into the same profile?"
    ):
        raise SetupAbort("keeping existing login")

    terminal_qr = context.confirm(
        "Render the login QR here in the terminal? (No opens a visible browser window)",
        default=True,
    )
    browser = WaBrowser(configuration, config_name=name)
    png = _qr_path(name, account)
    rendered_payload: str | None = None
    screenshot_written = False
    logged_in = False
    try:
        with browser.open_login(account, headed=not terminal_qr) as page:
            initial = browser.login_state(page)
            if initial == "unknown":
                raise SetupAbort("WhatsApp Web did not reach a QR login screen")
            if initial == "chats":
                context.say("already logged in")
                logged_in = True
            else:
                if terminal_qr:
                    context.say(
                        "Scan with WhatsApp → Settings → Linked devices → Link a "
                        "device. The QR refreshes about every 20 seconds."
                    )
                else:
                    context.say("Scan the QR in the opened browser window…")
                deadline = time.monotonic() + 180
                while time.monotonic() < deadline:
                    if page.locator(SEL["chat_list_pane"]).count():
                        context.say("logged in; session persisted")
                        logged_in = True
                        break
                    if terminal_qr:
                        payload = browser.read_qr_payload(page)
                        if payload and payload != rendered_payload:
                            import segno

                            rendered_payload = payload
                            output = io.StringIO()
                            segno.make(payload).terminal(out=output, compact=True)
                            context.say("--- refreshed WhatsApp login QR ---")
                            context.say(output.getvalue().rstrip())
                        elif payload is None and not screenshot_written:
                            if browser.screenshot_qr(page, png):
                                screenshot_written = True
                                context.say(f"QR saved locally: {png}")
                                context.say("Open this file locally and scan it.")
                    page.wait_for_timeout(2_000)
                else:
                    raise SetupAbort("login timed out — run wactl setup again")
            page.wait_for_timeout(int(LOGIN_SYNC_SECONDS * 1000))
    except VendorUnavailable as error:
        raise SetupAbort(str(error)) from error
    finally:
        if logged_in and png.exists():
            png.unlink()

    if account not in configuration.accounts:
        context.invoke_or_abort(
            OperationRequest(
                operation="accounts.add",
                raw_args={"name": account},
                config_name=name,
                command_path=("accounts", "add"),
            )
        )
    doctor_result = context.invoke_or_abort(
        OperationRequest(
            operation="doctor",
            raw_args={},
            config_name=name,
            command_path=("doctor",),
        )
    )
    context.say(f"doctor all_ok: {str(bool(doctor_result.get('all_ok'))).lower()}")
    context.say(
        f"Next: wactl chats list --config {name} --account {account} "
        "--unread-only --json"
    )


wactl.register_setup_flow(_setup)
main = wactl.run
