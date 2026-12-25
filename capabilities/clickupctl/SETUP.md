# Set up clickupctl

Install the capability, then run the local human setup flow:

```bash
uv tool install zcap-clickupctl
clickupctl setup
```

To install from a [repository checkout](https://github.com/alexzanco/zcap) instead,
run `uv tool install .` in `capabilities/clickupctl`.

The distribution is named `zcap-clickupctl`; the command stays `clickupctl`. If
`uv tool list` still shows a tool named `clickupctl` (installed before the
distribution rename), run `uv tool uninstall clickupctl` first.

Create a ClickUp API token in ClickUp settings. Setup reads it through a hidden
prompt, lists the workspaces the token can see and asks which one this
configuration serves (only when there are several), then optionally asks for list
aliases and lead/task defaults, verifies them, and writes a private `0600`
configuration. It never prints the token.

The configuration named `default` is used whenever `--config` is omitted. One token
can serve several configurations, one per workspace: for example `default` for
personal work and `team` for a shared lead pipeline.

Inspect safe configuration discovery after setup:

```bash
clickupctl config list --json
clickupctl config get --name default --json
clickupctl hierarchy get --json
clickupctl tasks search --list LIST_ID --json
clickupctl comments list --task-id TASK_ID --json
```

Copy [`config.example.yaml`](https://github.com/alexzanco/zcap/blob/main/capabilities/clickupctl/config.example.yaml) only when a local operator can protect the destination;
do not pass tokens on command lines. Aliases are optional shortcuts; any list in
the workspace also works as `--list LIST_ID`. An explicit `--list` overrides the
relevant lead or task default; without a default, lead and task commands need one.

## Workspace scoping and raw list IDs

Setup stores the chosen `workspace_id`. Workspace commands (`hierarchy get`,
`tasks search`, `lists create`) and any `--list` given as a raw ID stay inside it:
a list ID from another workspace is refused. Configurations written before this
field existed fall back to the token's only workspace, and otherwise ask for
`workspace_id` (`clickupctl workspaces list` shows the IDs).

Personal-productivity example: `clickupctl setup`, keep the name `default`, pick
the personal workspace, add no aliases. Keep one folder per area in ClickUp; agents
read `hierarchy get`, propose `lists create --folder ID`, and use `tasks search`
for reviews.

## Time zone

ClickUp stores a date without a time at 4 am of the time zone of the user who set
it ([date formatting](https://developer.clickup.com/docs/general-time)).
`clickupctl` reads and writes dates in the time zone of the token's ClickUp user
([authorized user](https://developer.clickup.com/reference/getauthorizeduser)). Set
`timezone: Europe/Berlin` (an IANA name) in the configuration to override it, or if
ClickUp does not report one. The same zone bounds `tasks search` date filters.

## Export limits

`leads export` reads each task's comments page by page. If it cannot reach the
oldest one (at most 200 requests a task), it sets `comments_complete` to false and
lists the tasks in `incomplete_comment_task_ids`. Threaded replies to comments are
not part of the export. Tasks changed while it runs can be missed or repeated.

## Personal data

Leads, tasks and comments can contain personal data such as contact details.
`clickupctl` keeps on your machine the API token in its configuration and, in its
state directory (`~/.local/state/clickupctl`), the audit log, a record of create
requests and large results, which include task content. Whatever your agent reads
is sent to the model provider it uses. You are responsible for having a lawful
basis for that, for the provider's terms and for deleting data you no longer need.

## Agent-runtime integration

Install [`skill/SKILL.md`](https://github.com/alexzanco/zcap/blob/main/capabilities/clickupctl/skill/SKILL.md) through the runtime's documented skill mechanism and make
`clickupctl` available on its executable path. The skill discovers only declared
operations; it never calls ClickUp directly. Keep setup local and human-run.

For separate agent identities, use distinct persistent `ZCAP_CONFIG_HOME` and
`ZCAP_STATE_HOME` roots, normally with `default` configuration in each. See the
[configuration and deployment guide](https://github.com/alexzanco/zcap/blob/main/docs/configuration-and-deployment.md)
for selection versus isolation guidance.
