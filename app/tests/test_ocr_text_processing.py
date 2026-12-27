import unittest
import math
import random
from copy import deepcopy
from unittest.mock import patch

from ocr_text_processing import (
    normalize_ocr_text,
    is_valid_content,
    merge_horizontal_lines
)
from ocr_quality import (
    score_ocr_items,
    filter_repeated_diamond_texture_items,
    deduplicate_contained_overlapping_ocr_items,
)
from ocr_quality import _group_horizontal_lines
import ocr_quality


def _reference_group_horizontal_lines(items):
    """Pre-optimization implementation used for differential checks."""
    lines = []
    for item in sorted(items, key=lambda value: (value["y"], value["x"])):
        matching_lines = [
            line
            for line in lines
            if all(_same_horizontal_line_reference(member, item) for member in line["items"])
        ]
        if not matching_lines:
            lines.append({"anchor": item, "items": [item]})
            continue
        line = min(
            matching_lines,
            key=lambda value: abs(
                (float(value["anchor"]["y"]) + float(value["anchor"]["h"]) / 2.0)
                - (float(item["y"]) + float(item["h"]) / 2.0)
            ),
        )
        line["items"].append(item)
        if float(item["h"]) > float(line["anchor"]["h"]):
            line["anchor"] = item
    return [line["items"] for line in lines]


def _same_horizontal_line_reference(anchor, candidate):
    anchor_height = float(anchor["h"])
    candidate_height = float(candidate["h"])
    anchor_center = float(anchor["y"]) + anchor_height / 2.0
    candidate_center = float(candidate["y"]) + candidate_height / 2.0
    center_delta = abs(anchor_center - candidate_center)
    min_height = min(anchor_height, candidate_height)
    first_top = float(anchor["y"])
    first_bottom = first_top + anchor_height
    second_top = float(candidate["y"])
    second_bottom = second_top + candidate_height
    overlap = max(0.0, min(first_bottom, second_bottom) - max(first_top, second_top))
    overlap_ratio = overlap / max(1.0, min(anchor_height, candidate_height))
    return center_delta < min_height * 0.5 or overlap_ratio >= 0.8


def _group_ids(groups):
    return [[item["test_id"] for item in group] for group in groups]

