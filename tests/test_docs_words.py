"""Offline checks for token normalization in app.docs.words."""

import unittest

from app.docs import words


class WordsTests(unittest.TestCase):
    def test_ies_plurals_also_produce_y_singular(self):
        self.assertEqual(words("dependencies"), ["dependencie", "dependency"])
        self.assertEqual(words("categories"), ["categorie", "category"])
        self.assertEqual(words("policies"), ["policie", "policy"])

    def test_existing_normalization_is_preserved(self):
        self.assertEqual(words("installs"), ["install"])
        self.assertEqual(words("class"), ["class"])
        self.assertEqual(words("is"), [])  # stop word
        self.assertEqual(words("OrgExplorer"), ["org", "explorer"])

    def test_non_y_ies_words_do_not_get_bogus_singulars(self):
        self.assertEqual(words("series"), ["serie"])
        self.assertEqual(words("ties"), ["tie"])


if __name__ == "__main__":
    unittest.main()
