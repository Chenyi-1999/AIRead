"""Exercise the Windows parent-exit path without a model or a user process."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from studio.child_lifetime import own_child


class ChildLifetime(unittest.TestCase):
    def test_unable_to_attach_does_not_leave_an_unowned_child(self):
        child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"],
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with patch("studio.child_lifetime.guard_child", side_effect=OSError("guard unavailable")):
            with self.assertRaisesRegex(OSError, "unavailable"), own_child(child):
                self.fail("must never enter an unguarded synthesis")
        self.assertIsNotNone(child.poll())

    @unittest.skipUnless(os.name == "nt", "Windows job object")
    def test_abrupt_parent_exit_releases_only_its_owned_child(self):
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        body = """
from studio.child_lifetime import own_child
import os, sys, subprocess
child = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(45)'],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=subprocess.CREATE_NO_WINDOW)
with own_child(child):
    print(child.pid, flush=True)
    if sys.stdin.readline().strip() == 'exit':
        os._exit(37)
"""
        directory = Path(__file__).resolve().parents[2]
        peer = subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"],
                                stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(peer.communicate, timeout=8)
        with subprocess.Popen([sys.executable, "-c", body], cwd=directory, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW) as host:
            pid = int(host.stdout.readline())
            handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE only
            try:
                self.assertTrue(handle)
                self.assertEqual(kernel.WaitForSingleObject(handle, 0), 258)  # WAIT_TIMEOUT
                host.communicate("exit\n", timeout=10)
                self.assertEqual(host.returncode, 37)
                self.assertEqual(kernel.WaitForSingleObject(handle, 6000), 0)
                self.assertIsNone(peer.poll())
            finally:
                if handle:
                    kernel.CloseHandle(handle)
                if host.poll() is None:
                    host.communicate(timeout=8)


if __name__ == "__main__":
    unittest.main()
