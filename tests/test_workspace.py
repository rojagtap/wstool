import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from wstool.storage import Storage, valid_segment
from wstool import cli

class WorkspaceTests(unittest.TestCase):
    def test_names_block_traversal_and_windows_reserved_names(self):
        for value in ("../escape", "..", "/absolute", "a\\b", "CON", "aux.txt", "trailing.", ""):
            self.assertFalse(valid_segment(value))
        self.assertTrue(valid_segment("feature-one"))

    def test_local_data_is_ignored_and_discovered_from_descendant(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".gitignore").write_text("existing\n")
            storage = Storage(root / ".wstool-local")
            storage.initialize(root)
            storage.initialize(root)
            (root / "child").mkdir()
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(Storage.discover(cwd=root / "child").root, storage.root.resolve())
            self.assertEqual((root / ".gitignore").read_text(), "existing\n/.wstool-local/\n")
            self.assertTrue((storage.root / "templates").is_dir())

    def test_explicit_data_overrides_local(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".wstool-local").mkdir()
            self.assertEqual(Storage.discover(explicit=root / "chosen", cwd=root).root, (root / "chosen").resolve())

    def test_rebase_excludes_linked_repos_by_default(self):
        with tempfile.TemporaryDirectory() as temp:
            manifest = {"sources": [{"type": "symlink", "real_path": temp, "target_name": "external"}]}
            with patch.object(cli, "is_git_repo", return_value=True), patch.object(cli, "git_default_base", return_value="main"), patch.object(cli, "_current_branch", return_value="main"):
                self.assertEqual(cli._select_rebase_targets(manifest), [])
                self.assertEqual(len(cli._select_rebase_targets(manifest, include_linked=True)), 1)

    def test_absolute_source_path_maps_to_its_claude_session_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            checkout = root / "web"
            checkout.mkdir()
            with patch.object(cli, "CLAUDE_PROJECTS_DIR", root / "claude-projects"):
                found = cli.resolve_source_project_claude_dir(str(checkout))
                self.assertEqual(found, root / "claude-projects" / cli.encode_cwd_for_claude(checkout))

    def test_manifest_cannot_point_owned_worktree_outside_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".workspace.json").write_text(json.dumps({"sources": [{"type": "git_worktree", "target_name": "repo", "real_path": str(root.parent / "outside") }]}))
            with self.assertRaises(cli.WorkspaceError):
                cli.read_manifest(root)

    def test_clean_create_saved_archetype_and_private_template(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo, data, work = root / "repo", root / "data", root / "work"
            repo.mkdir()
            env = dict(os.environ, HOME=str(root), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                       GIT_AUTHOR_NAME="Test Contributor", GIT_AUTHOR_EMAIL="test@example.invalid",
                       GIT_COMMITTER_NAME="Test Contributor", GIT_COMMITTER_EMAIL="test@example.invalid")
            def run(*args, cwd=None):
                return subprocess.run(args, cwd=cwd, env=env, check=True, text=True, capture_output=True)
            run("git", "init", "-b", "main", str(repo))
            (repo / "example.txt").write_text("example")
            run("git", "-C", str(repo), "add", ".")
            run("git", "-C", str(repo), "commit", "-m", "Initial example")
            (data / "archetypes").mkdir(parents=True)
            (data / "templates" / "custom").mkdir(parents=True)
            (data / "templates" / "custom" / "CLAUDE.md.tmpl").write_text("# $project_name\nPrivate local template\n")
            (data / "archetypes" / "demo.toml").write_text(
                f'name = "demo"\ndescription = "Local test"\ntemplate = "custom"\n'
                f'[[sources]]\ntype = "gitw"\nsource = {json.dumps(str(repo))}\ntarget_name = "repo"\n')
            # An installed but unselected integration must not execute.
            fake_bin = root / "bin"
            fake_bin.mkdir()
            marker = root / "called"
            fake = fake_bin / "agentsync"
            fake.write_text(f'#!/bin/sh\ntouch "{marker}"\nexit 1\n')
            fake.chmod(0o755)
            env["PATH"] = str(fake_bin) + os.pathsep + env["PATH"]
            args = [sys.executable, "-m", "wstool", "--data-dir", str(data), "--workspace", str(work)]
            run(*args, "create", "feature", "demo")
            self.assertFalse(marker.exists())
            project = work / "feature"
            self.assertTrue((project / "PROGRESS.md").exists())
            self.assertTrue((project / ".claude" / "commands" / "progress.md").exists())
            self.assertIn("Private local template", (project / "CLAUDE.md").read_text())
            run(*args, "archetype", "save", "saved", "--from", "feature")
            self.assertTrue((data / "archetypes" / "saved.toml").exists())
            result = run("git", "-C", str(project), "ls-files")
            self.assertNotIn("repo/example.txt", result.stdout)

if __name__ == "__main__":
    unittest.main()
