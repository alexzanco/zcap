from __future__ import annotations

from contextlib import contextmanager

from zcap.doctor import DoctorCheck
from zcap.errors import VendorUnavailable
from zcap.setup import SetupIo, run_setup


class _Locator:
    def __init__(self, count: int) -> None:
        self._count = count

    def count(self) -> int:
        return self._count


class _Page:
    def __init__(self) -> None:
        self.chat_checks = 0

    def locator(self, selector: str):
        if selector == "#pane-side":
            self.chat_checks += 1
            return _Locator(1 if self.chat_checks > 2 else 0)
        return _Locator(0)

    def wait_for_timeout(self, _milliseconds: int) -> None:
        return None


class FakeLoginBrowser:
    def __init__(self, *_args, **_kwargs) -> None:
        self.page = _Page()
        self.payloads = iter(["session-granting-qr-payload", "rotated-qr-payload"])

    @contextmanager
    def open_login(self, _account: str, *, headed: bool):
        assert headed is False
        yield self.page

    def login_state(self, _page: _Page) -> str:
        return "qr"

    def read_qr_payload(self, _page: _Page) -> str:
        return next(self.payloads)

    def screenshot_qr(self, _page: _Page, _path) -> None:
        raise AssertionError("data-ref should avoid the screenshot fallback")


def test_setup_renders_qr_without_emitting_the_raw_payload(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "browsers" / "chromium-1").mkdir(parents=True)  # for doctor
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "browsers"))
    import wactl.capability as capability_module

    monkeypatch.setattr(capability_module, "WaBrowser", FakeLoginBrowser)
    monkeypatch.setattr(
        capability_module,
        "check_chromium",
        lambda: DoctorCheck("chromium", True, "ok"),
    )
    answers = iter(["personal", "test", ""])
    emitted: list[str] = []
    io = SetupIo(
        input=lambda _prompt: next(answers),
        hidden_input=lambda _prompt: "",
        emit=emitted.append,
        interactive=True,
    )

    assert run_setup(capability_module.wactl, io=io) == 0
    rendered = "\n".join(emitted)
    assert "session-granting-qr-payload" not in rendered
    assert "rotated-qr-payload" not in rendered
    assert rendered.count("refreshed WhatsApp login QR") == 2
    assert (
        "Next: wactl chats list --config personal --account test --unread-only --json"
        in rendered
    )
    assert (tmp_path / "config" / "wactl" / "personal.yaml").exists()


def test_setup_does_not_install_chromium_without_confirmation(monkeypatch) -> None:
    import wactl.capability as capability_module

    monkeypatch.setattr(
        capability_module,
        "check_chromium",
        lambda: DoctorCheck("chromium", False, "missing"),
    )
    invoked = False

    def no_subprocess(*_args, **_kwargs):
        nonlocal invoked
        invoked = True
        raise AssertionError("installation must not run without confirmation")

    monkeypatch.setattr(capability_module.subprocess, "run", no_subprocess)
    io = SetupIo(
        input=lambda _prompt: "n",
        hidden_input=lambda _prompt: "",
        emit=lambda _text: None,
        interactive=True,
    )
    assert run_setup(capability_module.wactl, io=io) == 2
    assert invoked is False


def test_setup_keeps_same_account_aliases_separate_by_configuration(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "browsers" / "chromium-1").mkdir(parents=True)  # for doctor
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "browsers"))
    import wactl.capability as capability_module

    selected: list[str] = []

    class RecordingBrowser(FakeLoginBrowser):
        def __init__(self, *_args, config_name: str, **_kwargs) -> None:
            selected.append(config_name)
            super().__init__()

    monkeypatch.setattr(capability_module, "WaBrowser", RecordingBrowser)
    monkeypatch.setattr(
        capability_module,
        "check_chromium",
        lambda: DoctorCheck("chromium", True, "ok"),
    )

    for configuration in ("personal", "business"):
        answers = iter([configuration, "default", ""])
        io = SetupIo(
            input=lambda _prompt: next(answers),
            hidden_input=lambda _prompt: "",
            emit=lambda _text: None,
            interactive=True,
        )
        assert run_setup(capability_module.wactl, io=io) == 0

    assert selected == ["personal", "personal", "business", "business"]
    assert (tmp_path / "config" / "wactl" / "personal.yaml").exists()
    assert (tmp_path / "config" / "wactl" / "business.yaml").exists()
    assert (tmp_path / "state" / "wactl" / "qr" / "personal").is_dir()
    assert (tmp_path / "state" / "wactl" / "qr" / "business").is_dir()


def test_setup_turns_vendor_failures_into_a_clean_abort(tmp_path, monkeypatch) -> None:
    class FailingBrowser(FakeLoginBrowser):
        def read_qr_payload(self, _page: _Page) -> None:
            return None

        def screenshot_qr(self, _page: _Page, _path) -> bool:
            raise VendorUnavailable("WhatsApp QR is temporarily unavailable")

    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "browsers" / "chromium-1").mkdir(parents=True)  # for doctor
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "browsers"))
    import wactl.capability as capability_module

    monkeypatch.setattr(capability_module, "WaBrowser", FailingBrowser)
    monkeypatch.setattr(
        capability_module,
        "check_chromium",
        lambda: DoctorCheck("chromium", True, "ok"),
    )
    answers = iter(["personal", "test", ""])
    emitted: list[str] = []
    io = SetupIo(
        input=lambda _prompt: next(answers),
        hidden_input=lambda _prompt: "",
        emit=emitted.append,
        interactive=True,
    )
    assert run_setup(capability_module.wactl, io=io) == 2
    assert emitted[-1] == "WhatsApp QR is temporarily unavailable"
