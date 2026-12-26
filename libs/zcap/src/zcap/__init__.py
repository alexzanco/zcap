"""Shared primitives for capability CLIs."""

from importlib.metadata import version

from zcap.capability import Capability
from zcap.declare import CapabilityDeclaration, CliFlag, CliValue
from zcap.doctor import check_binary, check_importable
from zcap.envelope import fit_page, read_result
from zcap.errors import (
    ConfigError,
    UncertainOutcome,
    VendorError,
    VendorUnavailable,
    ZcapError,
)
from zcap.operation import (
    ExecutionContext,
    OperationOutcome,
    PreparedOperation,
    run_each,
)
from zcap.runtime import (
    CapabilityConfiguration,
    InvocationResult,
    OnboardingMode,
    OperationRequest,
)
from zcap.vendors.google_onboarding import register_google_onboarding

__version__ = version("zcap-python")

__all__ = [
    "Capability",
    "CapabilityDeclaration",
    "CliValue",
    "CliFlag",
    "PreparedOperation",
    "run_each",
    "OperationOutcome",
    "ExecutionContext",
    "CapabilityConfiguration",
    "OnboardingMode",
    "OperationRequest",
    "InvocationResult",
    "ZcapError",
    "VendorError",
    "VendorUnavailable",
    "ConfigError",
    "UncertainOutcome",
    "read_result",
    "fit_page",
    "check_binary",
    "check_importable",
    "register_google_onboarding",
    "__version__",
]
