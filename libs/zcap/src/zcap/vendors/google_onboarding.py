"""Shared declarations for protected Google account onboarding."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from zcap import config
from zcap.declare import CapabilityDeclaration, CliFlag
from zcap.errors import ConfigError
from zcap.runtime import CapabilityConfiguration, OnboardingMode, OperationRequest
from zcap.setup import SetupAbort, SetupContext
from zcap.vendors import google_oauth, gws

NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
_OBJECT_RETURN = {"type": "object"}


class AuthorizeUrlArgs(BaseModel):
    """Arguments for beginning Google authorization."""

    model_config = ConfigDict(extra="forbid")

    name: NonEmptyString = Field(description="Local account name.")
    oauth_client_file: Path = Field(
        description="Private Google Desktop OAuth client file."
    )


class AuthorizeUrlWithScopesArgs(AuthorizeUrlArgs):
    """Arguments for capabilities allowing a per-account scope override."""

    scopes: Annotated[list[NonEmptyString] | None, CliFlag("--scope")] = None


class AuthorizeExchangeArgs(BaseModel):
    """Arguments for finishing Google authorization."""

    model_config = ConfigDict(extra="forbid")

    name: NonEmptyString = Field(description="Local account name.")
    raw_code_or_url: NonEmptyString


def _oauth_state_path(capability: str, name: str) -> Path:
    name = config.validate_local_name(name, kind="account")
    capability_state = config.state_dir(capability)
    parent = (capability_state / "oauth-pending").resolve()
    if not parent.is_relative_to(capability_state):
        raise ConfigError(
            f"oauth-pending path resolves outside capability state: {parent}"
        )
    path = (parent / f"{name}.json").resolve()
    if not path.is_relative_to(parent):
        raise ConfigError(f"account path resolves outside oauth-pending: {path}")
    parent.mkdir(parents=True, exist_ok=True)
    parent.chmod(0o700)
    return path


def register_google_onboarding(
    declaration: CapabilityDeclaration,
    *,
    scopes: Sequence[str],
    verify_identity: Callable[..., str],
    merge_account: Callable[..., BaseModel],
    project_accounts: Callable[[BaseModel], dict],
    scope_override: bool = False,
    returns: dict | None = _OBJECT_RETURN,
    prepare_gws: bool = True,
) -> None:
    """Register the standard Google account onboarding operations."""
    default_scopes = tuple(scopes)

    @declaration.read(
        examples=(f"{declaration.capability} accounts list --json",),
        returns=returns,
    )
    def accounts_list(binding: CapabilityConfiguration):
        """List verified Google Tasks accounts."""
        return project_accounts(binding.value)

    def authorize_url_audit(
        args: AuthorizeUrlArgs,
        binding: CapabilityConfiguration,
    ):
        selected_scopes = getattr(args, "scopes", None) or default_scopes
        return {
            "account": args.name,
            "configuration": binding.name,
            "scope_count": len(selected_scopes),
        }

    def begin(args: AuthorizeUrlArgs) -> dict:
        selected_scopes = getattr(args, "scopes", None) or default_scopes
        return {
            "account": args.name,
            "authorization_url": google_oauth.begin_authorization(
                oauth_client_file=args.oauth_client_file,
                scopes=list(selected_scopes),
                state_path=_oauth_state_path(declaration.capability, args.name),
            ),
        }

    def authorize_url(args):
        """Begin protected local Google Tasks authorization."""
        return begin(args)

    authorize_url.__annotations__["args"] = (
        AuthorizeUrlWithScopesArgs if scope_override else AuthorizeUrlArgs
    )
    declaration.mutation(
        path=("accounts", "authorize-url"),
        onboarding=OnboardingMode.IF_CONFIG_MISSING,
        noncanonical_reason="OAuth setup has a clearer domain verb.",
        audit=authorize_url_audit,
        returns=returns,
    )(authorize_url)

    def authorize_exchange_audit(
        args: AuthorizeExchangeArgs,
        binding: CapabilityConfiguration,
    ):
        return {"account": args.name, "configuration": binding.name}

    @declaration.mutation(
        path=("accounts", "authorize-exchange"),
        onboarding=OnboardingMode.IF_CONFIG_MISSING,
        noncanonical_reason="OAuth setup has a clearer domain verb.",
        hidden_input=("raw_code_or_url", "Paste the complete Google redirect URL: "),
        audit=authorize_exchange_audit,
        returns=returns,
    )
    def authorize_exchange(
        args: AuthorizeExchangeArgs,
        binding: CapabilityConfiguration,
    ):
        """Finish protected local Google Tasks authorization."""
        selected = binding.value
        credentials = google_oauth.exchange_code(
            raw_code_or_url=args.raw_code_or_url,
            state_path=_oauth_state_path(declaration.capability, args.name),
        )
        # Verify in a throwaway directory: until the identity is accepted, these
        # credentials must not reach any account's directory or token cache.
        with (
            gws.gws_verification_dir(declaration.capability, credentials)
            if prepare_gws
            else nullcontext()
        ) as config_dir:
            address = verify_identity(credentials, config_dir)
        accounts: Any = getattr(selected, "accounts", None)
        if not isinstance(accounts, dict):
            raise TypeError("Google onboarding configuration requires accounts")
        if args.name in accounts:
            raise ConfigError(
                f"account name {args.name!r} is already configured; nothing added"
            )
        for name, existing in accounts.items():
            existing_credentials = getattr(existing, "credentials", None)
            if getattr(existing_credentials, "email", None) == address:
                raise ConfigError(
                    f"that authorized {address}, which is already configured as "
                    f"account {name!r}; nothing added"
                )
        credentials.email = address
        updated = merge_account(selected, args.name, credentials)
        config.write_config(declaration.capability, binding.name, updated)
        projected = project_accounts(updated)
        rows = projected.get("accounts", {})
        account_result = rows.get(args.name, {}) if isinstance(rows, dict) else {}
        if not isinstance(account_result, dict):
            account_result = {}
        account_result = {
            key: value
            for key, value in account_result.items()
            if not key.startswith("default_")
        }
        return {
            "account": args.name,
            **account_result,
            "configuration": binding.name,
            "configured": True,
        }

    if getattr(declaration, "_setup_flow", None) is None:

        def google_setup(context: SetupContext) -> None:
            config_name = context.ask("Configuration name", default="default")
            try:
                config.validate_local_name(config_name, kind="configuration")
            except ConfigError as error:
                raise SetupAbort(str(error)) from error

            while True:
                account = context.ask("Account name (e.g. personal, work)")
                try:
                    config.validate_local_name(account, kind="account")
                except ConfigError as error:
                    raise SetupAbort(str(error)) from error
                client_path = Path(
                    context.ask(
                        "Path to your private Google Desktop OAuth client JSON"
                    )
                ).expanduser()
                if not client_path.is_file():
                    raise SetupAbort(f"OAuth client file not found: {client_path}")
                try:
                    public_mode = client_path.stat().st_mode & 0o077
                except OSError as error:
                    raise SetupAbort(
                        f"cannot inspect OAuth client file: {error}"
                    ) from error
                if public_mode:
                    context.say(
                        f"make the OAuth client private before continuing: "
                        f"chmod 600 {client_path}"
                    )

                begun = context.invoke_or_abort(
                    OperationRequest(
                        operation="accounts.authorize-url",
                        raw_args={
                            "name": account,
                            "oauth_client_file": str(client_path),
                        },
                        config_name=config_name,
                        command_path=("accounts", "authorize-url"),
                    )
                )
                context.say(str(begun.get("authorization_url", "")))
                context.say(
                    "Open the returned URL, sign in to the intended account, and "
                    "allow access. Google will redirect to a broken localhost page "
                    "because no local server is expected."
                )
                redirect = context.ask_hidden(
                    "Paste the complete Google redirect URL: "
                )
                try:
                    completed = context.invoke_or_abort(
                        OperationRequest(
                            operation="accounts.authorize-exchange",
                            raw_args={
                                "name": account,
                                "raw_code_or_url": redirect,
                            },
                            config_name=config_name,
                            command_path=("accounts", "authorize-exchange"),
                        )
                    )
                except SetupAbort as error:
                    if "already configured" in error.detail:
                        continue
                    raise
                for key in ("account", "configuration", "configured"):
                    if key in completed:
                        context.say(f"{key}: {completed[key]}")
                if not context.confirm("Add another account?", default=False):
                    break

            doctor = context.invoke_or_abort(
                OperationRequest(
                    operation="doctor",
                    raw_args={},
                    config_name=config_name,
                    command_path=("doctor",),
                )
            )
            checks = doctor.get("checks", {})
            if isinstance(checks, dict):
                for name, raw in checks.items():
                    if not isinstance(raw, dict):
                        continue
                    status = "ok" if raw.get("ok") else "not ok"
                    context.say(f"{name}: {status} — {raw.get('detail', '')}")
            context.say(f"all_ok: {str(bool(doctor.get('all_ok'))).lower()}")

        declaration.register_setup_flow(google_setup)

__all__ = [
    "register_google_onboarding",
]
