"""基于 SQLite 的开箱即用持久任务执行器。"""

from __future__ import annotations

import logging
from threading import Event, Thread
from typing import Any, Callable


logger = logging.getLogger(__name__)
TaskHandler = Callable[[dict[str, Any]], None]
FailureHandler = Callable[[dict[str, Any], Exception, bool], None]


class DurableTaskRunner:
    """单工作线程领取持久任务；进程重启后由 SQLite 恢复未完成任务。"""

    def __init__(
        self, store: Any, handlers: dict[str, TaskHandler],
        on_failure: FailureHandler, *, poll_interval: float = 0.1,
        name: str = "durable-document-worker",
    ) -> None:
        self.store = store
        self.handlers = handlers
        self.kinds = tuple(handlers)
        self.on_failure = on_failure
        self.poll_interval = poll_interval
        self._stop = Event()
        self._wake = Event()
        self._thread = Thread(target=self._run_loop, name=name, daemon=True)
        self._thread.start()

    def notify(self) -> None:
        self._wake.set()

    def shutdown(self, wait: bool = True) -> None:
        self._stop.set()
        self._wake.set()
        if wait and self._thread.is_alive():
            self._thread.join(timeout=30)

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            task = self.store.claim_next_task(self.kinds)
            if task is None:
                self._wake.wait(self.poll_interval)
                self._wake.clear()
                continue
            handler = self.handlers.get(task["task_kind"])
            if handler is None:
                error = RuntimeError(f"未知任务类型：{task['task_kind']}")
                retry = self.store.fail_or_retry_task(task["id"], str(error), retryable=False)
                self.on_failure(task, error, retry)
                continue
            try:
                handler(task)
            except Exception as exc:  # 业务错误已经由安全错误层转换，不输出密钥或正文。
                retry = self.store.fail_or_retry_task(
                    task["id"], f"{type(exc).__name__}: {str(exc)[:800]}",
                    retryable=getattr(exc, "retryable", True) is not False,
                )
                self.on_failure(task, exc, retry)
                logger.warning("持久任务 %s 执行失败（retry=%s）：%s", task["id"], retry, type(exc).__name__)
            else:
                self.store.complete_task(task["id"])

