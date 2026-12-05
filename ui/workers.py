from PyQt5.QtCore import QThread, pyqtSignal
import random
from core.api import WeLearnClient

class LoginThread(QThread):
    """登录线程"""

    login_result = pyqtSignal(bool, str)

    def __init__(self, client: WeLearnClient, username, password):
        super().__init__()
        self.client = client
        self.username = username
        self.password = password

    def run(self):
        success, message = self.client.login(self.username, self.password)
        self.login_result.emit(success, message)


class CourseThread(QThread):
    """获取课程线程"""

    course_result = pyqtSignal(bool, list, str)

    def __init__(self, client: WeLearnClient):
        super().__init__()
        self.client = client

    def run(self):
        success, courses, message = self.client.get_courses()
        self.course_result.emit(success, courses, message)


class UnitsThread(QThread):
    """获取单元线程（顺带预取每个单元的章节列表，供 单元->章节 树使用）"""

    units_result = pyqtSignal(bool, list, str)

    def __init__(self, client: WeLearnClient, cid, fetch_leaves=True):
        super().__init__()
        self.client = client
        self.cid = cid
        self.fetch_leaves = fetch_leaves

    def run(self):
        success, data, message = self.client.get_course_info(self.cid)
        if not success:
            self.units_result.emit(False, [], message)
            return

        if self.fetch_leaves:
            leaves_by_unit = {}
            for unit_index in range(len(data.get("units") or [])):
                ok, leaves, _msg = self.client.get_sco_leaves(
                    self.cid, data["uid"], data["classid"], unit_index
                )
                # None 表示这一单元拉取失败，与「确实没有章节」区分开
                leaves_by_unit[unit_index] = leaves if ok else None
            data["leaves_by_unit"] = leaves_by_unit

        self.units_result.emit(True, [data], message)


