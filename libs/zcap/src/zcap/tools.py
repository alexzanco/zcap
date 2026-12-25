"""``zcap list`` / ``install`` / ``uninstall`` for the built-in example CLIs.

Security rule: a bare name is resolved only through the built-in catalog, which maps
it to the exact distribution ``zcap-<name>``. Anything else needs an explicit
``--from`` that is shown back and confirmed. A user-typed name is never passed to
uv or pip as a requirement.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from zcap import config
from zcap.catalog import CATALOG, CatalogEntry, lookup

_NAME = re.compile(r"^[a-z][a-z0-9-]*$")
_LIST_LINE = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s+v?(?P<version>\S+)\s*$"
)
_URL_PREFIXES = ("git+", "https://", "http://", "ssh://", "git://")


@dataclass(frozen=True)
class RunResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class Runner:
    """Subprocess seam. ``capture=False`` attaches the child to the terminal."""

    def __call__(
        self,
        argv: Sequence[str],
        *,
        capture: bool = True,
        cwd: Path | None = None,
    ) -> RunResult:
        try:
            completed = subprocess.run(  # noqa: S603 - argv list, no shell
                list(argv), cwd=cwd, capture_output=capture, text=True, check=False
            )
        except FileNotFoundError as error:
            return RunResult(127, "", str(error))
        return RunResult(
            completed.returncode, completed.stdout or "", completed.stderr or ""
        )


@dataclass
class ToolsIo:
    """Injectable output and prompts."""

    emit: Callable[[str], None] = print
    err: Callable[[str], None] = field(
        default=lambda message: print(message, file=sys.stderr)
    )
    ask: Callable[[str], str] = input
    interactive: bool = field(
        default_factory=lambda: sys.stdin.isatty() and sys.stdout.isatty()
    )

    @classmethod
    def terminal(cls) -> ToolsIo:
        return cls()


class ToolsError(Exception):
    """A user-facing failure; ``main`` prints it and exits 1 (2 if ``usage``)."""

    def __init__(self, message: str, *, usage: bool = False) -> None:
        super().__init__(message)
        self.usage = usage


@dataclass(frozen=True)
class Installed:
    name: str
    version: str


def _confirm(io: ToolsIo, question: str, *, default: bool, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not io.interactive:
        return False
    suffix = "[Y/n]" if default else "[y/N]"
    try:
        answer = io.ask(f"{question} {suffix} ").strip().lower()
    except EOFError:
        return False
    return default if not answer else answer in ("y", "yes")


# --- backend ---------------------------------------------------------------------


def _backend(runner: Runner) -> str:
    if runner(["uv", "--version"]).returncode == 0:
        return "uv"
    if runner(["pipx", "--version"]).returncode == 0:
        return "pipx"
    raise ToolsError(
        "neither uv nor pipx was found; install uv first: "
        "https://docs.astral.sh/uv/getting-started/installation/"
    )


def installed_tools(runner: Runner, backend: str | None = None) -> dict[str, Installed]:
    """Map installed tool distribution name to its version; empty if unknown."""
    if backend is None:
        try:
            backend = _backend(runner)
        except ToolsError:
            return {}
    argv = ["uv", "tool", "list"] if backend == "uv" else ["pipx", "list", "--short"]
    result = runner(argv)
    if result.returncode != 0:
        return {}
    found: dict[str, Installed] = {}
    for line in result.stdout.splitlines():
        if line.startswith(("-", " ")):
            continue  # uv lists executables as "- name"
        match = _LIST_LINE.match(line)
        if match:
            found[match["name"]] = Installed(match["name"], match["version"])
    return found


def _bin_dir(runner: Runner, backend: str) -> Path | None:
    argv = ["uv", "tool", "dir", "--bin"] if backend == "uv" else None
    if argv is None:
        return None
    result = runner(argv)
    text = result.stdout.strip()
    return Path(text) if result.returncode == 0 and text else None


def _executable(runner: Runner, backend: str, name: str) -> str:
    directory = _bin_dir(runner, backend)
    if directory is not None and (directory / name).exists():
        return str(directory / name)
    return shutil.which(name) or name


# --- list ------------------------------------------------------------------------


def list_tools(*, runner: Runner | None = None, io: ToolsIo | None = None) -> int:
    runner = runner or Runner()
    io = io or ToolsIo.terminal()
    installed = installed_tools(runner)
    rows = [("TOOL", "PROVIDER", "INSTALLED", "DESCRIPTION")]
    legacy: list[Installed] = []
    for entry in CATALOG:
        current = installed.get(entry.distribution)
        rows.append(
            (
                entry.name,
                entry.provider,
                current.version if current else "-",
                entry.description,
            )
        )
        if entry.name in installed:
            legacy.append(installed[entry.name])
    widths = [max(len(row[i]) for row in rows) for i in range(3)]
    for row in rows:
        io.emit("  ".join(row[i].ljust(widths[i]) for i in range(3)) + "  " + row[3])
    for old in legacy:
        io.emit(
            f"note: pre-rename install `{old.name} {old.version}` found; "
            f"`zcap install {old.name}` offers to replace it with zcap-{old.name}"
        )
    return 0


# --- install ---------------------------------------------------------------------


@dataclass(frozen=True)
class InstallPlan:
    """A resolved source: what to show the user and the uv argv to run."""

    description: str
    uv_args: tuple[str, ...]
    prepare: Callable[[], tuple[str, ...]] | None = None


def deployments_root() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    return Path(base) / "zcap" / "deployments"


def _workspace_root(path: Path) -> Path | None:
    for candidate in (path, *path.parents):
        pyproject = candidate / "pyproject.toml"
        try:
            data = tomllib.loads(pyproject.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            continue
        if "workspace" in data.get("tool", {}).get("uv", {}):
            return candidate
    return None


def _deployment_dir(root: Path, runner: Runner) -> Path:
    head = runner(["git", "rev-parse", "--short", "HEAD"], cwd=root)
    sha = (
        head.stdout.strip() if head.returncode == 0 and head.stdout.strip() else "nogit"
    )
    label = f"local.{sha}"
    status = runner(["git", "status", "--porcelain"], cwd=root)
    if sha == "nogit" or (status.returncode == 0 and status.stdout.strip()):
        label += ".dirty"
    return deployments_root() / label


def _local_checkout_args(
    entry: CatalogEntry, root: Path, runner: Runner, reinstall: bool
) -> tuple[str, ...]:
    """Build wheels, export constraints, return the ``uv tool install`` argv tail."""
    out_dir = _deployment_dir(root, runner)
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel_stems = (entry.distribution.replace("-", "_"), "zcap_python")
    for stem in wheel_stems:
        for stale in out_dir.glob(f"{stem}-*.whl"):
            stale.unlink()
    for package in (entry.distribution, "zcap-python"):
        built = runner(
            ["uv", "build", "--wheel", "--out-dir", str(out_dir), "--package", package],
            cwd=root,
        )
        if built.returncode != 0:
            raise ToolsError(f"uv build failed for {package}:\n{built.stderr.strip()}")
    wheels = {stem: sorted(out_dir.glob(f"{stem}-*.whl")) for stem in wheel_stems}
    for stem, found in wheels.items():
        if len(found) != 1:
            raise ToolsError(
                f"expected one {stem} wheel in {out_dir}, found {len(found)}"
            )
    constraints = out_dir / f"constraints-{entry.distribution}.txt"
    exported = runner(
        [
            "uv", "export", "--locked", "--no-dev", "--no-emit-workspace",
            "--no-hashes", "--package", entry.distribution,
            "--output-file", str(constraints),
        ],
        cwd=root,
    )  # fmt: skip
    if exported.returncode != 0:
        raise ToolsError(f"uv export failed:\n{exported.stderr.strip()}")
    return (
        str(wheels[wheel_stems[0]][0]),
        "--with", str(wheels["zcap_python"][0]),
        "--constraints", str(constraints),
    )  # fmt: skip


def _sibling_args(wheel: Path, entry: CatalogEntry | None) -> tuple[str, ...]:
    """Reuse a deployment directory's zcap-python wheel and constraints, if present."""
    args: list[str] = [str(wheel)]
    siblings = sorted(wheel.parent.glob("zcap_python-*.whl"))
    if len(siblings) == 1 and "zcap_python" not in wheel.name:
        args += ["--with", str(siblings[0])]
    if entry is not None:
        constraints = wheel.parent / f"constraints-{entry.distribution}.txt"
        if constraints.is_file():
            args += ["--constraints", str(constraints)]
    return tuple(args)


