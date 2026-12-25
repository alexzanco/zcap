import zcap
import zcap.capability
from zcap import (
    Capability,
    CapabilityConfiguration,
    CapabilityDeclaration,
    CliFlag,
    CliValue,
    ConfigError,
    ExecutionContext,
    InvocationResult,
    OnboardingMode,
    OperationOutcome,
    OperationRequest,
    PreparedOperation,
    UncertainOutcome,
    VendorError,
    VendorUnavailable,
    ZcapError,
    __version__,
    check_binary,
    check_importable,
    read_result,
    fit_page,
    register_google_onboarding,
)

EXPECTED_PUBLIC_API = {
    "Capability",
    "CapabilityConfiguration",
    "CapabilityDeclaration",
    "CliFlag",
    "CliValue",
    "ConfigError",
    "UncertainOutcome",
    "read_result",
    "fit_page",
    "ExecutionContext",
    "OnboardingMode",
    "InvocationResult",
    "OperationRequest",
    "OperationOutcome",
    "PreparedOperation",
    "VendorError",
    "VendorUnavailable",
    "ZcapError",
    "__version__",
    "check_binary",
    "check_importable",
    "register_google_onboarding",
}


def test_authoring_api_imports_from_package_root():
    imported = {
        Capability,
        CapabilityConfiguration,
        CapabilityDeclaration,
        CliFlag,
        CliValue,
        ConfigError,
        UncertainOutcome,
        read_result,
        fit_page,
        ExecutionContext,
        OnboardingMode,
        InvocationResult,
        OperationRequest,
        OperationOutcome,
        PreparedOperation,
        VendorError,
        VendorUnavailable,
        ZcapError,
        __version__,
        check_binary,
        check_importable,
        register_google_onboarding,
    }

    assert len(imported) == len(EXPECTED_PUBLIC_API)
    assert set(zcap.__all__) == EXPECTED_PUBLIC_API


def test_capability_is_the_existing_implementation():
    assert zcap.Capability is zcap.capability.Capability