class StudyThread(QThread):
    """学习线程"""

    progress_update = pyqtSignal(str, str)
    study_finished = pyqtSignal(dict)

    def __init__(
        self, client: WeLearnClient, cid, uid, classid, unit_idx, accuracy_config, current_units,
        selected_chapters=None, course_plans=None,
    ):
        super().__init__()
        self.client = client
        self.cid = cid
        self.uid = uid
        self.classid = classid
        self.unit_idx = unit_idx
        self.accuracy_config = accuracy_config
        self.current_units = current_units
        # 界面勾选的具体章节（叶子 dict 列表）；为 None 时退回按单元整取
        self.selected_chapters = selected_chapters
        # 多课程计划：[{course, cid, uid, classid, chapters, fallback_units}]
        # 提供时优先按计划逐课程执行，忽略上面的单课程参数
        self.course_plans = course_plans
        self._stop_flag = False

    def process_chapters(self, chapters):
        """处理给定章节列表，返回 (w1s, w1f, w2s, w2f)"""
        way1_succeed, way1_failed, way2_succeed, way2_failed = 0, 0, 0, 0

        for course in chapters:
            if self._stop_flag:
                break

            course_location = course.get("location") or course.get("name") or "未知课程"

            if course.get("isvisible") == "false":
                self.progress_update.emit("skip", f"[跳过] {course_location}")
                continue

            if "未" in course.get("iscomplete", ""):
                self.progress_update.emit("start", f"[进行] {course_location}")

                if isinstance(self.accuracy_config, tuple):
                    accuracy = str(
                        random.randint(
                            self.accuracy_config[0], self.accuracy_config[1]
                        )
                    )
                else:
                    accuracy = str(self.accuracy_config)

                w1_s, w1_f, w2_s, w2_f = self.client.submit_course_progress(
                    self.cid, self.uid, self.classid, course["id"], accuracy
                )

                way1_succeed += w1_s
                way1_failed += w1_f
                way2_succeed += w2_s
                way2_failed += w2_f

                status_msg = f"[完成] {course_location} - 正确率: {accuracy}%"
                status_msg += " (步骤1:成功)" if w1_s else " (步骤1:失败)"
                status_msg += " (步骤2:成功)" if w2_s else " (步骤2:失败)"

                self.progress_update.emit("finish", status_msg)
            else:
                self.progress_update.emit(
                    "completed", f"[已完成] {course_location}"
                )

        return way1_succeed, way1_failed, way2_succeed, way2_failed

    def process_unit(self, unit_index):
        try:
            success, leaves, message = self.client.get_sco_leaves(
                self.cid, self.uid, self.classid, unit_index
            )
            if not success:
                 self.progress_update.emit("error", f"获取单元详情失败: {message}")
                 return 0, 0, 0, 0

            return self.process_chapters(leaves)

        except Exception as e:
            self.progress_update.emit(
                "error", f"处理单元 {unit_index + 1} 时发生错误: {str(e)}"
            )

        return 0, 0, 0, 0

    def run_one_course(self, cid, uid, classid, selected_chapters, fallback_units):
        """在指定课程上下文里执行选定章节 + 单元兜底，返回 (w1s, w1f, w2s, w2f)"""
        saved = (self.cid, self.uid, self.classid)
        self.cid, self.uid, self.classid = cid, uid, classid
        way1_succeed = way1_failed = way2_succeed = way2_failed = 0
        try:
            # 界面勾选了具体章节：先处理这些章节
            if selected_chapters is not None:
                self.progress_update.emit(
                    "unit_start",
                    f"\n=== 开始处理界面选定的 {len(selected_chapters)} 个章节 ===",
                )
                result = self.process_chapters(selected_chapters)
                way1_succeed += result[0]
                way1_failed += result[1]
                way2_succeed += result[2]
                way2_failed += result[3]
                self.progress_update.emit("unit_finish", "=== 选定章节处理完成 ===\n")

            # 单元级兜底（例如某单元章节拉取失败时按整单元处理）
            for unit_index in fallback_units or []:
                if self._stop_flag:
                    break
                self.progress_update.emit(
                    "unit_start", f"\n=== 开始处理第 {unit_index + 1} 单元 ==="
                )
                result = self.process_unit(unit_index)
                way1_succeed += result[0]
                way1_failed += result[1]
                way2_succeed += result[2]
                way2_failed += result[3]
                self.progress_update.emit(
                    "unit_finish", f"=== 第 {unit_index + 1} 单元处理完成 ===\n"
                )
        finally:
            self.cid, self.uid, self.classid = saved

        return way1_succeed, way1_failed, way2_succeed, way2_failed

    def run(self):
        total_way1_succeed, total_way1_failed = 0, 0
        total_way2_succeed, total_way2_failed = 0, 0
        self._stop_flag = False

        try:
            if self.course_plans:
                # 多课程：逐门课程按各自的章节选择执行
                for index, plan in enumerate(self.course_plans):
                    if self._stop_flag:
                        break
                    course_name = plan.get("course_name") or plan.get("cid") or f"课程 {index + 1}"
                    self.progress_update.emit(
                        "unit_start",
                        f"\n===== 课程 {index + 1}/{len(self.course_plans)}: {course_name} =====",
                    )
                    result = self.run_one_course(
                        plan.get("cid"), plan.get("uid"), plan.get("classid"),
                        plan.get("chapters") or [], plan.get("fallback_units") or [],
                    )
                    total_way1_succeed += result[0]
                    total_way1_failed += result[1]
                    total_way2_succeed += result[2]
                    total_way2_failed += result[3]
                    self.progress_update.emit(
                        "unit_finish",
                        f"===== 课程 {index + 1}/{len(self.course_plans)} 处理完成 =====\n",
                    )
            else:
                # 单课程（兼容旧调用）
                unit_indices = self.unit_idx if isinstance(self.unit_idx, list) else [self.unit_idx]
                result = self.run_one_course(
                    self.cid, self.uid, self.classid,
                    self.selected_chapters, unit_indices,
                )
                total_way1_succeed, total_way1_failed = result[0], result[1]
                total_way2_succeed, total_way2_failed = result[2], result[3]

            result = {
                "way1_succeed": total_way1_succeed,
                "way1_failed": total_way1_failed,
                "way2_succeed": total_way2_succeed,
                "way2_failed": total_way2_failed,
            }
            self.study_finished.emit(result)

        except Exception as e:
            self.progress_update.emit("error", f"学习过程中发生错误: {str(e)}")
    
    def stop(self):
        """停止学习"""
        self._stop_flag = True


