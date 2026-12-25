"""Own a release lock by UID and token; never delete a replacement object."""

from __future__ import annotations

import json
import os
import socket
import sys
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Callable, Iterator

LOCK = "lkm-release-lock"
OWNER = "lkm.dev/release-owner"
NAMESPACE = "lkm"


def delete_uid(command: Callable, resource: str, name: str, uid: str, *, version: str | None = None) -> None:
    if resource not in {"jobs", "configmaps"}:
        raise ValueError("unsupported conditional delete resource")
    api = "/apis/batch/v1" if resource == "jobs" else "/api/v1"
    preconditions = {"uid": uid}
    if version is not None:
        preconditions["resourceVersion"] = version
    command(
        "delete", "--raw", f"{api}/namespaces/{NAMESPACE}/{resource}/{name}",
        "-f", "-", "--request-timeout=15s",
        data={
            "apiVersion": "v1", "kind": "DeleteOptions",
            "preconditions": preconditions,
            "propagationPolicy": "Foreground" if resource == "jobs" else "Background",
        },
    )


class Session:
    def __init__(self, command: Callable, overlay: str) -> None:
        self.command = command
        self.overlay = overlay
        self.owner = uuid.uuid4().hex
        self.uid: str | None = None

    def acquire(self) -> None:
        raw = self.command("create", "-f", "-", "-o", "json", "--request-timeout=15s", data={
            "apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": LOCK, "namespace": NAMESPACE, "labels": {
                "app.kubernetes.io/part-of": "lkm",
            }},
            "data": {
                "owner": self.owner, "overlay": self.overlay, "phase": "preflight",
                "pid": str(os.getpid()),
                "hostname": socket.gethostname(),
                "startedAt": datetime.now(timezone.utc).isoformat(),
            },
        })
        result = json.loads(raw)
        self.uid = result.get("metadata", {}).get("uid")
        if not self.uid:
            raise RuntimeError("发布锁创建结果缺少 UID，已停止发布并保留现场")

    def check(self) -> dict:
        raw = self.command(
            "get", f"configmap/{LOCK}", "--ignore-not-found", "-o", "json",
            "--request-timeout=15s",
        )
        current = json.loads(raw) if raw else {}
        meta = current.get("metadata", {})
        if (
            not self.uid or meta.get("uid") != self.uid or meta.get("deletionTimestamp")
            or current.get("data", {}).get("owner") != self.owner
        ):
            raise RuntimeError("发布锁已丢失或所有权发生变化，停止后续操作")
        return current

    def phase(self, value: str) -> None:
        current = self.check()
        patch = {
            "metadata": {
                "uid": self.uid, "resourceVersion": current["metadata"]["resourceVersion"],
            },
            "data": {"phase": value},
        }
        self.command(
            "patch", f"configmap/{LOCK}", "--type=merge", "-p", json.dumps(patch),
            "--request-timeout=15s",
        )

    def write(self, *args: str, data: dict | None = None) -> str:
        self.check()
        return self.command(*args, data=data)

    def release(self) -> None:
        current = self.check()
        delete_uid(
            self.command, "configmaps", LOCK, current["metadata"]["uid"],
            version=current["metadata"]["resourceVersion"],
        )


CURRENT: ContextVar[Session | None] = ContextVar("lkm_release_session", default=None)


def require() -> Session:
    session = CURRENT.get()
    if session is None:
        raise RuntimeError("未持有发布锁，拒绝变更集群")
    return session


def check() -> None:
    session = CURRENT.get()
    if session is not None:
        session.check()


@contextmanager
def hold(command: Callable, overlay: str) -> Iterator[Session]:
    if CURRENT.get() is not None:
        raise RuntimeError("同一上下文不允许嵌套发布")
    session = Session(command, overlay)
    # Failed acquisition must never enter the cleanup path of another owner.
    session.acquire()
    token = CURRENT.set(session)
    try:
        yield session
    finally:
        failed = sys.exc_info()[0] is not None
        CURRENT.reset(token)
        try:
            session.release()
        except Exception as exc:
            if not failed:
                raise RuntimeError("发布结束但锁清理失败，请核对所有权后处理残留锁") from exc
            print(
                "发布失败后锁清理未完成，保留原始错误；请核对锁所有权和运行中的 Job",
                file=sys.stderr,
            )
