"""Stamp a new zcap capability from the repository's authoring conventions."""

from __future__ import annotations

import argparse
import importlib
import keyword
import re
import sys
from importlib.resources import files
from pathlib import Path
from string import Template

from zcap.testing import regenerate_agent_context_snapshot

_NAME = re.compile(r"^[a-z][a-z0-9-]*$")
_MEMBERS = re.compile(
    r"(?m)^(?P<head>members\s*=\s*\[\s*\n)"
    r"(?P<body>(?:[ \t]*\"[^\n]+\",\s*\n)*)"
    r"(?P<tail>[ \t]*\])"
)
_TEMPLATES = {
    "pyproject.toml.template": "pyproject.toml",
    "package_init.py.template": "src/${package}/__init__.py",
    "config.py.template": "src/${package}/config.py",
    "capability_none.py.template": "src/${package}/capability.py",
    "capability_google.py.template": "src/${package}/capability.py",
    "test_cli.py.template": "tests/test_cli.py",
    "test_snapshot.py.template": "tests/test_agent_context_snapshot.py",
    "SKILL.md.template": "skill/SKILL.md",
    "SETUP.md.template": "SETUP.md",
    "config.example.yaml.template": "config.example.yaml",
    "LICENSE.template": "LICENSE",
}


def _class_name(name: str) -> str:
    return "".join(part.capitalize() for part in name.replace("-", "_").split("_"))


def _render(
    target: Path, *, name: str, provider: str, workspace_mode: bool
) -> None:
    package = name.replace("-", "_")
    values = {
        "name": name,
        "package": package,
        "class_name": _class_name(name),
        "uv_sources": (
            "[tool.uv.sources]\nzcap-python = { workspace = true }\n"
            if workspace_mode
            else ""
        ),
    }
    template_root = files("zcap.scaffold").joinpath("templates")
    selected = {
        key: value
        for key, value in _TEMPLATES.items()
        if not key.startswith("capability_")
        or key == f"capability_{provider}.py.template"
    }
    for template_name, relative_template in selected.items():
        relative = Template(relative_template).substitute(values)
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        source = template_root.joinpath(template_name).read_text()
        destination.write_text(Template(source).substitute(values))


def _write_snapshot(target: Path, package: str) -> None:
    source = str(target / "src")
    sys.path.insert(0, source)
    previous_bytecode_setting = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        capability_module = importlib.import_module(f"{package}.capability")
        capability = getattr(capability_module, package)
        regenerate_agent_context_snapshot(
            capability.cli(), target / "tests" / "agent_context.snapshot.json"
        )
    finally:
        sys.dont_write_bytecode = previous_bytecode_setting
        sys.path.remove(source)
        for module_name in tuple(sys.modules):
            if module_name == package or module_name.startswith(f"{package}."):
                del sys.modules[module_name]


def _section_headers(contents: str) -> list[re.Match[str]]:
    return list(re.finditer(r"(?m)^\[([^]]+)\]\s*$", contents))


def _workspace_headers(contents: str) -> list[re.Match[str]]:
    return [
        header
        for header in _section_headers(contents)
        if header.group(1) == "tool.uv.workspace"
    ]


def _workspace_pyproject(root: Path) -> bool:
    try:
        contents = (root / "pyproject.toml").read_text()
    except OSError:
        return False
    return len(_workspace_headers(contents)) == 1


def _insert_member(root: Path, member: str) -> bool:
    pyproject = root / "pyproject.toml"
    try:
        original = pyproject.read_text()
    except OSError:
        return False
    section_headers = _section_headers(original)
    workspace_headers = _workspace_headers(original)
    if len(workspace_headers) != 1:
        return False
    header = workspace_headers[0]
    following = next(
        (item for item in section_headers if item.start() > header.start()), None
    )
    section_end = following.start() if following is not None else len(original)
    section = original[header.end() : section_end]
    matches = list(_MEMBERS.finditer(section))
    if len(matches) != 1:
        return False
    match = matches[0]
    existing = re.findall(r'^\s*"([^"\n]+)",\s*$', match["body"], re.MULTILINE)
    if member in existing:
        return True
    replacement = (
        match["head"]
        + match["body"]
        + f'    "{member}",\n'
        + match["tail"]
    )
    start = header.end() + match.start()
    end = header.end() + match.end()
    updated = original[:start] + replacement + original[end:]
    pyproject.write_text(updated)
    return True


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zcap",
        description="Developer tooling for zcap capabilities.",
    )
    subparsers = parser.add_subparsers(dest="operation", required=True)
    new = subparsers.add_parser(
        "new",
        help="Stamp a capability (names conventionally end in 'ctl').",
    )
    new.add_argument("name", help="lowercase package/console name, usually <domain>ctl")
    new.add_argument("--provider", choices=("google", "none"), default="none")
    new.add_argument(
        "--directory",
        type=Path,
        default=None,
        help=(
            "parent directory for the capability "
            "(default: capabilities/ in a uv workspace, current directory otherwise)"
        ),
    )
    subparsers.add_parser("list", help="List the built-in example CLIs.")
    install = subparsers.add_parser(
        "install",
        help="Install a built-in example CLI (calctl, mailctl, taskctl, ...).",
        description=(
            "Install a catalog tool as an isolated uv tool (pipx if uv is missing). "
            "Source: --from, else $ZCAP_SOURCE, else PyPI zcap-<name> (dependencies "
            "not locked). A --from or $ZCAP_SOURCE install must be confirmed (--yes "
            "without a terminal). Names outside the catalog are refused without --from."
        ),
    )
    install.add_argument("name")
    install.add_argument("--version", help="PyPI version to install")
    install.add_argument(
        "--from",
        dest="source",
        help="checkout directory, wheel file, or git URL (confirmed before use)",
    )
    install.add_argument("--reinstall", action="store_true", help="replace an install")
    install.add_argument("--no-setup", action="store_true", help="skip the setup offer")
    install.add_argument("-y", "--yes", action="store_true", help="assume yes")
    uninstall = subparsers.add_parser(
        "uninstall", help="Uninstall a built-in example CLI (data is kept)."
    )
    uninstall.add_argument("name")
    uninstall.add_argument("-y", "--yes", action="store_true", help="assume yes")
    guide = subparsers.add_parser(
        "guide",
        help="One short page about several tools, for an agent's instructions.",
        description=(
            "Prints every command of the named tools and the common rules once. Put it "
            "into the instructions of an agent, so that it needs no --help calls. "
            "Print it again after an update or a change of the rules file."
        ),
    )
    guide.add_argument("names", nargs="+", metavar="TOOL")
    approval = subparsers.add_parser(
        "approval",
        help="Phone approval through Telegram (experimental).",
        description=(
            "Experimental. It stops a careless agent, not one that works around it."
        ),
    )
    commands = approval.add_subparsers(dest="approval_command", required=True)
    setup = commands.add_parser(
        "setup", help="Set the bot token and your chat (a person, at a terminal)."
    )
    setup.add_argument(
        "--api-url",
        default=None,
        help="Bot API address, saved in the settings; for tests with a fake server",
    )
    commands.add_parser("test", help="Send a test request and wait for the answer.")
    return parser


