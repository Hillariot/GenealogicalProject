"""Own one subprocess tree; cancellation/timeout terminates inference before cleanup."""

import asyncio
import os
import signal
import subprocess


async def terminate_tree(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        # PID belongs to this Popen instance, never a discovered external process.
        await asyncio.to_thread(
            subprocess.run,
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    await asyncio.to_thread(process.wait, timeout=15)


async def run_process(args, cwd, timeout):
    logpath = cwd / "process.log"
    with logpath.open("wb") as log:
        env = os.environ.copy()
        env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1")
        process = subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            if os.name == "nt"
            else 0,
            start_new_session=os.name != "nt",
        )
        try:
            async with asyncio.timeout(timeout):
                while process.poll() is None:
                    await asyncio.sleep(0.1)
            return process.returncode
        finally:
            # Shield cleanup even when Worker cancels this task on lost lease.
            cleanup = asyncio.create_task(terminate_tree(process))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise
