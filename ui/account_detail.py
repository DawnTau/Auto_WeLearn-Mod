"""
账号详情对话框
用于单个账号的精细化管理：手动选课、单独执行、查看日志
"""
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGroupBox, QPushButton,
    QListWidget, QListWidgetItem, QLabel, QTextEdit, QMessageBox,
    QComboBox, QSpinBox, QSplitter, QWidget, QProgressBar,
    QDialogButtonBox, QGridLayout, QTreeWidget, QTreeWidgetItem,
    QScrollArea, QFrame
)
from PyQt5.QtGui import QFontDatabase, QColor, QBrush
from core.api import WeLearnClient
from core.account_manager import Account
from ui.workers import LoginThread, CourseThread, UnitsThread, TimeStudyThread, StudyThread


class AccuracyRangeDialog(QDialog):
    """随机正确率范围设置对话框"""

    def __init__(self, min_value=70, max_value=100, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置随机正确率")
        self.setModal(True)

        layout = QVBoxLayout(self)
        input_layout = QGridLayout()

        input_layout.addWidget(QLabel("最小正确率:"), 0, 0)
        self.min_accuracy = QSpinBox()
        self.min_accuracy.setRange(0, 100)
        self.min_accuracy.setValue(min_value)
        self.min_accuracy.setSuffix("%")
        input_layout.addWidget(self.min_accuracy, 0, 1)

        input_layout.addWidget(QLabel("最大正确率:"), 1, 0)
        self.max_accuracy = QSpinBox()
        self.max_accuracy.setRange(0, 100)
        self.max_accuracy.setValue(max_value)
        self.max_accuracy.setSuffix("%")
        input_layout.addWidget(self.max_accuracy, 1, 1)

        self.max_accuracy.setMinimum(self.min_accuracy.value())
        self.min_accuracy.valueChanged.connect(self.max_accuracy.setMinimum)
        self.max_accuracy.valueChanged.connect(self.min_accuracy.setMaximum)

        layout.addLayout(input_layout)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_values(self):
        return self.min_accuracy.value(), self.max_accuracy.value()


class AccountDetailDialog(QDialog):
    """
    账号详情对话框
    提供单个账号的完整控制：登录、选课、参数设置、执行任务
    """
    
    # 信号：状态更新（用于通知主界面刷新）
    status_updated = pyqtSignal(str, str, str)  # username, status, progress
    
    def __init__(self, account: Account, parent=None):
        super().__init__(parent)
        self.account = account
        self.client = WeLearnClient()  # 每个账号独立的会话
        
        # 状态数据
        self.is_logged_in = False
        self.courses = []
        self.current_course = None
        self.current_units = []
        self.uid = ""
        self.classid = ""
        # 多课程：cid -> 课程树节点 / 课程单元数据 / 正在拉取的线程
        self.course_items = {}
        self.course_data = {}
        self.units_threads = {}
        # 树勾选联动、课程勾选联动时的重入守卫
        self._updating_tree = False
        self._updating_courses = False

        # 线程
        self.login_thread = None
        self.course_thread = None
        self.study_thread = None  # 刷作业/刷时长通用
        
        self.init_ui()
        self.setWindowTitle(f"账号管理 - {account.nickname or account.username}")
        self.setMinimumSize(760, 620)
    
    def init_ui(self):
        layout = QVBoxLayout(self)
        
        # ========== 账号信息 ==========
        info_layout = QHBoxLayout()
        info_layout.addWidget(QLabel(f"<b>用户名:</b> {self.account.username}"))
        info_layout.addWidget(QLabel(f"<b>昵称:</b> {self.account.nickname or '无'}"))
        self.status_label = QLabel(f"<b>状态:</b> {self.account.status}")
        info_layout.addWidget(self.status_label)
        info_layout.addStretch()
        
        self.login_btn = QPushButton("登录")
        self.login_btn.clicked.connect(self.do_login)
        info_layout.addWidget(self.login_btn)
        
        layout.addLayout(info_layout)
        
        # ========== 分割器：左侧课程选择 + 右侧日志 ==========
        splitter = QSplitter(Qt.Orientation.Horizontal)
        
        # 左侧：课程和设置
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        
        # 课程列表（可多选，勾选后才会去拉该课程的单元/章节）
        course_group = QGroupBox("课程列表（勾选可多选）")
        course_layout = QVBoxLayout(course_group)

        self.refresh_courses_btn = QPushButton("刷新课程")
        self.refresh_courses_btn.setEnabled(False)
        self.refresh_courses_btn.clicked.connect(self.refresh_courses)
        course_layout.addWidget(self.refresh_courses_btn)

        self.courses_list = QListWidget()
        self.courses_list.setMinimumHeight(90)
        self.courses_list.setMaximumHeight(150)
        self.courses_list.itemClicked.connect(self.on_course_selected)
        self.courses_list.itemChanged.connect(self.on_course_item_changed)
        course_layout.addWidget(self.courses_list)
        
        left_layout.addWidget(course_group)
        
        # 任务设置
        settings_group = QGroupBox("任务设置")
        settings_layout = QVBoxLayout(settings_group)
        
        # 当前选中课程
        course_info_layout = QHBoxLayout()
        course_info_layout.addWidget(QLabel("已选课程:"))
        self.current_course_label = QLabel("未选择")
        self.current_course_label.setStyleSheet("color: #666; font-style: italic;")
        self.current_course_label.setWordWrap(True)
        course_info_layout.addWidget(self.current_course_label)
        course_info_layout.addStretch()
        settings_layout.addLayout(course_info_layout)
        
        # 单元/章节选择（可展开的树）
        unit_group = QGroupBox("选择单元 / 章节")
        unit_group_layout = QVBoxLayout(unit_group)

        # 全选/取消全选/展开/折叠按钮
        select_btn_layout = QHBoxLayout()
        self.select_all_btn = QPushButton("全选")
        self.select_none_btn = QPushButton("取消全选")
        self.expand_all_btn = QPushButton("展开全部")
        self.collapse_all_btn = QPushButton("折叠全部")
        self.select_all_btn.clicked.connect(self.select_all_units)
        self.select_none_btn.clicked.connect(self.select_none_units)
        self.expand_all_btn.clicked.connect(self.expand_all_units)
        self.collapse_all_btn.clicked.connect(self.collapse_all_units)
        for _btn in (
            self.select_all_btn, self.select_none_btn,
            self.expand_all_btn, self.collapse_all_btn,
        ):
            select_btn_layout.addWidget(_btn)
        select_btn_layout.addStretch()
        unit_group_layout.addLayout(select_btn_layout)

        # 课程 -> 单元 -> 章节 树
        self.unit_tree = QTreeWidget()
        self.unit_tree.setHeaderLabels(["课程 / 单元 / 章节", "状态"])
        self.unit_tree.setColumnWidth(0, 260)
        self.unit_tree.setMinimumHeight(220)
        self.unit_tree.setMaximumHeight(400)
        self.unit_tree.itemChanged.connect(self.on_unit_item_changed)
        unit_group_layout.addWidget(self.unit_tree)

        self.selection_label = QLabel("尚未加载章节")
        self.selection_label.setStyleSheet("color: #666;")
        unit_group_layout.addWidget(self.selection_label)

        settings_layout.addWidget(unit_group)
        
        # === 模式选择 ===
        mode_layout = QHBoxLayout()
        mode_layout.addWidget(QLabel("模式:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["刷作业", "刷时长"])
        self.mode_combo.currentTextChanged.connect(self.on_mode_changed)
        mode_layout.addWidget(self.mode_combo)
        mode_layout.addStretch()
        settings_layout.addLayout(mode_layout)
        
        # === 刷作业设置 ===
        self.homework_widget = QWidget()
        homework_layout = QHBoxLayout(self.homework_widget)
        homework_layout.setContentsMargins(0, 0, 0, 0)
        homework_layout.addWidget(QLabel("正确率设置:"))
        self.accuracy_mode_combo = QComboBox()
        self.accuracy_mode_combo.addItems(["固定正确率", "随机正确率"])
        self.accuracy_mode_combo.currentTextChanged.connect(
            self.on_accuracy_mode_changed
        )
        homework_layout.addWidget(self.accuracy_mode_combo)

        self.fixed_accuracy_spin = QSpinBox()
        self.fixed_accuracy_spin.setRange(0, 100)
        self.fixed_accuracy_spin.setValue(100)
        self.fixed_accuracy_spin.setSuffix("%")
        homework_layout.addWidget(self.fixed_accuracy_spin)

        self.random_accuracy_range = (70, 100)
        self.random_accuracy_btn = QPushButton("设置随机范围")
        self.random_accuracy_btn.clicked.connect(self.set_random_accuracy)
        self.random_accuracy_btn.hide()
        homework_layout.addWidget(self.random_accuracy_btn)

        self.random_accuracy_label = QLabel("70%-100%")
        self.random_accuracy_label.hide()
        homework_layout.addWidget(self.random_accuracy_label)
        homework_layout.addStretch()
        settings_layout.addWidget(self.homework_widget)
        
        # === 刷时长设置 ===
        self.time_widget = QWidget()
        time_layout = QVBoxLayout(self.time_widget)
        time_layout.setContentsMargins(0, 0, 0, 0)
        
        # 第一行：总时长
        time_row1 = QHBoxLayout()
        time_row1.addWidget(QLabel("总时长:"))
        self.time_spin = QSpinBox()
        self.time_spin.setRange(1, 1200)
        self.time_spin.setValue(1200)
        self.time_spin.setSuffix(" 分钟")
        self.time_spin.setToolTip("所有选中章节平分的总学习时长")
        time_row1.addWidget(self.time_spin)
        time_row1.addWidget(QLabel("  随机扰动:"))
        self.time_random_spin = QSpinBox()
        self.time_random_spin.setRange(0, 30)
        self.time_random_spin.setValue(5)
        self.time_random_spin.setSuffix(" 分钟")
        self.time_random_spin.setToolTip("随机增减范围，如设5则实际时长为 55~65 分钟")
        time_row1.addWidget(self.time_random_spin)
        time_row1.addStretch()
        time_layout.addLayout(time_row1)
        
        # 第二行：并发数
        time_row2 = QHBoxLayout()
        time_row2.addWidget(QLabel("并发数:"))
        self.concurrent_spin = QSpinBox()
        self.concurrent_spin.setRange(1, 300)
        self.concurrent_spin.setValue(1)
        self.concurrent_spin.setToolTip("同时刷多少个课程，越高刷得越快")
        time_row2.addWidget(self.concurrent_spin)
        time_row2.addStretch()
        time_layout.addLayout(time_row2)
        
        settings_layout.addWidget(self.time_widget)
        self.time_widget.hide()  # 默认显示刷作业
        
        left_layout.addWidget(settings_group)
        
        # 控制按钮
        control_layout = QHBoxLayout()
        self.start_btn = QPushButton("开始刷作业")
        self.start_btn.setEnabled(False)
        self.start_btn.clicked.connect(self.start_study)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_study)
        control_layout.addWidget(self.start_btn)
        control_layout.addWidget(self.stop_btn)
        left_layout.addLayout(control_layout)
        
        # 进度条
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        left_layout.addWidget(self.progress_bar)
        
        # 左栏内容超过窗口高度时滚动，避免控件被挤压后互相覆盖
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_scroll.setWidget(left_widget)
        splitter.addWidget(left_scroll)
        
        # 右侧：日志
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(0, 0, 0, 0)
        
        log_group = QGroupBox("运行日志")
        log_layout = QVBoxLayout(log_group)
        
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        log_font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        available_fonts = set(QFontDatabase().families())
        for family in ("Menlo", "Monaco", "Consolas", "Courier New"):
            if family in available_fonts:
                log_font.setFamily(family)
                break
        log_font.setPointSize(12)
        self.log_text.setFont(log_font)
        log_layout.addWidget(self.log_text)
        
        clear_log_btn = QPushButton("清空日志")
        clear_log_btn.clicked.connect(lambda: self.log_text.clear())
        log_layout.addWidget(clear_log_btn)
        
        right_layout.addWidget(log_group)
        splitter.addWidget(right_widget)
        
        splitter.setSizes([350, 350])
        layout.addWidget(splitter)
    
    def log(self, message: str):
        """添加日志"""
        self.log_text.append(message)
        self.log_text.verticalScrollBar().setValue(
            self.log_text.verticalScrollBar().maximum()
        )
    
    def update_status(self, status: str, progress: str = ""):
        """更新状态并通知主界面"""
        self.account.status = status
        self.account.progress = progress
        self.status_label.setText(f"<b>状态:</b> {status}")
        self.status_updated.emit(self.account.username, status, progress)
    
    def do_login(self):
        """执行登录"""
        self.login_btn.setEnabled(False)
        self.login_btn.setText("登录中...")
        self.log("正在登录...")
        self.update_status("登录中")
        
        self.login_thread = LoginThread(self.client, self.account.username, self.account.password)
        self.login_thread.login_result.connect(self.on_login_result)
        self.login_thread.start()
    
    def on_login_result(self, success: bool, message: str):
        """登录结果回调"""
        self.login_btn.setEnabled(True)
        
        if success:
            self.is_logged_in = True
            self.login_btn.setText("已登录")
            self.login_btn.setEnabled(False)
            self.refresh_courses_btn.setEnabled(True)
            self.log("登录成功")
            self.update_status("已登录")
            # 自动刷新课程
            self.refresh_courses()
        else:
            self.login_btn.setText("登录")
            self.log(f"登录失败: {message}")
            self.update_status("登录失败", message)
            QMessageBox.warning(self, "登录失败", message)
    
    def refresh_courses(self):
        """刷新课程列表"""
        self.refresh_courses_btn.setEnabled(False)
        self.refresh_courses_btn.setText("获取中...")
        self.log("正在获取课程列表...")
        
        self.course_thread = CourseThread(self.client)
        self.course_thread.course_result.connect(self.on_courses_result)
        self.course_thread.start()
    
    def on_courses_result(self, success: bool, courses: list, message: str):
        """课程列表结果回调（重建为可多选的复选框列表）"""
        self.refresh_courses_btn.setEnabled(True)
        self.refresh_courses_btn.setText("刷新课程")

        if not success:
            self.log(f"获取课程失败: {message}")
            QMessageBox.warning(self, "失败", message)
            return

        self.courses = courses
        # 重建列表时屏蔽 itemChanged，避免 setCheckState 触发加载
        self._updating_courses = True
        try:
            self.courses_list.clear()
            self.unit_tree.clear()
            self.course_items.clear()
            self.course_data.clear()
            for course in courses:
                item = QListWidgetItem(f"{course['name']} (进度: {course['per']}%)")
                item.setData(Qt.ItemDataRole.UserRole, course)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                # 默认不勾选：勾哪门才去拉哪门的单元/章节
                item.setCheckState(Qt.CheckState.Unchecked)
                self.courses_list.addItem(item)
        finally:
            self._updating_courses = False

        self.log(f"获取到 {len(courses)} 门课程，勾选要刷的课程（可多选）")
        self.update_selection_summary()

    def on_course_selected(self, item: QListWidgetItem):
        """单击课程：只用于查看，真正加入执行范围的是复选框"""
        course = item.data(Qt.ItemDataRole.UserRole)
        if course:
            self.current_course = course
            self.log(f"查看课程: {course['name']}（勾选复选框才会加入执行）")

    def on_course_item_changed(self, item: QListWidgetItem):
        """课程复选框变化：勾选则懒加载章节，取消则移除该课程节点"""
        if self._updating_courses:
            return
        course = item.data(Qt.ItemDataRole.UserRole)
        if not course:
            return

        if item.checkState() == Qt.CheckState.Checked:
            self.load_course_units(course)
        else:
            self.remove_course_node(course.get('cid'))

    def load_course_units(self, course):
        """为勾选的课程建树节点，并后台拉取它的单元与章节"""
        cid = course.get('cid')
        if not cid or cid in self.course_items:
            return

        node = QTreeWidgetItem([course.get('name') or cid, "加载中..."])
        node.setData(
            0, Qt.ItemDataRole.UserRole, {"kind": "course", "course": course}
        )
        self._updating_tree = True
        try:
            node.setFlags(node.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            node.setCheckState(0, Qt.CheckState.Checked)
            self.unit_tree.addTopLevelItem(node)
            node.setExpanded(True)
        finally:
            self._updating_tree = False

        self.course_items[cid] = node
        self.selection_label.setText("正在加载章节...")
        self.start_btn.setEnabled(False)
        self.log(f"正在获取《{course.get('name')}》的单元信息...")

        thread = UnitsThread(self.client, cid)
        thread.units_result.connect(
            lambda ok, data, msg, c=cid: self.on_course_units_result(c, ok, data, msg)
        )
        self.units_threads[cid] = thread
        thread.start()

    def remove_course_node(self, cid):
        """取消勾选课程：移除节点，迟到的加载结果会被丢弃"""
        node = self.course_items.pop(cid, None)
        self.course_data.pop(cid, None)
        self.units_threads.pop(cid, None)
        if node is not None:
            index = self.unit_tree.indexOfTopLevelItem(node)
            if index >= 0:
                self.unit_tree.takeTopLevelItem(index)
        self.update_selection_summary()

    def on_course_units_result(
        self, cid, success: bool, units_data: list, message: str
    ):
        """某门课程的单元信息结果回调"""
        self.units_threads.pop(cid, None)
        node = self.course_items.get(cid)
        if node is None:
            return  # 课程已被取消勾选或列表已刷新

        course_name = (node.data(0, Qt.ItemDataRole.UserRole) or {}).get(
            "course", {}
        ).get("name") or cid

        if not (success and units_data):
            node.setText(1, "加载失败")
            node.setForeground(1, QBrush(QColor("#c62828")))
            hint = QTreeWidgetItem(
                [f"（{message or '单元获取失败'}，取消勾选后重新勾选可重试）", ""]
            )
            hint.setFlags(Qt.ItemFlag.NoItemFlags)
            hint.setForeground(0, QBrush(QColor("#c62828")))
            self._updating_tree = True
            try:
                node.addChild(hint)
            finally:
                self._updating_tree = False
            self.log(f"《{course_name}》获取单元失败: {message}")
            self.update_selection_summary()
            return

        data = units_data[0]
        units = data.get('units') or []
        leaves_by_unit = data.get('leaves_by_unit') or {}
        self.course_data[cid] = {
            "uid": data.get('uid') or "",
            "classid": data.get('classid') or "",
            "units": units,
            "leaves_by_unit": leaves_by_unit,
        }

        self._updating_tree = True
        try:
            node.takeChildren()
            for i, unit in enumerate(units):
                unit_name = (
                    unit.get('name') or unit.get('unitname') or f'单元 {i+1}'
                )
                unit_node = QTreeWidgetItem([f"单元 {i+1}: {unit_name}", ""])
                unit_node.setFlags(
                    unit_node.flags() | Qt.ItemFlag.ItemIsUserCheckable
                )
                unit_node.setCheckState(0, Qt.CheckState.Checked)  # 默认全选
                unit_node.setData(
                    0, Qt.ItemDataRole.UserRole,
                    {"kind": "unit", "unit_index": i},
                )
                node.addChild(unit_node)

                leaves = leaves_by_unit.get(i)
                if leaves is None:
                    hint = QTreeWidgetItem(
                        ["（章节获取失败，执行时按整单元重新拉取）", ""]
                    )
                    hint.setFlags(Qt.ItemFlag.NoItemFlags)
                    hint.setForeground(0, QBrush(QColor("#c62828")))
                    unit_node.addChild(hint)
                    continue

                for chapter in leaves:
                    self._add_chapter_item(unit_node, chapter)
        finally:
            self._updating_tree = False

        total = sum(len(v or []) for v in leaves_by_unit.values())
        node.setText(1, f"{len(units)} 单元 / {total} 章节")
        self.log(f"《{course_name}》获取到 {len(units)} 个单元、{total} 个章节")
        self.start_btn.setEnabled(True)
        self.update_selection_summary()

    def _add_chapter_item(self, parent, chapter):
        """把一个章节作为子项挂到单元下"""
        name = chapter.get('name') or '未命名章节'
        visible = chapter.get('isvisible') != 'false'
        complete = '已完成' in (chapter.get('iscomplete') or '')
        learntime = chapter.get('learntime') or ''

        if not visible:
            status = '不可见（跳过）'
        else:
            status = '已完成' if complete else '未完成'
            # 00:00:00 视为没有学习记录，不显示
            if learntime and learntime.strip('0:'):
                status += f' · {learntime}'

        item = QTreeWidgetItem([f"  {name}", status])
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(0, Qt.CheckState.Checked)  # 默认全选
        item.setData(0, Qt.ItemDataRole.UserRole, chapter)

        if not visible:
            item.setForeground(0, QBrush(QColor("#999999")))
            item.setForeground(1, QBrush(QColor("#999999")))
        elif complete:
            item.setForeground(1, QBrush(QColor("#2e7d32")))

        parent.addChild(item)

    def on_unit_item_changed(self, item, column):
        """勾选联动：向下递归应用到子孙，向上递归回填三态"""
        if self._updating_tree:
            return

        self._updating_tree = True
        try:
            state = item.checkState(0)
            if state != Qt.CheckState.PartiallyChecked:
                self._apply_state(item, state)
            self._sync_up(item.parent())
        finally:
            self._updating_tree = False

        self.update_selection_summary()

    def _apply_state(self, item, state):
        """把勾选状态向下递归应用到所有可勾选子孙"""
        for i in range(item.childCount()):
            child = item.child(i)
            if child.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                child.setCheckState(0, state)
                self._apply_state(child, state)

    def _sync_up(self, parent):
        """根据子项勾选情况逐级向上回填三态（章节 -> 单元 -> 课程）"""
        while parent is not None:
            states = []
            for i in range(parent.childCount()):
                child = parent.child(i)
                if child.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    states.append(child.checkState(0))

            if not states:
                return
            if all(s == Qt.CheckState.Checked for s in states):
                parent.setCheckState(0, Qt.CheckState.Checked)
            elif all(s == Qt.CheckState.Unchecked for s in states):
                parent.setCheckState(0, Qt.CheckState.Unchecked)
            else:
                parent.setCheckState(0, Qt.CheckState.PartiallyChecked)
            parent = parent.parent()

    def _set_all_state(self, state):
        """整棵树批量设置勾选状态（不触发联动递归）"""
        self._updating_tree = True
        try:
            for i in range(self.unit_tree.topLevelItemCount()):
                course_node = self.unit_tree.topLevelItem(i)
                course_node.setCheckState(0, state)
                self._apply_state(course_node, state)
        finally:
            self._updating_tree = False
        self.update_selection_summary()

    def select_all_units(self):
        """全选（所有单元与章节）"""
        self._set_all_state(Qt.CheckState.Checked)

    def select_none_units(self):
        """取消全选（所有单元与章节）"""
        self._set_all_state(Qt.CheckState.Unchecked)

    def expand_all_units(self):
        """展开全部单元"""
        self.unit_tree.expandAll()

    def collapse_all_units(self):
        """折叠全部单元"""
        self.unit_tree.collapseAll()

    def collect_course_plans(self):
        """收集多课程执行计划

        返回 [{course, course_name, cid, uid, classid,
               chapters, fallback_units, load_failed}]
        - 只包含树里勾选（含半选）的课程
        - 单元勾选但没有任何可勾选章节项（章节拉取失败）时进 fallback_units
        """
        plans = []

        for i in range(self.unit_tree.topLevelItemCount()):
            course_node = self.unit_tree.topLevelItem(i)
            payload = course_node.data(0, Qt.ItemDataRole.UserRole) or {}
            if payload.get("kind") != "course":
                continue
            if course_node.checkState(0) == Qt.CheckState.Unchecked:
                continue

            course = payload.get("course") or {}
            cid = course.get('cid')
            info = self.course_data.get(cid) or {}
            chapters, fallback_units = [], []

            for j in range(course_node.childCount()):
                unit_node = course_node.child(j)
                unit_payload = unit_node.data(0, Qt.ItemDataRole.UserRole) or {}
                if unit_payload.get("kind") != "unit":
                    continue
                if unit_node.checkState(0) == Qt.CheckState.Unchecked:
                    continue
                unit_index = unit_payload.get("unit_index")

                picked = []
                for k in range(unit_node.childCount()):
                    child = unit_node.child(k)
                    if not (child.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                        continue
                    if child.checkState(0) == Qt.CheckState.Checked:
                        leaf = child.data(0, Qt.ItemDataRole.UserRole)
                        if leaf:
                            picked.append(leaf)

                if picked:
                    chapters.extend(picked)
                elif unit_index is not None:
                    # 单元勾着但没有可用章节项（例如章节拉取失败）：按整单元处理
                    fallback_units.append(unit_index)

            plans.append({
                "course": course,
                "course_name": course.get('name') or cid,
                "cid": cid,
                "uid": info.get("uid") or "",
                "classid": info.get("classid") or "",
                "chapters": chapters,
                "fallback_units": fallback_units,
                "load_failed": not info,
            })

        return plans

    def update_selection_summary(self):
        """刷新「已选 N 门课程 / M 个章节」摘要"""
        plans = self.collect_course_plans()
        chapters = [ch for p in plans for ch in p["chapters"]]
        visible = [ch for ch in chapters if ch.get('isvisible') != 'false']
        fallback = sum(len(p["fallback_units"]) for p in plans)
        failed = sum(1 for p in plans if p["load_failed"])

        text = f"已选 {len(plans)} 门课程 / {len(visible)} 个章节"
        if len(chapters) != len(visible):
            text += f"（另有 {len(chapters) - len(visible)} 个不可见将跳过）"
        if fallback:
            text += f"，{fallback} 个单元按整单元处理"
        if failed:
            text += f"，{failed} 门课程章节加载失败"
        self.selection_label.setText(text)

        names = [p["course_name"] for p in plans]
        if not names:
            self.current_course_label.setText("未选择")
        elif len(names) <= 3:
            self.current_course_label.setText("、".join(names))
        else:
            self.current_course_label.setText(
                "、".join(names[:3]) + f" 等 {len(names)} 门"
            )
    
    def on_mode_changed(self, mode: str):
        """模式切换"""
        if mode == "刷作业":
            self.homework_widget.show()
            self.time_widget.hide()
            self.start_btn.setText("开始刷作业")
        else:
            self.homework_widget.hide()
            self.time_widget.show()
            self.start_btn.setText("开始刷时长")

    def on_accuracy_mode_changed(self, mode: str):
        """切换固定正确率和随机正确率设置"""
        is_random = mode == "随机正确率"
        self.fixed_accuracy_spin.setVisible(not is_random)
        self.random_accuracy_btn.setVisible(is_random)
        self.random_accuracy_label.setVisible(is_random)

    def set_random_accuracy(self):
        """打开随机正确率设置对话框"""
        min_value, max_value = self.random_accuracy_range
        dialog = AccuracyRangeDialog(min_value, max_value, self)
        if dialog.exec_() == QDialog.DialogCode.Accepted:
            self.random_accuracy_range = dialog.get_values()
            min_value, max_value = self.random_accuracy_range
            self.random_accuracy_label.setText(f"{min_value}%-{max_value}%")

    def get_accuracy_config(self):
        """返回刷作业线程使用的正确率配置"""
        if self.accuracy_mode_combo.currentText() == "固定正确率":
            return self.fixed_accuracy_spin.value()
        return self.random_accuracy_range

    def start_study(self):
        """开始任务（可同时作用于多门课程）"""
        plans = self.collect_course_plans()
        if not plans:
            QMessageBox.warning(self, "警告", "请先在课程列表勾选至少一门课程")
            return

        failed = [p for p in plans if p["load_failed"]]
        if failed:
            names = "、".join(p["course_name"] for p in failed)
            QMessageBox.warning(
                self, "章节未加载",
                f"以下课程的单元/章节还没加载成功，请取消勾选后重新勾选再试：\n{names}",
            )
            return

        total_chapters = sum(len(p["chapters"]) for p in plans)
        total_fallback = sum(len(p["fallback_units"]) for p in plans)
        if total_chapters == 0 and total_fallback == 0:
            QMessageBox.warning(self, "警告", "请至少勾选一个章节或单元")
            return

        scope_desc = f"{len(plans)} 门课程 / {total_chapters} 个章节"
        if total_fallback:
            scope_desc += f" + {total_fallback} 个整单元"

        mode = self.mode_combo.currentText()

        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)  # 不确定进度

        if mode == "刷作业":
            accuracy_config = self.get_accuracy_config()
            self.log(f"开始刷作业 (已选 {scope_desc})...")
            self.update_status("运行中")

            self.study_thread = StudyThread(
                self.client,
                None, None, None, [],  # 单课程参数不再使用，由 course_plans 接管
                accuracy_config,
                [],
                course_plans=plans,
            )
        else:
            total_minutes = self.time_spin.value()
            random_range = self.time_random_spin.value()
            concurrent = self.concurrent_spin.value()
            self.log(f"开始刷时长 (已选 {scope_desc}, 总 {total_minutes}±{random_range} 分钟, {concurrent} 并发)...")
            self.update_status("运行中")

            self.study_thread = TimeStudyThread(
                self.client,
                None, None, None, [],  # 单课程参数不再使用，由 course_plans 接管
                total_minutes,     # 总分钟数（所有课程所有选中章节平分）
                random_range,      # 随机扰动分钟数
                [],
                max_concurrent=concurrent,
                course_plans=plans,
            )

        self.study_thread.progress_update.connect(self.on_progress_update)
        self.study_thread.study_finished.connect(self.on_study_finished)
        self.study_thread.start()
    
    def stop_study(self):
        """停止任务"""
        if self.study_thread and self.study_thread.isRunning():
            self.study_thread.quit()
            self.study_thread.wait(2000)
            if self.study_thread.isRunning():
                self.study_thread.terminate()
        
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.progress_bar.setVisible(False)
        self.log("任务已停止")
        self.update_status("已停止")
    
    def on_progress_update(self, status: str, message: str):
        """进度更新回调"""
        self.log(message)
        self.update_status("运行中", status)
    
    def on_study_finished(self, result: dict):
        """任务完成回调"""
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.progress_bar.setVisible(False)
        
        mode = self.mode_combo.currentText()
        if mode == "刷作业":
            msg = f"步骤1成功: {result.get('way1_succeed', 0)}, 失败: {result.get('way1_failed', 0)}\n"
            msg += f"步骤2成功: {result.get('way2_succeed', 0)}, 失败: {result.get('way2_failed', 0)}"
            self.log(f"刷作业完成！\n{msg}")
        else:
            self.log("刷时长完成！")
        
        self.update_status("已完成")
        QMessageBox.information(self, "完成", "任务已完成！")
    
    def closeEvent(self, event):
        """关闭窗口时清理线程"""
        # 先停掉还在拉章节的线程
        for thread in list(self.units_threads.values()):
            if thread.isRunning():
                thread.quit()
                thread.wait(1000)
        self.units_threads.clear()

        # 再发送停止信号
        if self.study_thread:
            if hasattr(self.study_thread, 'stop'):
                self.study_thread.stop()
            if self.study_thread.isRunning():
                self.study_thread.quit()
                self.study_thread.wait(3000)
                if self.study_thread.isRunning():
                    self.study_thread.terminate()
                    self.study_thread.wait(1000)
        event.accept()
