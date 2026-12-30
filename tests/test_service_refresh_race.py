import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.service import Service


class ServiceRefreshRaceTests(unittest.TestCase):
    def test_case_1_overlapping_use_repos_stale_finishes_last(self) -> None:
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                svc = Service(Path(tmp), "http://localhost:8000")
                svc.session = object()

                started_first = asyncio.Event()
                release_first = asyncio.Event()
                call_count = 0

                async def fake_copy_docs(session, owner, repos, folder, progress):
                    nonlocal call_count
                    call_count += 1
                    repo_name = repos[0]["name"]
                    progress(0, len(repos))
                    if call_count == 1:
                        started_first.set()
                        await release_first.wait()
                    progress(len(repos), len(repos))
                    return [f"{repo_name}/README.md"]

                def fake_docs(folder, owner, repos):
                    return {"owner": owner, "repos": [r["name"] for r in repos]}

                with (
                    patch("app.service.copy_docs", side_effect=fake_copy_docs),
                    patch("app.service.Docs", side_effect=fake_docs),
                ):
                    task_old = asyncio.create_task(
                        svc.use_repos("AOSSIE-Org", [{"name": "RepoOld", "branch": "main"}], None)
                    )
                    await started_first.wait()

                    task_new = asyncio.create_task(
                        svc.use_repos("AOSSIE-Org", [{"name": "RepoNew", "branch": "main"}], None)
                    )
                    await asyncio.sleep(0.05)

                    release_first.set()
                    await asyncio.gather(task_old, task_new, return_exceptions=True)

                    refreshing = getattr(svc, "refreshing", None)
                    if refreshing is not None:
                        await asyncio.gather(refreshing, return_exceptions=True)
                    await asyncio.sleep(0.05)

                    self.assertEqual(svc.docs["repos"], ["RepoNew"])
                    self.assertEqual(svc.state["docs"]["files"], ["RepoNew/README.md"])

        asyncio.run(scenario())

    def test_case_2_keep_docs_fresh_vs_use_repos(self) -> None:
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                svc = Service(Path(tmp), "http://localhost:8000")
                svc.session = object()
                svc.config.save(owner="AOSSIE-Org", repos=[{"name": "RepoOld", "branch": "main"}])

                started_fresh = asyncio.Event()
                release_fresh = asyncio.Event()
                call_count = 0

                async def fake_copy_docs(session, owner, repos, folder, progress):
                    nonlocal call_count
                    call_count += 1
                    repo_name = repos[0]["name"]
                    progress(0, len(repos))
                    if call_count == 1:
                        started_fresh.set()
                        await release_fresh.wait()
                    progress(len(repos), len(repos))
                    return [f"{repo_name}/README.md"]

                def fake_docs(folder, owner, repos):
                    return {"owner": owner, "repos": [r["name"] for r in repos]}

                with (
                    patch("app.service.copy_docs", side_effect=fake_copy_docs),
                    patch("app.service.Docs", side_effect=fake_docs),
                ):
                    fresh_task = asyncio.create_task(svc.refresh_docs())
                    await started_fresh.wait()

                    await svc.use_repos("AOSSIE-Org", [{"name": "RepoNew", "branch": "main"}], None)
                    await asyncio.sleep(0.05)

                    release_fresh.set()
                    await asyncio.gather(fresh_task, return_exceptions=True)
                    refreshing = getattr(svc, "refreshing", None)
                    if refreshing is not None:
                        await asyncio.gather(refreshing, return_exceptions=True)
                    await asyncio.sleep(0.05)

                    self.assertEqual(svc.docs["repos"], ["RepoNew"])
                    self.assertEqual(svc.state["docs"]["files"], ["RepoNew/README.md"])

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
