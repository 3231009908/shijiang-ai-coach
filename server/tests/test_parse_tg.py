from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine.acoustic.parse_tg import analyze


TEXTGRID_WITHOUT_TRAILING_SILENCE = """File type = "ooTextFile"
Object class = "TextGrid"

xmin = 0
xmax = 6
tiers? <exists>
size = 2
item []:
    item [1]:
        class = "IntervalTier"
        name = "sentence"
        xmin = 0
        xmax = 6
        intervals: size = 4
        intervals [1]:
            xmin = 0
            xmax = 1
            text = ""
        intervals [2]:
            xmin = 1
            xmax = 2
            text = "第一句
0.95"
        intervals [3]:
            xmin = 2
            xmax = 5.5
            text = ""
        intervals [4]:
            xmin = 5.5
            xmax = 6
            text = "第二句
0.89"
    item [2]:
        class = "IntervalTier"
        name = "token"
        xmin = 0
        xmax = 6
        intervals: size = 1
        intervals [1]:
            xmin = 0
            xmax = 6
            text = ""
"""


class ParseTextGridTests(unittest.TestCase):
    def test_internal_pause_is_kept_when_trailing_silence_is_absent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            path = Path(temporary_dir) / "sample.TextGrid"
            path.write_text(TEXTGRID_WITHOUT_TRAILING_SILENCE, encoding="utf-8")
            stats, _ = analyze(path)

        self.assertEqual(stats["long_pause_3s_n"], 1)
        self.assertEqual(stats["max_pause_s"], 3.5)
        self.assertEqual(stats["low_conf_n"], 1)


if __name__ == "__main__":
    unittest.main()
