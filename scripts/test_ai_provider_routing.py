import unittest
from unittest.mock import AsyncMock

from repo_router import classify_repo_with_llm


class RepositoryProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_returns_matching_repository(self):
        provider = AsyncMock()
        provider.generate.return_value = "PictoPy"

        result = await classify_repo_with_llm(
            "I need help with image processing",
            ["PictoPy", "SkillBot"],
            provider,
        )

        self.assertEqual(result, "PictoPy")
        provider.generate.assert_awaited_once()

    async def test_matching_is_case_insensitive(self):
        provider = AsyncMock()
        provider.generate.return_value = "pictopy"

        result = await classify_repo_with_llm(
            "Help with PictoPy",
            ["PictoPy", "SkillBot"],
            provider,
        )

        self.assertEqual(result, "PictoPy")

    async def test_returns_none_for_unrelated_response(self):
        provider = AsyncMock()
        provider.generate.return_value = "none"

        result = await classify_repo_with_llm(
            "A general question",
            ["PictoPy", "SkillBot"],
            provider,
        )

        self.assertIsNone(result)

    async def test_returns_none_when_no_repositories_exist(self):
        provider = AsyncMock()

        result = await classify_repo_with_llm(
            "Help me",
            [],
            provider,
        )

        self.assertIsNone(result)
        provider.generate.assert_not_awaited()

    async def test_returns_none_when_provider_fails(self):
        provider = AsyncMock()
        provider.generate.side_effect = RuntimeError("Provider unavailable")

        result = await classify_repo_with_llm(
            "Help with PictoPy",
            ["PictoPy", "SkillBot"],
            provider,
        )

        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main(verbosity=2)
