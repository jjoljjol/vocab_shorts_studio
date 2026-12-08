#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""renderer.py 회귀 테스트 — 진행 바·트랙 그리기에서 폭이 뒤집히거나 둥근 사각형
반경이 짧은 변을 넘어 예외로 죽지 않는지 확인한다.

폰트가 없는 환경(GitHub Actions 기본 러너 등)에서는 카드 렌더링 테스트만 건너뛴다.
진행 바 테스트는 폰트 없이도 동작한다.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import renderer as R  # noqa: E402

BAR_Y = 306


def _word(i=0):
    return {
        "word": f"word{i}",
        "pos": "v",
        "meaning": "버리다",
        "example": "They abandoned the plan.",
        "translation": "그들은 계획을 버렸다.",
    }


def _filled_width(img):
    """진행 바(y=306)에서 배경과 달라진 오른쪽 끝 x 좌표를 돌려준다."""
    base = R.frame_base().convert("RGB")
    cur = img.convert("RGB")
    bp, cp = base.load(), cur.load()
    last = 139
    for x in range(140, 941):
        if bp[x, BAR_Y] != cp[x, BAR_Y]:
            last = x
    return last


class ProgressFillTest(unittest.TestCase):
    def setUp(self):
        self.r = R.ShortsRenderer([_word()], [])
        self.acc = (72, 227, 180)

    def test_tiny_fraction_does_not_raise_and_stays_visible(self):
        for frac in (1e-6, 0.0005, 0.002, 0.005, 0.009, 0.01):
            with self.subTest(frac=frac):
                img = R.frame_base()
                self.r.progress_fill(img, frac, self.acc)  # 예외 없이 통과해야 한다
                # 최소 폭(MIN_FILL_W)이 보장된다
                self.assertGreaterEqual(_filled_width(img), 140 + R.MIN_FILL_W - 2)

    def test_width_monotonic_and_capped(self):
        widths = []
        for frac in (0.0, 0.01, 0.25, 0.5, 0.99, 1.0, 1.5):
            img = R.frame_base()
            self.r.progress_fill(img, frac, self.acc)
            widths.append(_filled_width(img))
        self.assertEqual(widths, sorted(widths))
        self.assertLessEqual(widths[-1], 940)

    def test_zero_or_negative_fraction_draws_nothing(self):
        for frac in (0, -0.5):
            img = R.frame_base()
            self.r.progress_fill(img, frac, self.acc)
            self.assertEqual(_filled_width(img), 139)


class ProgressTrackTest(unittest.TestCase):
    def test_many_segments_do_not_raise(self):
        # 칸이 아주 많으면(구간 폭 < MIN_SEG_W) 통짜 트랙으로 대체되어야 한다
        for n in (2, 10, 40, 79, 81, 100, 150):
            with self.subTest(n=n):
                r = R.ShortsRenderer([_word()], [{"phrase": f"p{i}"} for i in range(n)])
                r.progress_track(R.frame_base(), segs=n)

    def test_segment_width_never_negative(self):
        for n in (2, 39, 40, 80, 81, 200):
            r = R.ShortsRenderer([_word()], [{"phrase": f"p{i}"} for i in range(n)])
            self.assertGreaterEqual(r.progress_track(R.frame_base(), segs=n), 0)


@unittest.skipUnless(R.KR_FONT, "한글 폰트가 없어 카드 렌더링 테스트를 건너뜁니다")
class CardRenderTest(unittest.TestCase):
    def test_idiom_card_with_many_idioms(self):
        for n in (1, 5, 60, 90):
            with self.subTest(n=n):
                r = R.ShortsRenderer([_word()], [{"phrase": f"phrase {i}"} for i in range(n)])
                for k in (0, n - 1):
                    self.assertEqual(r.build_idiom(k).size, (R.W, R.H))

    def test_word_cards_render(self):
        r = R.ShortsRenderer([_word(0), _word(1)], [])
        for k in range(2):
            self.assertEqual(r.build_word_a(k).size, (R.W, R.H))
            self.assertEqual(r.build_word_b(k).size, (R.W, R.H))

    def test_render_frame_from_cache(self):
        r = R.ShortsRenderer([_word()], [{"phrase": "make up for"}])
        r.build_cache()
        for fi in (0, r.total_frames // 2, r.total_frames - 1):
            self.assertEqual(r.render_frame(fi).size, (R.W, R.H))


if __name__ == "__main__":
    unittest.main()