class TimeStudyThread(QThread):
    """刷时长线程 - 支持并发刷多个课程，按单元总时长分配"""

    progress_update = pyqtSignal(str, str)
    study_finished = pyqtSignal(dict)

    def __init__(
        self, client: WeLearnClient, cid, uid, classid, unit_idx,
        total_minutes, random_range, current_units, max_concurrent=10,
        selected_chapters=None, course_plans=None,
    ):
        super().__init__()
        self.client = client
        self.cid = cid
        self.uid = uid
        self.classid = classid
        self.unit_idx = unit_idx
        self.total_minutes = total_minutes  # 所有选中章节平分的总分钟数
        self.random_range = random_range    # 随机扰动分钟数
        self.current_units = current_units
        self.max_concurrent = max_concurrent
        # 界面勾选的具体章节（叶子 dict 列表）；为 None 时退回按单元整取
        self.selected_chapters = selected_chapters
        # 多课程计划：[{course, cid, uid, classid, chapters, fallback_units}]
        # 提供时优先按计划逐课程收集章节，忽略上面的单课程参数
        self.course_plans = course_plans
        self._stop_flag = False
        self.per_course_time = 0  # 每课程秒数，在处理单元时计算

    def calculate_unit_time(self, course_count):
        """计算单元总时间和每课程时间"""
        # 添加随机扰动
        actual_minutes = self.total_minutes + random.randint(-self.random_range, self.random_range)
        actual_minutes = max(1, actual_minutes)  # 确保至少1分钟
        total_seconds = actual_minutes * 60
        
        # 平分到每个课程
        self.per_course_time = total_seconds // course_count if course_count > 0 else total_seconds
        return actual_minutes, self.per_course_time

    def study_single_course(self, job):
        """刷单个课程的时长。job = {"cid", "uid", "chapter"}"""
        if self._stop_flag:
            return False

        chapter = job["chapter"]
        cid = job.get("cid") or self.cid
        uid = job.get("uid") or self.uid
        course_location = chapter.get("location", "未知课程")
        learning_time = self.per_course_time

        self.progress_update.emit(
            "start", f"[并发刷时长] {course_location} - {learning_time}秒"
        )

        success = self.client.simulate_time(cid, uid, chapter["id"], learning_time)
        
        if success:
            self.progress_update.emit(
                "finish", f"[完成] {course_location} - {learning_time}秒"
            )
        else:
            self.progress_update.emit("error", f"[失败] {course_location}")
        
        return success

    def process_unit_concurrent(self, unit_index):
        """并发处理一个单元的所有课程"""
        from concurrent.futures import ThreadPoolExecutor, as_completed
        
        success_count, fail_count = 0, 0

        try:
            success, leaves, message = self.client.get_sco_leaves(
                self.cid, self.uid, self.classid, unit_index
            )
            if not success:
                self.progress_update.emit("error", f"获取单元详情失败: {message}")
                return 0, 0

            # 过滤可见的课程
            visible_chapters = [
                ch for ch in leaves 
                if ch.get("isvisible") != "false"
            ]
            
            if not visible_chapters:
                self.progress_update.emit("skip", "该单元没有可刷的课程")
                return 0, 0
            
            # 计算每课程时间
            actual_minutes, per_course_seconds = self.calculate_unit_time(len(visible_chapters))
            
            self.progress_update.emit(
                "info", f"发现 {len(visible_chapters)} 个课程，单元总时长 {actual_minutes} 分钟，每课程 {per_course_seconds} 秒，{self.max_concurrent} 并发"
            )

            # 使用线程池并发刷
            with ThreadPoolExecutor(max_workers=self.max_concurrent) as executor:
                futures = {
                    executor.submit(
                        self.study_single_course,
                        {"cid": self.cid, "uid": self.uid, "chapter": ch},
                    ): ch
                    for ch in visible_chapters
                }
                
                for future in as_completed(futures):
                    if self._stop_flag:
                        executor.shutdown(wait=False, cancel_futures=True)
                        break
                    
                    if future.result():
                        success_count += 1
                    else:
                        fail_count += 1

        except Exception as e:
            self.progress_update.emit(
                "error", f"处理单元 {unit_index + 1} 时发生错误: {str(e)}"
            )

        return success_count, fail_count

    def run(self):
        from concurrent.futures import ThreadPoolExecutor, as_completed
        
        total_success, total_fail = 0, 0
        self._stop_flag = False

        try:
            # unit_idx 现在是一个列表
            unit_indices = self.unit_idx if isinstance(self.unit_idx, list) else [self.unit_idx]

            # 第一步：收集要刷时长的课程，统一包装成 job 以支持多课程
            all_jobs = []

            def add_chapters(cid, uid, chapters, label=""):
                picked = [ch for ch in chapters if ch.get("isvisible") != "false"]
                skipped = len(chapters) - len(picked)
                msg = f"使用界面选定的 {len(picked)} 个章节"
                if label:
                    msg += f"（{label}）"
                if skipped:
                    msg += f"（跳过 {skipped} 个不可见）"
                self.progress_update.emit("info", msg)
                all_jobs.extend(
                    {"cid": cid, "uid": uid, "chapter": ch} for ch in picked
                )

            if self.course_plans:
                # 多课程：逐门课程收集
                for index, plan in enumerate(self.course_plans):
                    if self._stop_flag:
                        break
                    plan_cid = plan.get("cid")
                    plan_uid = plan.get("uid")
                    plan_classid = plan.get("classid")
                    course_name = plan.get("course_name") or plan_cid or f"课程 {index + 1}"
                    self.progress_update.emit(
                        "info",
                        f"课程 {index + 1}/{len(self.course_plans)}: {course_name}",
                    )

                    add_chapters(
                        plan_cid, plan_uid, plan.get("chapters") or [],
                        label=course_name,
                    )

                    for unit_index in plan.get("fallback_units") or []:
                        if self._stop_flag:
                            break
                        success, leaves, message = self.client.get_sco_leaves(
                            plan_cid, plan_uid, plan_classid, unit_index
                        )
                        if success:
                            visible = [ch for ch in leaves if ch.get("isvisible") != "false"]
                            all_jobs.extend(
                                {"cid": plan_cid, "uid": plan_uid, "chapter": ch}
                                for ch in visible
                            )
                            self.progress_update.emit(
                                "info",
                                f"  {course_name} 单元 {unit_index + 1}: 发现 {len(visible)} 个课程",
                            )
                        else:
                            self.progress_update.emit(
                                "error",
                                f"  {course_name} 单元 {unit_index + 1}: 获取失败 - {message}",
                            )
            else:
                # 单课程（兼容旧调用）
                if self.selected_chapters is not None:
                    add_chapters(self.cid, self.uid, self.selected_chapters)

                if unit_indices:
                    self.progress_update.emit("info", f"正在收集 {len(unit_indices)} 个单元的课程信息...")

                    for unit_index in unit_indices:
                        if self._stop_flag:
                            break

                        success, leaves, message = self.client.get_sco_leaves(
                            self.cid, self.uid, self.classid, unit_index
                        )

                        if success:
                            visible = [ch for ch in leaves if ch.get("isvisible") != "false"]
                            all_jobs.extend(
                                {"cid": self.cid, "uid": self.uid, "chapter": ch}
                                for ch in visible
                            )
                            self.progress_update.emit("info", f"单元 {unit_index + 1}: 发现 {len(visible)} 个课程")
                        else:
                            self.progress_update.emit("error", f"单元 {unit_index + 1}: 获取失败 - {message}")

            if not all_jobs:
                self.progress_update.emit("error", "没有找到可刷的课程")
                return

            # 第二步：计算每课程时间
            actual_minutes, per_course_seconds = self.calculate_unit_time(len(all_jobs))
            self.progress_update.emit(
                "info",
                f"总共 {len(all_jobs)} 个课程，总时长 {actual_minutes} 分钟，每课程 {per_course_seconds} 秒"
            )
            if per_course_seconds > 1800:
                self.progress_update.emit(
                    "info",
                    "提示：本课程实测上限 1800 秒（timelitsec），超出部分可能不计入",
                )
            self.progress_update.emit(
                "info", 
                f"开始并发刷时长 (并发数: {self.max_concurrent})..."
            )
            
            # 第三步：并发处理所有课程
            with ThreadPoolExecutor(max_workers=self.max_concurrent) as executor:
                futures = {
                    executor.submit(self.study_single_course, job): job
                    for job in all_jobs
                }
                
                for future in as_completed(futures):
                    if self._stop_flag:
                        executor.shutdown(wait=False, cancel_futures=True)
                        break
                    
                    if future.result():
                        total_success += 1
                    else:
                        total_fail += 1

            result = {
                "way1_succeed": total_success,
                "way1_failed": total_fail,
                "way2_succeed": total_success,
                "way2_failed": total_fail,
            }
            self.study_finished.emit(result)

        except Exception as e:
            self.progress_update.emit("error", f"刷时长过程中发生错误: {str(e)}")
    
    def stop(self):
        """停止刷时长"""
        self._stop_flag = True

