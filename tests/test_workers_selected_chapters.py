"""刷作业 / 刷时长线程按「界面选定的具体章节」执行的回归测试。"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from ui.workers import StudyThread, TimeStudyThread


class FakeClient:
    def __init__(self):
        self.calls = []

    def get_sco_leaves(self, cid, uid, classid, unit_idx):
        self.calls.append(("get_sco_leaves", unit_idx))
        return True, [{
            "id": f"UNIT{unit_idx}-SCO1",
            "isvisible": "true",
            "iscomplete": "未完成",
            "location": f"unit{unit_idx} chapter1",
        }], "Success"

    def submit_course_progress(self, cid, uid, classid, scoid, accuracy):
        self.calls.append(("submit", scoid, accuracy))
        return 1, 0, 1, 0

    def simulate_time(self, cid, uid, scoid, learning_time):
        self.calls.append(("time", scoid, learning_time))
        return True


def chapter(scoid, visible="true", complete="未完成"):
    return {
        "id": scoid,
        "name": scoid,
        "isvisible": visible,
        "iscomplete": complete,
        "learntime": "00:00:00",
        "location": f"course > {scoid}",
    }


class SelectedChaptersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_study_thread_only_submits_selected_chapters(self):
        client = FakeClient()
        selected = [chapter("SCO-1"), chapter("SCO-2", visible="false"),
                    chapter("SCO-3", complete="已完成")]
        thread = StudyThread(
            client, "cid", "uid", "classid", [], 90, [],
            selected_chapters=selected,
        )
        messages, results = [], []
        thread.progress_update.connect(lambda s, m: messages.append((s, m)))
        thread.study_finished.connect(results.append)

        thread.run()

        submitted = [c[1] for c in client.calls if c[0] == "submit"]
        self.assertEqual(submitted, ["SCO-1"])
        # 不应再按单元拉取章节
        self.assertFalse([c for c in client.calls if c[0] == "get_sco_leaves"])
        self.assertEqual(results[0]["way1_succeed"], 1)
        self.assertTrue(any(s == "skip" for s, _ in messages))

    def test_time_thread_uses_selected_chapters(self):
        client = FakeClient()
        selected = [chapter("SCO-A"), chapter("SCO-B"),
                    chapter("SCO-C", visible="false")]
        thread = TimeStudyThread(
            client, "cid", "uid", "classid", [], 2, 0, [],
            max_concurrent=2, selected_chapters=selected,
        )
        results = []
        thread.study_finished.connect(results.append)

        thread.run()

        timed = sorted((c[1], c[2]) for c in client.calls if c[0] == "time")
        self.assertEqual(timed, [("SCO-A", 60), ("SCO-B", 60)])
        self.assertEqual(results[0]["way1_succeed"], 2)

    def test_time_thread_warns_when_per_chapter_exceeds_platform_limit(self):
        client = FakeClient()
        thread = TimeStudyThread(
            client, "cid", "uid", "classid", [], 1200, 0, [],
            max_concurrent=1, selected_chapters=[chapter("SCO-X")],
        )
        messages = []
        thread.progress_update.connect(lambda s, m: messages.append(m))

        thread.run()

        self.assertTrue(
            any("1800" in m for m in messages),
            msg=f"messages={messages}",
        )
        self.assertEqual(
            [c[2] for c in client.calls if c[0] == "time"], [72000]
        )

    def test_threads_still_fetch_by_unit_when_no_chapters_given(self):
        client = FakeClient()
        thread = TimeStudyThread(
            client, "cid", "uid", "classid", [0, 1], 2, 0, [],
            max_concurrent=1,
        )
        thread.run()

        self.assertEqual(
            [c[1] for c in client.calls if c[0] == "get_sco_leaves"], [0, 1]
        )
        timed = sorted(c[1] for c in client.calls if c[0] == "time")
        self.assertEqual(timed, ["UNIT0-SCO1", "UNIT1-SCO1"])


if __name__ == "__main__":
    unittest.main()
