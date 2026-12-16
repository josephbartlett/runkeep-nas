"""Use only synthetic terms, isolated Git settings and disposable local remotes."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "tools" / "repo_guard.py"
INSTALL = ROOT / "tools" / "install_hooks.py"
MARKER = "copper-kite"


@unittest.skipUnless(shutil.which("git"), "Git is needed to exercise repository checks")
class RepositoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo = self.base / "sample checkout"
        self.repo.mkdir()
        self.terms = self.base / "local words"
        self.terms.write_text(MARKER + "\n", encoding="utf-8")
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(("GIT_", "RUNKEEP_"))
        }
        self.env.update(
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_ALLOW_PROTOCOL="file",
            GIT_TERMINAL_PROMPT="0",
            GIT_AUTHOR_NAME="Test Collector",
            GIT_AUTHOR_EMAIL="collector@example.invalid",
            GIT_COMMITTER_NAME="Test Collector",
            GIT_COMMITTER_EMAIL="collector@example.invalid",
            RUNKEEP_PRIVATE_TERMS_FILE=str(self.terms),
        )
        self.git("init", "-q", "-b", "main")
        self.doc = self.repo / "README.md"
        self.doc.write_bytes(b"Fictional run\n")
        self.git("add", "README.md")
        self.git("commit", "-qm", "Start a sample archive")

    def invoke(self, *command, reject=False):
        result = subprocess.run(
            command, cwd=self.repo, env=self.env, capture_output=True, timeout=30, check=False
        )
        output = (result.stdout + result.stderr).decode("utf-8", "replace")
        if reject:
            self.assertNotEqual(result.returncode, 0)
        else:
            self.assertEqual(result.returncode, 0, output)
        return output

    def git(self, *args, **kwargs):
        return self.invoke("git", *args, **kwargs)

    def guard(self, *args, reject=False):
        output = self.invoke(sys.executable, "-I", "-B", GUARD, *args, reject=reject)
        self.assertNotIn(MARKER, output.casefold())
        self.assertNotIn("Traceback", output)
        if reject:
            self.assertIn("Repository check", output)
        return output

    def install(self, **kwargs):
        return self.invoke(sys.executable, "-I", "-B", INSTALL, **kwargs)

    def test_worktree_catches_untracked_files_without_printing_contents_or_names(self):
        path = self.repo / "scratch notes.md"
        for data in (
            MARKER.upper().encode(),
            ("Al" + "\u200bPHA.2").encode(),
            b"\x00binary",
            b"\xff",
            b"x" * (1024 * 1024 + 1),
            b"-----BEGIN " + b"PRIVATE KEY-----\n",
            b'key = """-----BEGIN ' + b"OPENSSH PRIVATE KEY-----\r\n",
            b"ghp_" + b"z" * 36,
        ):
            path.write_bytes(data)
            output = self.guard("worktree", reject=True)
            self.assertNotIn(path.name, output)
            self.assertNotIn("zzzz", output)
        path.write_bytes(b"Harmless example\n")
        self.guard("worktree")
        path.rename(self.repo / f"{MARKER}.md")
        self.guard("worktree", reject=True)

    def test_private_name_variants_are_rejected_without_echoing_the_match(self):
        for spelling in ("COPPER Kite", "copper_kite", "copper.kite", "copper/kite", "CopperKite"):
            with self.subTest(spelling=spelling):
                self.doc.write_text(spelling, encoding="utf-8")
                self.assertNotIn(spelling, self.guard("worktree", reject=True))
        self.doc.write_text("A copper sheet and a kite", encoding="utf-8")
        self.guard("worktree")
        self.terms.write_text("---\nkey\n", encoding="utf-8")
        self.doc.write_text("k-e-y", encoding="utf-8")
        self.guard("worktree")
        self.doc.write_text("key", encoding="utf-8")
        self.guard("worktree", reject=True)

    def test_only_root_packaging_manifest_is_a_permitted_in_file(self):
        path = self.repo / "MANIFEST.in"
        path.write_text("include LICENSE\n", encoding="utf-8")
        self.guard("worktree")
        path.write_text(MARKER, encoding="utf-8")
        self.guard("worktree", reject=True)
        path.write_text("include LICENSE\n", encoding="utf-8")
        (self.repo / "nested").mkdir()
        path.rename(self.repo / "nested" / "MANIFEST.in")
        self.guard("worktree", reject=True)

    def test_staged_checks_the_index_in_both_directions(self):
        self.doc.write_text(MARKER, encoding="utf-8")
        self.guard("staged")
        self.git("add", "README.md")
        self.doc.write_bytes(b"Clean working copy\n")
        self.guard("worktree")
        self.assertIn("staged object", self.guard("staged", reject=True))

    def test_ignored_private_output_cannot_be_forced_through_the_index(self):
        shutil.copyfile(ROOT / ".gitignore", self.repo / ".gitignore")
        for relative in ("vault/notes.md", "capture.html", "recovery.dpapi", ".env.test"):
            path = self.repo / relative
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"sample")
            self.git("check-ignore", "-q", relative)
            self.guard("worktree")
            self.git("add", "-f", "--", relative)
            self.assertIn("source file policy", self.guard("staged", reject=True))
            self.git("restore", "--staged", "--", relative)

    def test_links_and_oversized_staged_blobs_fail_closed(self):
        oid = self.git("rev-parse", "HEAD:README.md").strip()
        self.git("update-index", "--add", "--cacheinfo", f"120000,{oid},link.md")
        self.guard("staged", reject=True)
        self.git("restore", "--staged", "--", "link.md")
        self.doc.write_bytes(b"y" * (1024 * 1024 + 1))
        self.git("add", "README.md")
        self.assertIn("oversized", self.guard("staged", reject=True))

    def test_history_detects_content_removed_from_the_tip(self):
        self.doc.write_text(MARKER, encoding="utf-8")
        self.git("commit", "-qam", "Add temporary text")
        self.doc.write_bytes(b"Clean again\n")
        self.git("commit", "-qam", "Replace temporary text")
        self.guard("staged")
        self.assertIn("blob ", self.guard("history", reject=True))

    def test_history_checks_all_names_even_when_the_bytes_are_reused(self):
        self.git("mv", "README.md", "report.html")
        self.git("commit", "-qm", "Rename source")
        self.git("mv", "report.html", "README.md")
        self.git("commit", "-qm", "Restore previous name")
        self.assertIn("source file policy", self.guard("history", reject=True))

    def test_history_checks_a_tree_tag_with_no_commit(self):
        self.git("mv", "README.md", "report.html")
        tree = self.git("write-tree").strip()
        self.git("mv", "report.html", "README.md")
        self.git("tag", "snapshot", tree)
        self.assertIn("source file policy", self.guard("history", reject=True))

    def test_history_includes_detached_head_and_refuses_incomplete_clones(self):
        self.git("switch", "--detach", "-q")
        self.git("commit", "--allow-empty", "-qm", MARKER)
        self.assertIn("commit ", self.guard("history", reject=True))
        shallow = self.base / "shallow"
        self.git("clone", "-q", "--depth=1", self.repo.as_uri(), str(shallow))
        self.repo = shallow
        self.assertIn("Full history", self.guard("history", reject=True))

    def test_history_covers_refs_annotations_and_commit_trailers(self):
        self.guard("history")
        self.git("branch", MARKER)
        self.assertIn("refs", self.guard("history", reject=True))
        self.git("branch", "-d", MARKER)
        self.git("tag", "-a", "sample", "-m", MARKER)
        self.assertIn("tag ", self.guard("history", reject=True))
        self.git("tag", "-d", "sample")
        self.git("commit", "--allow-empty", "-qm", f"A note\n\nReviewed-by: {MARKER}")
        self.assertIn("commit ", self.guard("history", reject=True))

    def test_private_terms_stay_outside_the_checkout_and_must_be_readable(self):
        self.env["RUNKEEP_PRIVATE_TERMS_FILE"] = str(self.doc)
        self.guard("staged", reject=True)
        self.env["RUNKEEP_PRIVATE_TERMS_FILE"] = str(self.base / MARKER)
        self.guard("staged", reject=True)
        del self.env["RUNKEEP_PRIVATE_TERMS_FILE"]
        self.guard("staged")
        self.env["GIT_AUTHOR_NAME"] = "AL" + "PHA"
        self.guard("staged", reject=True)

    def test_review_reads_event_data_as_text(self):
        event = self.base / "event.json"
        self.env["GITHUB_EVENT_PATH"] = str(event)
        pr = {"title": "Update sample", "body": None, "head": {"ref": "topic/demo"}}
        event.write_text(json.dumps({"pull_request": pr}), encoding="utf-8")
        self.guard("review")
        for field in ({"title": MARKER}, {"body": MARKER}, {"head": {"ref": MARKER}}):
            event.write_text(json.dumps({"pull_request": pr | field}), encoding="utf-8")
            self.guard("review", reject=True)

    def test_external_message_can_be_checked_before_git_receives_it(self):
        draft = self.base / "review draft"
        relative = Path("..") / draft.name
        draft.write_bytes(b"Improve the example\n")
        self.guard("message", relative)
        draft.write_text(MARKER, encoding="utf-8")
        self.assertIn("message contains", self.guard("message", relative, reject=True))

    def test_file_checks_distinguish_path_spelling_from_links(self):
        folder = self.base / "a long directory name"
        folder.mkdir()
        draft = folder / "review draft.md"
        draft.write_bytes(b"Ordinary text\n")
        if os.name == "nt":
            import ctypes

            # Windows runners can pass a short alias for the temporary directory.
            buffer = ctypes.create_unicode_buffer(32768)
            length = ctypes.windll.kernel32.GetShortPathNameW(str(draft), buffer, len(buffer))
            self.assertTrue(0 < length < len(buffer))
            self.assertTrue(Path(buffer.value).samefile(draft))
            self.guard("message", buffer.value)
        else:
            alias = self.base / "link"
            alias.symlink_to(folder, target_is_directory=True)
            self.assertIn("without links", self.guard("message", alias / draft.name, reject=True))
            (self.repo / "linked.md").symlink_to(draft)
            self.assertIn("without links", self.guard("worktree", reject=True))

    def test_installer_leaves_existing_hooks_and_custom_hook_paths_alone(self):
        hooks = self.repo / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        existing = hooks / "pre-push"
        existing.write_bytes(b"owned by another installer")
        self.install(reject=True)
        self.assertEqual(existing.read_bytes(), b"owned by another installer")
        self.assertFalse((hooks / "pre-commit").exists())
        self.git("config", "core.hooksPath", "my-hooks")
        self.install(reject=True)
        self.assertFalse((self.repo / "my-hooks").exists())

    def test_installed_hooks_block_unsafe_changes_and_allow_a_local_round_trip(self):
        self.install()
        self.install()
        self.git("branch", MARKER, reject=True)
        self.git("tag", MARKER, reject=True)
        self.doc.write_text(MARKER, encoding="utf-8")
        self.git("add", "README.md")
        self.assertIn("staged object", self.git("commit", "-qm", "Sample", reject=True))
        self.doc.write_bytes(b"Suitable text\n")
        self.git("add", "README.md")
        self.assertIn("message contains", self.git("commit", "-qm", MARKER, reject=True))
        self.git("commit", "-qm", "Document sample")
        remote = self.base / "remote.git"
        self.git("init", "-q", "--bare", str(remote))
        self.git("push", "-q", str(remote), f"HEAD:refs/heads/{MARKER}", reject=True)
        orphan = self.git("commit-tree", "HEAD^{tree}", "-m", MARKER).strip()
        self.guard("history")
        self.git("push", "-q", str(remote), f"{orphan}:refs/heads/topic", reject=True)
        self.assertEqual(self.git("ls-remote", str(remote)), "")
        self.git("push", "-q", str(remote), "HEAD:refs/heads/topic")
        self.assertIn(self.git("rev-parse", "HEAD").strip(), self.git("ls-remote", str(remote)))
