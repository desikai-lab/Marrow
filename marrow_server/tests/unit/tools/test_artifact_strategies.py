import unittest

from models import ReadRequest


class TestReadRequestModeDefault(unittest.TestCase):
    def test_readRequest_modeOmitted_defaultsToPaged(self):
        req = ReadRequest(path="spec.md")
        self.assertEqual(req.mode, "paged")

    def test_readRequest_modePaged_isAcceptedLiteral(self):
        req = ReadRequest(path="spec.md", mode="paged")
        self.assertEqual(req.mode, "paged")

    def test_readArtifactLogic_defaultMode_isPaged(self):
        import inspect

        from tools.artifacts import read_artifact_logic

        sig = inspect.signature(read_artifact_logic)
        self.assertEqual(sig.parameters["mode"].default, "paged")


class TestFullReadStrategyStrict(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile

        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "big.md")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("x" * 12000)

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_FullReadStrategy_ContentExceedsDefaultMaxChars_ReturnsCompleteContent(self):
        from tools.utils.artifact_strategies import FullReadStrategy

        result = FullReadStrategy().read(self.path)
        self.assertEqual(len(result), 12000)
        self.assertNotIn("truncated", result)

    def test_FullReadStrategy_SkipCharsAndDirectionProvided_AreIgnored(self):
        from tools.utils.artifact_strategies import FullReadStrategy

        result = FullReadStrategy().read(self.path, skip_chars=500, direction="end")
        self.assertEqual(len(result), 12000)
        self.assertTrue(result.startswith("x"))


class TestPagedReadStrategy(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile

        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "big.md")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("\n".join(f"line{i}" for i in range(2000)))  # well over 10000 chars

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_PagedReadStrategy_ContentExceedsMaxChars_TruncatesWithMarker(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.path)
        self.assertIn("[Text truncated: limit 10000 characters exceeded]", result)

    def test_PagedReadStrategy_DirectionEnd_ReturnsLastMaxCharsWindow(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.path, max_chars=50, direction="end")
        with open(self.path, encoding="utf-8") as f:
            full_text = f.read()
        lines = result.splitlines()
        self.assertEqual(lines[-1], "[EOF]")
        content_lines = [
            ln
            for ln in lines
            if ln and not ln.startswith("[Text truncated:") and ln != "[EOF]"
        ]
        self.assertTrue(content_lines)
        self.assertIn(content_lines[-1], full_text)


