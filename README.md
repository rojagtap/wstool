# multi-repo-worktree-cli — One feature, one folder

Give one feature a folder for its Git worktrees and a progress file your next Claude Code session can read.

Update the checkout flow in the web app and the API today. Tomorrow, a fresh Claude Code session reads why validation stays on the server and sees which test still needs writing.

- Give each repo its own feature branch without switching your main checkout.
- Save a recipe for the repos you work on together.
- Run `/progress` to review and commit the handoff.
- Rebase the feature's worktrees from one place.

## Install

Use Python 3.11 or newer and Git. The tool has no third-party Python dependencies.

[Download the release ZIP](https://github.com/rojagtap/multi-repo-worktree-cli/releases), extract it, and run this from the extracted folder:

```sh
python3 install.py
export PATH="$HOME/.local/bin:$PATH"
workspace --help
```

On Windows, use `python install.py` and add the bin directory printed by the installer to `PATH`.

The installer uses the bundled wheel. It does not build from source or import your agent settings. Both `workspace` and `wstool` run the same tool. If you manage your own Python environment, you can install the included wheel directly with `python3 -m pip install ./wstool-0.1.0-py3-none-any.whl`.

## Create a workspace for the web app and API

Set your Git name and email first: setup makes a local commit. The built-in `multi-repo` recipe needs existing Git checkouts with at least one commit at `~/projects/web` and `~/projects/api`.

```sh
workspace archetype show multi-repo
workspace create checkout multi-repo
cd ~/workspaces/checkout
workspace show
```

If your repos live elsewhere, run `workspace create checkout` instead and choose `gitw` for each Git repo. In either case, use the path printed by `create` if it differs from the example.

With the built-in recipe, `web/` and `api/` are separate Git worktrees, each on `ws/checkout` in its own repo. A worktree is another checkout of an existing repo. Make and commit code changes inside those worktrees as usual. The parent folder has its own Git repo for workspace files, including `.workspace.json`, `CLAUDE.md`, and `PROGRESS.md`. It does not track the worktrees.

## Pick up in a fresh Claude Code session

Start Claude Code in the workspace root, not inside `web/` or `api/`. Before you stop for the day, run `/progress` in Claude Code. It proposes a rewrite of `PROGRESS.md` and shows you the diff. After you approve it, the command asks Claude to write and commit the update in the workspace repo.

Keep the current goal, status, decisions, rejected options, open questions, and feedback in that one file. For checkout, that might be: “API validation is done. We kept it on the server so both clients share the same rules. Next: test the error state in the web app.”

Tomorrow, open a fresh session in the same folder. `CLAUDE.md` tells Claude to read `PROGRESS.md` first. You don't need to reopen yesterday's chat. To see when a decision changed, run this from the workspace root:

```sh
git log -p PROGRESS.md
```

## Reuse the same repos for the next feature

Save the current setup as a TOML recipe. The CLI calls it an *archetype*.

```sh
workspace archetype save web-api --from checkout
workspace create order-history web-api
```

The recipe keeps the source paths and types, not your current branches or progress. For a folder you want to link rather than check out, run `workspace add-source ~/projects/shared-docs` from inside the workspace, with a path that already exists. This makes a symlink to the original folder. On Windows, symlinks need Developer Mode or suitable permissions.

## Rebase the worktrees together

Run `workspace rebase` from inside the workspace. It fetches `origin` and rebases each clean worktree onto its recorded base. It skips dirty worktrees and repos with no `origin`.

If it pauses on a conflict, follow the printed instructions to finish the Git rebase in that worktree. Then run `workspace rebase --continue` to do the rest. To stop the run, use `workspace rebase --abort`. It does not undo worktrees that already rebased.

## Move an existing Claude Code session

You don't need this for the progress-file workflow. Back up your Claude Code data before moving an existing chat. Name the source project by its folder name under your source root, or by its full path.

From inside the workspace, preview a move from `web` under your source root and select the sessions you want:

```sh
workspace adopt-sessions web --dry-run
```

If the preview is right, repeat without `--dry-run`. To move selected sessions back to the web project's session folder, preview `workspace return-sessions --to web --dry-run` and then repeat without `--dry-run`.

## Good to know

- **Workspace paths.** New workspaces go under `~/workspaces` by default. Set `WSTOOL_WORKSPACE` or pass `--workspace PATH` before the subcommand to use another root. `WSTOOL_SOURCE_ROOT` changes where the picker looks and where a session project name resolves (default `~/projects`). It doesn't change the built-in recipe's paths.
- **Private recipes and templates.** `workspace data show` prints the active data directory. `--data-dir PATH` before the subcommand takes precedence over `WSTOOL_DATA_DIR`, then discovery up from the current directory, then OS defaults. Defaults are `~/Library/Application Support/wstool` on macOS, `$XDG_DATA_HOME/wstool` on Linux (or `~/.local/share/wstool`), and `%APPDATA%/wstool` on Windows (or `~/AppData/Roaming/wstool`).
- **Project-local settings.** Run `workspace data init --local` from the project root for `.wstool-local/archetypes/` and `.wstool-local/templates/`. It adds an ignore rule; it won't untrack files already in Git. User recipes and templates stay out of release bundles and can override built-ins by name. The progress template is reserved.
- **Linked folders aren't read-only.** Edits through symlinks change the original files. Rebase leaves linked repos alone unless you pass `--include-linked`, which can rebase the branch checked out in the original repo.
- **Local history stays local unless you share it.** The workspace repo keeps its metadata and progress history separate from the source repos. Keep private progress and session files out of published releases. `/progress` is a Claude Code prompt you invoke, not an automatic session-end hook.
- **Session moves depend on Claude Code's on-disk layout.** They move selected files under `~/.claude/projects/`; they do not copy or convert them. This is for Claude Code, not other agents. `fzf` is optional; there is a plain-text session picker.
- **AgentSync is optional.** If you want the same workspace instructions in Codex and Copilot, put the separate `agentsync` binary on `PATH` and create a new workspace with `--agentsync`. The release installer can download and verify a pinned binary on supported platforms: `python3 install.py --with-agentsync`. Installing it does not turn it on for every workspace. See [Dependencies](DEPENDENCIES.md).
- **Removal deletes the workspace's local history.** Inspect it with `workspace show checkout` and keep any progress history and scratch files you need. Run `workspace rm checkout` from outside the workspace. `--force` can discard uncommitted work and delete local branches. If you remove the program, keep the saved recipes and templates in the directory reported by `workspace data show`; on Linux that directory can also contain the installed version.
- **Operations aren't all-or-nothing.** A failed setup, rebase, or removal can leave partial changes. Filesystem behavior and session moves still need more platform testing.

## Docs and development

- [Architecture and limits](docs/architecture.md) · [Release process](RELEASING.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
- Related: [Local Agent Fleet](https://github.com/rojagtap/local-agent-fleet-cli) lets Claude Code and Codex start subagents and message each other's live sessions. It installs separately.
- Run the tests from the source checkout: `PYTHONPATH=src python3 -m unittest discover -s tests`.
