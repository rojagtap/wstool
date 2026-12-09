#!/usr/bin/env python3
"""workspace — multi-repository workspaces with durable progress documents."""
from __future__ import annotations

import argparse
import dataclasses as dc
import datetime as dt
import difflib
import json
import os
import shutil
import string
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, Iterable


from .storage import Storage, valid_segment

TOOL_ROOT = Path(__file__).resolve().parent / "resources"
BUILTIN_ARCHETYPES_DIR = TOOL_ROOT / "archetypes"
BUILTIN_TEMPLATES_DIR = TOOL_ROOT / "templates"
STORAGE = Storage.discover()
ARCHETYPES_DIR = STORAGE.root / "archetypes"
TEMPLATES_DIR = STORAGE.root / "templates"
DEFAULT_WORKSPACE = Path(os.environ.get("WSTOOL_WORKSPACE", str(Path.home() / "workspaces")))
SOURCE_ROOT = Path(os.environ.get("WSTOOL_SOURCE_ROOT", str(Path.home() / "projects")))
VERSION = "0.1.0"
AGENTSYNC_ENABLED = False

def template_directory(name: str) -> Path:
    if not valid_segment(name):
        raise WorkspaceError(f"invalid template name: {name!r}")
    local = TEMPLATES_DIR / name
    return local if name != "_progress" and local.is_dir() else BUILTIN_TEMPLATES_DIR / name
MANIFEST_NAME = ".workspace.json"
TMPL_SUFFIX = ".tmpl"
CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"

# Progress system: a per-workspace mutable PROGRESS.md tracked in a workspace-
# local metadata git repo, plus a /progress slash command. Seeded into every
# workspace by do_scaffold() and retrofittable via `adopt-progress`.
PROGRESS_TEMPLATE_NAME = "_progress"
PROGRESS_DOC_NAME = "PROGRESS.md"
PROGRESS_BLOCK_MARKER = "wstool:progress-block:v1"
PROGRESS_DOC_MARKER = "wstool:progress-doc:v1"

# Block appended to a workspace's CLAUDE.md so Claude knows the progress doc
# exists and reads it on session start. The marker on the first line is used
# for idempotence detection.
PROGRESS_CLAUDE_MD_BLOCK = """\
<!-- ${marker} -->
## Progress doc

This workspace has a progress doc at `PROGRESS.md` capturing the current
state of the feature — decisions, rejected alternatives, open questions,
feedback inbox, references, and linked artifacts. Its history is the git
log of this workspace dir.

- **Read `PROGRESS.md` at the start of work in this workspace** before
  making non-trivial changes. It is the primary source of "where did we
  leave off."
- For history of past states (e.g., "why did we change our mind on X?"),
  run `git log -p PROGRESS.md` from this dir. Default to the current doc;
  reach for history only on demand.
- Use the `/progress` slash command to update the doc and commit. Do not
  edit `PROGRESS.md` outside the slash command — it owns the
  review-diff-commit flow.
"""

# AgentSync integration: when available, init + sync distributes workspace
# instructions to Claude, Copilot, and Codex automatically.
AGENTSYNC_PROGRESS_BLOCK_MARKER = "wstool:progress-block:v1"

TYPE_SYMLINK = "symlink"
TYPE_WORKTREE = "git_worktree"
TYPE_ASK = "ask"

TYPE_ALIASES = {
    "sl": TYPE_SYMLINK,
    "symlink": TYPE_SYMLINK,
    "gitw": TYPE_WORKTREE,
    "git_worktree": TYPE_WORKTREE,
    "ask": TYPE_ASK,
}


# ──────────────────────────────────────────────────────────────── errors ──

class WorkspaceError(Exception):
    """User-visible error. Printed without traceback."""


def die(msg: str, code: int = 1) -> None:
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


def warn(msg: str) -> None:
    print(f"warning: {msg}", file=sys.stderr)


# ──────────────────────────────────────────────────────── data classes ──

@dc.dataclass
class SourceSpec:
    """A source as declared in an archetype (pre-resolution)."""
    type: str                      # TYPE_SYMLINK | TYPE_WORKTREE | TYPE_ASK
    source: str                    # raw tilde-path
    target_name: str
    base: str | None = None        # gitw only
    branch: str | None = None      # gitw only; may contain placeholders

    _ALLOWED_KEYS = {"type", "source", "target_name", "base", "branch"}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SourceSpec:
        unknown = set(d) - cls._ALLOWED_KEYS
        if unknown:
            raise WorkspaceError(
                f"source entry has unknown keys {sorted(unknown)}; "
                f"allowed: {sorted(cls._ALLOWED_KEYS)}. "
                f"(hint: root-level keys like scratch_dirs must appear "
                f"BEFORE any [[sources]] block in TOML)"
            )
        raw_type = d.get("type", TYPE_SYMLINK)
        if raw_type not in TYPE_ALIASES:
            raise WorkspaceError(
                f"unknown source type {raw_type!r}; "
                f"valid: {sorted(set(TYPE_ALIASES))}"
            )
        return cls(
            type=TYPE_ALIASES[raw_type],
            source=d["source"],
            target_name=d["target_name"],
            base=d.get("base"),
            branch=d.get("branch"),
        )


@dc.dataclass
class Archetype:
    name: str
    description: str
    sources: list[SourceSpec]
    scratch_dirs: list[str]
    template: str | None = None   # name of dir under templates/, or None

    @classmethod
    def load(cls, path: Path) -> Archetype:
        try:
            with path.open("rb") as f:
                data = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise WorkspaceError(f"invalid TOML in {path}: {e}") from e
        except FileNotFoundError:
            raise WorkspaceError(f"archetype not found: {path}")

        name = data.get("name")
        if not name:
            raise WorkspaceError(f"{path}: missing required field 'name'")
        if name != path.stem:
            raise WorkspaceError(
                f"{path}: name {name!r} must equal filename stem {path.stem!r}"
            )
        description = data.get("description")
        if not description:
            raise WorkspaceError(f"{path}: missing required field 'description'")

        raw_sources = data.get("sources", [])
        if not raw_sources:
            raise WorkspaceError(f"{path}: at least one [[sources]] entry required")
        sources = [SourceSpec.from_dict(s) for s in raw_sources]

        seen_targets: set[str] = set()
        for s in sources:
            if not valid_segment(s.target_name):
                raise WorkspaceError(
                    f"{path}: invalid target_name {s.target_name!r}"
                )
            if s.target_name in seen_targets:
                raise WorkspaceError(
                    f"{path}: duplicate target_name {s.target_name!r}"
                )
            seen_targets.add(s.target_name)

        scratch_dirs = data.get("scratch_dirs", [])
        for d in scratch_dirs:
            if not valid_segment(d):
                raise WorkspaceError(f"{path}: invalid scratch_dir {d!r}")

        template = data.get("template")
        if template is not None:
            if not valid_segment(template):
                raise WorkspaceError(f"{path}: invalid template {template!r}")
            if not template_directory(template).is_dir():
                raise WorkspaceError(
                    f"{path}: template {template!r} not found at "
                    f"{TEMPLATES_DIR / template}"
                )

        return cls(
            name=name,
            description=description,
            sources=sources,
            scratch_dirs=list(scratch_dirs),
            template=template,
        )


@dc.dataclass
class ResolvedSource:
    """Source after type resolution (no more `ask`) and path expansion."""
    type: str                      # TYPE_SYMLINK | TYPE_WORKTREE
    target_name: str
    upstream: Path                 # resolved source path (real path)
    base: str | None = None        # gitw only
    branch: str | None = None      # gitw only

    def to_manifest_entry(self, real_path: Path) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "type": self.type,
            "target_name": self.target_name,
            "real_path": str(real_path),
        }
        if self.type == TYPE_WORKTREE:
            entry["upstream"] = str(self.upstream)
            entry["branch"] = self.branch
            if self.base:
                entry["base"] = self.base
        return entry


# ───────────────────────────────────────────────────────────── manifest ──

def manifest_path(project_dir: Path) -> Path:
    return project_dir / MANIFEST_NAME


def read_manifest(project_dir: Path) -> dict[str, Any]:
    path = manifest_path(project_dir)
    if not path.exists():
        raise WorkspaceError(f"no manifest at {path}")
    with path.open() as f:
        manifest = json.load(f)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("sources"), list):
        raise WorkspaceError("invalid workspace manifest")
    for source in manifest["sources"]:
        if not isinstance(source, dict) or not valid_segment(source.get("target_name")):
            raise WorkspaceError("invalid source name in manifest")
        if source.get("type") not in (TYPE_SYMLINK, TYPE_WORKTREE):
            raise WorkspaceError("invalid source type in manifest")
        if source["type"] == TYPE_WORKTREE:
            expected = (project_dir / source["target_name"]).resolve()
            if Path(source.get("real_path", "")).resolve() != expected:
                raise WorkspaceError("manifest worktree path is outside its workspace target")
    return manifest


def write_manifest(project_dir: Path, manifest: dict[str, Any]) -> None:
    with manifest_path(project_dir).open("w") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")


def find_project_from_cwd(start: Path | None = None) -> Path:
    """Walk up from CWD looking for a .workspace.json."""
    cur = (start or Path.cwd()).resolve()
    for p in [cur, *cur.parents]:
        if (p / MANIFEST_NAME).exists():
            return p
    raise WorkspaceError(
        "not inside a workspace project (no .workspace.json found walking up from cwd)"
    )


# ───────────────────────────────────────────────────────────────── git ──

def git(repo: Path, *args: str, check: bool = True,
        capture: bool = False) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-C", str(repo), *args]
    return subprocess.run(
        cmd,
        check=check,
        text=True,
        capture_output=capture,
    )


def is_git_repo(path: Path) -> bool:
    """True iff `path` is the top-level of a git working tree (not a subdir).

    `git worktree add` from a subdir creates a worktree of the whole parent
    repo — not just the subdir — which is almost never what the caller wants.
    So for our purposes, only the repo root qualifies as a valid gitw source.
    """
    try:
        r = git(path, "rev-parse", "--show-toplevel",
                check=False, capture=True)
    except FileNotFoundError:
        return False
    if r.returncode != 0:
        return False
    toplevel = Path(r.stdout.strip()).resolve()
    return toplevel == path.resolve()


def git_repo_toplevel(path: Path) -> Path | None:
    """Return the top-level of the repo containing `path`, or None."""
    try:
        r = git(path, "rev-parse", "--show-toplevel",
                check=False, capture=True)
    except FileNotFoundError:
        return None
    if r.returncode != 0:
        return None
    return Path(r.stdout.strip()).resolve()


