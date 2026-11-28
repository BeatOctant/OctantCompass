"""`launch`: OctantCompass in front of the game's own command, as a Steam launch option (`octantcompass launch
%command%`).

The command after `launch` is run as it is given: the game, or anything the player puts before it (taskset, a capture
tool, their own wrapper). OctantCompass does not look at what it is. While it runs, the host is started the way the
window starts it, unless one already answers; when the command ends, the host is stopped only if this `launch`
started it, so a host from the login entry or the window keeps running. The game is never held up for the host: it
starts at once, and a host that cannot start leaves its reason in start.log for the window."""

import signal
import subprocess
import sys
import threading

from .frozen import system_environment
from .manager import Manager, Refused
from .window import hide_console

# How long a host this `launch` started may take to stop when asked, before it is ended.
STOP_SECONDS = 10
# Signals the command gets when this process gets them (Steam's Stop, a closed terminal).
FORWARDED = ("SIGTERM", "SIGINT", "SIGHUP")


def launch(places, command, serve_arguments=()):
    """Run command (a list) with the host running beside it. -> the command's exit code; 128 + the signal's number
    when a signal ended it, as a shell says."""
    hide_console()  # Steam starts the Windows executable with a console of its own
    manager = Manager(places, serve_arguments)
    starting = threading.Thread(target=start_host, args=(manager,), daemon=True)
    starting.start()
    try:
        game = subprocess.Popen(command, env=system_environment())
    except OSError as exc:
        print(f"octantcompass launch: {command[0]} could not be started: {exc}", file=sys.stderr)
        code = 127
    else:
        code = wait(game)
    starting.join()
    stop_host(manager)
    return code


def start_host(manager):
    try:
        manager.start()
    except (OSError, ValueError, Refused):
        pass  # the window shows why a host does not run; the game goes on without recommendations


def wait(game):
    """Wait for the command, passing on the signals that would end this process."""
    previous = {}
    for name in FORWARDED:
        number = getattr(signal, name, None)
        if number is not None:
            previous[number] = signal.signal(number, lambda signum, frame: game.send_signal(signum))
    try:
        code = game.wait()
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    return 128 - code if code < 0 else code


def stop_host(manager):
    """Stop the host this `launch` started, if it still runs: asked as the window asks, ended if it does not stop.
    A host that ended by itself (another one already answered) or that this `launch` did not start is left alone.
    When the one answering is another host (this one's still waits for it to finish starting), only this one's
    process is ended."""
    process = manager.process
    if process is None or process.poll() is not None:
        return
    if answering_is(manager, process):
        try:
            manager.host("/manage/stop", {})
        except Refused:
            pass
        try:
            process.wait(STOP_SECONDS)
            return
        except subprocess.TimeoutExpired:
            pass
    process.terminate()
    process.wait()


def answering_is(manager, process):
    """Whether the host that answers is process: itself, or the inner process of the standalone executable."""
    try:
        code, status = manager.host("/manage/status")
    except Refused:
        return False
    return code == 200 and process.pid in (status.get("pid"), status.get("parentPid"))