def resolve_source(
    name: str,
    *,
    version: str | None,
    source: str | None,
    runner: Runner,
    reinstall: bool,
) -> tuple[CatalogEntry | None, InstallPlan]:
    """Turn (name, --version, --from, ZCAP_SOURCE) into a plan; refuse unknown names."""
    entry = lookup(name)
    if not _NAME.fullmatch(name):
        raise ToolsError(f"invalid tool name {name!r}", usage=True)
    if entry is None and source is None:
        known = ", ".join(item.name for item in CATALOG)
        raise ToolsError(
            f"{name!r} is not in the built-in catalog ({known}). Only catalog names "
            "install by name; to install anything else pass an explicit --from "
            "<path|wheel|git-url>.",
            usage=True,
        )
    from_env = False
    if source is None and entry is not None:
        env_source = os.environ.get("ZCAP_SOURCE")
        if env_source:
            source, from_env = env_source, True
    if source is None:
        assert entry is not None
        spec = entry.distribution + (f"=={version}" if version else "")
        return entry, InstallPlan(f"PyPI: {spec}", (spec,))
    if version:
        raise ToolsError("--version only applies to PyPI installs", usage=True)
    label = "ZCAP_SOURCE" if from_env else "--from"
    if source.startswith(_URL_PREFIXES):
        url = source if source.startswith("git+") else f"git+{source}"
        if entry is None:
            return entry, InstallPlan(f"{label} git: {url}", (url,))
        base = url.split("#", 1)[0]
        args = (
            f"{entry.distribution} @ {base}#subdirectory={entry.git_subdirectory}",
            "--with",
            f"zcap-python @ {base}#subdirectory=libs/zcap",
        )
        return entry, InstallPlan(
            f"{label} git: {base} ({entry.git_subdirectory})", args
        )
    path = Path(source).expanduser().resolve()
    if path.is_file() and path.suffix == ".whl":
        return entry, InstallPlan(f"{label} wheel: {path}", _sibling_args(path, entry))
    if not path.is_dir() or not (path / "pyproject.toml").is_file():
        raise ToolsError(
            f"--from {source!r}: not a project directory, wheel or git URL"
        )
    root = _workspace_root(path)
    if entry is not None and root is not None:
        if not (root / entry.git_subdirectory / "pyproject.toml").is_file():
            raise ToolsError(f"{root} does not contain {entry.git_subdirectory}")
        return entry, InstallPlan(
            f"{label} checkout: {root} (build wheels, export constraints)",
            (),
            prepare=lambda: _local_checkout_args(entry, root, runner, reinstall),
        )
    return entry, InstallPlan(f"{label} directory: {path}", (str(path),))


