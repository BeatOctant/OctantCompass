import subprocess
import sys

import pytest

import octantcompass.cli as cli
import octantcompass.launch as launch


class FakeManager:
    """Stands for the window's Manager: start() spawns `host` (or nothing, when a host already answered)."""

    def __init__(self, host=None, answering=None):
        self.answering = answering
        self.host_process = host
        self.process = None
        self.calls = []

    def __call__(self, places, serve_arguments=()):
        self.serve_arguments = list(serve_arguments)
        return self

    def start(self):
        self.process = self.host_process
        return {"ok": True, "problem": None}

    def host(self, path, body=None):
        if path == "/manage/status":
            # The answering host: this one's, unless another one answered first.
            answering = self.answering if self.answering is not None else self.process
            return 200, {"pid": 1 if answering is None else answering.pid, "parentPid": 1}
        self.calls.append(path)
        if self.process is not None:
            self.process.terminate()
        return 200, {"stopping": True}


def python(code):
    return [sys.executable, "-c", code]


def test_the_command_runs_as_given_and_its_exit_code_is_returned(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "Manager", FakeManager())
    out = tmp_path / "args"
    command = python(f"import sys; open({str(out)!r}, 'w').write(' '.join(sys.argv[1:])); sys.exit(7)")
    assert launch.launch(tmp_path, command + ["-x", "--port", "5", "%command%"]) == 7
    assert out.read_text() == "-x --port 5 %command%"


def test_a_host_this_started_is_stopped_when_the_command_ends(tmp_path, monkeypatch):
    host = subprocess.Popen(python("import time; time.sleep(60)"))
    manager = FakeManager(host)
    monkeypatch.setattr(launch, "Manager", manager)
    try:
        assert launch.launch(tmp_path, python("pass"), ["--port", "1"]) == 0
        assert manager.calls == ["/manage/stop"]
        assert host.poll() is not None
        assert manager.serve_arguments == ["--port", "1"]
    finally:
        host.kill()


def test_a_host_that_already_ran_is_left_running(tmp_path, monkeypatch):
    manager = FakeManager(None)
    monkeypatch.setattr(launch, "Manager", manager)
    assert launch.launch(tmp_path, python("pass")) == 0
    assert manager.calls == []


def test_a_host_that_ended_by_itself_is_not_asked_to_stop(tmp_path, monkeypatch):
    # Another host answered first: the one this started ended at once, and the other one is not this one's to stop.
    host = subprocess.Popen(python("pass"))
    host.wait()
    manager = FakeManager(host)
    monkeypatch.setattr(launch, "Manager", manager)
    assert launch.launch(tmp_path, python("pass")) == 0
    assert manager.calls == []


def test_another_host_that_answered_first_is_not_stopped(tmp_path, monkeypatch):
    # This one's host still waits for the other one to finish starting: only this one's process is ended.
    host = subprocess.Popen(python("import time; time.sleep(60)"))
    other = subprocess.Popen(python("import time; time.sleep(60)"))
    manager = FakeManager(host, answering=other)
    monkeypatch.setattr(launch, "Manager", manager)
    try:
        assert launch.launch(tmp_path, python("pass")) == 0
        assert manager.calls == []
        assert host.poll() is not None and other.poll() is None
    finally:
        host.kill()
        other.kill()


@pytest.mark.skipif(sys.platform == "win32", reason="signals")
def test_a_signal_that_ends_the_command_is_returned_as_a_shell_says():
    game = subprocess.Popen(python("import os, signal; os.kill(os.getpid(), signal.SIGTERM)"))
    assert launch.wait(game) == 128 + 15


def test_a_command_that_cannot_start_still_stops_the_host(tmp_path, monkeypatch):
    host = subprocess.Popen(python("import time; time.sleep(60)"))
    manager = FakeManager(host)
    monkeypatch.setattr(launch, "Manager", manager)
    try:
        assert launch.launch(tmp_path, [str(tmp_path / "no-such-game")]) == 127
        assert manager.calls == ["/manage/stop"]
    finally:
        host.kill()


def test_launch_takes_everything_after_it_as_the_command(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "launch", lambda places, program, serve_arguments: seen.append((program, serve_arguments)) or 3)
    assert cli.main(["launch", "--data-dir", str(tmp_path), "--port", "1", "taskset", "-c", "2", "game", "--port", "9"]) == 3
    assert cli.main(["launch", "--data-dir", str(tmp_path), "--", "game", "--", "-x"]) == 3
    assert seen == [(["taskset", "-c", "2", "game", "--port", "9"], ["--port", "1"]), (["game", "--", "-x"], [])]


def test_launch_without_a_command_says_how_to_use_it(tmp_path, capsys):
    with pytest.raises(SystemExit) as exit:
        cli.main(["launch", "--data-dir", str(tmp_path)])
    assert exit.value.code == 2
    assert "%command%" in capsys.readouterr().err
