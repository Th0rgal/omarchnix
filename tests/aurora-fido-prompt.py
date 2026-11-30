"""Exercise the packaged notifier and the prompt lifetime without a sensor."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from aurora_fido.touchid import Notifier, publish_prompt


class PromptTest(unittest.TestCase):
    def test_notifier_has_all_helpers(self):
        path = Notifier()._env(os.getuid())["PATH"]
        for command in ("setpriv", "notify-send", "gdbus"):
            self.assertIsNotNone(shutil.which(command, path=path), command)

    def test_only_the_current_claim_is_locked(self):
        uid = os.getuid()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / f"prompt-{uid}"
            for title in ("Sign in to SSH", "Register a passkey"):
                owner = publish_prompt(uid, title, directory)
                self.assertIsNotNone(owner)
                # POSIX locks belong to the process. Check from a different
                # process, as the unprivileged monitor does.
                probe = [sys.executable, "-c",
                         "import fcntl, sys; f=open(sys.argv[1]); "
                         "fcntl.lockf(f, fcntl.LOCK_SH | fcntl.LOCK_NB)", str(path)]
                try:
                    self.assertEqual(subprocess.check_output(["cat", path], text=True), title)
                    self.assertEqual(path.stat().st_mode & 7, 0)
                    locked = subprocess.run(probe, capture_output=True, text=True)
                    self.assertIn("BlockingIOError", locked.stderr)
                finally:
                    os.close(owner)
                # Process death can leave a file. The unlocked title is ignored.
                subprocess.run(probe, check=True)


if __name__ == "__main__":
    unittest.main()