def _pre_rename(name: str, installed: dict[str, Installed]) -> Installed | None:
    return installed.get(name) if lookup(name) is not None else None


def install(
    name: str,
    *,
    version: str | None = None,
    source: str | None = None,
    reinstall: bool = False,
    assume_yes: bool = False,
    run_setup: bool = True,
    runner: Runner | None = None,
    io: ToolsIo | None = None,
) -> int:
    runner = runner or Runner()
    io = io or ToolsIo.terminal()
    entry, plan = resolve_source(
        name, version=version, source=source, runner=runner, reinstall=reinstall
    )
    # A source taken from the environment needs the same consent as --from.
    explicit = source is not None or (
        entry is not None and bool(os.environ.get("ZCAP_SOURCE"))
    )
    if explicit:
        io.emit(f"Install `{name}` from {plan.description}")
        if not _confirm(io, "Proceed?", default=False, assume_yes=assume_yes):
            raise ToolsError(
                "not confirmed; re-run with --yes to confirm non-interactively"
            )
    else:
        io.emit(f"Install `{name}` from {plan.description}")

    backend = _backend(runner)
    if backend == "pipx" and plan.prepare is not None:
        raise ToolsError("installing from a checkout needs uv (uv build/export)")
    installed = installed_tools(runner, backend)
    distribution = entry.distribution if entry else name

    old = _pre_rename(name, installed)
    if old is not None:
        io.emit(
            f"Found a pre-rename install `{old.name} {old.version}`; it owns the "
            f"`{name}` executable that zcap-{name} also provides."
        )
        if not _confirm(
            io, f"Uninstall `{old.name}` first?", default=True, assume_yes=assume_yes
        ):
            raise ToolsError(
                f"refusing to install over `{old.name}`; run "
                f"`{backend} tool uninstall {old.name}` first"
                if backend == "uv"
                else f"refusing to install over `{old.name}`; run "
                f"`pipx uninstall {old.name}` first"
            )
        removed = runner(_uninstall_argv(backend, old.name))
        if removed.returncode != 0:
            raise ToolsError(
                f"could not uninstall {old.name}:\n{removed.stderr.strip()}"
            )
        io.emit(f"Uninstalled `{old.name}`.")
    if distribution in installed and not reinstall:
        raise ToolsError(
            f"{distribution} {installed[distribution].version} is already installed; "
            "use --reinstall to replace it"
        )

    tail = plan.uv_args if plan.prepare is None else plan.prepare()
    force = ["--force"] if reinstall else []
    if backend == "uv":
        argv = ["uv", "tool", "install", *force, *tail]
    else:
        argv = _pipx_argv(tail, force)
    result = runner(argv, capture=False)
    if result.returncode != 0:
        raise ToolsError(f"{backend} failed to install {distribution}")
    io.emit(f"Installed {distribution}.")

    executable = _executable(runner, backend, name)
    if (
        run_setup
        and io.interactive
        and _confirm(io, f"Run `{name} setup` now?", default=True, assume_yes=False)
    ):
        runner([executable, "setup"], capture=False)
    elif run_setup:
        io.emit(f"Next: run `{name} setup` in a terminal.")
    doctor = runner([executable, "doctor"])
    for line in _doctor_summary(doctor, name):
        io.emit(line)
    return 0