class TestOCRTextProcessing(unittest.TestCase):
    def test_horizontal_grouping_matches_reference_for_seeded_layouts(self):
        rng = random.Random(0xC10D)
        texts = ["Hello", "World", "你好", "中文", "こんにちは", "かな", "한글"]
        for case in range(180):
            items = []
            mode = case % 6
            for index in range(rng.randint(1, 90)):
                if mode == 0:  # Many fragments on a few rows.
                    row = rng.randrange(8)
                    y = row * 40 + rng.choice((0, 0.25, 1.5, 6.0))
                    height = rng.choice((8, 12, 20, 24, 32))
                elif mode == 1:  # Separated rows.
                    y = index * 40 + rng.choice((0, 0.25, 1.5))
                    height = rng.choice((6, 10, 20))
                elif mode == 2:  # Touching and overlapping vertical spans.
                    y = rng.randrange(20) * 5
                    height = rng.choice((5, 10, 15, 20))
                elif mode == 3:  # Interleaved large and small boxes.
                    y = rng.randrange(15) * 9 + rng.choice((0.0, 0.125, 0.5))
                    height = rng.choice((2.5, 5.0, 9.0, 18.0, 36.0))
                elif mode == 4:  # Dense fractional coordinates.
                    y = rng.randrange(12) + rng.randrange(8) / 8
                    height = rng.choice((1.25, 2.5, 4.0, 7.75))
                else:  # Mixed language content; grouping must remain geometry-only.
                    y = rng.randrange(10) * 13 + rng.choice((0, 0.5, 2))
                    height = rng.choice((7, 13, 26))
                items.append({
                    "test_id": (case, index),
                    "text": rng.choice(texts),
                    "x": rng.randrange(1000) + rng.choice((0.0, 0.25, 0.5)),
                    "y": y,
                    "h": height,
                    "w": rng.randrange(1, 80),
                })
            rng.shuffle(items)
            self.assertEqual(
                _group_ids(_group_horizontal_lines(items)),
                _group_ids(_reference_group_horizontal_lines(items)),
                msg=f"differential mismatch in seeded case {case}",
            )

    def test_horizontal_grouping_large_separated_layout_keeps_singletons_ordered(self):
        items = [
            {"test_id": index, "text": "fragment", "x": 0, "y": index * 20, "h": 10, "w": 5}
            for index in range(2048)
        ]
        groups = _group_horizontal_lines(items)
        self.assertEqual(_group_ids(groups), [[index] for index in range(2048)])

    def test_horizontal_grouping_generator_matches_reference(self):
        items = [
            {"test_id": 0, "text": "A", "x": 0, "y": 0, "h": 2, "w": 1},
            {"test_id": 1, "text": "B", "x": 1, "y": 1, "h": 2, "w": 1},
            {"test_id": 2, "text": "C", "x": 2, "y": 1, "h": 1, "w": 1},
        ]
        self.assertEqual(
            _group_ids(_group_horizontal_lines(iter(items))),
            _group_ids(_reference_group_horizontal_lines(iter(items))),
        )

    def test_horizontal_grouping_preserves_equal_distance_ties_at_extreme_heights(self):
        for scale in (1.0, 1e150):
            items = [
                {"test_id": 0, "text": "A", "x": 0, "y": 0.0, "h": 2.0 * scale, "w": 1},
                {"test_id": 1, "text": "B", "x": 1, "y": 1.0 * scale, "h": 2.0 * scale, "w": 1},
                {"test_id": 2, "text": "C", "x": 2, "y": 1.0 * scale, "h": 1.0 * scale, "w": 1},
            ]
            groups = _group_horizontal_lines(items)
            self.assertEqual(_group_ids(groups), [[0, 2], [1]])
            self.assertEqual(
                _group_ids(groups),
                _group_ids(_reference_group_horizontal_lines(items)),
            )

    def test_horizontal_grouping_unusual_bboxes_match_reference_fallback(self):
        unusual_layouts = [
            [
                {"test_id": 0, "text": "a", "x": 0.0, "y": 0.0, "h": 0.0, "w": 1},
                {"test_id": 1, "text": "b", "x": 2.0, "y": 0.0, "h": -1.0, "w": 1},
                {"test_id": 2, "text": "c", "x": 3.0, "y": 1.0, "h": 2.0, "w": 1},
            ],
            [
                {"test_id": 0, "text": "a", "x": 0.0, "y": 0.0, "h": math.nan, "w": 1},
                {"test_id": 1, "text": "b", "x": 2.0, "y": 2.0, "h": 1.0, "w": 1},
            ],
            [
                {"test_id": 0, "text": "a", "x": 0.0, "y": 0.0, "h": math.inf, "w": 1},
                {"test_id": 1, "text": "b", "x": 2.0, "y": 20.0, "h": 1.0, "w": 1},
            ],
            [
                {"test_id": 0, "text": "a", "x": 0.0, "y": 1e16, "h": 1.0, "w": 1},
                {"test_id": 1, "text": "b", "x": 2.0, "y": 1e16 + 2.0, "h": 1.0, "w": 1},
            ],
        ]
        for items in unusual_layouts:
            self.assertEqual(
                _group_ids(_group_horizontal_lines(items)),
                _group_ids(_reference_group_horizontal_lines(items)),
            )

    def test_horizontal_grouping_keeps_legacy_bbox_exceptions(self):
        malformed_layouts = [
            [
                {"test_id": 0, "text": "a", "x": 0, "y": 0, "h": 10},
                {"test_id": 1, "text": "b", "x": 1, "y": 0},
            ],
            [
                {"test_id": 0, "text": "a", "x": 0, "y": 0, "h": "bad"},
                {"test_id": 1, "text": "b", "x": 1, "y": 0, "h": 10},
            ],
        ]
        for items in malformed_layouts:
            with self.assertRaises((KeyError, TypeError, ValueError)) as optimized_error:
                _group_horizontal_lines(items)
            with self.assertRaises(type(optimized_error.exception)):
                _reference_group_horizontal_lines(items)

    def test_mixed_vertical_horizontal_merge_matches_reference_grouping(self):
        items = [
            {"text": "縦書き一", "x": 300, "y": 0, "w": 16, "h": 80},
            {"text": "縦書き二", "x": 280, "y": 0, "w": 16, "h": 80},
            {"text": "Hello", "x": 100, "y": 4, "w": 40, "h": 14},
            {"text": "World", "x": 142, "y": 4.5, "w": 40, "h": 14},
            {"text": "Next", "x": 100, "y": 40, "w": 32, "h": 14},
        ]
        optimized = merge_horizontal_lines(items)
        with patch.object(ocr_quality, "_group_horizontal_lines", _reference_group_horizontal_lines):
            reference = merge_horizontal_lines(items)
        self.assertEqual(optimized, reference)

    def test_staggered_neighbor_bubble_columns_with_no_vertical_overlap_stay_separate(self):
        # Windows OCR coordinates from two adjacent bubbles. The short gutter
        # between them does not mean that their dialogue belongs together.
        items = [
            {"text": "右側甲乙丙", "x": 89, "y": 19, "w": 20, "h": 113},
            {"text": "右側甲乙丙丁", "x": 68, "y": 17, "w": 18, "h": 114},
            {"text": "右側甲乙", "x": 47, "y": 17, "w": 18, "h": 92},
            {"text": "左側甲乙", "x": 23, "y": 111, "w": 18, "h": 75},
        ]
        _, output = score_ocr_items(items, allow_relaxed=True)
        self.assertEqual(
            [item["text"] for item in output],
            ["右側甲乙丙右側甲乙丙丁右側甲乙", "左側甲乙"],
        )

    def test_rescoring_keeps_premerged_bubble_and_staggered_neighbor_separate(self):
        items = [
            {"text": "右側甲乙丙右側甲乙丙丁右側甲乙", "x": 512, "y": 142, "w": 61, "h": 144},
            {"text": "左側甲乙", "x": 488, "y": 236, "w": 17, "h": 74},
        ]
        _, output = score_ocr_items(items, allow_relaxed=True)
        self.assertEqual(len(output), 2)
        self.assertCountEqual([item["text"] for item in output], [item["text"] for item in items])

    def test_mixed_orientation_keeps_stacked_horizontal_fragments_top_to_bottom(self):
        # 005: two fragments can fall in the same coarse reading-order bucket.
        # A one-pixel x difference must not invert their vertical order.
        items = [
            {"text": "縦書きの文字", "x": 980, "y": 1068, "w": 18, "h": 120},
            {"text": "ラでが", "x": 849, "y": 1068, "w": 139, "h": 36},
            {"text": "イた", "x": 848, "y": 1108, "w": 85, "h": 36},
        ]
        _, output = score_ocr_items(items, allow_relaxed=True)
        self.assertEqual([item["text"] for item in output], ["縦書きの文字", "ラでが", "イた"])
    
    def test_normalize_ocr_text(self):
        """測試 normalize_ocr_text: 移除 CJK 中間空白與標點前空白"""
        self.assertEqual(normalize_ocr_text("測 試"), "測試")
        self.assertEqual(normalize_ocr_text("天 氣 真 好"), "天氣真好")
        self.assertEqual(normalize_ocr_text("測試 ，"), "測試，")
        self.assertEqual(normalize_ocr_text("你好 ！"), "你好！")
        self.assertEqual(normalize_ocr_text("「 測試"), "「測試")
        self.assertEqual(normalize_ocr_text("（ 括號"), "（括號")

    def test_is_valid_content(self):
        """測試 is_valid_content: 拒絕無效內容，接受單一 CJK 與數字"""
        # 拒絕空白
        self.assertFalse(is_valid_content(""))
        self.assertFalse(is_valid_content("   "))
        
        # 拒絕純符號
        self.assertFalse(is_valid_content("-=_"))
        self.assertFalse(is_valid_content("..."))
        
        # 拒絕特定無意義英文字母組合
        self.assertFalse(is_valid_content("ii"))
        self.assertFalse(is_valid_content("ll"))
        self.assertFalse(is_valid_content("rr"))
        
        # 接受單一 CJK
        self.assertTrue(is_valid_content("我"))
        self.assertTrue(is_valid_content("好"))
        
        # 接受數字
        self.assertTrue(is_valid_content("123"))
        self.assertTrue(is_valid_content("4"))

    def test_merge_horizontal_lines(self):
        """測試 merge_horizontal_lines: 相同水平線合併，處理 CJK 與英文的空白拼接，並回傳正確 bbox"""
        items = [
            {'text': 'Hello', 'x': 10, 'y': 10, 'w': 40, 'h': 20},
            {'text': 'World', 'x': 55, 'y': 11, 'w': 40, 'h': 20},
            {'text': '中', 'x': 100, 'y': 10, 'w': 20, 'h': 20},
            {'text': '文', 'x': 122, 'y': 10, 'w': 20, 'h': 20},
        ]
        merged = merge_horizontal_lines(items)
        
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]['text'], 'Hello World中文')
        
        # 預期的 bbox:
        # min x = 10
        # min y = 10
        # max x = 122 + 20 = 142
        # max y = max(10+20, 11+20) = 31
        # w = 142 - 10 = 132
        # h = 31 - 10 = 21
        self.assertEqual(merged[0]['x'], 10)
        self.assertEqual(merged[0]['y'], 10)
        self.assertEqual(merged[0]['w'], 132)
        self.assertEqual(merged[0]['h'], 21)

    def test_merge_horizontal_lines_no_mutation(self):
        """測試 merge_horizontal_lines: 不應該原地改動呼叫端傳入的 items (純函式無副作用)"""
        items = [
            {'text': 'B', 'x': 50, 'y': 10, 'w': 20, 'h': 20},
            {'text': 'A', 'x': 10, 'y': 10, 'w': 20, 'h': 20},
        ]
        original_items = deepcopy(items)
        merge_horizontal_lines(items)
        
        # 確認傳入的 items 完全沒被改變 (順序跟內容都不該動)
        self.assertEqual(items, original_items)

    def test_normalize_ocr_text_collapses_horizontal_space_and_cjk_punctuation(self):
        self.assertEqual(normalize_ocr_text("  「  測 試  !  」  "), "「測試!」")
        self.assertEqual(normalize_ocr_text("Hello   World\nSecond\tline"), "Hello World\nSecond line")

    def test_merge_horizontal_lines_keeps_small_punctuation_with_large_text(self):
        items = [
            {"text": "測試", "x": 0, "y": 0, "w": 48, "h": 30, "confidence": 0.9},
            {"text": "！", "x": 50, "y": 15, "w": 8, "h": 10, "confidence": 0.6},
        ]

        merged = merge_horizontal_lines(items)

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["text"], "測試！")
        self.assertEqual((merged[0]["x"], merged[0]["y"], merged[0]["w"], merged[0]["h"]), (0, 0, 58, 30))

    def test_merge_horizontal_lines_does_not_chain_across_rows(self):
        items = [
            {"text": "第一", "x": 0, "y": 0, "w": 35, "h": 20},
            {"text": "行", "x": 38, "y": 9, "w": 18, "h": 20},
            {"text": "第二行", "x": 0, "y": 18, "w": 56, "h": 20},
        ]

        merged = merge_horizontal_lines(items)

        self.assertEqual([item["text"] for item in merged], ["第一行", "第二行"])

    def test_merge_horizontal_lines_preserves_weighted_confidence(self):
        items = [
            {"text": "AB", "x": 0, "y": 0, "w": 20, "h": 20, "confidence": 0.9},
            {"text": "CDEF", "x": 22, "y": 0, "w": 40, "h": 20, "confidence": 50},
        ]

        merged = merge_horizontal_lines(items)

        self.assertEqual(len(merged), 1)
        self.assertAlmostEqual(merged[0]["confidence"], (0.9 * 2 + 0.5 * 4) / 6)
    def test_merge_horizontal_lines_rejects_tall_bridge_between_rows(self):
        items = [
            {"text": "上", "x": 0, "y": 0, "w": 10, "h": 10},
            {"text": "高框", "x": 12, "y": 0, "w": 20, "h": 40},
            {"text": "下", "x": 34, "y": 30, "w": 10, "h": 10},
        ]

        merged = merge_horizontal_lines(items)

        self.assertEqual([item["text"] for item in merged], ["上高框", "下"])

    def test_merge_horizontal_lines_ignores_empty_token_confidence(self):
        items = [
            {"text": "", "x": 0, "y": 0, "w": 1, "h": 20, "confidence": 1.0},
            {"text": "AB", "x": 2, "y": 0, "w": 20, "h": 20, "confidence": 0.5},
        ]

        merged = merge_horizontal_lines(items)

        self.assertEqual(merged[0]["text"], "AB")
        self.assertAlmostEqual(merged[0]["confidence"], 0.5)

    def test_score_ocr_items_groups_real_vertical_manga_bubbles_and_keeps_noise(self):
        # Exact text and bboxes returned by WindowsOCRBackend for
        # example/2026-10-30 00 13 08.png. The private image stays out of fixtures.
        items = [
            {"text": "宝 物 庫 は こ の 先 の", "x": 437, "y": 57, "w": 17, "h": 146},
            {"text": "建 造 物 に 必 ず あ る", "x": 411, "y": 56, "w": 18, "h": 148},
            {"text": "さ あ 真 実 を 言 わ な け れ ば い / 一", "x": 208, "y": 63, "w": 19, "h": 234},
            {"text": "仲 間 と 同 じ 道 を 辿 る ぞ 。", "x": 183, "y": 63, "w": 19, "h": 192},
            {"text": "早 く し ろ 。", "x": 158, "y": 63, "w": 18, "h": 81},
            {"text": "2", "x": 76, "y": 116, "w": 21, "h": 12},
            {"text": "ほ : ・ 本 当 ナ ン ダ :", "x": 65, "y": 296, "w": 18, "h": 144},
            {"text": "建 物 の 中 に は", "x": 39, "y": 294, "w": 18, "h": 110},
            {"text": "宝 の 山 が あ っ て : ・", "x": 13, "y": 295, "w": 19, "h": 146},
            {"text": "あ の 悪 魔 が", "x": 443, "y": 303, "w": 18, "h": 90},
            {"text": "嘘 を 言 っ て い る と は", "x": 418, "y": 302, "w": 17, "h": 165},
            {"text": "思 え ね え か ら な", "x": 392, "y": 303, "w": 17, "h": 128},
        ]
        original = deepcopy(items)

        _, scored = score_ocr_items(items, allow_relaxed=True)

        self.assertCountEqual(
            [item["text"] for item in scored],
            [
                "宝物庫はこの先の建造物に必ずある",
                "さあ真実を言わなければい / 一仲間と同じ道を辿るぞ。早くしろ。",
                "2",
                "あの悪魔が嘘を言っているとは思えねえからな",
                "ほ:・本当ナンダ:建物の中には宝の山があって:・",
            ],
        )
        self.assertEqual(items, original)
        self.assertCountEqual(
            [(item["x"], item["y"], item["w"], item["h"]) for item in scored],
            [(411.0, 56.0, 43.0, 148.0), (158.0, 63.0, 69.0, 234.0),
             (76, 116, 21, 12), (392.0, 302.0, 69.0, 165.0),
             (13.0, 294.0, 70.0, 147.0)],
        )
        self.assertTrue(all(item["confidence"] is None for item in scored))

        # The worker scores region results again. Already-combined paragraphs
        # must remain atomic despite their wider bounding boxes.
        _, rescored = score_ocr_items(scored, allow_relaxed=True)
        self.assertEqual(rescored, scored)

    def test_final_filter_drops_only_large_square_runs_of_repeated_diamonds(self):
        real_texture_noise = {
            "text": " ".join(["◆"] * 28),
            "x": 207,
            "y": 710,
            "w": 74,
            "h": 71,
        }
        punctuation_and_text = [
            {"text": "◆ ◆ ◆ ◆: ・", "x": 334, "y": 828, "w": 26, "h": 5},
            {"text": "◆ ◆ ◆ ◆", "x": 328, "y": 834, "w": 22, "h": 5},
            {"text": "！！！！！", "x": 20, "y": 20, "w": 70, "h": 20},
            {"text": "重要な◆◆◆◆◆◆◆◆◆◆◆◆◆◆◆◆。", "x": 20, "y": 50, "w": 80, "h": 80},
        ]

        score, scored = score_ocr_items(
            [real_texture_noise, *punctuation_and_text], allow_relaxed=True
        )
        final_items = filter_repeated_diamond_texture_items(scored)

        self.assertGreater(score, 0)
        self.assertIn(real_texture_noise["text"], [item["text"] for item in scored])
        self.assertNotIn(real_texture_noise["text"], [item["text"] for item in final_items])
        self.assertCountEqual(
            [item["text"] for item in final_items],
            [item["text"] for item in punctuation_and_text],
        )

    def test_repeated_diamonds_need_geometry_evidence_before_filtering(self):
        text = " ".join(["◆"] * 28)
        item = {"text": text, "x": 0, "y": 0, "w": 100, "h": 12}
        _, scored = score_ocr_items([item], allow_relaxed=True)

        self.assertEqual(len(scored), 1)
        self.assertEqual(scored[0]["text"], text)
        self.assertFalse(ocr_quality._is_repeated_diamond_texture({"text": text}))
        self.assertEqual(filter_repeated_diamond_texture_items(scored), scored)
        short_run = {"text": " ".join(["◆"] * 23), "x": 0, "y": 0, "w": 74, "h": 71}
        self.assertFalse(ocr_quality._is_repeated_diamond_texture(short_run))

    def test_deduplicates_contained_overlapping_fragment_when_cjk_characters_are_covered(self):
        full = {
            "text": "一如果有一帶一著大行李箱的孩子拜託你 ·",
            "x": 533, "y": 396, "w": 65, "h": 148,
        }
        duplicate_fragment = {"text": ", 子著如", "x": 525, "y": 413, "w": 70, "h": 17}

        result = deduplicate_contained_overlapping_ocr_items([full, duplicate_fragment])

        self.assertEqual(result, [full])

    def test_contained_overlap_keeps_distinct_text_and_overlapping_annotations(self):
        full = {"text": "如果有一帶著大行李箱的孩子", "x": 100, "y": 100, "w": 80, "h": 160}
        different_text = {"text": "這是註解", "x": 110, "y": 120, "w": 32, "h": 45}
        short_annotation = {"text": "爸爸", "x": 112, "y": 125, "w": 20, "h": 25}
        overlapping_annotation = {"text": "一帶著", "x": 112, "y": 125, "w": 28, "h": 35}

        self.assertEqual(
            deduplicate_contained_overlapping_ocr_items(
                [full, different_text, short_annotation, overlapping_annotation]
            ),
            [full, different_text, short_annotation, overlapping_annotation],
        )

    def test_contained_overlap_keeps_fragments_with_numbers_latin_or_important_punctuation(self):
        full = {"text": "如果有一帶著大行李箱的孩子", "x": 100, "y": 100, "w": 80, "h": 160}
        fragments = [
            {"text": "123子著如！", "x": 110, "y": 120, "w": 40, "h": 30},
            {"text": "ABC子著如", "x": 110, "y": 120, "w": 40, "h": 30},
            {"text": "子著如？", "x": 110, "y": 120, "w": 40, "h": 30},
        ]

        self.assertEqual(
            deduplicate_contained_overlapping_ocr_items([full, *fragments]),
            [full, *fragments],
        )

    def test_contained_text_in_nearby_bubble_is_kept_without_geometry_containment(self):
        full = {"text": "如果有一帶著大行李箱的孩子", "x": 100, "y": 100, "w": 80, "h": 160}
        nearby = {"text": "孩子", "x": 165, "y": 200, "w": 30, "h": 40}

        self.assertEqual(
            deduplicate_contained_overlapping_ocr_items([full, nearby]),
            [full, nearby],
        )

    def test_contained_overlap_dedup_fails_open_above_item_limit(self):
        items = [{"text": "重複文字", "x": 10, "y": 10, "w": 50, "h": 30}] * (
            ocr_quality.MAX_CONTAINED_OCR_DEDUP_ITEMS + 1
        )
        with patch.object(
            ocr_quality,
            "normalize_ocr_text",
            side_effect=AssertionError("over-limit input must skip pair work"),
        ):
            self.assertIs(deduplicate_contained_overlapping_ocr_items(items), items)

    def test_vertical_grouping_keeps_nearby_bubbles_separate_and_preserves_digits(self):
        items = [
            {"text": "右側第一欄", "x": 100, "y": 0, "w": 16, "h": 80},
            {"text": "左側第一欄", "x": 76, "y": 0, "w": 16, "h": 80},
            # The next dialog is nearby but separated by a visible column gutter.
            {"text": "右側第二欄", "x": 46, "y": 0, "w": 16, "h": 80},
            {"text": "左側第二欄", "x": 22, "y": 0, "w": 16, "h": 80},
            {"text": "7", "x": 0, "y": 0, "w": 8, "h": 8},
        ]

        _, scored = score_ocr_items(items, allow_relaxed=True)

        self.assertCountEqual(
            [item["text"] for item in scored],
            ["右側第一欄左側第一欄", "右側第二欄左側第二欄", "7"],
        )

    def test_vertical_grouping_accepts_integer_rounded_gap_at_eighty_percent(self):
        items = [
            {"text": "右側欄", "x": 720, "y": 136, "w": 14, "h": 78},
            {"text": "左側欄", "x": 688, "y": 135, "w": 20, "h": 158},
        ]

        _, scored = score_ocr_items(items, allow_relaxed=True)

        self.assertEqual([item["text"] for item in scored], ["右側欄左側欄"])
        self.assertEqual(
            (scored[0]["x"], scored[0]["y"], scored[0]["w"], scored[0]["h"]),
            (688, 135, 46, 158),
        )

    def test_vertical_grouping_joins_leftover_column_to_premerged_fragment(self):
        # A region may have merged two columns before the page-level pass sees
        # the adjacent third column.
        items = [
            {"text": "右側第一欄中間欄", "x": 76, "y": 0, "w": 40, "h": 80},
            {"text": "左側欄", "x": 50, "y": 0, "w": 16, "h": 80},
        ]

        _, scored = score_ocr_items(items, allow_relaxed=True)

        self.assertEqual([item["text"] for item in scored], ["右側第一欄中間欄左側欄"])
        _, rescored = score_ocr_items(scored, allow_relaxed=True)
        self.assertEqual(rescored, scored)

    def test_vertical_grouping_keeps_premerged_adjacent_dialogue_separate(self):
        items = [
            {"text": "右側第一欄左側第一欄", "x": 76, "y": 0, "w": 40, "h": 80},
            {"text": "右側第二欄", "x": 46, "y": 0, "w": 16, "h": 80},
            {"text": "左側第二欄", "x": 22, "y": 0, "w": 16, "h": 80},
        ]

        _, scored = score_ocr_items(items, allow_relaxed=True)

        self.assertCountEqual(
            [item["text"] for item in scored],
            ["右側第一欄左側第一欄", "右側第二欄左側第二欄"],
        )
        _, rescored = score_ocr_items(scored, allow_relaxed=True)
        self.assertCountEqual(rescored, scored)

    def test_vertical_grouping_does_not_absorb_horizontal_text(self):
        items = [
            {"text": "直排第一欄", "x": 100, "y": 0, "w": 16, "h": 80},
            {"text": "直排第二欄", "x": 76, "y": 0, "w": 16, "h": 80},
            {"text": "横排", "x": 0, "y": 30, "w": 48, "h": 20},
            {"text": "文字", "x": 51, "y": 30, "w": 48, "h": 20},
        ]

        _, scored = score_ocr_items(items, allow_relaxed=True)

        self.assertCountEqual(
            [item["text"] for item in scored],
            ["直排第一欄直排第二欄", "横排文字"],
        )

    def test_single_vertical_column_isolated_from_horizontal_text(self):
        items = [
            {"text": "直排欄", "x": 100, "y": 0, "w": 16, "h": 80},
            {"text": "橫排文字", "x": 130, "y": 30, "w": 40, "h": 10},
        ]

        _, scored = score_ocr_items(items, allow_relaxed=True)

        self.assertEqual(
            [item["text"] for item in scored],
            ["直排欄", "橫排文字"],
        )

    def test_mixed_vertical_and_horizontal_items_keep_horizontal_left_to_right_order(self):
        items = [
            {"text": "直排段", "x": 300, "y": 0, "w": 30, "h": 60},
            {"text": "LEFT", "x": 0, "y": 0, "w": 10, "h": 10},
            {"text": "RIGHT", "x": 100, "y": 0, "w": 10, "h": 10},
        ]

        _, scored = score_ocr_items(items, allow_relaxed=True)

        self.assertEqual([item["text"] for item in scored], ["直排段", "LEFT", "RIGHT"])

    def test_mixed_rows_keep_vertical_rtl_and_horizontal_ltr_subsequences(self):
        items = [
            {"text": "直排右段", "x": 300, "y": 0, "w": 30, "h": 60},
            {"text": "直排左段", "x": 200, "y": 0, "w": 30, "h": 60},
            {"text": "LEFT", "x": 0, "y": 0, "w": 10, "h": 10},
            {"text": "RIGHT", "x": 100, "y": 0, "w": 10, "h": 10},
        ]

        _, scored = score_ocr_items(items, allow_relaxed=True)

        self.assertEqual(
            [item["text"] for item in scored],
            ["直排右段", "LEFT", "直排左段", "RIGHT"],
        )

if __name__ == '__main__':
    unittest.main()
