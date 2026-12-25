from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from zcap import tools
from zcap.catalog import CATALOG, lookup
from zcap.scaffold import main
from zcap.tools import RunResult, ToolsIo

REPO = Path(__file__).resolve().parents[3]


class FakeRunner:
    def __init__(self, tool_list: str = "", *, have_uv=True, have_pipx=False, fail=()):
        self.calls: list[list[str]] = []
        self.tool_list = tool_list
        self.have = {"uv": have_uv, "pipx": have_pipx}
        self.fail = fail

    def __call__(self, argv, *, capture=True, cwd=None):
        argv = list(argv)
        self.calls.append(argv)
        if argv[0] in self.have and argv[1:] == ["--version"]:
            return RunResult(0 if self.have[argv[0]] else 127)
        if any(part in argv for part in self.fail):
            return RunResult(1, "", "boom")
        if argv[:3] == ["uv", "tool", "list"] or argv[:2] == ["pipx", "list"]:
            return RunResult(0, self.tool_list)
        if argv[:4] == ["uv", "tool", "dir", "--bin"]:
            return RunResult(0, "/nonexistent-bin\n")
        if argv[:2] == ["git", "rev-parse"]:
            return RunResult(0, "abc1234\n")
        if argv[:2] == ["git", "status"]:
            return RunResult(0, "")
        if argv[:2] == ["uv", "build"]:
            out = Path(argv[argv.index("--out-dir") + 1])
            stem = {
                "zcap-calctl": "zcap_calctl-0.4.0",
                "zcap-python": "zcap_python-0.6.0",
            }
            (
                out / f"{stem[argv[argv.index('--package') + 1]]}-py3-none-any.whl"
            ).write_text("")
        if argv[1:] == ["doctor"]:
            return RunResult(0, '{"result": {"all_ok": true, "checks": {}}}')
        return RunResult(0, "ok")

    def installs(self):
        return [c for c in self.calls if c[:3] == ["uv", "tool", "install"]]

    def mutating(self):
        return [
            c
            for c in self.calls
            if c[:3] in (["uv", "tool", "install"], ["uv", "tool", "uninstall"])
            or c[:2] in (["pipx", "install"], ["pipx", "uninstall"])
        ]


def make_io(*answers, interactive=True):
    out: list[str] = []
    queue = list(answers)
    io = ToolsIo(
        emit=out.append,
        err=out.append,
        ask=lambda prompt: queue.pop(0) if queue else "",
        interactive=interactive,
    )
    return io, out


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("ZCAP_SOURCE", raising=False)


def test_catalog_matches_workspace_packages():
    assert {e.name for e in CATALOG} == {
        p.name for p in (REPO / "capabilities").iterdir() if p.is_dir()
    }
    for entry in CATALOG:
        data = tomllib.loads(
            (REPO / "capabilities" / entry.name / "pyproject.toml").read_text()
        )
        assert data["project"]["name"] == entry.distribution == f"zcap-{entry.name}"
        assert entry.name in data["project"]["scripts"]


def test_non_catalog_name_never_reaches_runner():
    runner = FakeRunner()
    io, _ = make_io()
    for bad in ("requests", "zcap", "evilctl"):
        with pytest.raises(tools.ToolsError) as error:
            tools.install(bad, runner=runner, io=io)
        assert error.value.usage
    with pytest.raises(tools.ToolsError):
        tools.uninstall("requests", runner=runner, io=io)
    assert runner.calls == []


def test_invalid_name_is_refused_even_with_from():
    runner = FakeRunner()
    io, _ = make_io("y")
    with pytest.raises(tools.ToolsError):
        tools.install("-e", source="/x", runner=runner, io=io)
    assert runner.calls == []


def test_pypi_install_uses_exact_distribution():
    runner = FakeRunner()
    io, _ = make_io(interactive=False)
    assert tools.install("calctl", version="0.4.0", runner=runner, io=io) == 0
    assert runner.installs() == [["uv", "tool", "install", "zcap-calctl==0.4.0"]]
    assert ["uv", "tool", "install", "--force"] not in [c[:4] for c in runner.calls]


def test_reinstall_adds_force_and_existing_install_is_refused_without_it():
    runner = FakeRunner("zcap-calctl v0.4.0\n- calctl\n")
    io, _ = make_io(interactive=False)
    with pytest.raises(tools.ToolsError, match="--reinstall"):
        tools.install("calctl", runner=runner, io=io)
    assert runner.installs() == []
    tools.install("calctl", reinstall=True, runner=runner, io=io)
    assert runner.installs() == [["uv", "tool", "install", "--force", "zcap-calctl"]]