def _doctor_summary(doctor: RunResult, name: str) -> list[str]:
    """Condense the doctor envelope; fall back to raw output if unparseable."""
    try:
        result = json.loads(doctor.stdout)["result"]
        checks = result["checks"]
        failed = [key for key, check in checks.items() if not check.get("ok")]
    except (ValueError, KeyError, TypeError, AttributeError):
        raw = (doctor.stdout or doctor.stderr).strip()
        lines = [raw] if raw else []
    else:
        if result.get("all_ok") and not failed:
            return ["doctor: all checks passed"]
        lines = [f"doctor: failing checks: {', '.join(failed) or 'see output'}"]
    if doctor.returncode != 0:
        lines.append(f"`{name} doctor` reported problems; `{name} setup` fixes most.")
    return lines


def _pipx_argv(tail: Sequence[str], force: list[str]) -> list[str]:
    """Translate the uv argv tail to pipx; pipx takes extra deps via --pip-args."""
    spec, extra, index = tail[0], [], 1
    while index < len(tail):
        flag, value = tail[index], tail[index + 1]
        extra += ["--constraint", value] if flag == "--constraints" else [value]
        index += 2
    argv = ["pipx", "install", *force, spec]
    if extra:
        argv += ["--pip-args", " ".join(extra)]
    return argv


# --- uninstall -------------------------------------------------------------------


def _uninstall_argv(backend: str, name: str) -> list[str]:
    return ["uv", "tool", "uninstall", name] if backend == "uv" else [
        "pipx", "uninstall", name,
    ]  # fmt: skip


def uninstall(
    name: str,
    *,
    assume_yes: bool = False,
    runner: Runner | None = None,
    io: ToolsIo | None = None,
) -> int:
    runner = runner or Runner()
    io = io or ToolsIo.terminal()
    entry = lookup(name)
    if entry is None:
        raise ToolsError(
            f"{name!r} is not in the built-in catalog; remove other tools with "
            "`uv tool uninstall <distribution>` yourself",
            usage=True,
        )
    backend = _backend(runner)
    installed = installed_tools(runner, backend)
    target = entry.distribution
    if target not in installed:
        old = _pre_rename(name, installed)
        if old is None:
            raise ToolsError(f"{target} is not installed")
        if not _confirm(
            io,
            f"{target} is not installed but pre-rename `{old.name}` is; uninstall it?",
            default=True,
            assume_yes=assume_yes,
        ):
            raise ToolsError("nothing uninstalled")
        target = old.name
    result = runner(_uninstall_argv(backend, target), capture=False)
    if result.returncode != 0:
        raise ToolsError(f"{backend} failed to uninstall {target}")
    io.emit(f"Uninstalled {target}. Your data was left in place:")
    io.emit(f"  config: {config.xdg_config_home() / name}")
    io.emit(f"  state and audit log: {config.xdg_state_home() / name}")
    return 0


__all__ = [
    "InstallPlan",
    "Installed",
    "RunResult",
    "Runner",
    "ToolsError",
    "ToolsIo",
    "install",
    "installed_tools",
    "list_tools",
    "resolve_source",
    "uninstall",
]
