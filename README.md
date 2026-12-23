# wstool: one folder per feature, across all your repos

Yesterday you added checkout validation to the API. Today you open a fresh session to show the error in the web app. Why explain the feature, the two repos and yesterday's decisions all over again?

wstool groups **Git worktrees for the repos you edit**, links to reference repos, and two short files in one folder. `CLAUDE.md` explains the feature. `PROGRESS.md` says where you stopped and what's next. Start a second feature in its own folder, even if it touches the same repos.

The folders work with any editor or agent. Claude Code gets a built-in `/progress` command. [See the options for Codex, Copilot CLI and OpenCode](#which-agent-gets-what).

![Create a feature folder with the picker: two repos as worktrees, the docs as a link. Write the feature briefing into CLAUDE.md. A fresh Claude Code session then knows the feature and the next file to change.](docs/media/workspace.gif)

## Why

A Git worktree gives you a checkout of one repo on another branch. A feature can span several repos. wstool keeps those checkouts together and gives the feature its own history, separate from the code.

- **Everything in reach.** Repos you change are worktrees on a feature branch. Repos you only need for reference are links to the original folder. The agent sees them all as subfolders.
- **A briefing for this feature.** The folder has its own `CLAUDE.md`: what the feature is, which folder is which repo, what matters. Open Claude Code in the feature folder so it sees the briefing.
- **Memory between sessions.** `PROGRESS.md` holds the feature's current state: goal, status, decisions, rejected options, open questions, reviewer feedback, links. The `/progress` command rewrites it and commits it, so `git log -p PROGRESS.md` shows how the feature got here.
- **Less repeated exploration.** In my Claude Code sessions, the Explore subagents mostly disappeared.

**Save progress before you stop.** Run `/progress` in Claude Code. It proposes a rewrite of `PROGRESS.md`, shows you the diff, and after you approve, commits it in the workspace repo. For example: "API validation is done. Kept it on the server so both clients share the same rules. Next: test the error state in the web app."

![A real Claude Code session in the feature folder: Claude makes a small change, then /progress rewrites PROGRESS.md with the status, decisions and next step. After your OK it commits it, and git log shows the progress history. Working time is sped up.](docs/media/progress.gif)

To see how the feature got here, run `git log -p PROGRESS.md` in the workspace folder.

**The next day.** Open a fresh session in the same folder and keep going. No need to reopen yesterday's chat.

When the feature ships, remove the folder, or keep it for later maintenance.

## Install

Use Python 3.11 or newer and Git. No third-party Python packages.

[Download the release ZIP](https://github.com/rojagtap/wstool/releases), extract it, and run this from the extracted folder:

```sh
python3 install.py
export PATH="$HOME/.local/bin:$PATH"
workspace --help
```

On Windows, use `python install.py` and add the bin folder the installer prints to `PATH`. The command is `workspace` (also available as `wstool`). If you manage your own Python environment, you can install the bundled wheel with `python3 -m pip install ./multi_repo_worktree_cli-0.1.0-py3-none-any.whl`.

## Create a feature folder

Set your Git name and email first: setup makes a local commit. Then create a workspace and answer the prompts for each repo (`gitw` for a worktree you'll change, `sl` for a link you'll only read):

```sh
workspace create checkout
cd ~/workspaces/checkout
workspace show
```

Or save the set of repos as a recipe (the CLI calls it an *archetype*) and reuse it for the next feature:

```sh
workspace archetype save web-api --from checkout
workspace create order-history web-api
```

You can also add a repo later from inside the folder: `workspace add-source ~/projects/shared-docs` links it, `--type gitw` makes a worktree instead.

A typical folder:

```text
checkout/
├── CLAUDE.md        # the feature briefing, for Claude Code
├── PROGRESS.md      # current state, rewritten by /progress
├── api/             # worktree on ws/checkout
├── web/             # worktree on ws/checkout
├── docs -> ~/projects/docs   # link, for reference
└── notes/           # scratch space
```

The folder has its own small Git repo for `CLAUDE.md`, `PROGRESS.md` and workspace settings. It doesn't track the worktrees: you commit code inside `api/` and `web/` as usual.

## Work in it with your agent

**Write the briefing once.** Start Claude Code in the workspace folder, not inside `api/` or `web/`, and say:

> We're building the new checkout flow: server-side validation in `api/`, the form and error states in `web/`. `docs/` is reference only. Add a short feature briefing to CLAUDE.md: the goal, which folder does what, and the key files.

**Then just give tasks.** The briefing asks Claude Code to read `PROGRESS.md` at the start. In a fresh session, try:

> Add the error state for an expired card.

Check whether the agent can find the form and the validation decision without you repeating the repo paths.

**Save before you stop.** Run `/progress` as described under [Save progress before you stop](#why) above.

## Keep the worktrees current

```sh
workspace rebase
```

From inside the workspace, this fetches `origin` and rebases each clean worktree onto its base branch. It skips dirty worktrees and linked repos (add `--include-linked` to include them). On a conflict it pauses like `git rebase`: fix it, then run `workspace rebase --continue`, or `--abort`.

## More commands

| Command | What it does |
|---|---|
| `workspace list` / `show [name]` | List workspaces, or show one's repos and worktree state |
| `workspace add-source` / `rm-source` | Add or remove a repo in the current workspace |
| `workspace archetype save/show` | Save and view recipes |
| `workspace adopt-progress [name \| --all]` | Add `PROGRESS.md` and `/progress` to a workspace made before they existed |
| `workspace adopt-sessions <project>` | Move existing Claude Code chats from a repo into this workspace (`--dry-run` first) |
| `workspace return-sessions --to <project>` | Move chats back |
| `workspace rm <name>` | Remove a workspace and its worktrees |
| `workspace data show` / `data init --local` | Where your private recipes and templates live |

## Good to know

- **Paths.** Workspaces go under `~/workspaces` by default. Set `WSTOOL_WORKSPACE` or pass `--workspace PATH`. `WSTOOL_SOURCE_ROOT` (default `~/projects`) is where the repo picker looks.
- **Linked folders are not read-only.** Edits through a link change the original files.
- **Other agents.** The briefing is a `CLAUDE.md` and `/progress` is a Claude Code command. To generate briefing files for Codex and Copilot CLI, create the workspace with `--agentsync` (needs the separate [AgentSync](DEPENDENCIES.md) binary; `python3 install.py --with-agentsync` can fetch a pinned, verified one). See the table below.
- **Moving chats depends on Claude Code's file layout.** `adopt-sessions` moves files under `~/.claude/projects/`. Back up first. `fzf` is optional.
- **Removal deletes local history.** `workspace rm` removes the workspace repo with its progress history. Check `workspace show <name>` first. `--force` can discard uncommitted work and delete local branches.
- **Not all-or-nothing.** A failed setup, rebase or removal can leave partial changes.

## Which agent gets what

| | Claude Code | Codex | Copilot CLI | OpenCode |
|---|---|---|---|---|
| Feature folder, worktrees, links, `rebase` | yes | yes | yes | yes |
| Briefing | `CLAUDE.md` | `AGENTS.md` with AgentSync | `.github/copilot-instructions.md` with AgentSync | not targeted |
| Progress update | `/progress` command | `command-progress` skill with AgentSync | `progress.prompt.md` with AgentSync | no dedicated setup |
| `adopt-sessions` / `return-sessions` | yes | no | no | no |

- **Without `--agentsync`** the workspace has only `CLAUDE.md` and a Claude Code command. Any agent can still read `CLAUDE.md` and `PROGRESS.md` if you ask it to: "Read CLAUDE.md and PROGRESS.md first."
- **With `--agentsync`** wstool keeps the briefing in `.ai/src/AGENTS.md` and the command in `.ai/src/commands/`, and runs `agentsync init --tools claude,copilot,codex` and `agentsync sync`. AgentSync then writes each agent's own files. AgentSync 0.47.0 generates `.claude/commands/progress.md`, `.agents/skills/command-progress/SKILL.md` and `.github/prompts/progress.prompt.md`. These are different formats. File generation was checked, not invocation in Codex or Copilot CLI. Don't assume `/progress` works there.
- **OpenCode** is not in the tools wstool passes to AgentSync.

## Docs and development

- [Architecture and limits](docs/architecture.md) · [Release process](RELEASING.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
- Run the tests from the checkout: `PYTHONPATH=src python3 -m unittest discover -s tests`.

## More tools for working with coding agents

- [Local Agent Fleet](https://github.com/rojagtap/fleet): let one agent ask an open session for help or start a worker in any of four coding CLIs.
- [agent-context-kit](https://github.com/rojagtap/agent-context-kit): choose which MCP servers and skills to load in Claude Code and Codex.
- [designmap](https://github.com/rojagtap/designmap): keep track of the low-level design while your agent writes the code.
