"""The derived public command and operation surface for mailctl."""

from __future__ import annotations

from zcap import Capability, CapabilityConfiguration, doctor
from zcap.vendors.google_onboarding import register_google_onboarding

from mailctl import accounts, mailbox
from mailctl.config import MailctlConfig
from mailctl.models import (
    DigestResult,
    MailFetchResult,
    TriageRequest,
    TriageResult,
    UnsubscribeResult,
)
from mailctl.triage_run import TriageRun

LABEL_LIST_RETURN = {
    "type": "object",
    "properties": {
        "account": {"type": "string"},
        "labels": {
            "type": "array",
            "items": {"type": "object", "additionalProperties": True},
        },
    },
    "required": ["account", "labels"],
    "additionalProperties": False,
}
LABEL_ENSURE_RETURN = {
    "type": "object",
    "description": "Mapping from requested Gmail label name to provider label ID.",
    "additionalProperties": {"type": "string"},
}
GWS_READ_RETURN = {
    "type": "object",
    "description": "Allowlisted bounded Gmail provider read response.",
    "additionalProperties": True,
}

mailctl = Capability(
    "mailctl",
    config=MailctlConfig,
    description="Audited, confirmation-bound Gmail triage.",
    doctor_checks=(
        lambda: doctor.check_importable("googleapiclient"),
        lambda: doctor.check_importable("google.oauth2.credentials"),
    ),
    onboarding_config=MailctlConfig.for_onboarding,
)
mailctl.dependency(TriageRun, lambda binding: TriageRun(binding.value))
register_google_onboarding(
    mailctl,
    scopes=accounts.DEFAULT_SCOPES,
    scope_override=True,
    verify_identity=accounts.verify_identity,
    merge_account=accounts.merge_account,
    project_accounts=accounts.project_accounts,
    returns=None,
    prepare_gws=False,
)


def _fetch_audit(args: mailbox.FetchArgs):
    return {"account": args.account, "requested_limit": args.limit}


def _apply_audit(args: TriageRequest):
    return {
        "account": args.account,
        "decision_count": len(args.decisions),
        "include_archived": args.include_archived,
    }


def _unsubscribe_audit(args: mailbox.UnsubscribeArgs):
    return {"account": args.account, "message_id": args.message_id}


def _account_audit(args: mailbox.AccountArgs):
    return {"account": args.account}


def _labels_audit(args: mailbox.EnsureLabelsArgs):
    return {"account": args.account, "name_count": len(args.names)}


def _digest_audit(args: mailbox.DigestArgs):
    return {"account": args.account, "hours": args.hours}


def _gws_audit(args: mailbox.GwsReadArgs):
    return {"account": args.account, "method": args.method}


@mailctl.read(
    path=("mail", "fetch"),
    paginated=True,
    noncanonical_reason="Fetch denotes provider retrieval into triage state.",
    audit=_fetch_audit,
    returns=MailFetchResult,
)
def mail_fetch(
    args: mailbox.FetchArgs,
    binding: CapabilityConfiguration[MailctlConfig],
    triage_run: TriageRun,
):
    """Fetch one bounded Gmail page."""
    return mailbox.fetch(binding.value, args, triage_run)


@mailctl.confirmed_mutation(
    path=("mail", "apply"),
    noncanonical_reason="Apply is the domain term for a prepared triage plan.",
    audit=_apply_audit,
    returns=TriageResult,
)
def mail_apply(args: TriageRequest, triage_run: TriageRun):
    """Apply one confirmed triage plan."""
    return mailbox.prepare_triage(triage_run, args)


@mailctl.confirmed_mutation(
    path=("mail", "unsubscribe"),
    noncanonical_reason="Unsubscribe is the mailbox domain mutation.",
    audit=_unsubscribe_audit,
    returns=UnsubscribeResult,
)
def mail_unsubscribe(
    args: mailbox.UnsubscribeArgs,
    binding: CapabilityConfiguration[MailctlConfig],
):
    """Unsubscribe one message after current confirmation."""
    return mailbox._prepare_unsubscribe(binding.value, args)


@mailctl.read(
    path=("mail", "digest"),
    noncanonical_reason="Digest is an audited activity summary.",
    audit=_digest_audit,
    returns=DigestResult,
)
def mail_digest(args: mailbox.DigestArgs):
    """Summarize recent mailbox mutation activity."""
    return mailbox._digest(args)


@mailctl.read(
    path=("mail", "labels", "list"),
    audit=_account_audit,
    returns=LABEL_LIST_RETURN,
)
def mail_labels_list(
    args: mailbox.AccountArgs,
    binding: CapabilityConfiguration[MailctlConfig],
):
    """List Gmail labels."""
    return mailbox.labels_list(binding.value, args)


@mailctl.mutation(
    path=("mail", "labels", "create"),
    operation="mail.labels.ensure",
    audit=_labels_audit,
    returns=LABEL_ENSURE_RETURN,
)
def mail_labels_create(
    args: mailbox.EnsureLabelsArgs,
    binding: CapabilityConfiguration[MailctlConfig],
):
    """Idempotently ensure labels by name."""
    return mailbox.labels_ensure(binding.value, args)


@mailctl.read(
    path=("mail", "messages", "get"),
    operation="mail.gws-read",
    fixed_args={"method": "messages.get"},
    audit=_gws_audit,
    returns=GWS_READ_RETURN,
)
def mail_messages_get(
    args: mailbox.GwsReadArgs,
    binding: CapabilityConfiguration[MailctlConfig],
):
    """Get one Gmail message through the allowlisted vendor read."""
    return mailbox.gws_read(binding.value, args)


mailctl.alias(
    path=("mail", "threads", "get"),
    of="mail.gws-read",
    fixed_args={"method": "threads.get"},
    description="Get one Gmail thread through the allowlisted vendor read.",
)


main = mailctl.run
