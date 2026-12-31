"""Identify the plugin a branch is about; files and folders come from a real git repository."""

import logging
from types import SimpleNamespace

import pytest
from github import GithubException

from plugins.githubplugin import GitHubHelper, GithubPlugin
from plugins.githubplugin.tests.test_install import Fork
from tests.mock.core import MockSmartHome
from tests.plugin_contract.base import make_plugin_instance


class FakeRepo:
    """the parts of the GitHub repo API that list folders and compare branches"""

    def __init__(self, git, owner: str = 'alice'):
        self.git = git
        self.owner = SimpleNamespace(login=owner)
        self.full_name = f'{owner}/plugins'
        self.forks: list[FakeRepo] = []
        self.error: Exception | None = None
        self.compared = 0

    def get_contents(self, path: str, ref: str):
        tree = self.git.heads[ref].commit.tree
        return [SimpleNamespace(path=entry.path, type='dir' if entry.type == 'tree' else 'file') for entry in tree]

    def get_forks(self):
        return self.forks

    def compare(self, base: str, head: str):
        self.compared += 1
        if self.error:
            raise self.error
        branch = head.split(':', maxsplit=1)[1]
        names = self.git.git.diff('--name-only', f'{base}...{branch}').splitlines()
        return SimpleNamespace(files=[SimpleNamespace(filename=name) for name in names[:300]])


@pytest.fixture
def alice(tmp_path):
    fork = Fork(tmp_path / 'plugins.git')
    fork.commit('develop', bar='1.0.0', baz='1.0.0')
    return fork


@pytest.fixture
def github(alice):
    return FakeRepo(alice.repo)


@pytest.fixture
def plugin(github):
    plugin = make_plugin_instance(GithubPlugin, MockSmartHome())
    plugin.gh = GitHubHelper(None, logging.getLogger('test'))
    plugin.gh._github = object()
    plugin.gh.git_repo = github
    plugin.gh.forks = {'alice': {'repo': github, 'branches': {}}}
    return plugin


def detect(plugin, branch: str) -> tuple[list[str], str]:
    plugins = plugin.fetch_github_plugins_from(owner='alice', branch=branch)
    return plugin.identify_plugin('alice', branch, plugins)


def test_only_changed_plugin_is_selected(plugin, alice):
    alice.commit('foo_1_3_0', foo='1.3.0')
    assert detect(plugin, 'foo_1_3_0') == (['foo'], 'foo')


def test_changes_on_develop_do_not_count(plugin, alice):
    alice.commit('fix', foo='1.3.0')
    alice.commit('develop', bar='2.0.0')
    assert detect(plugin, 'fix') == (['foo'], 'foo')


def test_changed_files_win_over_branch_name(plugin, alice):
    alice.commit('bar', foo='1.3.0')
    assert detect(plugin, 'bar') == (['foo'], 'foo')


def test_new_plugin(plugin, alice):
    alice.commit('feature/new', new='1.0.0')
    assert detect(plugin, 'feature/new') == (['new'], 'new')


def test_several_changed_plugins_select_none(plugin, alice):
    alice.commit('foo', foo='1.3.0', baz='1.3.0')
    assert detect(plugin, 'foo') == (['baz', 'foo'], '')


def test_removed_plugins_and_files_outside_of_plugins_are_ignored(plugin, alice):
    alice.commit('cleanup', foo='1.3.0', **{'.github': '1'})
    alice.repo.heads['cleanup'].checkout()
    alice.repo.git.rm('-r', 'baz')
    alice.repo.index.commit('remove baz')
    alice.repo.heads['develop'].checkout()
    assert detect(plugin, 'cleanup') == (['foo'], 'foo')


@pytest.mark.parametrize('error', [GithubException(403, {'message': 'rate limit'}, {}), ConnectionError('offline')])
def test_branch_name_is_used_if_github_does_not_answer(plugin, github, alice, error):
    alice.commit('foo', foo='1.3.0')
    alice.commit('other', foo='1.3.0')
    github.error = error
    assert detect(plugin, 'foo') == ([], 'foo')
    assert detect(plugin, 'other') == ([], '')


def test_unchanged_branch_uses_the_branch_name(plugin, alice):
    alice.repo.create_head('foo')
    assert detect(plugin, 'foo') == ([], 'foo')


def test_truncated_file_list_identifies_nothing(plugin, alice, tmp_path):
    for number in range(300):
        (tmp_path / 'plugins.git' / 'bar' / f'file{number}').write_text('')
    alice.commit('big', foo='1.3.0')
    assert detect(plugin, 'big') == ([], '')


def test_comparison_is_cached_with_the_branch(plugin, github, alice):
    alice.commit('fix', foo='1.3.0')
    plugin.gh.forks['alice']['branches']['fix'] = {}
    plugins = plugin.fetch_github_plugins_from(owner='alice', branch='fix')
    assert plugin.identify_plugin('alice', 'fix', plugins) == (['foo'], 'foo')
    assert plugin.identify_plugin('alice', 'fix', plugins) == (['foo'], 'foo')
    assert github.compared == 1
    alice.commit('fix', bar='1.3.0')
    assert plugin.identify_plugin('alice', 'fix', plugins, fetch=True) == (['bar', 'foo'], '')


def test_branches_of_the_main_repo_are_available(alice):
    main = FakeRepo(alice.repo, 'smarthomeNG')
    fork = FakeRepo(alice.repo, 'alice')
    main.forks = [fork]
    helper = GitHubHelper(None, logging.getLogger('test'))
    helper._github = object()
    helper.git_repo = main
    alice.commit('add-new', new='1.0.0')

    assert helper.get_forks()
    assert sorted(helper.forks) == ['alice', 'smarthomeNG']
    assert 'new' in helper.get_plugins_from(owner='smarthomeNG', branch='add-new')
    assert helper.get_changed_dirs('smarthomeNG', 'add-new') == {'new'}


def test_forks_are_fetched_again_after_github_was_unavailable():
    helper = GitHubHelper(None, logging.getLogger('test'))
    helper._github = SimpleNamespace(get_repo=lambda name: None)
    assert not helper.get_forks()
    assert helper.forks == {}
