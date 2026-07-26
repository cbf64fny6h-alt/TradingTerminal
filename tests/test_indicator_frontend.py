import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class FrontendChartWheelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.node = os.environ.get("NODE_BINARY") or shutil.which("node")
        if not cls.node:
            raise unittest.SkipTest("Node.js is unavailable")

        javascript = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        setup_start = javascript.index("function setupInteractiveChart(kind)")
        marker = "canvas.addEventListener('wheel', (event) => {"
        body_start = javascript.index(marker, setup_start) + len(marker)
        body_end = javascript.index(
            "\n    }, { passive: false });",
            body_start,
        )
        cls.wheel_handler_body = javascript[body_start:body_end]

    def exercise_wheel_sequence(self, events: list[dict]) -> dict:
        script = """
          'use strict';
          const body = JSON.parse(process.argv[1]);
          const suppliedEvents = JSON.parse(process.argv[2]);
          const actions = [];
          const panChart = (kind, amount) => actions.push({ type: 'pan', kind, amount });
          const zoomChart = (kind, amount) => actions.push({ type: 'zoom', kind, amount });
          const wheelGesture = { axis: null, remainder: 0, lastAt: 0 };
          const handler = new Function(
            'panChart',
            'zoomChart',
            'kind',
            'wheelGesture',
            `return (event) => {${body}\\n};`
          )(panChart, zoomChart, 'manual', wheelGesture);
          let prevented = 0;
          suppliedEvents.forEach((suppliedEvent, index) => {
            const event = {
              deltaX: 0,
              deltaY: 0,
              deltaMode: 0,
              ctrlKey: false,
              metaKey: false,
              timeStamp: 1_000 + (index * 10),
              ...suppliedEvent,
              preventDefault() { prevented += 1; }
            };
            handler(event);
          });
          process.stdout.write(JSON.stringify({ actions, prevented }));
        """
        completed = subprocess.run(
            [
                self.node,
                "-e",
                script,
                json.dumps(self.wheel_handler_body),
                json.dumps(events),
            ],
            cwd=ROOT,
            capture_output=True,
            check=False,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            completed.returncode,
            0,
            completed.stdout + completed.stderr,
        )
        return json.loads(completed.stdout)

    def exercise_wheel(self, **event_values: object) -> dict:
        return self.exercise_wheel_sequence([event_values])

    def assert_single_action(self, result: dict, expected_type: str) -> dict:
        self.assertEqual(result["prevented"], 1)
        self.assertEqual(len(result["actions"]), 1, result)
        action = result["actions"][0]
        self.assertEqual(action["type"], expected_type)
        self.assertEqual(action["kind"], "manual")
        self.assertNotEqual(action["amount"], 0)
        return action

    def test_horizontal_magic_mouse_scroll_pans_through_time(self) -> None:
        positive = self.assert_single_action(
            self.exercise_wheel(deltaX=36, deltaY=0),
            "pan",
        )
        negative = self.assert_single_action(
            self.exercise_wheel(deltaX=-36, deltaY=0),
            "pan",
        )
        self.assertLess(positive["amount"] * negative["amount"], 0)

    def test_vertical_magic_mouse_scroll_zooms(self) -> None:
        positive = self.assert_single_action(
            self.exercise_wheel(deltaX=0, deltaY=36),
            "zoom",
        )
        negative = self.assert_single_action(
            self.exercise_wheel(deltaX=0, deltaY=-36),
            "zoom",
        )
        self.assertLess(positive["amount"] * negative["amount"], 0)

    def test_diagonal_noise_selects_only_the_dominant_axis(self) -> None:
        horizontal = self.exercise_wheel(deltaX=36, deltaY=2)
        vertical = self.exercise_wheel(deltaX=2, deltaY=36)
        self.assert_single_action(horizontal, "pan")
        self.assert_single_action(vertical, "zoom")

    def test_ctrl_and_meta_pinch_always_zoom(self) -> None:
        ctrl_pinch = self.exercise_wheel(
            deltaX=42,
            deltaY=-8,
            ctrlKey=True,
        )
        meta_pinch = self.exercise_wheel(
            deltaX=-42,
            deltaY=8,
            metaKey=True,
        )
        self.assert_single_action(ctrl_pinch, "zoom")
        self.assert_single_action(meta_pinch, "zoom")

    def test_small_magic_mouse_deltas_accumulate_smoothly(self) -> None:
        vertical = self.exercise_wheel_sequence(
            [{"deltaY": 2} for _ in range(4)]
        )
        horizontal = self.exercise_wheel_sequence(
            [{"deltaX": 3} for _ in range(6)]
        )
        self.assertEqual(vertical["prevented"], 4)
        self.assertEqual(horizontal["prevented"], 6)
        self.assert_single_action(
            {**vertical, "prevented": 1},
            "zoom",
        )
        self.assert_single_action(
            {**horizontal, "prevented": 1},
            "pan",
        )

    def test_ambiguous_diagonal_gesture_is_ignored(self) -> None:
        result = self.exercise_wheel(deltaX=20, deltaY=18)
        self.assertEqual(result["prevented"], 1)
        self.assertEqual(result["actions"], [])

    def test_axis_is_locked_until_the_magic_mouse_gesture_ends(self) -> None:
        result = self.exercise_wheel_sequence([
            {"deltaX": 18, "timeStamp": 1_000},
            {"deltaY": 24, "timeStamp": 1_050},
            {"deltaY": 8, "timeStamp": 1_200},
        ])
        self.assertEqual(
            [action["type"] for action in result["actions"]],
            ["pan", "zoom"],
        )


class FrontendIndicatorTests(unittest.TestCase):
    def test_frontend_indicator_golden_vectors(self) -> None:
        node = os.environ.get("NODE_BINARY") or shutil.which("node")
        if not node:
            self.skipTest("Node.js is unavailable")
        completed = subprocess.run(
            [node, str(ROOT / "tests" / "test_indicator_math.js")],
            cwd=ROOT,
            capture_output=True,
            check=False,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            completed.returncode,
            0,
            completed.stdout + completed.stderr,
        )
        self.assertIn(
            "frontend indicator golden vectors: OK",
            completed.stdout,
        )

    def test_indicator_module_loads_before_the_terminal(self) -> None:
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        indicator_source = (
            ROOT / "web" / "indicator_math.js"
        ).read_text(encoding="utf-8")

        self.assertLess(
            html.index('/indicator_math.js?v=0.9.0-build16'),
            html.index('/app.js?v=0.9.0-build16'),
        )
        self.assertIn("globalThis.CryptETIndicatorMath", app)
        self.assertIn(
            "normalized[index - 2].low",
            indicator_source,
        )
        self.assertIn(
            "normalized[index - 2].high",
            indicator_source,
        )
        self.assertNotIn(
            "Math.min(sar, candles[index - 1].low, candle.low)",
            app + indicator_source,
        )
        self.assertNotIn(
            "Math.max(sar, candles[index - 1].high, candle.high)",
            app + indicator_source,
        )


if __name__ == "__main__":
    unittest.main()
