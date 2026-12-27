"""Run web and dispatch as separate OS processes on one free Render instance.

On child exit, shut down both and exit nonzero so the host can restart them.
For paid deployments set SUPERVISE_DISPATCH=false and run the worker separately.
"""
import os
import signal
import subprocess
import sys
import time


def main():
    children = []
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True
        for child in children:
            if child.poll() is None:
                child.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    def start(*args):
        child = subprocess.Popen([sys.executable, *args])
        children.append(child)
        return child

    try:
        for command in (("manage.py", "deploy_migrate"), ("manage.py", "collectstatic", "--noinput")):
            code = start(*command).wait()
            if stopping or code:
                return code or 0
        if os.getenv("SUPERVISE_DISPATCH", "true").lower() == "true":
            start("manage.py", "dispatch_worker")
        start("-m", "uvicorn", "config.asgi:application", "--host", "0.0.0.0", "--port", os.getenv("PORT", "10000"), "--no-proxy-headers")
        active = [child for child in children if child.poll() is None]
        if len(active) != (2 if os.getenv("SUPERVISE_DISPATCH", "true").lower() == "true" else 1):
            return 1
        while not stopping:
            if any(child.poll() is not None for child in active):
                print("A service process exited; stopping the instance.", flush=True)
                return 1
            time.sleep(.25)
        return 0
    finally:
        stop(None, None)
        for child in children:
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    raise SystemExit(main())
