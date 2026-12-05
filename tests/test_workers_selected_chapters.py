"""刷作业 / 刷时长线程按「界面选定的具体章节」执行的回归测试。"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from ui.workers import StudyThread, TimeStudyThread


class FakeClient:
    def __init__(self):
        self.calls = []
        self.leaves_calls = []
        self.submitted = []
        self.timed = []

    def get_sco_leaves(self, cid, uid, classid, unit_idx):
        self.calls.append(("get_sco_leaves", unit_idx))
        self.leaves_calls.append((cid, uid, classid, unit_idx))
        return True, [{
            "id": f"UNIT{unit_idx}-SCO1",
            "isvisible": "true",
            "iscomplete": "未完成",
            "location": f"unit{unit_idx} chapter1",
        }], "Success"

    def submit_course_progress(self, cid, uid, classid, scoid, accuracy):
        self.calls.append(("submit", scoid, accuracy))
        self.submitted.append((cid, uid, scoid, accuracy))
        return 1, 0, 1, 0

    def simulate_time(self, cid, uid, scoid, learning_time):
        self.calls.append(("time", scoid, learning_time))
        self.timed.append((cid, uid, scoid, learning_time))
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


def plan(cid, uid, classid, chapters, fallback_units=None, name=None):
    return {
        "course": {"cid": cid, "name": name or cid},
        "course_name": name or cid,
        "cid": cid,
        "uid": uid,
        "classid": classid,
        "chapters": chapters,
        "fallback_units": fallback_units or [],
        "load_failed": False,
    }


class MultiCoursePlanTests(unittest.TestCase):
    """多课程计划：每门课用自己的 cid/uid/classid 执行"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_study_thread_runs_each_course_with_its_own_ids(self):
        client = FakeClient()
        plans = [
            plan("c1", "u1", "k1", [chapter("A1"), chapter("A2")], name="课程一"),
            plan("c2", "u2", "k2", [chapter("B1")], name="课程二"),
        ]
        thread = StudyThread(
            client, None, None, None, [], 90, [],
            course_plans=plans,
        )
        results = []
        thread.study_finished.connect(results.append)

        thread.run()

        self.assertEqual(
            [(c[0], c[1], c[2]) for c in client.submitted],
            [("c1", "u1", "A1"), ("c1", "u1", "A2"), ("c2", "u2", "B1")],
        )
        self.assertEqual(results[0]["way1_succeed"], 3)
        # 计划里没有 fallback，不应按单元拉取
        self.assertEqual(client.leaves_calls, [])

    def test_study_thread_fallback_units_use_the_plan_course_ids(self):
        client = FakeClient()
        plans = [
            plan("c1", "u1", "k1", [], fallback_units=[], name="课程一"),
            plan("c2", "u2", "k2", [], fallback_units=[3], name="课程二"),
        ]
        thread = StudyThread(
            client, None, None, None, [], 90, [],
            course_plans=plans,
        )
        thread.run()

        self.assertEqual(client.leaves_calls, [("c2", "u2", "k2", 3)])
        self.assertEqual(
            [(c[0], c[1], c[2]) for c in client.submitted],
            [("c2", "u2", "UNIT3-SCO1")],
        )

    def test_study_thread_skips_invisible_chapters_per_course(self):
        client = FakeClient()
        plans = [
            plan("c1", "u1", "k1", [chapter("A1", visible="false"), chapter("A2")]),
            plan("c2", "u2", "k2", [chapter("B1", complete="已完成")]),
        ]
        thread = StudyThread(
            client, None, None, None, [], 90, [],
            course_plans=plans,
        )
        thread.run()

        self.assertEqual([c[2] for c in client.submitted], ["A2"])

    def test_time_thread_splits_total_time_across_all_courses(self):
        client = FakeClient()
        plans = [
            plan("c1", "u1", "k1", [chapter("A1"), chapter("A2")]),
            plan("c2", "u2", "k2", [chapter("B1")]),
        ]
        thread = TimeStudyThread(
            client, None, None, None, [], 3, 0, [],
            max_concurrent=1, course_plans=plans,
        )
        results = []
        thread.study_finished.connect(results.append)

        thread.run()

        # 3 分钟平分给 3 个章节 = 每个 60 秒
        self.assertEqual(
            sorted(client.timed),
            sorted([
                ("c1", "u1", "A1", 60),
                ("c1", "u1", "A2", 60),
                ("c2", "u2", "B1", 60),
            ]),
        )
        self.assertEqual(results[0]["way1_succeed"], 3)

    def test_time_thread_fallback_units_fetch_with_plan_ids(self):
        client = FakeClient()
        plans = [
            plan("c1", "u1", "k1", [], fallback_units=[], name="课程一"),
            plan("c2", "u2", "k2", [], fallback_units=[5], name="课程二"),
        ]
        thread = TimeStudyThread(
            client, None, None, None, [], 2, 0, [],
            max_concurrent=1, course_plans=plans,
        )
        thread.run()

        self.assertEqual(client.leaves_calls, [("c2", "u2", "k2", 5)])
        self.assertEqual(client.timed, [("c2", "u2", "UNIT5-SCO1", 120)])


if __name__ == "__main__":
    unittest.main()
