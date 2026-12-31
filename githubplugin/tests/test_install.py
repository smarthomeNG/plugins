"""Install and remove against real git repositories; only the GitHub API and the network are replaced."""

import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from shutil import rmtree
from types import SimpleNamespace

import pytest
from git import Repo
from github import GithubException

from plugins.githubplugin import GitHubHelper, GithubPlugin
from plugins.githubplugin.gperror import GPError
from plugins.githubplugin.slot import PluginSlot, SlotState
from tests.mock.core import MockSmartHome
from tests.plugin_contract.base import make_plugin_instance


class FakeGitHub:
    """GitHub API answering from the local repositories that stand in for the forks"""

    def __init__(self, forks: Path):
        self.forks = forks
        self.online = True

    def get_repo(self, owner: str, repo: str):
        """same behaviour as GitHubHelper.get_repo(): None if GitHub does not answer"""
        if not self.online:
            return None
        local = Repo(self.forks / owner / f'{repo}.git')

        def get_branch(branch):
            if branch not in local.heads:
                raise GithubException(404, {'message': 'Branch not found'}, {})
            return SimpleNamespace(commit=SimpleNamespace(sha=local.heads[branch].commit.hexsha))

        def get_contents(path, ref):
            try:
                return local.heads[ref].commit.tree / path
            except KeyError:
                raise GithubException(404, {'message': 'Not Found'}, {})

        return SimpleNamespace(get_branch=get_branch, get_contents=get_contents)


class Fork:
    """a fork on 'GitHub' with branches that contain plugins"""

    def __init__(self, path: Path):
        self.repo = Repo.init(path, initial_branch='develop')
        with self.repo.config_writer() as config:
            config.set_value('user', 'name', 'test')
            config.set_value('user', 'email', 'test@example.com')
        self.commit('develop', foo='1.0.0')

    def commit(self, branch: str, **plugins: str) -> str:
        """commit the given plugin versions on the branch, create it if needed"""
        if self.repo.head.is_valid():
            if branch not in self.repo.heads:
                self.repo.create_head(branch)
            self.repo.heads[branch].checkout()
        for name, version in plugins.items():
            directory = Path(self.repo.working_dir) / name
            directory.mkdir(exist_ok=True)
            (directory / 'plugin.yaml').write_text(f'plugin:\n    version: {version}\n')
        self.repo.git.add('-A')
        self.repo.index.commit(f'{branch} {plugins}')
        head = self.repo.head.commit.hexsha
        if 'develop' in self.repo.heads:
            self.repo.heads['develop'].checkout()
        return head

    def delete(self, branch: str):
        self.repo.delete_head(branch, force=True)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """shng base directory with an original plugin 'foo', and two forks reachable as github.com"""
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', os.devnull)
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM', '1')
    monkeypatch.setenv('GIT_CONFIG_COUNT', '1')
    monkeypatch.setenv('GIT_CONFIG_KEY_0', f'url.{tmp_path}/forks/.insteadOf')
    monkeypatch.setenv('GIT_CONFIG_VALUE_0', 'https://github.com/')

    base = tmp_path / 'shng'
    original = base / 'plugins' / 'foo'
    original.mkdir(parents=True)
    (original / 'plugin.yaml').write_text('plugin:\n    version: 1.0.0\n')
    (original / 'edited').write_text('uncommitted')

    result = SimpleNamespace(
        base=base,
        plugins=base / 'plugins',
        repos=base / 'plugins' / 'priv_repos',
        github=FakeGitHub(tmp_path / 'forks'),
        alice=Fork(tmp_path / 'forks' / 'alice' / 'plugins.git'),
        bob=Fork(tmp_path / 'forks' / 'bob' / 'plugins.git'),
    )
    result.alice.commit('fix', foo='1.1.0')

    def start(allow_replace: bool = True) -> GithubPlugin:
        """a freshly started plugin that knows only what is on disk"""
        sh = MockSmartHome()
        sh._base_dir = str(base)
        plugin = make_plugin_instance(GithubPlugin, sh)
        plugin.allow_replace = allow_replace
        plugin.gh = result.github
        plugin.read_repos_from_dir()
        return plugin

    result.start = start
    return result