def _run_approval(args: argparse.Namespace) -> int:
    from zcap import approval, telegram
    from zcap.setup import SetupIo

    io = SetupIo.terminal()
    try:
        if args.approval_command == "test":
            return 0 if approval.send_test(emit=io.emit) else 1
        if not io.interactive:
            print(
                "zcap: approval setup is for a person at a terminal", file=sys.stderr
            )
            return 2
        approval.setup(
            api_url=args.api_url or telegram.API_URL,
            input_line=io.input,
            hidden_input=io.hidden_input,
            emit=io.emit,
        )
        return 0
    except telegram.ChannelError as error:
        print(f"zcap: {error}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("zcap: stopped", file=sys.stderr)
        return 130
    except Exception as error:
        # The message could hold the token, so only the type is reported.
        print(f"zcap: unexpected {type(error).__name__}", file=sys.stderr)
        return 1


def _run_tools(args: argparse.Namespace) -> int:
    from zcap import tools

    try:
        if args.operation == "list":
            return tools.list_tools()
        if args.operation == "install":
            return tools.install(
                args.name,
                version=args.version,
                source=args.source,
                reinstall=args.reinstall,
                assume_yes=args.yes,
                run_setup=not args.no_setup,
            )
        return tools.uninstall(args.name, assume_yes=args.yes)
    except tools.ToolsError as error:
        print(f"zcap: {error}", file=sys.stderr)
        return 2 if error.usage else 1


def main(argv: list[str] | None = None) -> int:
    """Run the zcap developer CLI."""
    args = _parser().parse_args(argv)
    if args.operation in ("list", "install", "uninstall"):
        return _run_tools(args)
    if args.operation == "guide":
        from zcap import guide

        return guide.main(args.names)
    if args.operation == "approval":
        return _run_approval(args)
    package = args.name.replace("-", "_")
    if (
        not _NAME.fullmatch(args.name)
        or not package.isidentifier()
        or keyword.iskeyword(package)
    ):
        print(
            "zcap: invalid name; use lowercase letters, digits, and hyphens, "
            "starting with a letter",
            file=sys.stderr,
        )
        return 2

    root = Path.cwd().resolve()
    workspace_mode = _workspace_pyproject(root)
    default_directory = Path("capabilities") if workspace_mode else Path(".")
    requested_directory = args.directory or default_directory
    directory = (
        requested_directory
        if requested_directory.is_absolute()
        else root / requested_directory
    )
    target = (directory / args.name).resolve()
    if target.exists():
        print(f"zcap: target already exists: {target}", file=sys.stderr)
        return 2

    _render(
        target,
        name=args.name,
        provider=args.provider,
        workspace_mode=workspace_mode,
    )
    _write_snapshot(target, package)
    inserted = False
    try:
        member = target.relative_to(root).as_posix()
    except ValueError:
        member = target.as_posix()
    if workspace_mode:
        inserted = _insert_member(root, member)

    print(f"Created {target}")
    print("Next steps:")
    if workspace_mode:
        if not inserted:
            print(f'  add this workspace member to pyproject.toml: "{member}",')
        print("  uv sync --all-packages")
        print(f"  uv run {args.name} doctor")
        print(f"  uv run pytest {member} -q")
    else:
        print(f"  cd {target}")
        print("  uv sync")
        print(f"  uv run {args.name} doctor")
        print("  uv run pytest -q")
        print(
            "  ensure zcap-python is resolvable from an index or an explicit "
            "[tool.uv.sources] entry you control until it is published"
        )
    print("  review tests/agent_context.snapshot.json before committing")
    print("  complete the generated SETUP.md and skill/SKILL.md stubs")
    print("  name the copyright holder in LICENSE, or choose another license")
    print("  see docs/AUTHORING.md for the authoring contract")
    return 0


__all__ = ["main"]
