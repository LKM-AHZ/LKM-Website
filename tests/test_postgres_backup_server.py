"""The backup supervisor bounds shutdown and cleans up partial startup."""

import importlib.util
import os
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "deploy/k8s/postgres"

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="依赖 POSIX 进程组信号语义"
)


@pytest.fixture
def supervisor(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(
        "postgres_backup_server", SCRIPTS / "backup_server.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Worker:
    pid = 12345

    def __init__(self, outcomes):
        self.returncode = None
        self.outcomes = iter(outcomes)
        self.waits = []

    def poll(self):
        return self.returncode

    def wait(self, *, timeout):
        self.waits.append(timeout)
        result = next(self.outcomes)
        if isinstance(result, BaseException):
            raise result
        self.returncode = result
        return result


def test_stop_targets_process_group_and_escalates_after_grace(supervisor, monkeypatch):
    worker = Worker([subprocess.TimeoutExpired("backup", 90), -signal.SIGKILL])
    sent = []
    monkeypatch.setattr(supervisor.os, "killpg", lambda pid, sig: sent.append((pid, sig)))
    assert supervisor.stop_worker(worker) == -signal.SIGKILL
    assert worker.waits == [90, 5]
    assert sent == [(worker.pid, signal.SIGTERM), (worker.pid, signal.SIGKILL)]


def test_normal_stop_does_not_force_kill(supervisor, monkeypatch):
    worker = Worker([0])
    sent = []
    monkeypatch.setattr(supervisor.os, "killpg", lambda pid, sig: sent.append(sig))
    assert supervisor.stop_worker(worker) == 0
    assert sent == [signal.SIGTERM]
    assert worker.waits == [90]


def test_reaped_worker_is_not_signalled_again(supervisor, monkeypatch):
    worker = Worker([])
    worker.returncode = 7

    def unexpected_signal(*_args):
        pytest.fail("must not signal a reaped process group")

    monkeypatch.setattr(supervisor.os, "killpg", unexpected_signal)
    assert supervisor.stop_worker(worker) == 7
    assert worker.waits == []


@pytest.fixture
def environment(supervisor, monkeypatch):
    events = []
    handlers = {signal.SIGTERM: signal.SIG_DFL, signal.SIGINT: signal.SIG_DFL}

    def install(sig, handler):
        old = handlers[sig]
        handlers[sig] = handler
        return old

    server = SimpleNamespace(
        server_close=lambda: events.append("closed"),
        shutdown=lambda: events.append("shutdown"),
        serve_forever=lambda: None,
    )
    monkeypatch.setattr(supervisor.signal, "signal", install)
    monkeypatch.setattr(supervisor, "ThreadingHTTPServer", lambda *_args: server)
    monkeypatch.setattr(
        supervisor.os, "killpg", lambda pid, sig: events.append((pid, sig)),
    )
    return events, handlers


def test_spawn_failure_closes_exporter_and_restores_signals(
    supervisor, monkeypatch, environment,
):
    events, handlers = environment

    def fail(*_args, **_kwargs):
        raise OSError("spawn failed")

    monkeypatch.setattr(supervisor.subprocess, "Popen", fail)
    with pytest.raises(OSError, match="spawn failed"):
        supervisor.main()
    assert events == ["closed"]
    assert set(handlers.values()) == {signal.SIG_DFL}


def test_thread_start_failure_stops_worker_without_shutdown_deadlock(
    supervisor, monkeypatch, environment,
):
    events, handlers = environment
    worker = Worker([0])
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *_a, **_k: worker)

    def fail():
        raise RuntimeError("thread failed")

    monkeypatch.setattr(
        supervisor.threading, "Thread", lambda **_kwargs: SimpleNamespace(start=fail),
    )
    with pytest.raises(RuntimeError, match="thread failed"):
        supervisor.main()
    assert events == [(worker.pid, signal.SIGTERM), "closed"]
    assert set(handlers.values()) == {signal.SIG_DFL}


def test_signal_during_spawn_is_not_lost(supervisor, monkeypatch, environment):
    events, handlers = environment
    worker = Worker([0])

    def spawn(*_args, **kwargs):
        assert kwargs["start_new_session"] is True
        handlers[signal.SIGTERM](signal.SIGTERM, None)
        return worker

    monkeypatch.setattr(supervisor.subprocess, "Popen", spawn)
    monkeypatch.setattr(
        supervisor.threading, "Thread",
        lambda **_kwargs: SimpleNamespace(start=lambda: None),
    )
    with pytest.raises(SystemExit) as stopped:
        supervisor.main()
    assert stopped.value.code == 0
    assert worker.waits == [90]
    assert events == [(worker.pid, signal.SIGTERM), "shutdown", "closed"]
    assert set(handlers.values()) == {signal.SIG_DFL}
