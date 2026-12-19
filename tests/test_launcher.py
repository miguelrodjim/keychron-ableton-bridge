import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER_SRC = REPO_ROOT / "Start_Keychron_MIDI.command"


def write_executable(path, content):
    path.write_text(content, encoding="utf-8")
    os.chmod(path, 0o755)


class TestLauncherScript(unittest.TestCase):
    def _prepare_workdir(self, tmpdir, with_requirements=True):
        work = Path(tmpdir)
        launcher = work / "Start_Keychron_MIDI.command"
        shutil.copy2(LAUNCHER_SRC, launcher)
        os.chmod(launcher, 0o755)
        if with_requirements:
            (work / "requirements.txt").write_text(
                "mido>=1.3.0\npython-rtmidi>=1.5.0\npynput>=1.7.0\n",
                encoding="utf-8",
            )
        return work, launcher

    def test_fails_when_requirements_txt_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _, launcher = self._prepare_workdir(tmpdir, with_requirements=False)
            result = subprocess.run(
                [str(launcher), "--setup-only"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Missing requirements file", result.stderr)

    def test_recovers_incomplete_venv_and_syncs_requirements_stamp(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            work, launcher = self._prepare_workdir(tmpdir)
            # Simulate an interrupted/incomplete venv directory with no binaries.
            (work / "venv").mkdir()
            log_file = work / "pip_calls.log"

            # Provide a fake python3 in PATH that creates a fake venv with working python/pip.
            fake_bin = work / "fake_bin"
            fake_bin.mkdir()
            write_executable(
                fake_bin / "python3",
                f"""#!/bin/bash
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
    mkdir -p "$3/bin"
    cat > "$3/bin/python" <<'EOF'
#!/bin/bash
exit 0
EOF
    chmod +x "$3/bin/python"
    cat > "$3/bin/pip" <<'EOF'
#!/bin/bash
echo "$@" >> "{log_file}"
exit 0
EOF
    chmod +x "$3/bin/pip"
    exit 0
fi
exit 1
""",
            )

            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env['PATH']}"

            # First run: recovers incomplete venv, runs pip install -r, writes stamp.
            res1 = subprocess.run(
                [str(launcher), "--setup-only"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(res1.returncode, 0, msg=res1.stdout + res1.stderr)
            self.assertIn("Incomplete virtual environment detected", res1.stdout)
            self.assertTrue((work / "venv" / ".requirements.sha256").is_file())
            calls = log_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(calls), 1)
            self.assertIn("install -r", calls[0])

            # Second run with unchanged requirements.txt: skips pip install.
            res2 = subprocess.run(
                [str(launcher), "--setup-only"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(res2.returncode, 0, msg=res2.stdout + res2.stderr)
            self.assertEqual(len(log_file.read_text(encoding="utf-8").splitlines()), 1)

            # Modify requirements.txt: triggers re-sync via pip install -r.
            (work / "requirements.txt").write_text(
                "mido>=1.3.1\npython-rtmidi>=1.5.0\npynput>=1.7.0\n",
                encoding="utf-8",
            )
            res3 = subprocess.run(
                [str(launcher), "--setup-only"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(res3.returncode, 0, msg=res3.stdout + res3.stderr)
            self.assertEqual(len(log_file.read_text(encoding="utf-8").splitlines()), 2)

    def test_failed_pip_install_exits_nonzero_without_writing_stamp(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            work, launcher = self._prepare_workdir(tmpdir)
            venv_bin = work / "venv" / "bin"
            venv_bin.mkdir(parents=True)
            write_executable(venv_bin / "python", "#!/bin/bash\nexit 1\n")
            write_executable(venv_bin / "pip", "#!/bin/bash\necho 'install failed' >&2\nexit 2\n")

            res = subprocess.run(
                [str(launcher), "--setup-only"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertFalse((work / "venv" / ".requirements.sha256").exists())


if __name__ == "__main__":
    unittest.main()
