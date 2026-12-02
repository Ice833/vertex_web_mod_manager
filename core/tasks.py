"""轻量后台任务注册表：HTTP 请求里启动长任务，前端轮询进度。"""
import threading
import traceback
import uuid
from datetime import datetime, timezone


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Tasks:
    def __init__(self, keep: int = 50):
        self._lock = threading.Lock()
        self._tasks = {}
        self._order = []
        self._keep = keep

    def run(self, name: str, fn) -> str:
        task_id = uuid.uuid4().hex[:12]
        record = {"id": task_id, "name": name, "status": "running",
                  "started": _now(), "finished": "", "result": None, "error": "",
                  "progress": {"current": 0, "total": 0, "message": ""}}
        with self._lock:
            self._tasks[task_id] = record
            self._order.append(task_id)
            self._trim()

        def progress(current=0, total=0, message=""):
            with self._lock:
                rec = self._tasks.get(task_id)
                if rec:
                    rec["progress"] = {"current": current, "total": total,
                                       "message": message}

        def runner():
            try:
                result = fn(progress)
                with self._lock:
                    self._tasks[task_id].update(status="done", result=result,
                                                finished=_now())
            except Exception as e:
                with self._lock:
                    self._tasks[task_id].update(status="failed", error=str(e),
                                                finished=_now())
                traceback.print_exc()

        threading.Thread(target=runner, name=f"task-{name}-{task_id}",
                         daemon=True).start()
        return task_id

    def _trim(self):
        while len(self._order) > self._keep:
            old = self._order.pop(0)
            self._tasks.pop(old, None)

    def get(self, task_id: str):
        with self._lock:
            rec = self._tasks.get(task_id)
            return dict(rec) if rec else None

    def cleanup_orphans(self):
        """启动时把上次残留的 running 标记为中断。"""
        with self._lock:
            self._tasks.clear()
            self._order.clear()
