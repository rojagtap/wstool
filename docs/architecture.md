# Architecture

cli.py contains workspace lifecycle/Git operations and optional host adapters.
storage.py selects private user data independently of package resources.
resources contains only generic built-ins. User archetypes are saved into app
data, never into the installed Python package.

The manifest records local repositories and worktrees. Package resources are
read-only installation assets; symlinks are ordinary writable references.
AgentSync is an explicit per-create option and uses a separately installed CLI.

The package has no runtime Python dependencies. Git is an external prerequisite.
Platform data paths are supported; filesystem semantics and session migration
still require platform-specific testing before stable support claims.

Further hardening before a stable release: operation-wide locking/rollback,
full destructive-operation recovery, and versioned vendor session formats.
