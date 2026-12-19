"""
Tests for the plugin selection of plugins/conftest.py's pytest_ignore_collect.

Each test runs a real `pytest --collect-only` over a temporary plugins tree that holds a copy of
conftest.py, so the hook is exercised exactly as pytest calls it.

Coverage
--------
- a plugin without version bounds is collected
- a plugin whose py_minversion is above the running Python is not collected
- a plugin whose py_maxversion is below the running Python is not collected
- a plugin whose plugin.yaml cannot be parsed is still collected
- a plugin with a package missing from the environment is skipped and reported with the install command
- requirements that are installed or meant for another Python version skip nothing
- with CI set, or for plugins named in SHNG_TEST_REQUIRED_PLUGINS, a missing package is reported but skips nothing
"""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

import pytest

PLUGINS_DIR = pathlib.Path(__file__).resolve().parents[1]
CORE_DIR = PLUGINS_DIR.parent


class CollectionTestCase(unittest.TestCase):
    """Runs pytest over a temporary plugins tree."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        shutil.copy(PLUGINS_DIR / 'conftest.py', self.root / 'conftest.py')

    def _make_plugin(self, name, plugin_yaml='plugin:\n    version: 1.0.0\n', requirements=None):
        tests_dir = self.root / name / 'tests'
        tests_dir.mkdir(parents=True)
        (self.root / name / 'plugin.yaml').write_text(plugin_yaml)
        (tests_dir / f'test_{name}.py').write_text('def test_x():\n    pass\n')
        if requirements is not None:
            (self.root / name / 'requirements.txt').write_text(requirements)

    def _collect(self, *paths, **extra_env):
        """Run the collection over paths (default: the whole tree); fails with pytest's output if it breaks."""
        env = {k: v for k, v in os.environ.items() if k not in ('CI', 'SHNG_TEST_REQUIRED_PLUGINS')}
        env |= {'PYTHONPATH': str(CORE_DIR), **extra_env}
        result = subprocess.run(
            [sys.executable, '-m', 'pytest', '--collect-only', '-q', '-p', 'no:cacheprovider', *(paths or ['.'])],
            capture_output=True,
            text=True,
            env=env,
            cwd=self.root,
        )
        self.assertIn(
            result.returncode, (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED), result.stdout + result.stderr
        )
        return result.stdout

    def _collected_plugins(self, output=None):
        output = self._collect() if output is None else output
        return sorted({line.split('/')[0] for line in output.splitlines() if '::' in line})


class TestVersionBoundsCollection(CollectionTestCase):
    def test_plugin_without_bounds_is_collected(self):
        self._make_plugin('plain', 'plugin:\n    version: 1.0.0\n')
        self.assertEqual(self._collected_plugins(), ['plain'])

    def test_plugin_requiring_newer_python_is_not_collected(self):
        self._make_plugin('future', "plugin:\n    version: 1.0.0\n    py_minversion: '99.0'\n")
        self.assertEqual(self._collected_plugins(), [])

    def test_plugin_limited_to_older_python_is_not_collected(self):
        self._make_plugin('past', "plugin:\n    version: 1.0.0\n    py_maxversion: '1.0'\n")
        self.assertEqual(self._collected_plugins(), [])

    def test_plugin_with_unparsable_plugin_yaml_is_still_collected(self):
        self._make_plugin('broken', 'plugin: [unclosed\n')
        self.assertEqual(self._collected_plugins(), ['broken'])


class TestMissingRequirements(CollectionTestCase):
    MISSING = 'shng-no-such-package>=1.0\n'

    def test_plugin_with_missing_package_is_skipped_and_reported(self):
        self._make_plugin('plain')
        self._make_plugin('needy', requirements=f'pytest\n{self.MISSING}')
        output = self._collect()
        self.assertEqual(self._collected_plugins(output), ['plain'])
        self.assertIn('NOT TESTED: needy (missing: shng-no-such-package)', output)
        self.assertIn('tools/build_test_requirements.py', output)
        self.assertIn('-m pip install -r requirements/test_plugins.txt', output)

    def test_plugin_named_on_the_command_line_is_skipped_too(self):
        self._make_plugin('needy', requirements=self.MISSING)
        output = self._collect('needy/tests')
        self.assertEqual(self._collected_plugins(output), [])
        self.assertIn('NOT TESTED: needy', output)

    def test_satisfied_and_inapplicable_requirements_skip_nothing(self):
        self._make_plugin(
            'fine',
            requirements="# comment\n\npytest  # inline\nruamel_yaml\nshng-no-such-package;python_version<'3.0'\n",
        )
        output = self._collect()
        self.assertEqual(self._collected_plugins(output), ['fine'])
        self.assertNotIn('missing', output)

    def test_plugin_without_tests_is_not_reported(self):
        self._make_plugin('untested', requirements=self.MISSING)
        (self.root / 'untested/tests/test_untested.py').unlink()
        self.assertNotIn('untested', self._collect())

    def test_ci_skips_nothing_but_reports_the_missing_package(self):
        self._make_plugin('needy', requirements=self.MISSING)
        output = self._collect(CI='true')
        self.assertEqual(self._collected_plugins(output), ['needy'])
        self.assertIn('MISSING PACKAGES: needy (missing: shng-no-such-package)', output)

    def test_required_plugins_are_not_skipped(self):
        self._make_plugin('needy', requirements=self.MISSING)
        self._make_plugin('other', requirements=self.MISSING)
        output = self._collect(SHNG_TEST_REQUIRED_PLUGINS='needy third')
        self.assertEqual(self._collected_plugins(output), ['needy'])
        self.assertIn('MISSING PACKAGES: needy', output)
        self.assertIn('NOT TESTED: other', output)


if __name__ == '__main__':
    unittest.main()
