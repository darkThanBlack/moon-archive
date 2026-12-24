#!/usr/bin/env python3
"""
run_key_capture.py - timed lldb key-capture window for WeChat 4.x (macOS)

Attaches lldb to a running (re-signed, get-task-allow) WeChat process, loads
find_keys_lldb.py (CCCrypt / CCCryptorCreate / CCCryptorCreateWithMode
breakpoints), lets the process run for a bounded window, then sends Ctrl-C,
`process detach` and `quit` so WeChat is left running at full speed.

lldb is run on a pty so it behaves like an interactive terminal: Ctrl-C
returns to the `(lldb)` prompt and commands can be typed afterwards.

Usage:
    python3 run_key_capture.py [--pid PID] [--seconds 90] [--log FILE]

Notes:
    - The breakpoint callback runs inside lldb: every CCCrypt call of the
      target stops all its threads for a moment, so the target feels laggy
      while attached.  Keep the window short (60-120 s).
    - New keys are written to keys.json by find_keys_lldb.py as soon as they
      are verified, independently of this driver.
    - Use --detach-only? no: this driver always detaches after the window.
"""

import argparse
import os
import pty
import select
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def find_wechat_pid():
    try:
        out = subprocess.check_output(["/usr/bin/pgrep", "-x", "WeChat"])
        return int(out.split()[0])
    except (subprocess.CalledProcessError, ValueError, IndexError):
        return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--seconds", type=int, default=90,
                    help="capture window length (default 90)")
    ap.add_argument("--log", default="",
                    help="lldb output log (default: <tmp>/lldb_capture_<ts>.log)")
    ap.add_argument("--script", default=os.path.join(HERE, "find_keys_lldb.py"))
    args = ap.parse_args()

    pid = args.pid or find_wechat_pid()
    if pid <= 0:
        sys.exit("WeChat is not running (no PID)")
    cmd = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "command="]).decode()
    if "WeChat" not in cmd:
        sys.exit("pid %d is not WeChat: %s" % (pid, cmd.strip()[:120]))

    log_path = args.log or os.path.join(
        os.environ.get("TMPDIR", "/tmp"),
        "lldb_capture_%s.log" % time.strftime("%Y%m%d_%H%M%S"))
    log = open(log_path, "w")
    state = {"last_prompt": 0.0}

    def pump(timeout):
        r, _, _ = select.select([master], [], [], timeout)
        if master not in r:
            return
        try:
            data = os.read(master, 65536)
        except OSError:
            return
        if not data:
            return
        text = data.decode("utf-8", "replace")
        log.write(text)
        log.flush()
        if "(lldb)" in text:
            state["last_prompt"] = time.time()

    lldb_args = [
        "/usr/bin/lldb", "-p", str(pid),
        "-o", "command script import %s" % args.script,
        "-o", "process continue",
    ]
    env = os.environ.copy()
    env["WECHAT_DB_DIR"] = env.get("WECHAT_DB_DIR", "")
    env["WECHAT_KEYS_FILE"] = env.get("WECHAT_KEYS_FILE", "")

    child, master = pty.fork()
    if child == 0:
        try:
            os.execvpe("/usr/bin/lldb", lldb_args, env)
        finally:
            os._exit(127)

    print("attached (lldb pid %d -> WeChat pid %d), window %ds, log %s" % (
        child, pid, args.seconds, log_path), flush=True)

    # read the attach banner
    deadline = time.time() + args.seconds
    while time.time() < deadline:
        pump(0.5)

    # window over: Ctrl-C to interrupt, wait for prompt, detach, quit
    os.write(master, b"\x03")
    t_end = time.time() + 10
    while time.time() < t_end and state["last_prompt"] < time.time() - 5:
        pump(0.3)
    os.write(master, b"process detach\n")
    time.sleep(0.7)
    pump(0.3)
    os.write(master, b"quit\n")

    t_end = time.time() + 20
    exited = False
    while time.time() < t_end:
        pump(0.3)
        try:
            wpid, _status = os.waitpid(child, os.WNOHANG)
            if wpid == child:
                exited = True
                break
        except ChildProcessError:
            exited = True
            break
    if not exited:
        print("lldb did not exit in time; sending second Ctrl-C", flush=True)
        os.write(master, b"\x03")
        time.sleep(1.5)
        pump(0.3)
        try:
            os.waitpid(child, os.WNOHANG)
        except ChildProcessError:
            pass
    # final drain
    for _ in range(10):
        pump(0.1)
    log.close()
    print("detached; log at %s" % log_path, flush=True)


if __name__ == "__main__":
    main()