def version(env, name: str = 'foo') -> str:
    return (env.plugins / name / 'plugin.yaml').read_text().split()[-1]


def assert_original(env):
    assert PluginSlot(env.plugins, 'foo').state is SlotState.ORIGINAL
    assert version(env) == '1.0.0'
    assert (env.plugins / 'foo' / 'edited').read_text() == 'uncommitted'


def test_replace_and_remove_after_restart_without_github(env):
    env.start().create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    assert version(env) == '1.1.0'

    env.github.online = False
    plugin = env.start()
    assert plugin.repos['foo']['original'] == '1.0.0'
    assert plugin.remove_plugin('foo')

    assert_original(env)
    assert plugin.repos == {}
    assert not (env.repos / 'alice_wt_fix').exists()
    assert not (env.repos / 'alice').exists()


def test_replacing_needs_the_parameter(env):
    with pytest.raises(GPError):
        env.start(allow_replace=False).create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    assert_original(env)


def test_remove_works_after_the_parameter_was_switched_off(env):
    env.start().create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    env.start(allow_replace=False).remove_plugin('foo')
    assert_original(env)


def test_only_priv_names_without_replace(env):
    with pytest.raises(GPError):
        env.start().create_repo('foo', 'alice', 'foo', 'fix')
    assert_original(env)


def test_merged_and_deleted_branch(env):
    """neither hides other installations nor prevents removal"""
    env.bob.commit('other', foo='1.2.0')
    plugin = env.start()
    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    plugin.create_repo('priv_foo', 'bob', 'foo', 'other')
    env.alice.delete('fix')

    plugin = env.start()
    assert set(plugin.repos) == {'foo', 'priv_foo'}
    assert plugin.repos['foo']['clean'] is False
    assert plugin.repos['priv_foo']['clean'] is True
    assert plugin.remove_plugin('foo')
    assert_original(env)
    assert version(env, 'priv_foo') == '1.2.0'


def test_branch_with_slash_survives_restart(env):
    env.alice.commit('fix_it/foo_wt_x', foo='1.3.0')
    env.start().create_repo('foo', 'alice', 'foo', 'fix_it/foo_wt_x', replace=True)
    plugin = env.start()
    assert plugin.repos['foo']['branch'] == 'fix_it/foo_wt_x'
    assert plugin.remove_plugin('foo')
    assert_original(env)
    assert [p.name for p in env.repos.iterdir()] == ['_originals']


