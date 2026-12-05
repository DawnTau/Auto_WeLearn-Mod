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


def make_units_payload():
    """两个单元：0 号有 3 个章节，1 号章节拉取失败（None）"""
    leaves_by_unit = {
        0: [
            {"id": "SCO-1", "name": "01. Unit Goals", "isvisible": "true",
             "iscomplete": "未完成", "learntime": "00:00:00",
             "location": "Unit 01 > Goals > 01"},
            {"id": "SCO-2", "name": "02. Hidden", "isvisible": "false",
             "iscomplete": "未完成", "learntime": "00:00:00",
             "location": "Unit 01 > Goals > 02"},
            {"id": "SCO-3", "name": "03. Done", "isvisible": "true",
             "iscomplete": "已完成", "learntime": "00:02:30",
             "location": "Unit 01 > Goals > 03"},
        ],
        1: None,
    }
    return [{
        "uid": "uid",
        "classid": "classid",
        "units": [
            {"name": "Unit 01", "id": "U-1"},
            {"name": "Unit 02", "id": "U-2"},
        ],
        "leaves_by_unit": leaves_by_unit,
    }]


class AccountDetailDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        FakeStudyThread.instances.clear()
        self.original_study_thread = account_detail.StudyThread
        account_detail.StudyThread = FakeStudyThread
        self.dialog = account_detail.AccountDetailDialog(
            Account("demo", "password")
        )
        self.dialog.show()
        self.app.processEvents()

    def tearDown(self):
        self.dialog.close()
        account_detail.StudyThread = self.original_study_thread

    def _load_tree(self):
        self.dialog.current_course = {"cid": "course"}
        self.dialog.on_units_result(True, make_units_payload(), "Success")
        self.app.processEvents()

    def test_units_are_rendered_as_expandable_tree(self):
        self._load_tree()

        tree = self.dialog.unit_tree
        self.assertEqual(tree.topLevelItemCount(), 2)

        parent = tree.topLevelItem(0)
        self.assertIn("Unit 01", parent.text(0))
        self.assertEqual(parent.childCount(), 3)
        self.assertEqual(parent.data(0, Qt.ItemDataRole.UserRole), 0)
        self.assertEqual(parent.checkState(0), Qt.CheckState.Checked)

        self.assertEqual(parent.child(0).text(0).strip(), "01. Unit Goals")
        self.assertEqual(parent.child(0).text(1), "未完成")
        self.assertEqual(parent.child(1).text(1), "不可见（跳过）")
        self.assertEqual(parent.child(2).text(1), "已完成 · 00:02:30")
        self.assertEqual(
            parent.child(0).data(0, Qt.ItemDataRole.UserRole)["id"], "SCO-1"
        )

    def test_parent_check_state_follows_children(self):
        self._load_tree()
        parent = self.dialog.unit_tree.topLevelItem(0)

        parent.child(0).setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(parent.checkState(0), Qt.CheckState.PartiallyChecked)

        parent.setCheckState(0, Qt.CheckState.Unchecked)
        for i in range(parent.childCount()):
            self.assertEqual(
                parent.child(i).checkState(0), Qt.CheckState.Unchecked
            )

        parent.child(1).setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(parent.checkState(0), Qt.CheckState.PartiallyChecked)

        parent.setCheckState(0, Qt.CheckState.Checked)
        for i in range(parent.childCount()):
            self.assertEqual(
                parent.child(i).checkState(0), Qt.CheckState.Checked
            )

    def test_collect_selected_chapters_skips_unchecked_and_keeps_failed_unit(self):
        self._load_tree()
        parent = self.dialog.unit_tree.topLevelItem(0)
        parent.child(1).setCheckState(0, Qt.CheckState.Unchecked)

        chapters, fallback_units = self.dialog.collect_selected_chapters()

        self.assertEqual([ch["id"] for ch in chapters], ["SCO-1", "SCO-3"])
        self.assertEqual(fallback_units, [1])

    def test_select_none_and_select_all_update_summary(self):
        self._load_tree()
        # 3 个章节里 1 个不可见，摘要只数可见的
        self.assertIn("已选 2 个章节", self.dialog.selection_label.text())
        self.assertIn("1 个不可见将跳过", self.dialog.selection_label.text())

        self.dialog.select_none_units()
        self.app.processEvents()
        self.assertEqual(
            self.dialog.selection_label.text(), "已选 0 个章节"
        )
        self.assertEqual(self.dialog.collect_selected_chapters(), ([], []))

        self.dialog.select_all_units()
        self.app.processEvents()
        self.assertIn("已选 2 个章节", self.dialog.selection_label.text())

    def test_random_accuracy_range_is_passed_to_study_thread(self):
        self.dialog.accuracy_mode_combo.setCurrentText("随机正确率")
        self.dialog.random_accuracy_range = (72, 88)
        self.dialog.random_accuracy_label.setText("72%-88%")

        self._load_tree()
        self.dialog.start_study()

        self.assertEqual(len(FakeStudyThread.instances), 1)
        thread = FakeStudyThread.instances[0]
        self.assertEqual(thread.args[5], (72, 88))
        # 单元 1 章节拉取失败 -> 按整单元兜底
        self.assertEqual(thread.args[4], [1])
        self.assertEqual(
            [ch["id"] for ch in thread.kwargs["selected_chapters"]],
            ["SCO-1", "SCO-2", "SCO-3"],
        )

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
