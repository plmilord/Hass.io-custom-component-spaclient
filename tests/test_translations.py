"""Every translation must cover the same keys as strings.json."""

import json
import pathlib
import unittest

COMPONENT = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "spaclient"


def keys(tree, prefix=""):
    """Return the dotted paths of all the strings in a translation tree."""
    if isinstance(tree, str):
        return {prefix}
    return set().union(*(keys(value, f"{prefix}.{key}" if prefix else key) for key, value in tree.items()))


class TranslationTests(unittest.TestCase):
    def test_translations_match_strings(self):
        expected = keys(json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8")))
        files = sorted((COMPONENT / "translations").glob("*.json"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(language=path.stem):
                self.assertEqual(keys(json.loads(path.read_text(encoding="utf-8"))), expected)

    def test_placeholders_are_kept(self):
        strings = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))["entity"]
        for path in sorted((COMPONENT / "translations").glob("*.json")):
            translated = json.loads(path.read_text(encoding="utf-8"))["entity"]
            for platform, entities in strings.items():
                for key, value in entities.items():
                    with self.subTest(language=path.stem, entity=key):
                        self.assertEqual("{number}" in value["name"], "{number}" in translated[platform][key]["name"])


if __name__ == "__main__":
    unittest.main()