class TestPagedReadStrategyEof(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile

        self.tmp = tempfile.mkdtemp()
        self.small_path = self._write("small.md", "abcdefghij")  # N = 11
        self.empty_path = self._write("empty.md", "")  # N = 0
        self.long_path = self._write("long.md", "x" * 100)  # N = 101
        self.exact_path = self._write("exact.md", "x" * 50)  # N = 51
        self.over_path = self._write("over.md", "x" * 51)  # N = 52
        self.lines_path = self._write("lines.md", "abc\ndef")  # N = 14 with line numbers
        self.multibyte_path = self._write("multi.md", "ééé")  # N = 4 rendered chars

    def _write(self, name, content):
        import os

        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_PagedReadStrategy_SkipCharsBeyondEof_ReturnsEofWithTotal(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.small_path, skip_chars=50)
        self.assertEqual(
            result,
            "[Text truncated: 11 characters skipped at the beginning]\n[EOF]",
        )

    def test_PagedReadStrategy_SkipCharsEqualsTotal_ReturnsEofWithTotal(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.small_path, skip_chars=11)
        self.assertEqual(
            result,
            "[Text truncated: 11 characters skipped at the beginning]\n[EOF]",
        )

    def test_PagedReadStrategy_SkipCharsInsideReachingEnd_AppendsEof(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.small_path, skip_chars=5)
        self.assertEqual(
            result,
            "[Text truncated: 5 characters skipped at the beginning]\nfghij\n[EOF]",
        )

    def test_PagedReadStrategy_SkipCharsZeroWholeFile_AppendsEof(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.small_path)
        self.assertEqual(result, "abcdefghij\n[EOF]")

    def test_PagedReadStrategy_EmptyFile_ReturnsEof(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.empty_path)
        self.assertEqual(result, "[EOF]")

    def test_PagedReadStrategy_DirectionEndFileSmallerThanMax_AppendsEof(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.small_path, max_chars=100, direction="end")
        self.assertEqual(result, "abcdefghij\n[EOF]")

    def test_PagedReadStrategy_SkipCharsInsideNotReachingEnd_NoEofMarker(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.long_path, max_chars=50)
        self.assertEqual(
            result,
            "x" * 50 + "\n[Text truncated: limit 50 characters exceeded]",
        )
        self.assertNotIn("[EOF]", result)

    def test_PagedReadStrategy_RemainingExactlyMaxChars_AppendsEofNoLimitBanner(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.exact_path, max_chars=50)
        self.assertEqual(result, "x" * 50 + "\n[EOF]")
        self.assertNotIn("limit 50", result)

    def test_PagedReadStrategy_RemainingMaxCharsPlusOne_ShowsLimitBanner(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.over_path, max_chars=50)
        self.assertIn("[Text truncated: limit 50 characters exceeded]", result)
        self.assertNotIn("[EOF]", result)

    def test_PagedReadStrategy_LineNumbers_SkipBeyondEof_ReportsRenderedTotal(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.lines_path, skip_chars=999, line_numbers=True)
        self.assertEqual(
            result,
            "[Text truncated: 14 characters skipped at the beginning]\n[EOF]",
        )

    def test_PagedReadStrategy_MultibyteFile_SkipBeyondEof_ReportsRenderedCharTotal(self):
        from tools.utils.artifact_strategies import PagedReadStrategy

        result = PagedReadStrategy().read(self.multibyte_path, skip_chars=999)
        self.assertEqual(
            result,
            "[Text truncated: 4 characters skipped at the beginning]\n[EOF]",
        )

    def test_FullReadStrategy_SkipCharsProvided_NoEofMarker(self):
        from tools.utils.artifact_strategies import FullReadStrategy

        result = FullReadStrategy().read(self.small_path, skip_chars=5, direction="end")
        self.assertEqual(result, "abcdefghij")
        self.assertNotIn("[EOF]", result)

    def test_SectionReadStrategy_SkipBeyondEnd_Unchanged(self):
        from tools.utils.artifact_strategies import SectionReadStrategy

        path = self._write(
            "section.md", "# Title\n\n## Target\nbody text\n\n## Next\nother"
        )
        result = SectionReadStrategy().read(path, section_name="Target", skip_chars=999)
        self.assertEqual(
            result,
            "[Text truncated: 999 characters skipped at the beginning]\n",
        )
        self.assertNotIn("[EOF]", result)

    def test_LinesReadStrategy_SkipBeyondEnd_Unchanged(self):
        from tools.utils.artifact_strategies import LinesReadStrategy

        result = LinesReadStrategy().read(
            self.lines_path, start_line=1, end_line=2, skip_chars=999
        )
        self.assertEqual(
            result,
            "[Text truncated: 999 characters skipped at the beginning]\n",
        )
        self.assertNotIn("[EOF]", result)


class TestArtifactStrategyFactoryPaged(unittest.TestCase):
    def test_ArtifactStrategyFactory_PagedMode_ReturnsPagedReadStrategy(self):
        from tools.utils.artifact_strategies import ArtifactStrategyFactory, PagedReadStrategy

        strategy = ArtifactStrategyFactory.get_read_strategy("paged")
        self.assertIsInstance(strategy, PagedReadStrategy)


class TestSectionReadStrategyFull(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile

        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "doc.md")
        section_body = "\n".join(f"detail line {i}" for i in range(600))  # > 10000 chars
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(f"# Intro\nshort\n\n## Target\n{section_body}\n\n## Next\nother\n")

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_SectionReadStrategy_SectionExceedsDefaultMaxChars_ReturnsCompleteSection(self):
        from tools.utils.artifact_strategies import SectionReadStrategy

        result = SectionReadStrategy().read(self.path, section_name="Target")
        self.assertIn("detail line 599", result)
        self.assertNotIn("truncated", result)


class TestLinesReadStrategyFull(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile

        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "doc.md")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("\n".join(f"line {i}" for i in range(1, 1501)))  # 1500 lines, > 10000 chars

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_LinesReadStrategy_RangeExceedsDefaultMaxChars_ReturnsCompleteRange(self):
        from tools.utils.artifact_strategies import LinesReadStrategy

        result = LinesReadStrategy().read(self.path, start_line=1, end_line=1500)
        self.assertIn("line 1500", result)
        self.assertNotIn("truncated", result)


class TestGetSessionContextRegression(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        from unittest.mock import patch

        self.tmp = tempfile.mkdtemp()
        self.project_dir = os.path.join(self.tmp, "TestProject", "artifacts")
        os.makedirs(self.project_dir)
        self.patchers = [
            patch("config.PROJECTS_ROOT", self.tmp),
        ]
        for p in self.patchers:
            p.start()
        with open(os.path.join(self.project_dir, "session.md"), "w", encoding="utf-8") as f:
            f.write("# Session State\n" + ("padding line\n" * 900))  # > 10000 chars

    def tearDown(self):
        import shutil

        for p in self.patchers:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_GetSessionContext_SessionMdExceedsDefaultMaxChars_NotTruncated(self):
        from tools.artifacts import read_artifact_logic

        result = read_artifact_logic("TestProject", "session.md", mode="full")
        self.assertNotIn("truncated", result)
        self.assertIn("padding line", result.splitlines()[-1])
