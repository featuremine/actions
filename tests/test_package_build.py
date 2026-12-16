# COPYRIGHT (c) 2026 by Featuremine Corporation.
#
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Exercise build action shell commands without installing or publishing packages.

Run: python -m unittest discover -s tests -p test_package_build.py -v
Requires PyYAML and Bash.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ACTION = yaml.safe_load((ROOT / "package/build/action.yml").read_text())
GIT_BASH = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
BASH = str(GIT_BASH) if os.name == "nt" and GIT_BASH.exists() else shutil.which("bash")
STEPS = ACTION["runs"]["steps"]


def step_named(prefix):
    return next(step for step in STEPS if step.get("name", "").startswith(prefix))


class PackageBuildTest(unittest.TestCase):
    def run_step(self, prefix, *, runner="Windows", extra_options="", real=False,
                 fail=False, cwd=None, **variables):
        step = step_named(prefix)
        script = step["run"].replace("${{ inputs.extra_options }}", extra_options)
        env = dict(os.environ, RUNNER_OS=runner, workspace="C:/workspace with spaces",
                   GENERATOR="", BUILD_TYPE="Release", BUILD_WHEEL="true",
                   BUILD_DOCS="false", JOBS="2", CMAKE_VERSION="4.3.0")
        env.update(variables)
        if not real:
            # Bash functions preserve argument boundaries and also work on Windows.
            script = r"""
record() { printf '%s\0' "$@"; return "${FAIL_COMMAND:-0}"; }
cmake() { record cmake "$@"; }
ctest() { record ctest "$@"; }
python() { record python "$@"; }
python3() { record python3 "$@"; }
""" + script
        if fail:
            env["FAIL_COMMAND"] = "7"
        result = subprocess.run([BASH, "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                                env=env, cwd=cwd, capture_output=True)
        if not fail:
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        return result

    def args(self, prefix, **kwargs):
        return self.run_step(prefix, **kwargs).stdout.decode().rstrip("\0").split("\0")

    def test_windows_generator_and_paths_with_spaces(self):
        args = self.args("Configure", GENERATOR="Visual Studio 18 2026",
                         extra_options='-DBUILD_SHARED_LIBS=ON -DTEST_PATH="some path"')
        self.assertEqual(args[:9], ["cmake", "-S", "C:/workspace with spaces", "-B",
                                   "C:/workspace with spaces/build", "-G",
                                   "Visual Studio 18 2026", "-A", "x64"])
        for expected in ["-DBUILD_TESTING=ON", "-DBUILD_WHEEL=ON",
                         "-DBUILD_DOCUMENTATION=OFF", "-DBUILD_SHARED_LIBS=ON",
                         "-DOPENSSL_ROOT_DIR=C:/Program Files/OpenSSL",
                         "-DTEST_PATH=some path"]:
            self.assertIn(expected, args)

    def test_default_generator_and_boolean_inputs(self):
        for runner in ("Windows", "Linux", "macOS"):
            with self.subTest(runner=runner):
                args = self.args("Configure", runner=runner, BUILD_DOCS="true", BUILD_WHEEL="false")
                self.assertNotIn("-G", args)
                self.assertEqual("-A" in args, runner == "Windows")
                for expected in ["-DBUILD_WHEEL=OFF", "-DBUILD_API_DOCS=ON",
                                 "-DBUILD_DOCUMENTATION=ON", "-DBUILD_DOCUMENTATION_FORCE=ON"]:
                    self.assertIn(expected, args)

    def test_ninja_does_not_receive_visual_studio_architecture(self):
        args = self.args("Configure", GENERATOR="Ninja")
        self.assertIn("Ninja", args)
        self.assertNotIn("-A", args)

    def test_build_and_test_arguments(self):
        for runner in ("Windows", "Linux", "macOS"):
            with self.subTest(runner=runner):
                self.assertEqual(self.args("Build $", runner=runner, JOBS="4", BUILD_TYPE="Debug"),
                                 ["cmake", "--build", "C:/workspace with spaces/build",
                                  "--config", "Debug", "--parallel", "4"])
                self.assertEqual(self.args("Test $", runner=runner, BUILD_TYPE="Debug"),
                                 ["ctest", "--test-dir", "C:/workspace with spaces/build",
                                  "-C", "Debug", "--output-on-failure"])

    def test_install_uses_selected_python(self):
        for runner in ("Windows", "Linux", "macOS"):
            with self.subTest(runner=runner):
                python = "python" if runner == "Windows" else "python3"
                self.assertEqual(self.args("Install requested CMake", runner=runner),
                                 [python, "-m", "pip", "install", "cmake==4.3.0"])
        self.assertEqual(self.args("Install Windows wheel"),
                         ["python", "-m", "pip", "install", "setuptools", "wheel"])

    def test_requirements_path_with_spaces(self):
        with tempfile.TemporaryDirectory(prefix="action requirements ") as directory:
            requirement = Path(directory) / "python package" / "requirements.txt"
            requirement.parent.mkdir()
            requirement.write_text("wheel\n")
            for runner in ("Windows", "Linux", "macOS"):
                with self.subTest(runner=runner):
                    python = "python" if runner == "Windows" else "python3"
                    self.assertEqual(self.args("Install Python requirements", runner=runner, cwd=directory),
                                     [python, "-m", "pip", "install", "-r",
                                      "./python package/requirements.txt"])
            result = self.run_step("Install Python requirements", cwd=directory, fail=True)
            self.assertEqual(result.returncode, 7)

    def test_failures_stop_the_action(self):
        for prefix in ("Install requested CMake", "Install Windows wheel", "Configure", "Build $", "Test $"):
            with self.subTest(step=prefix):
                self.assertEqual(self.run_step(prefix, fail=True).returncode, 7)

    def test_real_cmake_build_and_ctest(self):
        with tempfile.TemporaryDirectory(prefix="package build test ") as directory:
            workspace = Path(directory)
            (workspace / "CMakeLists.txt").write_text(
                'cmake_minimum_required(VERSION 3.20)\n'
                'project(ActionSmokeTest NONE)\n'
                'enable_testing()\n'
                'add_test(NAME smoke COMMAND "${CMAKE_COMMAND}" -E echo "test passed")\n')
            variables = dict(real=True, workspace=workspace.as_posix(), GENERATOR="" if os.name == "nt" else "Unix Makefiles",
                             runner="Windows" if os.name == "nt" else "Linux",
                             BUILD_WHEEL="false")
            self.run_step("Configure", **variables)
            self.run_step("Build $", **variables)
            result = self.run_step("Test $", **variables)
            self.assertIn(b"100% tests passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