def test_from_requires_confirmation():
    runner = FakeRunner()
    io, out = make_io("n")
    with pytest.raises(tools.ToolsError, match="not confirmed"):
        tools.install(
            "calctl", source="git+https://example.com/r.git", runner=runner, io=io
        )
    assert runner.mutating() == []
    assert any("example.com" in line for line in out)
    io, _ = make_io(interactive=False)
    with pytest.raises(tools.ToolsError):
        tools.install(
            "calctl", source="git+https://example.com/r.git", runner=runner, io=io
        )
    assert runner.mutating() == []


def test_git_source_for_catalog_tool_pins_subdirectory_and_core():
    runner = FakeRunner()
    io, _ = make_io("y", "n")
    tools.install(
        "calctl", source="git+https://example.com/r.git@v1", runner=runner, io=io
    )
    (call,) = runner.installs()
    assert (
        call[3]
        == "zcap-calctl @ git+https://example.com/r.git@v1#subdirectory=capabilities/calctl"
    )
    assert call[-1].startswith(
        "zcap-python @ git+https://example.com/r.git@v1#subdirectory=libs/zcap"
    )


def test_non_catalog_name_with_from_directory_is_confirmed_and_plain(tmp_path):
    project = tmp_path / "mine"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='mine'\n")
    runner = FakeRunner()
    io, _ = make_io("y", "n")
    tools.install("minectl", source=str(project), runner=runner, io=io)
    assert runner.installs() == [["uv", "tool", "install", str(project)]]


def test_local_checkout_flow_builds_exports_and_installs(tmp_path):
    runner = FakeRunner()
    io, _ = make_io(interactive=False)
    tools.install(
        "calctl",
        source=str(REPO / "capabilities/calctl"),
        assume_yes=True,
        runner=runner,
        io=io,
    )
    deploy = tmp_path / "data/zcap/deployments/local.abc1234"
    builds = [c for c in runner.calls if c[:2] == ["uv", "build"]]
    packages = [b[b.index("--package") + 1] for b in builds]
    assert packages == ["zcap-calctl", "zcap-python"]
    assert all(b[b.index("--out-dir") + 1] == str(deploy) for b in builds)
    export = next(c for c in runner.calls if c[:2] == ["uv", "export"])
    for flag in ("--locked", "--no-dev", "--no-emit-workspace", "--no-hashes"):
        assert flag in export
    assert export[export.index("--package") + 1] == "zcap-calctl"
    (call,) = runner.installs()
    assert call[3].endswith("zcap_calctl-0.4.0-py3-none-any.whl")
    assert call[call.index("--with") + 1].endswith("zcap_python-0.6.0-py3-none-any.whl")
    assert call[call.index("--constraints") + 1] == str(
        deploy / "constraints-zcap-calctl.txt"
    )
    assert "--force" not in call


def test_dirty_checkout_gets_distinct_deployment_dir():
    def dirty(argv, **kwargs):
        if list(argv)[:2] == ["git", "status"]:
            return RunResult(0, " M file\n")
        return FakeRunner()(argv, **kwargs)

    root = tools._workspace_root(REPO)
    assert tools._deployment_dir(root, dirty).name == "local.abc1234.dirty"


def test_zcap_source_env_selects_checkout_without_flag(monkeypatch):
    monkeypatch.setenv("ZCAP_SOURCE", str(REPO))
    runner = FakeRunner()
    io, _ = make_io(interactive=False)
    tools.install("calctl", assume_yes=True, runner=runner, io=io)
    assert any(c[:2] == ["uv", "build"] for c in runner.calls)


@pytest.mark.parametrize(
    "source", [str(REPO), "git+https://example.test/other.git", "/tmp/x.whl"]
)
def test_zcap_source_env_needs_the_same_confirmation_as_from(
    monkeypatch, tmp_path, source
):
    if source.endswith(".whl"):
        source = str(tmp_path / "zcap_calctl-9-py3-none-any.whl")
        Path(source).write_text("")
    monkeypatch.setenv("ZCAP_SOURCE", source)
    runner = FakeRunner()
    io, out = make_io(interactive=False)

    with pytest.raises(tools.ToolsError, match="not confirmed"):
        tools.install("calctl", runner=runner, io=io)

    assert runner.mutating() == []
    assert not any(c[:2] == ["uv", "build"] for c in runner.calls)
    assert any("ZCAP_SOURCE" in line for line in out)


def test_wheel_source_reuses_deployment_siblings(tmp_path):
    deploy = tmp_path / "rel"
    deploy.mkdir()
    wheel = deploy / "zcap_calctl-0.4.0-py3-none-any.whl"
    core = deploy / "zcap_python-0.6.0-py3-none-any.whl"
    wheel.write_text("")
    core.write_text("")
    (deploy / "constraints-zcap-calctl.txt").write_text("")
    runner = FakeRunner()
    io, _ = make_io(interactive=False)
    tools.install("calctl", source=str(wheel), assume_yes=True, runner=runner, io=io)
    (call,) = runner.installs()
    assert call[3:] == [
        str(wheel),
        "--with",
        str(core),
        "--constraints",
        str(deploy / "constraints-zcap-calctl.txt"),
    ]


