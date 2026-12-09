"""bilinote 的单元测试：python -m unittest discover -s tests -v"""

from __future__ import annotations

import unittest

import bilinote as bn

SRT = """\ufeff1\r
00:00:01,000 --> 00:00:03,500\r
第一句话，关于<font color="#fff">关键词</font>。\r
\r
2\r
00:00:03,500 --> 00:00:05,000\r
{\\an8}第二句话。\r
"""


class TestParseSrt(unittest.TestCase):
    def test_parses_timestamps_and_text(self) -> None:
        segs = bn.parse_srt(SRT)
        self.assertEqual(len(segs), 2)
        self.assertAlmostEqual(segs[0].start, 1.0)
        self.assertAlmostEqual(segs[0].end, 3.5)
        self.assertIn("关键词", segs[0].text)

    def test_strips_tags(self) -> None:
        segs = bn.parse_srt(SRT)
        self.assertNotIn("<font", segs[0].text)
        self.assertNotIn("\\an8", segs[1].text)

    def test_empty_input(self) -> None:
        self.assertEqual(bn.parse_srt(""), [])

    def test_ignores_garbage_blocks(self) -> None:
        self.assertEqual(len(bn.parse_srt("随便写点什么\n\n00:00:00,000 --> 00:00:01,000\n好的")), 1)


class TestParseBiliJson(unittest.TestCase):
    def test_body_items(self) -> None:
        payload = '{"body": [{"from": 1.5, "to": 2.5, "content": "你好"}, {"from": 0.5, "to": 1.0, "content": "开头"}]}'
        segs = bn.parse_bili_json(payload)
        self.assertEqual([s.text for s in segs], ["开头", "你好"])
        self.assertAlmostEqual(segs[0].start, 0.5)

    def test_skips_blank_content(self) -> None:
        payload = '{"body": [{"from": 0, "to": 1, "content": "   "}, {"from": 1, "to": 2, "content": "有效"}]}'
        self.assertEqual([s.text for s in bn.parse_bili_json(payload)], ["有效"])


class TestMergeParagraphs(unittest.TestCase):
    def test_breaks_on_long_gap(self) -> None:
        segs = [bn.Segment(0, 1, "A"), bn.Segment(1, 2, "B"), bn.Segment(10, 11, "C")]
        paras = bn.merge_paragraphs(segs, gap=1.6)
        self.assertEqual(len(paras), 2)

    def test_breaks_on_sentence_end(self) -> None:
        segs = [bn.Segment(0, 1, "第一句。"), bn.Segment(1, 2, "第二句")]
        self.assertEqual(len(bn.merge_paragraphs(segs)), 2)

    def test_merges_continuous_fragment(self) -> None:
        segs = [bn.Segment(0, 1, "因为"), bn.Segment(1, 2, "所以")]
        paras = bn.merge_paragraphs(segs)
        self.assertEqual(len(paras), 1)
        self.assertEqual(bn._join(paras[0]), "因为所以")


class TestTerms(unittest.TestCase):
    TEXT = (
        "费曼学习法强调输出。费曼学习法的核心是讲给别人听，讲不出来就是卡点。"
        "卡点会暴露理解的缺失，暴露之后再去补课。"
    )

    def test_long_terms_survive(self) -> None:
        terms = [t for t, _ in bn.extract_terms(self.TEXT)]
        self.assertIn("费曼学习法", terms)

    def test_no_function_word_fragments(self) -> None:
        terms = [t for t, _ in bn.extract_terms(self.TEXT)]
        for junk in ("的地", "悉感", "讲得", "出来"):
            self.assertNotIn(junk, terms)

    def test_single_occurrence_dropped(self) -> None:
        terms = [t for t, _ in bn.extract_terms("卡点卡点 独特词", min_count=2)]
        self.assertNotIn("独特", terms)


class TestMisc(unittest.TestCase):
    def test_parse_bvid_from_url(self) -> None:
        self.assertEqual(bn.parse_bvid("https://www.bilibili.com/video/BV1uPCvzzEGC?t=12&spm=x"), "BV1uPCvzzEGC")

    def test_parse_bvid_bare(self) -> None:
        self.assertEqual(bn.parse_bvid("BV1uPCvzzEGC"), "BV1uPCvzzEGC")

    def test_parse_bvid_invalid(self) -> None:
        self.assertEqual(bn.parse_bvid("https://example.com/av123"), "")

    def test_fmt_time(self) -> None:
        self.assertEqual(bn.fmt_time(0), "00:00")
        self.assertEqual(bn.fmt_time(95), "01:35")

    def test_key_points_keep_original_order(self) -> None:
        terms = {"卡点": 3}
        points = bn.pick_key_points("卡点很重要。这句话没有关键词。卡点要反复讲。", terms, k=2)
        self.assertEqual(points[0], "卡点很重要。")
        self.assertEqual(points[1], "卡点要反复讲。")


class TestRender(unittest.TestCase):
    def test_render_has_meta_and_sections(self) -> None:
        segs = bn.parse_srt(SRT.replace("00:00:01,000", "00:00:01,000"))
        note = bn.build(bn.Video(bvid="BV1uPCvzzEGC", title="测试视频", owner="某人"), segs)
        self.assertIn("# 测试视频", note)
        self.assertIn("UP主：某人", note)
        self.assertIn("笔记大纲", note)
        self.assertIn("https://www.bilibili.com/video/BV1uPCvzzEGC?t=", note)

    def test_render_without_subtitles(self) -> None:
        note = bn.build(bn.Video(title="空"), [])
        self.assertIn("没有拿到字幕", note)


class TestDemoFixture(unittest.TestCase):
    def test_demo_produces_sections(self) -> None:
        segs = bn.demo_segments()
        self.assertGreater(len(segs), 10)
        note = bn.build(bn.Video(title="演示"), segs)
        self.assertGreaterEqual(note.count("###"), 3)


if __name__ == "__main__":
    unittest.main()
