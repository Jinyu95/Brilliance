"""Interpreter selection at the boundary between Brilliance and its workers."""

import os
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from unittest.mock import patch

from brilliance.julia_runtime import _python_julia_environment
from brilliance.research_environment import DEFAULT_RUNTIME_CONFIG, ResearchEnvironment


class WorkerVenvTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.prefix = self.root / ".venv"
        self.builder = venv.EnvBuilder(symlinks=os.name == "posix", with_pip=False)
        self.builder.create(self.prefix)
        entry = "Scripts/python.exe" if os.name == "nt" else "bin/python"
        self.python = self.prefix / entry
        # This fixture tests interpreter selection independently of a Julia installation.
        with patch.object(ResearchEnvironment, "validate"):
            self.runtime = ResearchEnvironment.load(DEFAULT_RUNTIME_CONFIG, source_root=self.root)

    def test_child_imports_from_configured_environment(self):
        # Install a unique module in the venv so using the base interpreter is observable.
        purelib = subprocess.check_output(
            [self.python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
            text=True,
        ).strip()
        (Path(purelib) / "brilliance_worker_venv_probe.py").write_text("", encoding="utf-8")
        prefix = subprocess.check_output(
            [self.runtime.python_executable, "-c",
             "import brilliance_worker_venv_probe, sys; print(sys.prefix)"],
            env=self.runtime.process_environment(), text=True,
        ).strip()
        self.assertEqual(Path(prefix), self.prefix)
        self.assertEqual(self.runtime.python_executable, self.python)

    @unittest.skipUnless(os.name == "posix", "POSIX venv interpreter symlinks")
    def test_shared_executable_is_insufficient_to_identify_a_venv(self):
        sibling = self.root / "sibling"
        self.builder.create(sibling)
        for executable, prefix, expected in (
            (self.python, self.prefix, True),
            (sibling / "bin" / "python", sibling, False),
            (Path(sys._base_executable), Path(sys.base_prefix), False),
        ):
            with self.subTest(prefix=prefix):
                self.assertTrue(self.python.samefile(executable))
                with patch.object(sys, "executable", str(executable)), patch.object(sys, "prefix", str(prefix)):
                    self.assertEqual(self.runtime.is_active_python(), expected)

    def test_julia_metadata_is_looked_up_under_the_configured_venv(self):
        project = self.prefix / "julia_env"
        metadata = project / "pyjuliapkg" / "meta.json"
        metadata.parent.mkdir(parents=True)
        metadata.write_text("{}", encoding="utf-8")
        self.assertEqual(_python_julia_environment({"BRILLIANCE_PYTHON": str(self.python)}), project)
