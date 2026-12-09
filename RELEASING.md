# Release preparation

Each repository has its own version, artifacts and workflow. There are no
cross-project dependencies. Choose an available public package/project name,
confirm license/redistribution rights, and update the version before publication.

1. Run tests and review platform/vendor support.
2. For Python packages: create a clean build environment and install
   requirements-build.lock with --require-hashes from the registry required
   by your environment. The lock names public packages; corporate devices
   must use their configured package-manager mirror. For Fleet, Node and
   Python standard library suffice.
3. Run `python tools/build_release.py` with the build environment's interpreter.
4. Inspect dist, install the resulting ZIP into a temporary --prefix, and
   verify SHA256SUMS. ZIP/tar metadata uses fixed timestamps and no author,
   UID/GID names, machine paths, personal signatures or attestations.
5. Create the selected version tag. Run the manual GitHub release workflow
   from that tag to build/upload artifacts. It creates a draft only when the
   explicit draft-release option is selected; otherwise it uploads CI artifacts.
6. Review the draft release, then publish it.

The release ZIP includes an installer and ready-to-install payload. Users
need the documented runtime; they do not compile or build source. Python
wheels can also be installed with pip; Fleet has an npm tarball.

Version update locations: release.json and package.json/pyproject.toml,
plus any displayed Python __version__/CLI version. CI verifies agreement.
Avoid publishing a stable version until outstanding state/compatibility
limitations in architecture docs are resolved. No metrics from personal
usage or generated datasets should enter release notes.