def git_default_base(repo: Path) -> str:
    """Find `origin/HEAD` branch, e.g. `origin/master`."""
    r = git(repo, "symbolic-ref", "refs/remotes/origin/HEAD",
            check=False, capture=True)
    if r.returncode == 0:
        ref = r.stdout.strip()
        return ref.removeprefix("refs/remotes/")
    r = git(repo, "rev-parse", "--abbrev-ref", "HEAD", capture=True)
    return r.stdout.strip()


def branch_exists(repo: Path, branch: str) -> bool:
    r = git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}",
            check=False)
    return r.returncode == 0


def branch_checked_out_elsewhere(repo: Path, branch: str) -> Path | None:
    r = git(repo, "worktree", "list", "--porcelain", capture=True)
    wt: Path | None = None
    for line in r.stdout.splitlines():
        if line.startswith("worktree "):
            wt = Path(line[len("worktree "):])
        elif line == f"branch refs/heads/{branch}":
            return wt
    return None


def worktree_is_dirty(worktree: Path) -> tuple[bool, str]:
    r = git(worktree, "status", "--porcelain", capture=True)
    out = r.stdout.strip()
    return (bool(out), out)


def git_worktree_add(upstream: Path, target: Path, branch: str, base: str) -> None:
    # `--track` makes the new branch track `base` as its upstream, so
    # `git pull`/`git push`/`git status` "ahead/behind" work without the
    # user having to run `git branch --set-upstream-to` manually.
    git(upstream, "worktree", "add", "--track", "-b", branch, str(target), base)


def git_worktree_remove(upstream: Path, target: Path, force: bool = False) -> None:
    args = ["worktree", "remove", str(target)]
    if force:
        args.append("--force")
    git(upstream, *args)


def git_worktree_prune(upstream: Path) -> None:
    git(upstream, "worktree", "prune")


def git_branch_delete(upstream: Path, branch: str, force: bool = False) -> bool:
    """Delete a local branch. Returns True if removed, False if absent."""
    if not branch_exists(upstream, branch):
        return False
    flag = "-D" if force else "-d"
    r = git(upstream, "branch", flag, branch, check=False, capture=True)
    if r.returncode != 0:
        # `-d` refuses unmerged branches; caller decides whether to escalate.
        return False
    return True


# ─────────────────────────────────────────────────── validation + scaffold ──

def expand_path(raw: str) -> Path:
    return Path(raw).expanduser()


def resolve_source_strict(raw: str) -> Path:
    """Expand ~, resolve symlinks, require existence."""
    p = expand_path(raw)
    if not p.exists():
        raise WorkspaceError(f"source does not exist: {raw} (resolved to {p})")
    return p.resolve(strict=True)


def auto_branch(project_name: str) -> str:
    return f"ws/{project_name}"


def resolve_sources(
    specs: Iterable[SourceSpec], project_name: str, ask_answer: callable,
) -> list[ResolvedSource]:
    """Apply type resolution (`ask` prompts) + path expansion + branch defaults.

    `ask_answer(spec) -> (type, base_override, branch_override)` is called once
    per `ask` source. Passed in so tests can supply a canned responder.
    """
    resolved: list[ResolvedSource] = []
    for s in specs:
        real = resolve_source_strict(s.source)
        t = s.type
        base = s.base
        branch = s.branch
        if t == TYPE_ASK:
            t, base_over, branch_over = ask_answer(s)
            if base_over is not None:
                base = base_over
            if branch_over is not None:
                branch = branch_over
        if t == TYPE_WORKTREE:
            if not is_git_repo(real):
                toplevel = git_repo_toplevel(real)
                if toplevel is not None and toplevel != real:
                    raise WorkspaceError(
                        f"{s.target_name}: source {real} is inside git repo "
                        f"{toplevel}, but git worktree requires the repo root. "
                        f"Use type='sl' for this subdir, or point source at "
                        f"{toplevel}."
                    )
                raise WorkspaceError(
                    f"{s.target_name}: source {real} is not a git repo "
                    f"(required for git_worktree)"
                )
            if base is None:
                base = git_default_base(real)
            if branch is None:
                branch = auto_branch(project_name)
            else:
                branch = branch.replace("<project>", project_name).replace(
                    "<project-name>", project_name
                )
        resolved.append(ResolvedSource(
            type=t, target_name=s.target_name,
            upstream=real, base=base, branch=branch,
        ))
    return resolved


def validate_scaffold(
    project_dir: Path, resolved: list[ResolvedSource], force: bool,
) -> None:
    """Raise WorkspaceError if anything would fail. Pure check, no writes."""
    if project_dir.exists():
        if project_dir.is_dir() and not any(project_dir.iterdir()):
            if not force:
                raise WorkspaceError(
                    f"project dir exists (but empty): {project_dir}; "
                    f"rerun with --force to use it"
                )
        else:
            raise WorkspaceError(
                f"project dir exists and is non-empty: {project_dir}"
            )

    seen_targets: set[str] = set()
    for r in resolved:
        if not valid_segment(r.target_name):
            raise WorkspaceError(f"invalid target name: {r.target_name!r}")
        if r.target_name in seen_targets:
            raise WorkspaceError(f"duplicate target_name {r.target_name!r}")
        seen_targets.add(r.target_name)
        if r.type == TYPE_WORKTREE:
            if branch_exists(r.upstream, r.branch or ""):
                raise WorkspaceError(
                    f"{r.target_name}: branch {r.branch!r} already exists "
                    f"in {r.upstream}; pick another with --branch or delete it"
                )
            wt = branch_checked_out_elsewhere(r.upstream, r.branch or "")
            if wt is not None:
                raise WorkspaceError(
                    f"{r.target_name}: branch {r.branch!r} already checked out at {wt}"
                )


def _render_source_list(sources_manifest: list[dict[str, Any]]) -> str:
    """Markdown bullet list of a project's sources. Used in CLAUDE.md-style
    templates so every project's seeded CLAUDE.md reflects its actual sources.
    """
    lines = []
    for s in sources_manifest:
        t = s["type"]
        if t == TYPE_WORKTREE:
            lines.append(
                f"- `{s['target_name']}/` — worktree of `{s['upstream']}` "
                f"on branch `{s['branch']}`"
            )
        else:
            lines.append(
                f"- `{s['target_name']}/` — symlink to `{s['real_path']}`"
            )
    return "\n".join(lines)


def render_template(
    template_name: str,
    project_dir: Path,
    variables: dict[str, str],
) -> list[Path]:
    """Copy templates/<name>/ into project_dir. Files ending in .tmpl are
    rendered through string.Template.safe_substitute and written without the
    suffix. Directory structure is preserved. Returns list of rendered paths.
    """
    src_root = template_directory(template_name)
    if not src_root.is_dir():
        raise WorkspaceError(f"template {template_name!r} not found at {src_root}")

    rendered: list[Path] = []
    for src in sorted(src_root.rglob("*")):
        if src.is_dir():
            continue
        rel = src.relative_to(src_root)
        is_tmpl = src.suffix == TMPL_SUFFIX
        dest_rel = rel.with_suffix("") if is_tmpl else rel
        dest = project_dir / dest_rel
        dest.parent.mkdir(parents=True, exist_ok=True)

        if is_tmpl:
            content = src.read_text()
            content = string.Template(content).safe_substitute(variables)
            dest.write_text(content)
        else:
            shutil.copy2(src, dest)
        rendered.append(dest)
    return rendered


# ─────────────────────────────────────────────────── agentsync helpers ──


def _init_agentsync(project_dir: Path, tools: str = "claude,copilot,codex") -> bool:
    """Run agentsync init, scaffolding .ai/src/ with base templates.
    Returns True if successful, False if agentsync is not installed or fails.
    """
    if not AGENTSYNC_ENABLED:
        return False
    agentsync = shutil.which("agentsync")
    if not agentsync:
        raise WorkspaceError("AgentSync was selected but is not installed; install it or omit --agentsync")
    result = subprocess.run(
        [agentsync, "init", str(project_dir),
         "--tools", tools, "--yes"],
        check=False, capture_output=True,
    )
    if result.returncode != 0:
        raise WorkspaceError("AgentSync init failed: " + result.stderr.decode(errors="replace"))
    return True


def _sync_agentsync(project_dir: Path) -> None:
    """Run agentsync sync to produce final output files. Non-fatal on failure."""
    agentsync = shutil.which("agentsync")
    if not agentsync:
        raise WorkspaceError("AgentSync is required by this workspace but is not installed")
    result = subprocess.run([agentsync, "sync"], cwd=str(project_dir), check=False, capture_output=True)
    if result.returncode != 0:
        raise WorkspaceError("AgentSync sync failed: " + result.stderr.decode(errors="replace"))


def _has_agentsync(project_dir: Path) -> bool:
    """Check if agentsync was initialized in this workspace."""
    return (project_dir / ".ai" / "src").is_dir()



# ─────────────────────────────────────────────────────────── scaffold ──


def do_scaffold(
    project_dir: Path,
    resolved: list[ResolvedSource],
    scratch_dirs: list[str],
    archetype_name: str | None,
    archetype_description: str = "",
    template: str | None = None,
) -> None:
    """Apply the scaffold. Assumes validate_scaffold passed."""
    project_dir.mkdir(parents=True, exist_ok=True)

    sources_manifest: list[dict[str, Any]] = []
    for r in resolved:
        target = project_dir / r.target_name
        if r.type == TYPE_SYMLINK:
            target.symlink_to(r.upstream)
            real_path = r.upstream
        else:
            git_worktree_add(r.upstream, target, r.branch or "", r.base or "")
            real_path = target.resolve()
        sources_manifest.append(r.to_manifest_entry(real_path))

    for d in scratch_dirs:
        (project_dir / d).mkdir(exist_ok=True)

    # Initialize agentsync before template rendering so .ai/src/ exists
    # for archetype templates that target it (e.g., .ai/src/AGENTS.md.tmpl).
    has_as = _init_agentsync(project_dir)

    if template:
        variables = {
            "project_name": project_dir.name,
            "archetype_name": archetype_name or "",
            "archetype_description": archetype_description,
            "created_date": dt.date.today().isoformat(),
            "workspace_path": str(project_dir),
            "source_list": _render_source_list(sources_manifest),
        }
        render_template(template, project_dir, variables)

    # When agentsync is active, move the archetype's CLAUDE.md into
    # .ai/src/AGENTS.md so agentsync sync distributes it to all tools.
    # The sync step later will regenerate CLAUDE.md from AGENTS.md.
    if has_as:
        claude_md = project_dir / "CLAUDE.md"
        agents_md = project_dir / ".ai" / "src" / "AGENTS.md"
        if claude_md.exists() and not agents_md.exists():
            agents_md.parent.mkdir(parents=True, exist_ok=True)
            claude_md.rename(agents_md)
        elif claude_md.exists():
            # Archetype content takes precedence over generic base AGENTS.md
            agents_md.write_text(claude_md.read_text())
            claude_md.unlink()

    manifest = {
        "project_name": project_dir.name,
        "archetype": archetype_name,
        "description": archetype_description or None,
        "template": template,
        "created": dt.date.today().isoformat(),
        "workspace_path": str(project_dir),
        "sources": sources_manifest,
        "scratch_dirs": list(scratch_dirs),
    }
    write_manifest(project_dir, manifest)

    # Always seed the progress system after the archetype template has run, so
    # the progress block appends to whatever AGENTS.md/CLAUDE.md the archetype
    # wrote (or creates one if none). Initial commit captures everything
    # including the manifest.
    adopt_progress(project_dir)

    # Sync agentsync after all .ai/src/ content is in place.
    if has_as:
        _sync_agentsync(project_dir)