def test_version_with_from_is_usage_error():
    with pytest.raises(tools.ToolsError):
        tools.resolve_source(
            "calctl", version="1", source="/x", runner=FakeRunner(), reinstall=False
        )


def test_pre_rename_install_is_offered_for_uninstall_first():
    runner = FakeRunner("calctl v0.3.0\n- calctl\n")
    io, out = make_io("y", interactive=True)
    tools.install("calctl", runner=runner, io=io)
    assert runner.mutating()[0] == ["uv", "tool", "uninstall", "calctl"]
    assert runner.mutating()[1][:4] == ["uv", "tool", "install", "zcap-calctl"]
    assert any("pre-rename" in line for line in out)


def test_pre_rename_declined_aborts_without_changes():
    runner = FakeRunner("calctl v0.3.0\n- calctl\n")
    io, _ = make_io("n")
    with pytest.raises(tools.ToolsError, match="refusing"):
        tools.install("calctl", runner=runner, io=io)
    assert runner.mutating() == []


def test_pipx_fallback_and_missing_installer():
    runner = FakeRunner(have_uv=False, have_pipx=True)
    io, _ = make_io(interactive=False)
    tools.install("calctl", runner=runner, io=io)
    assert ["pipx", "install", "zcap-calctl"] in runner.calls
    with pytest.raises(tools.ToolsError, match="neither uv nor pipx"):
        tools.install("calctl", runner=FakeRunner(have_uv=False), io=io)


def test_setup_then_doctor_after_install():
    runner = FakeRunner()
    io, out = make_io("y")
    tools.install("calctl", runner=runner, io=io)
    names = [c for c in runner.calls if c and c[0].endswith("calctl")]
    assert [c[1] for c in names] == ["setup", "doctor"]
    assert "doctor: all checks passed" in "\n".join(out)
    runner = FakeRunner()
    io, _ = make_io("n")
    tools.install("calctl", runner=runner, io=io)
    assert [c[1] for c in runner.calls if c[0].endswith("calctl")] == ["doctor"]


def test_failed_install_raises_and_skips_setup():
    runner = FakeRunner(fail=("zcap-calctl",))
    io, _ = make_io("y")
    with pytest.raises(tools.ToolsError):
        tools.install("calctl", runner=runner, io=io)
    assert not [c for c in runner.calls if c and c[0].endswith("calctl")]


def test_list_marks_installed_versions_and_legacy():
    runner = FakeRunner("zcap-mailctl v0.4.0\n- mailctl\ncalctl v0.3.0\n- calctl\n")
    io, out = make_io()
    assert tools.list_tools(runner=runner, io=io) == 0
    text = "\n".join(out)
    assert any(line.startswith("mailctl") and "0.4.0" in line for line in out)
    assert any(line.startswith("taskctl") and "Google" in line for line in out)
    assert "pre-rename install `calctl 0.3.0`" in text


def test_list_without_installer_still_prints_catalog():
    io, out = make_io()
    assert tools.list_tools(runner=FakeRunner(have_uv=False), io=io) == 0
    assert sum(1 for entry in CATALOG if any(entry.name in line for line in out)) == 5


def test_uninstall_exact_distribution_and_reports_data(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "st"))
    runner = FakeRunner("zcap-calctl v0.4.0\n- calctl\n")
    io, out = make_io()
    assert tools.uninstall("calctl", runner=runner, io=io) == 0
    assert runner.mutating() == [["uv", "tool", "uninstall", "zcap-calctl"]]
    assert str(tmp_path / "cfg" / "calctl") in "\n".join(out)
    assert str(tmp_path / "st" / "calctl") in "\n".join(out)


def test_uninstall_not_installed_and_legacy():
    io, _ = make_io()
    with pytest.raises(tools.ToolsError, match="not installed"):
        tools.uninstall("calctl", runner=FakeRunner(), io=io)
    runner = FakeRunner("calctl v0.3.0\n- calctl\n")
    io, _ = make_io("y")
    tools.uninstall("calctl", runner=runner, io=io)
    assert runner.mutating() == [["uv", "tool", "uninstall", "calctl"]]


def test_cli_dispatch_exit_codes(capsys):
    assert main(["install", "requests"]) == 2
    assert "built-in catalog" in capsys.readouterr().err
    assert main(["uninstall", "requests"]) == 2
    with pytest.raises(SystemExit):
        main(["install"])


def test_lookup_is_exact():
    assert lookup("calctl") is not None
    assert lookup("zcap-calctl") is None and lookup("Calctl") is None