def commit_all(worktree: Path):
    repo = Repo(worktree)
    repo.git.add('-A')
    repo.git.execute(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-m', 'mine'])


@pytest.mark.parametrize('commit', [False, True])
def test_local_work_blocks_removal_and_replacement(env, commit):
    env.bob.commit('other', foo='1.2.0')
    plugin = env.start()
    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    worktree = env.repos / 'alice_wt_fix'
    (worktree / 'foo' / 'mine').write_text('work')
    if commit:
        commit_all(worktree)

    plugin = env.start()
    with pytest.raises(GPError, match='alice_wt_fix'):
        plugin.remove_plugin('foo')
    with pytest.raises(GPError, match='alice_wt_fix'):
        plugin.create_repo('foo', 'bob', 'foo', 'other', replace=True)
    with pytest.raises(GPError, match='alice_wt_fix'):
        plugin.create_repo('priv_foo', 'alice', 'foo', 'fix')
    assert (env.plugins / 'foo' / 'mine').read_text() == 'work'
    assert set(plugin.repos) == {'foo'}

    repo = Repo(worktree)
    repo.git.reset('--hard', 'origin/fix')
    repo.git.clean('-fd')
    assert plugin.remove_plugin('foo')
    assert_original(env)
    assert not (env.repos / 'alice').exists()


def test_deleting_the_worktree_discards_local_work(env):
    plugin = env.start()
    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    (env.plugins / 'foo' / 'mine').write_text('work')
    commit_all(env.repos / 'alice_wt_fix')
    rmtree(env.repos / 'alice_wt_fix')

    plugin = env.start()
    assert plugin.remove_plugin('foo')
    assert_original(env)
    assert not (env.repos / 'alice').exists()
    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    assert not (env.plugins / 'foo' / 'mine').exists()


def test_rewritten_branch_is_not_local_work(env):
    plugin = env.start()
    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    env.alice.delete('fix')
    env.alice.commit('fix', foo='1.4.0')
    with pytest.raises(GPError):
        plugin.pull_repo('foo')
    assert version(env) == '1.1.0'

    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    assert version(env) == '1.4.0'
    assert plugin.remove_plugin('foo')
    assert_original(env)


def test_worktree_without_link(env):
    """after the link was deleted manually: reused name gets the current code, local work is not overwritten"""
    env.start().create_repo('priv_foo', 'alice', 'foo', 'fix')
    (env.plugins / 'priv_foo').unlink()
    env.alice.commit('fix', foo='1.1.5')
    plugin = env.start()
    plugin.create_repo('priv_foo', 'alice', 'foo', 'fix')
    assert version(env, 'priv_foo') == '1.1.5'

    (env.plugins / 'priv_foo' / 'mine').write_text('work')
    (env.plugins / 'priv_foo').unlink()
    with pytest.raises(GPError, match='alice_wt_fix'):
        env.start().create_repo('priv_foo', 'alice', 'foo', 'fix')
    assert (env.repos / 'alice_wt_fix' / 'foo' / 'mine').read_text() == 'work'


def test_interrupted_clone(env):
    leftover = env.repos / 'alice.part'
    leftover.mkdir(parents=True)
    (leftover / 'half').write_text('')
    plugin = env.start()
    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    assert version(env) == '1.1.0'
    assert not leftover.exists()


def test_damaged_clone_is_reported(env):
    (env.repos / 'alice').mkdir(parents=True)
    with pytest.raises(GPError, match='alice'):
        env.start().create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    assert_original(env)


def test_pull_never_merges_local_commits(env):
    plugin = env.start()
    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    (env.plugins / 'foo' / 'mine').write_text('work')
    commit_all(env.repos / 'alice_wt_fix')
    env.alice.commit('fix', foo='1.1.1')
    with pytest.raises(GPError):
        plugin.pull_repo('foo')
    assert version(env) == '1.1.0'


def test_worktree_shared_by_several_plugins(env):
    env.alice.commit('both', foo='1.1.0', bar='1.1.0')
    env.alice.commit('other', foo='1.2.0')
    plugin = env.start()
    plugin.create_repo('priv_a', 'alice', 'foo', 'both')
    plugin.create_repo('priv_b', 'alice', 'foo', 'other')
    plugin.create_repo('priv_c', 'alice', 'bar', 'both')

    assert plugin.remove_plugin('priv_a')
    assert version(env, 'priv_c') == '1.1.0'
    assert version(env, 'priv_b') == '1.2.0'


def test_default_branch_of_the_fork(env):
    env.alice.commit('develop', foo='1.5.0')
    plugin = env.start()
    plugin.create_repo('foo', 'alice', 'foo', 'develop', replace=True)
    assert version(env) == '1.5.0'
    plugin.remove_plugin('foo')
    assert_original(env)
    assert not (env.repos / 'alice').exists()


def test_second_pr_replaces_the_first(env):
    env.bob.commit('other', foo='1.2.0')
    plugin = env.start()
    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    plugin.create_repo('foo', 'bob', 'foo', 'other', replace=True)
    assert version(env) == '1.2.0'
    assert not (env.repos / 'alice').exists()
    plugin.remove_plugin('foo')
    assert_original(env)


def test_branch_without_the_plugin(env):
    env.alice.commit('empty', bar='1.0.0')
    plugin = env.start()
    with pytest.raises(GPError):
        plugin.create_repo('nothere', 'alice', 'nothere', 'empty', replace=True)
    with pytest.raises(GPError):
        plugin.create_repo('foo', 'alice', 'foo', 'nobranch', replace=True)
    assert_original(env)
    assert plugin.repos == {}


def test_pull_directly_after_install(env):
    plugin = env.start()
    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    head = env.alice.commit('fix', foo='1.1.1')
    assert plugin.pull_repo('foo')
    assert version(env) == '1.1.1'
    assert plugin.repos['foo']['lcommit'] == head


def test_reinstall_gets_the_current_and_even_rewritten_branch(env):
    env.alice.commit('other', foo='1.2.0')
    plugin = env.start()
    plugin.create_repo('priv_keep', 'alice', 'foo', 'other')
    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    plugin.remove_plugin('foo')
    env.alice.delete('fix')
    env.alice.commit('fix', foo='1.4.0')
    plugin.create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    assert version(env) == '1.4.0'


def test_priv_name_taken(env):
    env.alice.commit('other', foo='1.2.0')
    plugin = env.start()
    plugin.create_repo('priv_foo', 'alice', 'foo', 'fix')
    with pytest.raises(GPError):
        plugin.create_repo('priv_foo', 'alice', 'foo', 'other')
    assert version(env, 'priv_foo') == '1.1.0'

    plugin.create_repo('priv_foo', 'alice', 'foo', 'other', rename=True)
    assert version(env, 'priv_foo') == '1.2.0'
    assert version(env, 'priv_foo_1.1.0') == '1.1.0'
    assert set(plugin.repos) == {'priv_foo', 'priv_foo_1.1.0'}
    assert set(env.start().repos) == {'priv_foo', 'priv_foo_1.1.0'}


def test_restore_support_of_a_githubplugin_branch(env):
    env.alice.commit('old', githubplugin='2.0.0')
    env.alice.commit('new', githubplugin='9.0.0')
    new = Path(env.alice.repo.working_dir)
    env.alice.repo.heads['new'].checkout()
    (new / 'githubplugin' / 'slot.py').write_text('')
    env.alice.commit('new', githubplugin='9.0.1')
    plugin = env.start()
    assert plugin.can_restore('alice', 'old') is False
    assert plugin.can_restore('alice', 'new') is True


@pytest.mark.parametrize('nested', [False, True])
def test_rate_limit_of_old_and_new_pygithub(nested):
    now = datetime.now(timezone.utc)
    core = SimpleNamespace(limit=60, remaining=42, reset=now + timedelta(seconds=90))
    overview = SimpleNamespace(resources=SimpleNamespace(core=core)) if nested else SimpleNamespace(core=core)
    helper = GitHubHelper(SimpleNamespace(now=lambda: now), logging.getLogger(__name__))
    helper._github = SimpleNamespace(get_rate_limit=lambda: overview)
    assert helper.get_rate_limit() == [60, 42, 90]


def test_installed_plugins_are_listed_before_github_answers(env, monkeypatch):
    env.start().create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    plugin = env.start()
    plugin.repos = {}
    listed = []

    def slow(*args):
        listed.append(set(plugin.repos))

    monkeypatch.setattr(env.github, 'get_repo', slow)
    plugin.run()
    assert listed[0] == {'foo'}


def test_start_without_github_lists_installed_plugins(env):
    env.start().create_repo('foo', 'alice', 'foo', 'fix', replace=True)
    env.github.online = False
    plugin = env.start()
    plugin.repos = {}
    plugin.run()
    assert plugin.alive
    assert plugin.repos['foo']['original'] == '1.0.0'