# ─────────────────────────────────────────────────── progress system ──

def _claude_md_has_progress_block(claude_md: Path) -> bool:
    if not claude_md.exists():
        return False
    return PROGRESS_BLOCK_MARKER in claude_md.read_text()


def _append_progress_block_to_claude_md(
    claude_md: Path, project_name: str,
) -> bool:
    """Append the progress block to CLAUDE.md, creating the file if absent.
    Idempotent — does nothing if the block (by marker) is already present.
    Returns True if the file was modified.
    """
    if _claude_md_has_progress_block(claude_md):
        return False
    block = string.Template(PROGRESS_CLAUDE_MD_BLOCK).safe_substitute(
        marker=PROGRESS_BLOCK_MARKER,
    )
    if claude_md.exists():
        existing = claude_md.read_text()
        sep = "" if existing.endswith("\n\n") else (
            "\n" if existing.endswith("\n") else "\n\n"
        )
        claude_md.write_text(existing + sep + block)
    else:
        claude_md.write_text(f"# {project_name}\n\n{block}")
    return True


def seed_progress_artifacts(project_dir: Path) -> list[Path]:
    """Render templates/_progress/ into project_dir and append the progress
    block to the appropriate agents file. Idempotent — files that already
    exist are left untouched, and the block is detected by marker.

    When agentsync is initialized (.ai/src/ exists):
      - progress command → .ai/src/commands/progress.md
      - progress block → appended to .ai/src/AGENTS.md
    Otherwise (fallback to legacy behavior):
      - progress command → .claude/commands/progress.md
      - progress block → appended to CLAUDE.md

    PROGRESS.md and .gitignore always go to the project root.

    Returns the list of files newly created or modified.
    """
    src_root = BUILTIN_TEMPLATES_DIR / PROGRESS_TEMPLATE_NAME
    if not src_root.is_dir():
        raise WorkspaceError(
            f"missing built-in progress template at {src_root}"
        )

    project_name = project_dir.name
    use_agentsync = _has_agentsync(project_dir)
    variables = {
        "project_name": project_name,
        "created_date": dt.date.today().isoformat(),
        "workspace_path": str(project_dir),
    }

    touched: list[Path] = []
    for src in sorted(src_root.rglob("*")):
        if src.is_dir():
            continue
        rel = src.relative_to(src_root)
        is_tmpl = src.suffix == TMPL_SUFFIX
        dest_rel = rel.with_suffix("") if is_tmpl else rel

        # Reroute .claude/commands/ → .ai/src/commands/ when agentsync active
        if use_agentsync and str(dest_rel).startswith(".claude/commands/"):
            dest_rel = Path(".ai/src/commands") / dest_rel.name

        dest = project_dir / dest_rel
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        content = src.read_text()
        if is_tmpl:
            content = string.Template(content).safe_substitute(variables)
        dest.write_text(content)
        touched.append(dest)

    # Append progress block to the appropriate file
    if use_agentsync:
        agents_md = project_dir / ".ai" / "src" / "AGENTS.md"
        if _append_progress_block_to_claude_md(agents_md, project_name):
            touched.append(agents_md)
    else:
        claude_md = project_dir / "CLAUDE.md"
        if _append_progress_block_to_claude_md(claude_md, project_name):
            touched.append(claude_md)

    return touched


def _ensure_metadata_git_repo(project_dir: Path) -> bool:
    """Ensure the workspace dir is a git repo (for tracking PROGRESS.md and
    other metadata). Returns True if `git init` ran, False if already a repo.

    Note: this is the metadata repo, distinct from any git_worktree sources
    inside the workspace. The whitelist .gitignore keeps this repo from ever
    seeing changes inside the source dirs.
    """
    if (project_dir / ".git").exists():
        return False
    git(project_dir, "init", "--quiet")
    return True


@dc.dataclass
class AdoptProgressResult:
    git_initialized: bool
    files_touched: list[Path]
    committed: bool


def adopt_progress(project_dir: Path) -> AdoptProgressResult:
    """Seed progress artifacts and ensure the workspace metadata git repo
    exists, then commit any new/modified metadata. Idempotent.

    Used by `do_scaffold` (for new projects) and `cmd_adopt_progress` (for
    existing projects that predate the progress system).
    """
    touched = seed_progress_artifacts(project_dir)
    git_initialized = _ensure_metadata_git_repo(project_dir)

    # Do not include unrelated staged changes in metadata commits.
    staged = git(project_dir, "diff", "--cached", "--name-only", capture=True).stdout.strip()
    if staged:
        raise WorkspaceError("metadata repository has staged changes; finish them before adopting progress")
    metadata_paths = [str(p.relative_to(project_dir)) for p in touched]
    if git_initialized and (project_dir / MANIFEST_NAME).exists():
        metadata_paths.append(MANIFEST_NAME)
    if metadata_paths:
        git(project_dir, "add", "--", *metadata_paths)
    diff = git(project_dir, "diff", "--cached", "--quiet", check=False)
    committed = diff.returncode != 0
    if committed:
        msg = (
            "Initialize workspace metadata"
            if git_initialized else "Update progress artifacts"
        )
        git(project_dir, "commit", "--quiet", "-m", msg)

    return AdoptProgressResult(
        git_initialized=git_initialized,
        files_touched=touched,
        committed=committed,
    )


# ──────────────────────────────────────────────────────── interactive ──

