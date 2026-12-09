# Dependencies

Runtime Python >=3.11: standard library only (PSF license). Git is required for
worktree/metadata commands (GPL-2.0; external program, not bundled). fzf is
optional for interactive selection (MIT; external program).

Optional AgentSync: the former agent_sync repository now redirects to
https://github.com/yelmuratoff/exuno. Installer pins agentsync compatibility
binaries from release 0.47.0 and verifies published SHA-256 digests. The binary
is downloaded only with --with-agentsync; it is not vendored in this export.
Review upstream terms and compatibility before enabling. No pip extra can
install this external CLI; the release installer's option handles it separately.
AgentSync requires no integration with other exported projects.

Public build packages from https://pypi.org/simple:
build 1.2.2.post1 (MIT), setuptools 80.9.0 (MIT), wheel 0.45.1 (MIT).
Support dependencies are packaging==25.0 (Apache-2.0/BSD-2-Clause) and
pyproject-hooks==1.2.0 (MIT). requirements-build.lock pins these and the build
tools with SHA-256 hashes for reproducible builds.
Runtime wheel installation uses no package index and no dependency downloads.

CI uses checkout@v4/setup-python@v5/upload-artifact@v4 and optional GitHub CLI.
These are build services/actions rather than bundled runtime dependencies.
