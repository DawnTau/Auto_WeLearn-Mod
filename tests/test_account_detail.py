import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

from core.account_manager import Account
import ui.account_detail as account_detail


class FakeSignal:
    def connect(self, callback):
        self.callback = callback


class FakeStudyThread:
    instances = []

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.progress_update = FakeSignal()
        self.study_finished = FakeSignal()
        self.__class__.instances.append(self)

    def start(self):
        pass

    def isRunning(self):
        return False


class FakeUnitsThread:
    """拦截勾选课程时起的后台线程，测试里手动回填数据"""

    instances = []

    def __init__(self, client, cid):
        self.client = client
        self.cid = cid
        self.units_result = FakeSignal()
        self.started = False
        self.__class__.instances.append(self)

    def start(self):
        self.started = True

    def isRunning(self):
        return False

    def quit(self):
        pass

    def wait(self, msecs=0):
        return True


def make_units_payload(cid="c1"):
    """每门课两个单元：0 号有 3 个章节，1 号章节拉取失败（None）"""
    leaves_by_unit = {
        0: [
            {"id": f"{cid}-SCO-1", "name": "01. Unit Goals", "isvisible": "true",
             "iscomplete": "未完成", "learntime": "00:00:00",
             "location": "Unit 01 > Goals > 01"},
            {"id": f"{cid}-SCO-2", "name": "02. Hidden", "isvisible": "false",
             "iscomplete": "未完成", "learntime": "00:00:00",
             "location": "Unit 01 > Goals > 02"},
            {"id": f"{cid}-SCO-3", "name": "03. Done", "isvisible": "true",
             "iscomplete": "已完成", "learntime": "00:02:30",
             "location": "Unit 01 > Goals > 03"},
        ],
        1: None,
    }
    return [{
        "uid": f"uid-{cid}",
        "classid": f"classid-{cid}",
        "units": [
            {"name": "Unit 01", "id": "U-1"},
            {"name": "Unit 02", "id": "U-2"},
        ],
        "leaves_by_unit": leaves_by_unit,
    }]


COURSES = [
    {"cid": "c1", "name": "课程一", "per": 10},
    {"cid": "c2", "name": "课程二", "per": 20},
]


class AccountDetailDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        FakeStudyThread.instances.clear()
        FakeUnitsThread.instances.clear()
        self.original_study_thread = account_detail.StudyThread
        self.original_units_thread = account_detail.UnitsThread
        account_detail.StudyThread = FakeStudyThread
        account_detail.UnitsThread = FakeUnitsThread
        self.dialog = account_detail.AccountDetailDialog(
            Account("demo", "password")
        )
        self.dialog.show()
        self.app.processEvents()

    def tearDown(self):
        self.dialog.close()
        account_detail.StudyThread = self.original_study_thread
        account_detail.UnitsThread = self.original_units_thread

    # ---------- 辅助 ----------
    def _load_courses(self, courses=None):
        courses = courses or COURSES
        self.dialog.on_courses_result(True, courses, "Success")
        self.app.processEvents()
        return courses

    def _check_course(self, index=0, payload=None):
        """勾选课程列表第 index 项，并回填该课程的单元数据"""
        item = self.dialog.courses_list.item(index)
        item.setCheckState(Qt.CheckState.Checked)
        self.app.processEvents()

        thread = FakeUnitsThread.instances[-1]
        data = payload if payload is not None else make_units_payload(thread.cid)
        thread.units_result.callback(True, data, "Success")
        self.app.processEvents()

        return self.dialog.unit_tree.topLevelItem(
            self.dialog.unit_tree.topLevelItemCount() - 1
        )

    def _load_two_courses(self):
        self._load_courses()
        first = self._check_course(0)
        second = self._check_course(1)
        return first, second

    # ---------- 课程多选 ----------
    def test_courses_list_is_multi_selectable_and_defaults_unchecked(self):
        self._load_courses()

        self.assertEqual(self.dialog.courses_list.count(), 2)
        for i in range(self.dialog.courses_list.count()):
            item = self.dialog.courses_list.item(i)
            self.assertTrue(item.flags() & Qt.ItemFlag.ItemIsUserCheckable)
            self.assertEqual(item.checkState(), Qt.CheckState.Unchecked)

    def test_checking_course_lazily_loads_three_level_tree(self):
        self._load_courses()
        node = self._check_course(0)

        self.assertEqual(len(FakeUnitsThread.instances), 1)
        self.assertEqual(FakeUnitsThread.instances[0].cid, "c1")
        self.assertTrue(FakeUnitsThread.instances[0].started)

        self.assertEqual(self.dialog.unit_tree.topLevelItemCount(), 1)
        self.assertIn("课程一", node.text(0))
        self.assertEqual(node.childCount(), 2)

        unit = node.child(0)
        self.assertIn("Unit 01", unit.text(0))
        self.assertEqual(unit.childCount(), 3)
        self.assertEqual(
            unit.data(0, Qt.ItemDataRole.UserRole),
            {"kind": "unit", "unit_index": 0},
        )
        self.assertEqual(unit.checkState(0), Qt.CheckState.Checked)

        self.assertEqual(unit.child(0).text(0).strip(), "01. Unit Goals")
        self.assertEqual(unit.child(0).text(1), "未完成")
        self.assertEqual(unit.child(1).text(1), "不可见（跳过）")
        self.assertEqual(unit.child(2).text(1), "已完成 · 00:02:30")
        self.assertEqual(
            unit.child(0).data(0, Qt.ItemDataRole.UserRole)["id"], "c1-SCO-1"
        )

    def test_three_level_check_state_propagates_down_and_up(self):
        self._load_courses()
        node = self._check_course(0)
        unit = node.child(0)

        # 章节取消 -> 单元半选 -> 课程半选
        unit.child(0).setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(unit.checkState(0), Qt.CheckState.PartiallyChecked)
        self.assertEqual(node.checkState(0), Qt.CheckState.PartiallyChecked)

        # 单元取消 -> 其下章节全部取消
        unit.setCheckState(0, Qt.CheckState.Unchecked)
        for i in range(unit.childCount()):
            self.assertEqual(
                unit.child(i).checkState(0), Qt.CheckState.Unchecked
            )

        # 章节勾回 -> 单元半选
        unit.child(1).setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(unit.checkState(0), Qt.CheckState.PartiallyChecked)

        # 单元勾满 -> 其下章节全部勾上，课程回填
        unit.setCheckState(0, Qt.CheckState.Checked)
        for i in range(unit.childCount()):
            self.assertEqual(
                unit.child(i).checkState(0), Qt.CheckState.Checked
            )
        self.assertEqual(node.checkState(0), Qt.CheckState.Checked)

    def test_unchecking_course_removes_node_and_plan(self):
        self._load_two_courses()
        self.assertEqual(self.dialog.unit_tree.topLevelItemCount(), 2)

        self.dialog.courses_list.item(1).setCheckState(Qt.CheckState.Unchecked)
        self.app.processEvents()

        self.assertEqual(self.dialog.unit_tree.topLevelItemCount(), 1)
        self.assertNotIn("c2", self.dialog.course_items)
        self.assertNotIn("c2", self.dialog.course_data)
        self.assertEqual(
            [p["cid"] for p in self.dialog.collect_course_plans()], ["c1"]
        )

    def test_late_units_result_for_unchecked_course_is_dropped(self):
        self._load_courses()
        self.dialog.courses_list.item(0).setCheckState(Qt.CheckState.Checked)
        self.app.processEvents()
        thread = FakeUnitsThread.instances[-1]

        # 结果回来前取消勾选
        self.dialog.courses_list.item(0).setCheckState(Qt.CheckState.Unchecked)
        self.app.processEvents()
        thread.units_result.callback(True, make_units_payload("c1"), "Success")
        self.app.processEvents()

        self.assertEqual(self.dialog.unit_tree.topLevelItemCount(), 0)
        self.assertEqual(self.dialog.collect_course_plans(), [])

    # ---------- 多课程计划 ----------
    def test_collect_course_plans_covers_multiple_courses(self):
        first, second = self._load_two_courses()

        # 课程一取消一个可见章节；课程二取消一个可见章节
        first.child(0).child(0).setCheckState(0, Qt.CheckState.Unchecked)
        second.child(0).child(2).setCheckState(0, Qt.CheckState.Unchecked)

        plans = self.dialog.collect_course_plans()

        self.assertEqual([p["cid"] for p in plans], ["c1", "c2"])
        self.assertEqual(
            [ch["id"] for ch in plans[0]["chapters"]],
            ["c1-SCO-2", "c1-SCO-3"],
        )
        self.assertEqual(
            [ch["id"] for ch in plans[1]["chapters"]],
            ["c2-SCO-1", "c2-SCO-2"],
        )
        self.assertEqual(plans[0]["uid"], "uid-c1")
        self.assertEqual(plans[0]["classid"], "classid-c1")
        self.assertEqual(plans[1]["uid"], "uid-c2")
        self.assertEqual(plans[1]["classid"], "classid-c2")
        # 单元 1 章节拉取失败 -> 整单元兜底
        self.assertEqual(plans[0]["fallback_units"], [1])
        self.assertEqual(plans[1]["fallback_units"], [1])
        self.assertFalse(plans[0]["load_failed"])
        self.assertFalse(plans[1]["load_failed"])

    def test_unchecking_unit_drops_its_chapters_from_plan(self):
        self._load_courses()
        node = self._check_course(0)
        node.child(0).setCheckState(0, Qt.CheckState.Unchecked)

        plans = self.dialog.collect_course_plans()
        self.assertEqual(plans[0]["chapters"], [])
        # 单元 0 被取消，只剩单元 1 的整单元兜底
        self.assertEqual(plans[0]["fallback_units"], [1])

    def test_summary_counts_courses_and_visible_chapters(self):
        self._load_two_courses()

        text = self.dialog.selection_label.text()
        self.assertIn("已选 2 门课程 / 4 个章节", text)
        self.assertIn("2 个不可见将跳过", text)
        self.assertIn("2 个单元按整单元处理", text)

        # 全不选 = 课程本身也不勾，执行计划为空
        self.dialog.select_none_units()
        self.app.processEvents()
        self.assertIn("已选 0 门课程 / 0 个章节", self.dialog.selection_label.text())
        self.assertEqual(self.dialog.collect_course_plans(), [])

        self.dialog.select_all_units()
        self.app.processEvents()
        self.assertIn("已选 2 门课程 / 4 个章节", self.dialog.selection_label.text())

    # ---------- 启动线程 ----------
    def test_start_study_passes_course_plans_for_multiple_courses(self):
        self._load_two_courses()
        self.dialog.start_study()

        self.assertEqual(len(FakeStudyThread.instances), 1)
        plans = FakeStudyThread.instances[0].kwargs["course_plans"]
        self.assertEqual([p["cid"] for p in plans], ["c1", "c2"])
        self.assertEqual(len(plans[0]["chapters"]), 3)
        self.assertEqual(len(plans[1]["chapters"]), 3)
        self.assertEqual(plans[0]["uid"], "uid-c1")
        self.assertEqual(plans[1]["uid"], "uid-c2")

    def test_start_study_refuses_course_whose_units_failed_to_load(self):
        self._load_courses()
        self.dialog.courses_list.item(0).setCheckState(Qt.CheckState.Checked)
        self.app.processEvents()
        thread = FakeUnitsThread.instances[-1]
        thread.units_result.callback(False, [], "网络错误")
        self.app.processEvents()

        # 拦截 QMessageBox.warning
        warnings = []
        original = account_detail.QMessageBox.warning
        account_detail.QMessageBox.warning = (
            lambda *a, **k: warnings.append(a)
        )
        try:
            self.dialog.start_study()
        finally:
            account_detail.QMessageBox.warning = original

        self.assertEqual(FakeStudyThread.instances, [])
        self.assertTrue(warnings)
        self.assertIn("网络错误", self.dialog.unit_tree.topLevelItem(0).child(0).text(0))

    def test_random_accuracy_range_is_passed_to_study_thread(self):
        self.dialog.accuracy_mode_combo.setCurrentText("随机正确率")
        self.dialog.random_accuracy_range = (72, 88)
        self.dialog.random_accuracy_label.setText("72%-88%")

        self._load_courses()
        self._check_course(0)
        self.dialog.start_study()

        self.assertEqual(len(FakeStudyThread.instances), 1)
        thread = FakeStudyThread.instances[0]
        self.assertEqual(thread.args[5], (72, 88))
        self.assertEqual(thread.args[4], [])
        self.assertEqual(
            [ch["id"] for ch in thread.kwargs["course_plans"][0]["chapters"]],
            ["c1-SCO-1", "c1-SCO-2", "c1-SCO-3"],
        )

    # ---------- 原有控件行为 ----------
    def test_random_accuracy_controls_are_hidden_in_fixed_mode(self):
        self.assertTrue(self.dialog.fixed_accuracy_spin.isVisible())
        self.assertFalse(self.dialog.random_accuracy_btn.isVisible())

        self.dialog.accuracy_mode_combo.setCurrentText("随机正确率")

        self.assertFalse(self.dialog.fixed_accuracy_spin.isVisible())
        self.assertTrue(self.dialog.random_accuracy_btn.isVisible())
        self.assertTrue(self.dialog.random_accuracy_label.isVisible())

    def test_accuracy_range_keeps_minimum_below_or_equal_to_maximum(self):
        dialog = account_detail.AccuracyRangeDialog()

        dialog.min_accuracy.setValue(85)
        self.assertEqual(dialog.max_accuracy.minimum(), 85)

        dialog.max_accuracy.setValue(80)
        self.assertEqual(dialog.max_accuracy.value(), 85)
        self.assertEqual(dialog.get_values(), (85, 85))

        dialog.close()


if __name__ == "__main__":
    unittest.main()