def prompt(msg: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    try:
        ans = input(f"{msg}{suffix}: ").strip()
    except EOFError:
        return default or ""
    return ans or (default or "")


def prompt_yn(msg: str, default: bool = False) -> bool:
    d = "Y/n" if default else "y/N"
    ans = prompt(f"{msg} [{d}]").lower()
    if not ans:
        return default
    return ans.startswith("y")


def prompt_type(target_name: str, default: str | None = None) -> str:
    default_short = {TYPE_SYMLINK: "sl", TYPE_WORKTREE: "gitw"}.get(default or "")
    while True:
        ans = prompt(f"  {target_name} — type (sl/gitw)", default_short).lower()
        if ans in ("sl", "symlink"):
            return TYPE_SYMLINK
        if ans in ("gitw", "git_worktree"):
            return TYPE_WORKTREE
        print(f"    invalid type {ans!r}; try 'sl' or 'gitw'")


def ask_for_source_type(spec: SourceSpec) -> tuple[str, str | None, str | None]:
    """Called for each `type = ask` source."""
    t = prompt_type(spec.target_name)
    return t, None, None


def interactive_collect_sources(
    project_name: str,
) -> tuple[list[SourceSpec], list[str], str]:
    """Drive the interactive flow for `workspace create` with no archetype."""
    print(f"Creating project {project_name!r} (interactive).")
    use_fzf = _have_fzf()
    if use_fzf:
        print("Add sources one at a time. ESC in the picker to finish.\n")
    else:
        print("Add sources one at a time. Empty source path to finish.\n")
    specs: list[SourceSpec] = []
    while True:
        if use_fzf:
            picked = fzf_pick_path("Source path")
            raw = (picked or "").strip()
        else:
            raw = prompt("Source path (empty to finish)").strip()
        if not raw:
            if not specs:
                print("  (need at least one source — ESC again to abort "
                      "project creation)")
                # Offer a chance to bail out entirely on second empty.
                if not prompt_yn("add a source?", default=True):
                    raise WorkspaceError("cancelled: project needs at least one source")
                continue
            break
        try:
            real = resolve_source_strict(raw)
        except WorkspaceError as e:
            print(f"  {e}")
            continue
        default_target = real.name
        target = prompt("  target_name", default_target)
        if "/" in target or not target:
            print(f"  invalid target_name {target!r}")
            continue
        if any(s.target_name == target for s in specs):
            print(f"  duplicate target_name {target!r}")
            continue
        t = prompt_type(target, default=TYPE_SYMLINK)
        base = None
        branch = None
        if t == TYPE_WORKTREE:
            if not is_git_repo(real):
                toplevel = git_repo_toplevel(real)
                if toplevel is not None and toplevel != real:
                    print(f"  {real} is inside git repo {toplevel}, "
                          f"not the repo root; falling back to symlink")
                else:
                    print(f"  {real} is not a git repo; falling back to symlink")
                t = TYPE_SYMLINK
            else:
                default_base = git_default_base(real)
                base = prompt("  base ref", default_base) or default_base
                branch = prompt("  branch", auto_branch(project_name))
        specs.append(SourceSpec(
            type=t, source=raw, target_name=target, base=base, branch=branch,
        ))
        print(f"  added {target} ({t})")
        print()

    raw_scratch = prompt("scratch dirs (comma-sep, empty for none)")
    scratch_dirs: list[str] = []
    if raw_scratch:
        scratch_dirs = [s.strip() for s in raw_scratch.split(",") if s.strip()]

    description = prompt("description (one line)", "")
    return specs, scratch_dirs, description


# ───────────────────────────────────────────────────── archetype helpers ──

def list_archetype_files() -> list[Path]:
    merged = {p.stem: p for p in BUILTIN_ARCHETYPES_DIR.glob("*.toml")}
    merged.update({p.stem: p for p in ARCHETYPES_DIR.glob("*.toml")})
    return sorted(merged.values(), key=lambda p: p.stem)


def load_archetype_by_name(name: str) -> Archetype:
    if not valid_segment(name):
        raise WorkspaceError(f"invalid archetype name: {name!r}")
    path = ARCHETYPES_DIR / f"{name}.toml"
    if not path.exists():
        path = BUILTIN_ARCHETYPES_DIR / f"{name}.toml"
    if not path.exists():
        available = [p.stem for p in list_archetype_files()]
        suggestions = difflib.get_close_matches(name, available, n=3)
        hint = f" did you mean: {', '.join(suggestions)}?" if suggestions else ""
        raise WorkspaceError(f"archetype {name!r} not found.{hint}")
    return Archetype.load(path)


def archetype_dict_for_save(
    manifest: dict[str, Any], name: str, description: str,
) -> dict[str, Any]:
    """Convert a project manifest into an archetype dict to write as TOML."""
    archetype: dict[str, Any] = {
        "name": name,
        "description": description,
    }
    if manifest.get("template"):
        archetype["template"] = manifest["template"]
    sources: list[dict[str, Any]] = []
    for s in manifest["sources"]:
        src_entry: dict[str, Any] = {
            "type": {"symlink": "sl", "git_worktree": "gitw"}[s["type"]],
            "source": _unexpand_home(s.get("upstream") or s["real_path"]),
            "target_name": s["target_name"],
        }
        # branch and base are instance-specific; deliberately dropped.
        sources.append(src_entry)
    archetype["sources"] = sources
    scratch = manifest.get("scratch_dirs") or []
    if scratch:
        archetype["scratch_dirs"] = list(scratch)
    return archetype


def _unexpand_home(path_str: str) -> str:
    p = Path(path_str)
    home = Path.home()
    try:
        rel = p.relative_to(home)
        return f"~/{rel}"
    except ValueError:
        return str(p)


def write_archetype_toml(path: Path, archetype: dict[str, Any]) -> None:
    """Minimal TOML writer for our schema (stdlib has no tomllib.dumps)."""
    lines: list[str] = []
    lines.append(f'name = {_toml_str(archetype["name"])}')
    lines.append(f'description = {_toml_str(archetype["description"])}')
    if "template" in archetype:
        lines.append(f'template = {_toml_str(archetype["template"])}')
    if "scratch_dirs" in archetype:
        items = ", ".join(_toml_str(d) for d in archetype["scratch_dirs"])
        lines.append(f"scratch_dirs = [{items}]")
    lines.append("")
    for s in archetype["sources"]:
        lines.append("[[sources]]")
        if "type" in s:
            lines.append(f'type = {_toml_str(s["type"])}')
        lines.append(f'source = {_toml_str(s["source"])}')
        lines.append(f'target_name = {_toml_str(s["target_name"])}')
        if "base" in s:
            lines.append(f'base = {_toml_str(s["base"])}')
        if "branch" in s:
            lines.append(f'branch = {_toml_str(s["branch"])}')
        lines.append("")
    path.write_text("\n".join(lines).rstrip() + "\n")


def _toml_str(s: str) -> str:
    # Conservative: use double-quoted strings, escape backslash + double-quote.
    escaped = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


# ──────────────────────────────────────────────── project discovery utils ──

def list_projects(workspace: Path) -> list[dict[str, Any]]:
    """Return manifest dicts for each project. Flags orphans separately."""
    if not workspace.exists():
        return []
    projects: list[dict[str, Any]] = []
    for child in sorted(workspace.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        m_path = child / MANIFEST_NAME
        if m_path.exists():
            try:
                with m_path.open() as f:
                    m = json.load(f)
                m["_orphan"] = False
                projects.append(m)
            except json.JSONDecodeError as e:
                projects.append({
                    "project_name": child.name,
                    "_orphan": True,
                    "_reason": f"invalid manifest: {e}",
                })
        else:
            projects.append({
                "project_name": child.name,
                "_orphan": True,
                "_reason": "no .workspace.json",
            })
    return projects


# ────────────────────────────────────────────────────────── cmd: create ──

def cmd_create(args: argparse.Namespace) -> None:
    if args.agentsync and not shutil.which("agentsync"):
        raise WorkspaceError("AgentSync was selected but is not installed")
    workspace: Path = args.workspace.expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    project_dir = workspace / args.project_name

    specs: list[SourceSpec]
    scratch_dirs: list[str]
    archetype_name: str | None
    description: str

    template: str | None = None
    if args.archetype:
        arch = load_archetype_by_name(args.archetype)
        specs = arch.sources
        scratch_dirs = arch.scratch_dirs
        archetype_name = arch.name
        description = arch.description
        template = arch.template
    else:
        specs, scratch_dirs, description = interactive_collect_sources(
            args.project_name
        )
        archetype_name = None

    resolved = resolve_sources(specs, args.project_name, ask_for_source_type)
    validate_scaffold(project_dir, resolved, args.force)

    if project_dir.exists() and args.force:
        # empty-dir force path: nothing to remove, just proceed.
        pass

    do_scaffold(
        project_dir, resolved, scratch_dirs, archetype_name,
        archetype_description=description, template=template,
    )

    _print_create_summary(
        project_dir, resolved, scratch_dirs, description, template=template,
    )


def _print_create_summary(
    project_dir: Path, resolved: list[ResolvedSource],
    scratch_dirs: list[str], description: str,
    template: str | None = None,
) -> None:
    print()
    print(f"✓ Created {project_dir}")
    if description:
        print(f"  description: {description}")
    for r in resolved:
        if r.type == TYPE_WORKTREE:
            print(f"  • {r.target_name}  (worktree, branch {r.branch})")
        else:
            print(f"  • {r.target_name}  (symlink → {r.upstream})")
    if scratch_dirs:
        print(f"  scratch dirs: {', '.join(scratch_dirs)}")
    if template:
        print(f"  template: {template} (seeded)")


# ──────────────────────────────────────────────────────────── cmd: list ──

def cmd_list(args: argparse.Namespace) -> None:
    workspace: Path = args.workspace.expanduser().resolve()
    if not workspace.exists():
        print(f"no workspace dir yet at {workspace} — run `workspace create` "
              f"to bootstrap")
        return
    projects = list_projects(workspace)
    if not projects:
        print(f"(no projects in {workspace})")
        return

    for p in projects:
        if p.get("_orphan"):
            print(f"  [orphan] {p['project_name']}  ({p['_reason']})")
            continue
        sources = p.get("sources", [])
        sl = sum(1 for s in sources if s["type"] == TYPE_SYMLINK)
        wt = sum(1 for s in sources if s["type"] == TYPE_WORKTREE)
        arch = p.get("archetype") or "-"
        created = p.get("created", "?")
        branches = [s["branch"] for s in sources if s["type"] == TYPE_WORKTREE]
        line = (f"  {p['project_name']}  "
                f"(archetype={arch}, created={created}, "
                f"symlinks={sl}, worktrees={wt})")
        print(line)
        if p.get("description"):
            print(f"      {p['description']}")
        for b in branches:
            print(f"      branch: {b}")


# ──────────────────────────────────────────────────────────── cmd: show ──

def cmd_show(args: argparse.Namespace) -> None:
    project_dir = _resolve_project_dir(args)
    manifest = read_manifest(project_dir)

    print(f"Project: {manifest['project_name']}")
    print(f"  path: {manifest['workspace_path']}")
    if manifest.get("description"):
        print(f"  description: {manifest['description']}")
    if manifest.get("archetype"):
        print(f"  archetype: {manifest['archetype']}")
    print(f"  created: {manifest.get('created', '?')}")
    print("  sources:")
    for s in manifest["sources"]:
        t = s["type"]
        if t == TYPE_WORKTREE:
            upstream = Path(s["upstream"])
            target = Path(s["real_path"])
            dirty, out = worktree_is_dirty(target) if target.exists() \
                else (False, "")
            state = "dirty" if dirty else "clean"
            missing = "" if target.exists() else " [MISSING]"
            print(f"    • {s['target_name']}  worktree  branch={s['branch']}  "
                  f"{state}{missing}")
            print(f"        upstream: {upstream}")
        else:
            real = Path(s["real_path"])
            missing = "" if real.exists() else " [MISSING]"
            print(f"    • {s['target_name']}  symlink → {real}{missing}")
    if manifest.get("scratch_dirs"):
        print(f"  scratch dirs: {', '.join(manifest['scratch_dirs'])}")


def _resolve_project_dir(args: argparse.Namespace) -> Path:
    if getattr(args, "project_name", None):
        workspace: Path = args.workspace.expanduser().resolve()
        return workspace / args.project_name
    return find_project_from_cwd()


# ───────────────────────────────────────────────────── cmd: add-source ──

def cmd_add_source(args: argparse.Namespace) -> None:
    project_dir = find_project_from_cwd()
    manifest = read_manifest(project_dir)

    real = resolve_source_strict(args.source)
    target_name = args.target or real.name
    if "/" in target_name or not target_name:
        die(f"invalid target_name {target_name!r}")

    if any(s["target_name"] == target_name for s in manifest["sources"]):
        die(f"target_name {target_name!r} already in use")

    raw_type = args.type or TYPE_SYMLINK
    t = TYPE_ALIASES.get(raw_type, raw_type)
    if t not in (TYPE_SYMLINK, TYPE_WORKTREE):
        die(f"--type must be sl or gitw, got {raw_type!r}")

    spec = SourceSpec(type=t, source=args.source, target_name=target_name,
                      base=args.base, branch=args.branch)
    resolved = resolve_sources(
        [spec], manifest["project_name"], ask_for_source_type,
    )[0]

    # Validate against live project: target path must not exist, branch free.
    target_path = project_dir / target_name
    if target_path.exists():
        die(f"{target_path} already exists")
    if resolved.type == TYPE_WORKTREE:
        if branch_exists(resolved.upstream, resolved.branch or ""):
            die(f"branch {resolved.branch!r} already exists in {resolved.upstream}")

    # Apply.
    if resolved.type == TYPE_SYMLINK:
        target_path.symlink_to(resolved.upstream)
        real_path = resolved.upstream
    else:
        git_worktree_add(resolved.upstream, target_path,
                         resolved.branch or "", resolved.base or "")
        real_path = target_path.resolve()

    manifest["sources"].append(resolved.to_manifest_entry(real_path))
    write_manifest(project_dir, manifest)
    print(f"✓ added {target_name} ({resolved.type}) to "
          f"{manifest['project_name']}")


# ───────────────────────────────────────────────────── cmd: rm-source ──

def cmd_rm_source(args: argparse.Namespace) -> None:
    project_dir = find_project_from_cwd()
    manifest = read_manifest(project_dir)

    sources = manifest["sources"]
    idx = next((i for i, s in enumerate(sources)
                if s["target_name"] == args.target_name), None)
    if idx is None:
        names = ", ".join(s["target_name"] for s in sources)
        die(f"no such target {args.target_name!r}; existing: {names}")

    s = sources[idx]
    target_path = project_dir / s["target_name"]

    if s["type"] == TYPE_WORKTREE:
        upstream = Path(s["upstream"])
        branch = s.get("branch")
        if target_path.exists():
            dirty, out = worktree_is_dirty(target_path)
            if dirty and not args.force:
                print(f"✗ worktree {s['target_name']} is dirty:", file=sys.stderr)
                for line in out.splitlines():
                    print(f"    {line}", file=sys.stderr)
                die("rerun with --force to remove anyway")
            git_worktree_remove(upstream, target_path, force=args.force)
        git_worktree_prune(upstream)
        if branch and git_branch_delete(upstream, branch, force=args.force):
            print(f"  deleted branch {branch} in {upstream}")
    else:
        if target_path.is_symlink() or target_path.exists():
            target_path.unlink()

    sources.pop(idx)
    write_manifest(project_dir, manifest)
    print(f"✓ removed {args.target_name} from {manifest['project_name']}")


# ─────────────────────────────────────────────────────────── cmd: rm ──

def cmd_rm(args: argparse.Namespace) -> None:
    workspace: Path = args.workspace.expanduser().resolve()
    project_dir = workspace / args.project_name
    if project_dir.is_symlink():
        raise WorkspaceError("refusing to remove a workspace through a symlink")
    if not project_dir.exists():
        die(f"no such project: {project_dir}")

    cwd = Path.cwd().resolve()
    try:
        cwd.relative_to(project_dir)
        die(f"refusing to rm {args.project_name}: your shell is inside it. "
            f"cd out first (e.g. `cd ~`) and retry.")
    except ValueError:
        pass  # cwd is not inside project_dir — good.

    manifest = read_manifest(project_dir)
    if not args.force:
        if (project_dir / ".git").exists() and worktree_is_dirty(project_dir)[0]:
            raise WorkspaceError("workspace metadata is dirty; retain or commit it before removal")
        source_names = {s["target_name"] for s in manifest["sources"]}
        metadata_names = {".git", ".gitignore", MANIFEST_NAME, "PROGRESS.md", "CLAUDE.md", "AGENTS.md", ".claude", ".ai", ".github"}
        for child in project_dir.iterdir():
            if child.name in source_names or child.name in metadata_names:
                continue
            if child.is_file() or child.is_symlink() or (child.is_dir() and any(child.iterdir())):
                raise WorkspaceError(f"workspace has local data at {child.name}; retain it before removal")
    dirty_worktrees: list[tuple[str, str]] = []
    for s in manifest["sources"]:
        if s["type"] != TYPE_WORKTREE:
            continue
        target = Path(s["real_path"])
        if target.exists():
            dirty, out = worktree_is_dirty(target)
            if dirty:
                dirty_worktrees.append((s["target_name"], out))

    if dirty_worktrees and not args.force:
        print("✗ Cannot remove: dirty worktrees", file=sys.stderr)
        for name, out in dirty_worktrees:
            summary = out.splitlines()
            print(f"  {name}: {len(summary)} changed file(s)", file=sys.stderr)
        die("rerun with --force to remove anyway")

    affected_upstreams: set[Path] = set()
    # Collect (upstream, branch) pairs for deletion AFTER the worktree is gone.
    # Can't delete a branch while a worktree still has it checked out.
    branches_to_delete: list[tuple[Path, str]] = []
    for s in manifest["sources"]:
        if s["type"] != TYPE_WORKTREE:
            continue
        upstream = Path(s["upstream"])
        target = Path(s["real_path"])
        branch = s.get("branch")
        if target.exists():
            git_worktree_remove(upstream, target, force=args.force)
        affected_upstreams.add(upstream)
        if branch:
            branches_to_delete.append((upstream, branch))

    shutil.rmtree(project_dir)

    for upstream in affected_upstreams:
        git_worktree_prune(upstream)

    deleted_branches: list[str] = []
    for upstream, branch in branches_to_delete:
        if git_branch_delete(upstream, branch, force=args.force):
            deleted_branches.append(f"{upstream.name}:{branch}")

    print(f"✓ removed {args.project_name}")
    if deleted_branches:
        print(f"  deleted branches: {', '.join(deleted_branches)}")


# ────────────────────────────────────────────── cmd: archetype list/show ──

def cmd_archetype_list(args: argparse.Namespace) -> None:
    files = list_archetype_files()
    if not files:
        print(f"(no archetypes in {ARCHETYPES_DIR})")
        return
    for p in files:
        try:
            a = Archetype.load(p)
        except WorkspaceError as e:
            print(f"  [invalid] {p.stem}: {e}")
            continue
        sl = sum(1 for s in a.sources if s.type == TYPE_SYMLINK)
        wt = sum(1 for s in a.sources if s.type == TYPE_WORKTREE)
        ak = sum(1 for s in a.sources if s.type == TYPE_ASK)
        tmpl = f", template={a.template}" if a.template else ""
        print(f"  {a.name:<24} symlinks={sl}, worktrees={wt}, ask={ak}{tmpl}")
        print(f"      {a.description}")


def cmd_archetype_show(args: argparse.Namespace) -> None:
    a = load_archetype_by_name(args.name)
    print(f"Archetype: {a.name}")
    print(f"  description: {a.description}")
    if a.template:
        t_dir = TEMPLATES_DIR / a.template
        t_files = sum(1 for p in t_dir.rglob("*") if p.is_file()) \
            if t_dir.exists() else 0
        print(f"  template: {a.template}  ({t_files} file(s))")
    print("  sources:")
    for s in a.sources:
        flags: list[str] = []
        p = expand_path(s.source)
        if not p.exists():
            flags.append("MISSING")
        if s.type == TYPE_WORKTREE and p.exists() and not is_git_repo(p):
            toplevel = git_repo_toplevel(p.resolve())
            if toplevel is not None and toplevel != p.resolve():
                flags.append("SUBDIR-OF-REPO")
            else:
                flags.append("NOT-A-GIT-REPO")
        flag_str = f"  [{', '.join(flags)}]" if flags else ""
        extra = ""
        if s.base:
            extra += f", base={s.base}"
        if s.branch:
            extra += f", branch={s.branch}"
        print(f"    • {s.target_name:<28} type={s.type}, source={s.source}"
              f"{extra}{flag_str}")
    if a.scratch_dirs:
        print(f"  scratch dirs: {', '.join(a.scratch_dirs)}")


# ──────────────────────────────────────────────────── cmd: archetype save ──

def cmd_archetype_save(args: argparse.Namespace) -> None:
    workspace: Path = args.workspace.expanduser().resolve()
    project_path = Path(args.source_project).expanduser()
    if not project_path.is_absolute() and not (project_path / MANIFEST_NAME).exists():
        project_path = workspace / args.source_project
    project_path = project_path.resolve()
    if not (project_path / MANIFEST_NAME).exists():
        die(f"no project manifest at {project_path}")

    manifest = read_manifest(project_path)
    # Prefer --description; then the project's own description; then a default.
    description = args.description or manifest.get("description") or (
        f"Saved from {manifest['project_name']} "
        f"({manifest.get('archetype') or 'ad-hoc'})"
    )

    archetype = archetype_dict_for_save(manifest, args.name, description)
    if not valid_segment(args.name):
        raise WorkspaceError("invalid archetype name")
    ARCHETYPES_DIR.mkdir(parents=True, exist_ok=True)
    out_path = ARCHETYPES_DIR / f"{args.name}.toml"
    if out_path.exists() and not args.force:
        die(f"archetype {args.name!r} already exists at {out_path}; "
            f"rerun with --force to overwrite")
    write_archetype_toml(out_path, archetype)
    print(f"✓ saved archetype → {out_path}")


# ────────────────────────────────────────────────────── cmd: archetype rm ──

def cmd_archetype_rm(args: argparse.Namespace) -> None:
    if not valid_segment(args.name):
        raise WorkspaceError("invalid archetype name")
    path = ARCHETYPES_DIR / f"{args.name}.toml"
    if not path.exists():
        die(f"archetype {args.name!r} not found")
    if not args.force:
        if not prompt_yn(f"Delete archetype {args.name!r}?"):
            print("aborted")
            return
    path.unlink()
    print(f"✓ removed archetype {args.name!r}")


# ────────────────────────────────────────────────── cmd: adopt-progress ──

def cmd_adopt_progress(args: argparse.Namespace) -> None:
    """Retrofit the progress system onto existing workspaces.

    Idempotent: re-running on an already-adopted workspace is a no-op (no
    duplicate commits, no overwrites of existing PROGRESS.md). Populates
    `PROGRESS.md` with the empty template only — actual content is
    synthesized separately by a Claude orchestration session that reads
    each workspace's session history (see plan).
    """
    workspace: Path = args.workspace.expanduser().resolve()
    if args.all:
        if args.project_name:
            die("pass either a project name or --all, not both")
        names = [
            p.name for p in sorted(workspace.iterdir())
            if p.is_dir() and not p.name.startswith(".")
            and (p / MANIFEST_NAME).exists()
        ] if workspace.exists() else []
        if not names:
            print(f"(no projects in {workspace})")
            return
    else:
        if not args.project_name:
            die("specify a project name or use --all")
        names = [args.project_name]

    for name in names:
        project_dir = workspace / name
        if not project_dir.exists():
            print(f"  ✗ {name}: not found, skipping")
            continue
        if not (project_dir / MANIFEST_NAME).exists():
            print(f"  ✗ {name}: not a wstool project (no .workspace.json), skipping")
            continue

        result = adopt_progress(project_dir)
        if result.git_initialized:
            print(f"  ✓ {name}: adopted (git initialized, "
                  f"{len(result.files_touched)} file(s) seeded)")
        elif result.files_touched or result.committed:
            print(f"  ✓ {name}: updated "
                  f"({len(result.files_touched)} file(s) seeded)")
        else:
            print(f"  • {name}: already adopted, no changes")



# ──────────────────────────────────────────────── sessions: discover/move ──

def encode_cwd_for_claude(path: Path) -> str:
    """Claude Code's dir-name encoding: absolute path with '/' and '.' replaced
    by '-'.

    Example: /home/user/projects/web becomes -home-user-projects-web.
    """
    s = str(path.resolve())
    return s.replace("/", "-").replace(".", "-")


def claude_dir_for_path(path: Path) -> Path:
    """Resolve the ~/.claude/projects/ dir for a given project path (may not
    exist if Claude Code has never been run there)."""
    return CLAUDE_PROJECTS_DIR / encode_cwd_for_claude(path)


def resolve_source_project_claude_dir(source: str) -> Path:
    """The source arg may be a project name (~/projects/<name>), a full path,
    or the encoded dir name itself. Return the encoded dir path."""
    # Absolute path? Check first: joining an absolute path onto
    # CLAUDE_PROJECTS_DIR would return the path itself.
    p = Path(source).expanduser()
    if p.is_absolute():
        return claude_dir_for_path(p.resolve())
    # Direct dir under ~/.claude/projects?
    direct = CLAUDE_PROJECTS_DIR / source
    if direct.is_dir():
        return direct
    # Bare name → try ~/projects/<name>
    source_candidate = SOURCE_ROOT / source
    if source_candidate.is_dir():
        return claude_dir_for_path(source_candidate.resolve())
    raise WorkspaceError(
        f"could not resolve {source!r} to a Claude Code project dir. "
        f"pass a bare name (e.g. 'web'), an absolute path, or the "
        f"encoded dir name directly (e.g. '-Users-...-web')."
    )


@dc.dataclass
class SessionInfo:
    path: Path                 # .jsonl file path
    uuid: str                  # filename without .jsonl
    date: str                  # ISO YYYY-MM-DD from first timestamp
    branch: str                # gitBranch at first occurrence, or '-'
    slug: str                  # Claude's auto slug, or '-'
    name: str                  # user-set customTitle (last one wins), or '-'
    msg_count: int
    first_user: str            # first non-boilerplate user message, truncated
    size_bytes: int
    # Companion dir (UUID-named subdir that sometimes exists alongside jsonl)
    companion_dir: Path | None


def _first_user_text(line_obj: dict[str, Any]) -> str | None:
    if line_obj.get("type") != "user":
        return None
    msg = line_obj.get("message", {})
    content = msg.get("content", "")
    text = ""
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text", "")
                break
    elif isinstance(content, str):
        text = content
    text = text.strip()
    # Skip boilerplate that isn't really the user's first prompt.
    if not text:
        return None
    boilerplate_prefixes = (
        "<teammate-message",
        "<command-",
        "<local-command-",
        "<task-notification",
        "<system-reminder",
        "Base directory for this skill:",
        "[Request interrupted",
        "Tool loaded",
    )
    if text.startswith(boilerplate_prefixes):
        return None
    return text


def scan_session(jsonl_path: Path) -> SessionInfo:
    slug, branch, first_user, name = None, None, None, None
    first_ts, msg_count = None, 0
    with jsonl_path.open() as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg_count += 1
            if first_ts is None and obj.get("timestamp"):
                first_ts = obj["timestamp"]
            if slug is None and obj.get("slug"):
                slug = obj["slug"]
            if branch is None and obj.get("gitBranch"):
                branch = obj["gitBranch"]
            # customTitle: last-wins (user may rename a session mid-conversation)
            if obj.get("customTitle"):
                name = obj["customTitle"]
            if first_user is None:
                u = _first_user_text(obj)
                if u:
                    first_user = u
    date = (first_ts or "")[:10] or "-"
    uuid = jsonl_path.stem
    companion = jsonl_path.parent / uuid
    return SessionInfo(
        path=jsonl_path,
        uuid=uuid,
        date=date,
        branch=branch or "-",
        slug=slug or "-",
        name=name or "-",
        msg_count=msg_count,
        first_user=(first_user or "-").replace("\n", " ")[:70],
        size_bytes=jsonl_path.stat().st_size,
        companion_dir=companion if companion.is_dir() else None,
    )


def list_sessions(claude_dir: Path) -> list[SessionInfo]:
    if not claude_dir.exists():
        return []
    sessions = []
    for jsonl in sorted(claude_dir.glob("*.jsonl")):
        try:
            sessions.append(scan_session(jsonl))
        except OSError:
            continue
    # Most recent first.
    sessions.sort(key=lambda s: s.date, reverse=True)
    return sessions


# ─────────────────────────────────────────────────── sessions: picker UI ──

def _truncate(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def pick_sessions(sessions: list[SessionInfo]) -> list[SessionInfo]:
    """Interactive numbered picker. Returns selected sessions.

    Prints a table, reads space-separated indices (or 'a'=all, 'n'=none),
    prints the current selection, allows re-entry. Enter confirms.
    """
    if not sessions:
        print("(no sessions to pick)")
        return []

    selected: set[int] = set()
    while True:
        print()
        print(f"  {'#':>3}  {'Date':<10}  {'Name / slug':<60}  "
              f"{'Msgs':>5}  First user message")
        print(f"  {'-'*3}  {'-'*10}  {'-'*60}  {'-'*5}  {'-'*40}")
        for i, s in enumerate(sessions):
            mark = "x" if i in selected else " "
            # Prefer user-set name; fall back to Claude's auto slug.
            label = s.name if s.name != "-" else s.slug
            print(f"[{mark}] {i:>3}  {s.date:<10}  "
                  f"{_truncate(label, 60):<60}  "
                  f"{s.msg_count:>5}  {_truncate(s.first_user, 50)}")

        print()
        print("Enter indices (space-separated), 'a'=all, 'n'=none, "
              "enter alone=confirm, 'q'=quit.")
        try:
            raw = input(f"[{len(selected)} selected]> ").strip()
        except EOFError:
            break
        if not raw:
            break
        if raw == "q":
            return []
        if raw == "a":
            selected = set(range(len(sessions)))
            continue
        if raw == "n":
            selected = set()
            continue
        # Parse indices; toggle each.
        bad: list[str] = []
        for tok in raw.split():
            try:
                i = int(tok)
            except ValueError:
                bad.append(tok)
                continue
            if not (0 <= i < len(sessions)):
                bad.append(tok)
                continue
            if i in selected:
                selected.remove(i)
            else:
                selected.add(i)
        if bad:
            print(f"  ignored invalid tokens: {' '.join(bad)}")

    return [sessions[i] for i in sorted(selected)]


def _format_session_row(i: int, s: SessionInfo) -> str:
    """Single-line formatted row. Index is embedded at column 0 (tab-separated)
    so fzf's `--with-nth=2..` can hide it while we still recover it on output.
    """
    label = s.name if s.name != "-" else s.slug
    return (
        f"{i}\t"
        f"{s.date:<10}  "
        f"{_truncate(label, 60):<60}  "
        f"{s.msg_count:>5}  "
        f"{_truncate(s.first_user, 60)}"
    )


def fzf_pick_sessions(sessions: list[SessionInfo]) -> list[SessionInfo]:
    """fzf-backed picker. Returns selected sessions. ESC returns empty list.

    Uses `--multi` for multi-select: TAB marks, Shift-TAB unmarks, Enter
    confirms, Ctrl-A marks all, Ctrl-D deselects all. fzf clears its drawing
    on exit so the terminal scrollback stays clean.
    """
    if not sessions:
        print("(no sessions to pick)")
        return []

    keys_line = (
        "TAB: mark  |  SHIFT-TAB: unmark  |  CTRL-A: all  |  CTRL-D: none  "
        "|  ENTER: confirm  |  ESC: cancel"
    )
    col_header = (
        f"  {'Date':<10}  {'Name / slug':<60}  "
        f"{'Msgs':>5}  First user message"
    )
    header_line = keys_line + "\n" + col_header
    rows = [_format_session_row(i, s) for i, s in enumerate(sessions)]

    cmd = [
        "fzf",
        "--multi",
        "--with-nth=2..",       # hide the leading index column from display
        "--delimiter=\t",
        "--header", header_line,
        "--header-lines=0",
        "--prompt", "pick sessions> ",
        "--bind", "ctrl-a:select-all,ctrl-d:deselect-all",
        "--height=80%",
        "--reverse",            # header at top, list grows down
        "--marker=✔ ",          # visible marker for selected rows
    ]
    proc = subprocess.run(
        cmd,
        input="\n".join(rows),
        text=True,
        capture_output=True,
        check=False,
    )
    # fzf exits 130 if user pressed ESC / ctrl-c (cancelled).
    # 1 means "no match" (user filtered everything out and confirmed nothing).
    # 0 means one or more selections made.
    if proc.returncode != 0 or not proc.stdout.strip():
        return []

    picked_indices: list[int] = []
    for line in proc.stdout.splitlines():
        idx_str = line.split("\t", 1)[0]
        try:
            picked_indices.append(int(idx_str))
        except ValueError:
            continue
    return [sessions[i] for i in picked_indices if 0 <= i < len(sessions)]


def _have_fzf() -> bool:
    return shutil.which("fzf") is not None


def run_picker(
    sessions: list[SessionInfo], force_plain: bool = False,
) -> list[SessionInfo]:
    """Dispatch to fzf picker if available (and not disabled), else fallback."""
    if not force_plain and _have_fzf():
        return fzf_pick_sessions(sessions)
    return pick_sessions(sessions)


# ───────────────────────────────────── interactive: fzf path picker ──

def _looks_like_container(d: Path) -> bool:
    """Heuristic: a dir is a 'container of projects' (not itself a project)
    if it has no build-system markers at its root. We intentionally do NOT
    check for `.git/` — a dir can be a git-tracked collection of sub-projects
    (e.g. project-group/) whose children are the things we actually want
    to symlink.
    """
    if not d.is_dir():
        return False
    markers = ("pom.xml", "package.json", "build.gradle", "Cargo.toml",
               "setup.py", "pyproject.toml", "Makefile", "go.mod")
    return not any((d / m).exists() for m in markers)


def list_path_candidates() -> list[Path]:
    """Candidates for the interactive source-path picker:
    - every dir directly under ~/projects/
    - every dir under container-like ~/projects/*/ (two levels deep, but only
      where the parent isn't itself a project)
    """
    root = SOURCE_ROOT
    if not root.is_dir():
        return []
    candidates: list[Path] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        candidates.append(child)
        if _looks_like_container(child):
            for grand in sorted(child.iterdir()):
                if grand.is_dir() and not grand.name.startswith("."):
                    candidates.append(grand)
    return candidates


def _unexpand(p: Path) -> str:
    """Render a path with ~ prefix if inside $HOME."""
    home = Path.home()
    try:
        return f"~/{p.relative_to(home)}"
    except ValueError:
        return str(p)


def fzf_pick_path(prompt_text: str = "Source path") -> str | None:
    """Show candidate paths in fzf, return selected or user-typed path.

    Returns None if the user cancelled (ESC) or confirmed empty input. Allows
    typing a path that's not in the candidate list by using --print-query and
    accepting the query when no selection matches.
    """
    candidates = list_path_candidates()
    # Display each as its ~-prefixed form; preserve full path as stdin.
    rows = [_unexpand(c) for c in candidates]
    rows_input = "\n".join(rows)

    cmd = [
        "fzf",
        "--prompt", f"{prompt_text}> ",
        "--header",
        "Type to filter  |  ENTER: accept highlighted or typed path  "
        "|  ESC: finish (no more sources)",
        "--print-query",        # first output line is the typed query
        "--expect", "enter",    # announce which key confirmed (for clarity)
        "--height=60%",
        "--reverse",
    ]
    proc = subprocess.run(
        cmd, input=rows_input, text=True, capture_output=True, check=False,
    )
    # fzf output with --print-query --expect=enter:
    #   line 1: query typed
    #   line 2: key pressed ("enter" or empty for ESC)
    #   line 3+: selected rows (may be empty)
    # Return code: 0 = match, 1 = no match but accepted query, 130 = ESC.
    if proc.returncode == 130:
        return None
    lines = proc.stdout.splitlines()
    query = lines[0] if len(lines) > 0 else ""
    selection = lines[2] if len(lines) > 2 else ""
    chosen = selection or query
    return chosen.strip() or None


# ───────────────────────────────────────────── sessions: move (adopt/return) ──

def _move_session(info: SessionInfo, dest_dir: Path) -> None:
    """Move both the .jsonl and the companion UUID dir (if present)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_jsonl = dest_dir / info.path.name
    if dest_jsonl.exists():
        raise WorkspaceError(
            f"destination file already exists: {dest_jsonl} (unexpected — "
            f"UUIDs should be globally unique). refusing to overwrite."
        )
    shutil.move(str(info.path), str(dest_jsonl))
    if info.companion_dir is not None:
        dest_companion = dest_dir / info.companion_dir.name
        if dest_companion.exists():
            # Unusual — companion already at destination. Roll back the jsonl.
            shutil.move(str(dest_jsonl), str(info.path))
            raise WorkspaceError(
                f"companion dir conflict at {dest_companion}; rolled back."
            )
        shutil.move(str(info.companion_dir), str(dest_companion))


def cmd_adopt_sessions(args: argparse.Namespace) -> None:
    project_dir = find_project_from_cwd()  # validates we're in a workspace
    dest_dir = claude_dir_for_path(project_dir)

    source_dir = resolve_source_project_claude_dir(args.source)
    if source_dir == dest_dir:
        die("source and destination are the same project")
    if not source_dir.exists():
        die(f"no Claude Code sessions for {args.source} at {source_dir}")

    print(f"Scanning sessions in {source_dir} ...")
    sessions = list_sessions(source_dir)
    if not sessions:
        print("(no sessions found)")
        return
    print(f"Found {len(sessions)} session(s).")

    picked = run_picker(sessions, force_plain=getattr(args, "no_fzf", False))
    if not picked:
        print("Nothing selected. No changes made.")
        return

    print()
    print(f"Destination: {dest_dir}")
    if args.dry_run:
        print(f"DRY RUN — would move {len(picked)} session(s):")
        for s in picked:
            size_mb = s.size_bytes / 1_000_000
            print(f"  {s.date}  {s.uuid}.jsonl  ({s.msg_count} msgs, {size_mb:.1f} MB)"
                  f"{'  +companion dir' if s.companion_dir else ''}")
        print("\nRun the same command without --dry-run to move them.")
        return

    # Actually move.
    moved: list[SessionInfo] = []
    for s in picked:
        try:
            _move_session(s, dest_dir)
            moved.append(s)
        except WorkspaceError as e:
            print(f"  ✗ {s.uuid}: {e}", file=sys.stderr)
    print()
    print(f"✓ Moved {len(moved)} session(s) to this project.")
    for s in moved:
        print(f"  {s.uuid}.jsonl  → moved"
              f"{' (+companion)' if s.companion_dir else ''}")
    if moved:
        src_name = source_dir.name
        print(f"\nReverse with: `workspace return-sessions --to {src_name}` "
              f"(from inside this project).")


def cmd_return_sessions(args: argparse.Namespace) -> None:
    """Move sessions FROM current project back TO a destination project."""
    project_dir = find_project_from_cwd()
    source_dir = claude_dir_for_path(project_dir)

    dest_dir = resolve_source_project_claude_dir(args.to)
    if source_dir == dest_dir:
        die("source and destination are the same project")
    if not source_dir.exists():
        print(f"(no sessions to return — {source_dir} does not exist)")
        return

    sessions = list_sessions(source_dir)
    if not sessions:
        print("(no sessions in current project to return)")
        return

    picked = run_picker(sessions, force_plain=getattr(args, "no_fzf", False))
    if not picked:
        print("Nothing selected. No changes made.")
        return

    print()
    print(f"Destination: {dest_dir}")
    if args.dry_run:
        print(f"DRY RUN — would move {len(picked)} session(s) back.")
        for s in picked:
            print(f"  {s.date}  {s.uuid}.jsonl")
        return

    moved: list[SessionInfo] = []
    for s in picked:
        try:
            _move_session(s, dest_dir)
            moved.append(s)
        except WorkspaceError as e:
            print(f"  ✗ {s.uuid}: {e}", file=sys.stderr)
    print()
    print(f"✓ Returned {len(moved)} session(s) to {dest_dir.name}.")


# ──────────────────────────────────────────────────────────── cmd: rebase ──

REBASE_STATE_NAME = ".workspace-rebase.json"


@dc.dataclass
class RebaseTarget:
    target_name: str
    real_path: Path
    base: str            # e.g. "origin/master"
    kind: str            # "worktree" | "symlink"
    branch: str | None   # current branch at discovery time (informational)

    def to_json(self) -> dict[str, Any]:
        return {
            "target_name": self.target_name,
            "real_path": str(self.real_path),
            "base": self.base,
            "kind": self.kind,
            "branch": self.branch,
        }

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> RebaseTarget:
        return cls(
            target_name=d["target_name"],
            real_path=Path(d["real_path"]),
            base=d["base"],
            kind=d["kind"],
            branch=d.get("branch"),
        )


def _rebase_state_path(project_dir: Path) -> Path:
    return project_dir / REBASE_STATE_NAME


def _read_rebase_state(project_dir: Path) -> dict[str, Any] | None:
    path = _rebase_state_path(project_dir)
    if not path.exists():
        return None
    with path.open() as f:
        return json.load(f)


def _write_rebase_state(project_dir: Path, state: dict[str, Any]) -> None:
    with _rebase_state_path(project_dir).open("w") as f:
        json.dump(state, f, indent=2)
        f.write("\n")


def _clear_rebase_state(project_dir: Path) -> None:
    path = _rebase_state_path(project_dir)
    if path.exists():
        path.unlink()


def _current_branch(repo: Path) -> str | None:
    r = git(repo, "rev-parse", "--abbrev-ref", "HEAD",
            check=False, capture=True)
    if r.returncode != 0:
        return None
    name = r.stdout.strip()
    return name if name and name != "HEAD" else None


def _has_origin_remote(repo: Path) -> bool:
    r = git(repo, "remote", "get-url", "origin", check=False, capture=True)
    return r.returncode == 0 and bool(r.stdout.strip())


def _rebase_in_progress(repo: Path) -> bool:
    gdir_r = git(repo, "rev-parse", "--git-dir", check=False, capture=True)
    if gdir_r.returncode != 0:
        return False
    gdir = Path(gdir_r.stdout.strip())
    if not gdir.is_absolute():
        gdir = (repo / gdir).resolve()
    return (gdir / "rebase-merge").exists() or (gdir / "rebase-apply").exists()


def _select_rebase_targets(
    manifest: dict[str, Any], include_linked: bool = False,
) -> list[RebaseTarget]:
    targets: list[RebaseTarget] = []
    for s in manifest["sources"]:
        real = Path(s["real_path"])
        if not real.exists():
            continue
        if s["type"] == TYPE_WORKTREE:
            base = s.get("base") or git_default_base(real)
            targets.append(RebaseTarget(
                target_name=s["target_name"],
                real_path=real,
                base=base,
                kind="worktree",
                branch=_current_branch(real),
            ))
        elif s["type"] == TYPE_SYMLINK and include_linked:
            if not is_git_repo(real):
                continue
            targets.append(RebaseTarget(
                target_name=s["target_name"],
                real_path=real,
                base=git_default_base(real),
                kind="symlink",
                branch=_current_branch(real),
            ))
    return targets


def _print_target_header(t: RebaseTarget) -> None:
    if t.kind == "worktree":
        detail = f"worktree on {t.branch or '?'}"
    else:
        detail = f"symlink → {t.real_path} (on {t.branch or '?'})"
    print(f"→ {t.target_name:<28} {detail}")


def _print_resume_instructions(project_dir: Path, paused: RebaseTarget) -> None:
    print()
    print(f"Rebase paused in {paused.target_name}.")
    print()
    print(f"  cd {paused.real_path}")
    print("  # resolve conflicts, then:")
    print("  git add <files> && git rebase --continue")
    print("  # or bail out:")
    print("  git rebase --abort")
    print()
    print("Resume the rest with:  workspace rebase --continue")
    print("Abandon the run with:  workspace rebase --abort")


def _print_dirty_skip(t: RebaseTarget, status_out: str) -> None:
    print(f"  skipping — uncommitted changes:")
    for line in status_out.splitlines():
        print(f"      {line}")
    print("  to include next time:")
    print(f"      cd {t.real_path} && git stash && "
          f"workspace rebase && cd - && git stash pop")


def _rebase_one(
    project_dir: Path,
    t: RebaseTarget,
    remaining: list[RebaseTarget],
    state: dict[str, Any],
) -> str:
    """Run fetch+rebase for one target. Returns 'done' | 'skipped' | 'paused'.

    On 'paused', writes state and leaves the conflicted repo as-is.
    """
    if not _has_origin_remote(t.real_path):
        print(f"  skipping — no 'origin' remote configured")
        state["skipped"].append({
            "target_name": t.target_name, "reason": "no-origin",
        })
        return "skipped"

    dirty, out = worktree_is_dirty(t.real_path)
    if dirty:
        _print_dirty_skip(t, out)
        state["skipped"].append({"target_name": t.target_name, "reason": "dirty"})
        return "skipped"

    print(f"  fetching origin...", flush=True)
    fetch = git(t.real_path, "fetch", "--quiet", "--prune", "--tags", "origin",
                check=False, capture=True)
    if fetch.returncode != 0:
        print(f"  ✗ fetch failed (exit {fetch.returncode})")
        _print_git_output(fetch)
        state["skipped"].append({
            "target_name": t.target_name, "reason": "fetch-failed",
        })
        return "skipped"

    print(f"  rebasing onto {t.base}...", flush=True)
    rebase = git(t.real_path, "rebase", "--quiet", t.base,
                 check=False, capture=True)
    if rebase.returncode == 0:
        print(f"  ✓ done")
        state["done"].append(t.target_name)
        return "done"

    # Non-zero: could be a conflict (rebase still in progress) or a hard fail.
    if _rebase_in_progress(t.real_path):
        state["paused"] = t.to_json()
        state["pending"] = [r.to_json() for r in remaining]
        _write_rebase_state(project_dir, state)
        _print_resume_instructions(project_dir, t)
        return "paused"

    print(f"  ✗ rebase failed (exit {rebase.returncode})")
    _print_git_output(rebase)
    state["skipped"].append({
        "target_name": t.target_name, "reason": "rebase-failed",
    })
    return "skipped"


def _print_git_output(r: subprocess.CompletedProcess[str]) -> None:
    """Indent and print any captured git stdout/stderr. Silent if both empty."""
    for stream in (r.stdout, r.stderr):
        text = (stream or "").strip()
        if not text:
            continue
        for line in text.splitlines():
            print(f"    {line}")


def _print_final_summary(state: dict[str, Any]) -> None:
    done = state.get("done", [])
    skipped = state.get("skipped", [])
    print()
    if done:
        print(f"Done:    {len(done)} repo(s) rebased ({', '.join(done)})")
    else:
        print("Done:    0 repos rebased")
    if skipped:
        parts = [f"{s['target_name']} ({s['reason']})" for s in skipped]
        print(f"Skipped: {len(skipped)} repo(s): {', '.join(parts)}")


def cmd_rebase(args: argparse.Namespace) -> None:
    project_dir = find_project_from_cwd()
    state = _read_rebase_state(project_dir)

    if args.cont:
        if state is None:
            die("no rebase in progress (no .workspace-rebase.json)")
        paused = RebaseTarget.from_json(state["paused"])
        if _rebase_in_progress(paused.real_path):
            die(f"finish the paused rebase first in {paused.real_path} "
                f"(git rebase --continue or --abort), then rerun "
                f"`workspace rebase --continue`")
        # We can't tell from here whether the user finished with --continue or
        # --abort. Treat it as done by default; the user can rerun from scratch
        # if they aborted and want to skip.
        state["done"].append(paused.target_name)
        state["paused"] = None

        pending = [RebaseTarget.from_json(d) for d in state["pending"]]
        while pending:
            t = pending.pop(0)
            _print_target_header(t)
            result = _rebase_one(project_dir, t, pending, state)
            if result == "paused":
                return
        _clear_rebase_state(project_dir)
        _print_final_summary(state)
        return

    if args.abort:
        if state is None:
            die("no rebase in progress (no .workspace-rebase.json)")
        paused_json = state.get("paused")
        if paused_json:
            paused = RebaseTarget.from_json(paused_json)
            if _rebase_in_progress(paused.real_path):
                print(f"Aborting rebase in {paused.target_name}...")
                git(paused.real_path, "rebase", "--abort", check=False)
        _clear_rebase_state(project_dir)
        done = state.get("done", [])
        print("✓ abandoned rebase run.")
        if done:
            print(f"  (repos already rebased in this run are unchanged: "
                  f"{', '.join(done)})")
        return

    # Fresh run — refuse if state exists.
    if state is not None:
        die("a rebase is already in progress; use `workspace rebase --continue` "
            "or `workspace rebase --abort`")

    targets = _select_rebase_targets(read_manifest(project_dir), args.include_linked)
    if not targets:
        print("(no git repos to rebase)")
        return

    state = {"paused": None, "pending": [], "done": [], "skipped": []}
    pending = list(targets)
    while pending:
        t = pending.pop(0)
        _print_target_header(t)
        result = _rebase_one(project_dir, t, pending, state)
        if result == "paused":
            return
    _clear_rebase_state(project_dir)
    _print_final_summary(state)


# ───────────────────────────────────────────────────────────── argparse ──

def cmd_data(args: argparse.Namespace) -> None:
    storage = Storage(Path.cwd() / ".wstool-local") if args.local else STORAGE
    if args.action == "init":
        storage.initialize(project=Path.cwd() if args.local else None)
    print(storage.root)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="workspace", description=__doc__)
    p.add_argument("--version", action="version", version=VERSION)
    p.add_argument("--data-dir", type=Path, help="private archetype/template storage (overrides discovery)")
    p.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE,
                   help=f"workspace dir (default: {DEFAULT_WORKSPACE})")

    sub = p.add_subparsers(dest="cmd", required=True)

    data = sub.add_parser("data", help="manage private app data")
    data.add_argument("action", choices=["show", "init"])
    data.add_argument("--local", action="store_true", help="use an ignored .wstool-local directory in this project")
    data.set_defaults(func=cmd_data)

    # create
    sp = sub.add_parser("create", help="create a new project")
    sp.add_argument("project_name")
    sp.add_argument("archetype", nargs="?",
                    help="archetype name; omit for interactive mode")
    sp.add_argument("--force", action="store_true",
                    help="allow scaffolding into an existing empty dir")
    sp.add_argument("--agentsync", action="store_true", help="explicitly enable the optional AgentSync integration")
    sp.set_defaults(func=cmd_create)

    # list
    sp = sub.add_parser("list", help="list projects in the workspace")
    sp.set_defaults(func=cmd_list)

    # show
    sp = sub.add_parser("show", help="show a project's manifest + worktree state")
    sp.add_argument("project_name", nargs="?")
    sp.set_defaults(func=cmd_show)

    # add-source
    sp = sub.add_parser("add-source", help="add a source to the current project")
    sp.add_argument("source")
    sp.add_argument("--target", help="target_name (default: basename)")
    sp.add_argument("--type", choices=sorted(TYPE_ALIASES),
                    help="sl | symlink | gitw | git_worktree (default: sl)")
    sp.add_argument("--base")
    sp.add_argument("--branch")
    sp.set_defaults(func=cmd_add_source)

    # rm-source
    sp = sub.add_parser("rm-source", help="remove a source from the current project")
    sp.add_argument("target_name")
    sp.add_argument("--force", action="store_true",
                    help="remove worktree even if dirty")
    sp.set_defaults(func=cmd_rm_source)

    # rm
    sp = sub.add_parser("rm", help="remove a project and all its worktrees")
    sp.add_argument("project_name")
    sp.add_argument("--force", action="store_true",
                    help="remove even if worktrees are dirty")
    sp.set_defaults(func=cmd_rm)

    # archetype
    sp = sub.add_parser("archetype", help="archetype file operations")
    asub = sp.add_subparsers(dest="arch_cmd", required=True)

    asp = asub.add_parser("list", help="list archetype files")
    asp.set_defaults(func=cmd_archetype_list)

    asp = asub.add_parser("show", help="show a parsed archetype")
    asp.add_argument("name")
    asp.set_defaults(func=cmd_archetype_show)

    asp = asub.add_parser("save", help="save the current project as a new archetype")
    asp.add_argument("name")
    asp.add_argument("--from", dest="source_project", required=True,
                     help="project name (inside --workspace) or absolute path")
    asp.add_argument("--description")
    asp.add_argument("--force", action="store_true")
    asp.set_defaults(func=cmd_archetype_save)

    asp = asub.add_parser("rm", help="delete an archetype file")
    asp.add_argument("name")
    asp.add_argument("--force", action="store_true")
    asp.set_defaults(func=cmd_archetype_rm)

    # adopt-progress
    sp = sub.add_parser(
        "adopt-progress",
        help="retrofit the progress system (PROGRESS.md + metadata git repo + "
             "/progress slash command) onto existing project(s)",
        description=(
            "Seed PROGRESS.md (empty template), .gitignore, .claude/commands/"
            "progress.md, and append the progress block to CLAUDE.md. "
            "Initialize a workspace-local metadata git repo and commit. "
            "Idempotent — re-runs on an already-adopted workspace are no-ops. "
            "PROGRESS.md content is left empty; populate it via a Claude "
            "orchestration session that reads the workspace's session history."
        ),
    )
    sp.add_argument(
        "project_name", nargs="?",
        help="project to adopt; omit and pass --all to adopt every project",
    )
    sp.add_argument(
        "--all", action="store_true",
        help="adopt every project under --workspace",
    )
    sp.set_defaults(func=cmd_adopt_progress)

    # adopt-sessions
    sp = sub.add_parser(
        "adopt-sessions",
        help="move Claude Code sessions from another project into this one",
    )
    sp.add_argument(
        "source",
        help="source project: bare name (e.g. 'web'), absolute path, "
             "or encoded ~/.claude/projects dir name",
    )
    sp.add_argument(
        "--dry-run", action="store_true",
        help="show what would move without actually moving",
    )
    sp.add_argument(
        "--no-fzf", action="store_true",
        help="force the plain-text picker instead of fzf (if fzf is installed)",
    )
    sp.set_defaults(func=cmd_adopt_sessions)

    # rebase
    sp = sub.add_parser(
        "rebase",
        help="fetch + rebase every git repo in the current project onto its "
             "base branch",
        description=(
            "Walks the current project's manifest and runs "
            "`git fetch && git rebase <base>` in every git_worktree source "
            "and, only with --include-linked, linked repositories. Pauses on "
            "conflict like `git rebase` itself. Resume with `--continue`; "
            "abandon with `--abort`.\n\n"
            "--abort only resets the currently-paused repo (via "
            "`git rebase --abort` inside it). Repos already rebased earlier "
            "in the same run are NOT reverted."
        ),
    )
    g = sp.add_mutually_exclusive_group()
    g.add_argument(
        "--continue", dest="cont", action="store_true",
        help="resume a paused rebase run",
    )
    g.add_argument(
        "--abort", action="store_true",
        help="abandon a paused rebase run (also aborts the paused repo's "
             "in-progress rebase, if any)",
    )
    sp.add_argument("--include-linked", action="store_true", help="also modify linked external repositories")
    sp.set_defaults(func=cmd_rebase)

    # return-sessions
    sp = sub.add_parser(
        "return-sessions",
        help="move sessions FROM this project BACK to another project",
    )
    sp.add_argument(
        "--to", required=True,
        help="destination project: bare name, absolute path, or encoded dir",
    )
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument(
        "--no-fzf", action="store_true",
        help="force the plain-text picker instead of fzf",
    )
    sp.set_defaults(func=cmd_return_sessions)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    global STORAGE, ARCHETYPES_DIR, TEMPLATES_DIR, AGENTSYNC_ENABLED
    STORAGE = Storage.discover(explicit=args.data_dir)
    ARCHETYPES_DIR = STORAGE.root / "archetypes"
    TEMPLATES_DIR = STORAGE.root / "templates"
    AGENTSYNC_ENABLED = getattr(args, "agentsync", False)
    try:
        for field in ("project_name", "target", "target_name"):
            value = getattr(args, field, None)
            if value and not valid_segment(value):
                raise WorkspaceError(f"invalid {field}: {value!r}")
        args.func(args)
    except WorkspaceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\naborted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())

