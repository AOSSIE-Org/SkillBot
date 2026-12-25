"""get_repo_path() must only read synced docs from repos/<name>, never a same-named local folder."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import repo_router


class GetRepoPathTest(unittest.TestCase):
    """Folders outside repos/ are ignored, wherever the bot was started from."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repos_dir = self.root / "bot" / "repos"
        self.repos_dir.mkdir(parents=True)
        self.launch_dir = self.root / "launch"
        self.launch_dir.mkdir()
        self._old_cwd = os.getcwd()
        os.chdir(self.launch_dir)
        patcher = mock.patch.object(repo_router, "REPOS_DIR", self.repos_dir, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        os.chdir(self._old_cwd)
        self._tmp.cleanup()

    def _write_doc(self, folder: Path, text: str) -> None:
        (folder / "notes").mkdir(parents=True)
        (folder / "notes" / "setup.md").write_text(text, encoding="utf-8")

    def test_ignores_same_named_folder_in_launch_directory(self) -> None:
        self._write_doc(self.launch_dir / "Example-Project", "local notes")
        # A repos/ folder next to wherever the bot was started is not the synced one either.
        self._write_doc(self.launch_dir / "repos" / "Example-Project", "launch-relative notes")
        self.assertIsNone(repo_router.get_repo_path("Example-Project"))
        self.assertEqual(repo_router.load_repo_context("Example-Project", "how do I setup"), "")

    def test_ignores_same_named_folder_in_parent_directory(self) -> None:
        self._write_doc(self.root / "Example-Project", "local notes")
        self.assertIsNone(repo_router.get_repo_path("Example-Project"))
        self.assertEqual(repo_router.load_repo_context("Example-Project", "how do I setup"), "")

    def test_reads_synced_docs_regardless_of_launch_directory(self) -> None:
        self._write_doc(self.repos_dir / "Example-Project", "synced setup guide")
        self._write_doc(self.launch_dir / "Example-Project", "local notes")
        self.assertEqual(repo_router.get_repo_path("Example-Project"), self.repos_dir / "Example-Project")
        context = repo_router.load_repo_context("Example-Project", "how do I setup")
        self.assertIn("synced setup guide", context)
        self.assertNotIn("local notes", context)


if __name__ == "__main__":
    unittest.main()
