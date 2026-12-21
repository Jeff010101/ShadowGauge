"""Check that local Markdown links in the top-level guides and docs resolve."""

import re
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]

LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)[ \t]*$")
SCHEME = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")


def guide_files():
    names = ["README.md", "CONTRIBUTING.md", "SECURITY.md"]
    files = [ROOT / n for n in names if (ROOT / n).is_file()]
    return files + sorted((ROOT / "docs").glob("*.md"))


def prose_lines(path):
    """Yield lines outside fenced code blocks."""
    fence = None
    for line in path.read_text(encoding="utf-8").splitlines():
        marker = line.lstrip()[:3]
        if marker in ("```", "~~~"):
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
            continue
        if fence is None:
            yield line


def anchors(path):
    """Return GitHub-style heading slugs for a Markdown file."""
    seen = {}
    slugs = set()
    for line in prose_lines(path):
        match = HEADING.match(line)
        if not match:
            continue
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", match.group(1))
        slug = re.sub(r"[^\w\- ]", "", text.lower()).strip().replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        slugs.add(slug if count == 0 else f"{slug}-{count}")
    return slugs


def local_links(path):
    for line in prose_lines(path):
        line = re.sub(r"`[^`]*`", "", line)
        for target in LINK.findall(line):
            if not SCHEME.match(target):
                yield target


class GuideLinkTests(unittest.TestCase):
    def test_local_links_and_anchors_resolve(self):
        files = guide_files()
        self.assertTrue(files)
        cache = {}
        for path in files:
            for target in local_links(path):
                with self.subTest(file=path.relative_to(ROOT).as_posix(), link=target):
                    raw, _, fragment = target.partition("#")
                    dest = (path.parent / unquote(raw)).resolve() if raw else path
                    self.assertTrue(dest.exists(), f"missing target {dest}")
                    if fragment and dest.is_file() and dest.suffix.lower() == ".md":
                        if dest not in cache:
                            cache[dest] = anchors(dest)
                        self.assertIn(unquote(fragment).lower(), cache[dest])


if __name__ == "__main__":
    unittest.main()
