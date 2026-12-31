#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2024-      Sebastian Helms           Morg @ knx-user-forum
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  Sample plugin for new plugins to run with SmartHomeNG version 1.10
#  and up.
#
#  SmartHomeNG is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG. If not, see <http://www.gnu.org/licenses/>.
#
#########################################################################

import os
from collections.abc import Iterator
from shutil import rmtree
from typing import TypedDict, Union

from lib.model.smartplugin import SmartPlugin
from .webif import WebInterface
from .gperror import GPError
from .slot import REPO_DIR, PluginSlot, SlotError, SlotState, plugin_version

from github import Auth
from github import Github, GithubException
from git import Repo
from git.exc import GitCommandError, GitError


#
# this is NOT the plugin class...
#


class GitHubHelper(object):
    """Helper class for handling the GitHub API"""

    def loggerr(self, msg: str):
        """log error message and raise GPError to signal WebIf"""

        # TODO: this need to be reworked if WebIf errors should be displayed in German or translated
        self.logger.error(msg)
        raise GPError(msg)

    def __init__(
        self, dt, logger, repo: str = 'plugins', apikey: str = '', auth: Union[Auth.Token, None] = None, **kwargs
    ):
        self.dt = dt
        self.logger = logger
        self.apikey = apikey
        # allow auth only, if apikey is set
        if auth is None:
            self.auth = bool(self.apikey)
        else:
            self.auth = auth and bool(self.apikey)

        # name of the repo, at present always 'plugins'
        self.repo = repo

        # github class instance
        self._github = None

        # contains a list of all smarthomeNG/plugins forks after fetching from GitHub:
        #
        # self.forks = {
        #   'owner': {
        #     'repo': git.Repo(path),
        #     'branches': {  # (optional!)
        #       '<branch1>': {'branch': git.Branch(name="<branch1>"), 'repo': git.Repo(path)', 'owner': '<owner>'},
        #       '<branch2>': {...}
        #     }
        #   }
        # }
        #
        # the 'branches' key and data is only inserted after branches have been fetched from github
        # repo and owner info are identical to the forks' data and present for branches return data
        # outside the self.forks dict
        self.forks = {}

        # contains a list of all PRs of smarthomeNG/plugins after fetching from GitHub:
        #
        # self.pulls = {
        #     <PR1 number>: {'title': '<title of the PR>', 'pull': github.PullRequest(title, number), 'git_repo': git.Repo(path), 'owner': '<fork owner>', 'repo': 'plugins', 'branch': '<branch>'},
        #     <PR2 number>: {...}
        # }
        #
        # as this is the GitHub PR data, no information is present which plugin "really" is
        # changed in the PR, need to identify this later
        self.pulls = {}

        # keeps the git.Repo() for smarthomeNG/plugins
        self.git_repo = None

    def login(self):
        try:
            if self.auth:
                auth = Auth.Token(self.apikey)
            else:
                auth = None

            self._github = Github(auth=auth, retry=None)

            if auth:
                self._github.get_user().login

            if not self._github:
                raise GPError('setup/login failed')
        except Exception as e:
            self._github = None
            self.loggerr(f'could not initialize Github object: {e}')

    def get_rate_limit(self):
        """return list of allowed and remaining requests and backoff seconds"""
        try:
            rl = self._github.get_rate_limit()
            # PyGithub < 2.7 has no 'resources'
            core = getattr(rl, 'resources', rl).core
            allow = core.limit
            remain = core.remaining
            backoff = (core.reset - self.dt.now()).total_seconds()
            if backoff < 0:
                backoff = 0
        except Exception as e:
            self.logger.warning(f'error while getting rate limits: {e}')
            return [0, 0, 0]

        return [allow, remain, backoff]

    def get_repo(self, user: str, repo: str):
        if not self._github:
            self.login()

        try:
            return self._github.get_repo(f'{user}/{repo}')
        except Exception:
            pass

    def set_repo(self) -> bool:
        if not self._github:
            self.login()

        self.git_repo = self.get_repo('smarthomeNG', self.repo)
        return True

    def get_pulls(self, fetch: bool = False) -> bool:
        if not self._github:
            self.login()

        if not self.git_repo:
            self.set_repo()

        # succeed if cached pulls present and fetch not requested
        if not fetch:
            if self.pulls != {}:
                self.logger.debug(f'using cached pulls: {self.pulls.keys()}')
                return True

        self.logger.debug('fetching pulls from github')
        self.pulls = {}
        try:
            for pull in self.git_repo.get_pulls():
                self.pulls[pull.number] = {
                    'title': pull.title,
                    'pull': pull,
                    'git_repo': pull.head.repo,
                    'owner': pull.head.repo.owner.login,
                    'repo': pull.head.repo.name,
                    'branch': pull.head.ref,
                }
        except AttributeError:
            self.logger.warning('github object not created. Check rate limit.')
            return False

        return True

    def get_forks(self, fetch: bool = False) -> bool:
        if not self._github:
            self.login()

        if not self.git_repo:
            self.set_repo()

        # succeed if cached forks present and fetch not requested
        if not fetch:
            if self.forks != {}:
                return True

        self.forks = {}
        try:
            for fork in self.git_repo.get_forks():
                self.forks[fork.full_name.split('/')[0]] = {'repo': fork}
        except AttributeError:
            self.logger.warning('github object not created. Check rate limit.')
            return False

        return True

    def get_branches_from(self, fork: Union[Repo, None] = None, owner: str = '', fetch: bool = False) -> dict:

        if fork is None and owner:
            try:
                fork = self.forks[owner]['repo']
            except Exception:
                pass
        if not fork:
            return {}

        # if not specifically told to fetch from github -
        if not fetch:
            # try to get cached branches
            try:
                b_list = self.forks[fork.owner.login]['branches']
            except KeyError:
                pass
            else:
                self.logger.debug(f'returning cached {b_list}')
                return b_list

        # fetch from github
        self.logger.debug('refreshing branches from github')
        branches = fork.get_branches()
        b_list = {}
        for branch in branches:
            b_list[branch.name] = {'branch': branch, 'repo': fork, 'owner': fork.owner.login}

        self.forks[fork.owner.login]['branches'] = b_list
        return b_list

    def get_plugins_from(
        self, fork: Union[Repo, None] = None, owner: str = '', branch: str = '', fetch: bool = False
    ) -> list:

        if not branch:
            return []

        if fork is None and owner:
            try:
                fork = self.forks[owner]['repo']
            except Exception:
                pass

        if not fork:
            return []

        # if not specifically told to fetch from github, -
        if not fetch:
            # try to get cached plugin list
            try:
                plugins = self.forks[fork.owner.login]['branches'][branch]['plugins']
            except KeyError:
                pass
            else:
                self.logger.debug(f'returning cached plugins {plugins}')
                return plugins

        # plugins not yet cached, fetch from github
        self.logger.debug('fetching plugins from github')
        contents = fork.get_contents('', ref=branch)
        plugins = [item.path for item in contents if item.type == 'dir' and not item.path.startswith('.')]

        try:
            # add plugins to branch entry, if present
            b = self.forks[fork.owner.login]['branches'][branch]
            b['plugins'] = plugins
        except KeyError:
            pass
        return sorted(plugins)


PUBLISHED_REFS = 'refs/githubplugin'
"""git refs with the last state of the branches fetched from GitHub"""


class RepoEntry(TypedDict):
    """An installed plugin: a link in the plugins directory into the worktree of a fork's branch."""

    plugin: str  # name of the plugin directory in the worktree
    owner: str  # owner of the GitHub fork
    branch: str  # branch in the fork
    gh_repo: str  # name of the fork, always 'plugins'
    url: str  # clone URL of the fork
    repo_path: str  # absolute path of the clone
    wt_path: str  # absolute path of the worktree
    disp_wt_path: str  # path of the worktree relative to the shng base directory
    link: str  # absolute path of the link
    repo: Repo | None  # the worktree, None if it is missing or damaged
    clean: bool  # worktree has no changes and is not ahead of GitHub
    lcommit: str  # local head commit
    rcommit: str  # head commit on GitHub, '' if it could not be read
    original: str  # version of the original plugin this one replaces, '' if none


#
# this IS the plugin class :)
#


class GithubPlugin(SmartPlugin):
    """
    This class supports testing foreign plugins by letting the user select a
    shng plugins fork and branch, and then setting up a local repo containing
    that fork. Additionally, the specified plugin will be soft-linked into the
    "live" plugins repo worktree, either as a private plugin ``priv_<name>`` or
    in place of the original plugin, which is put back on removal.
    """

    PLUGIN_VERSION = '3.0.0'
    ALLOW_MULTIINSTANCE = False

    def loggerr(self, msg: str):
        """log error message and raise GPError to signal WebIf"""
        self.logger.error(msg)
        raise GPError(msg)

    def __init__(self, sh):
        super().__init__()

        # installed plugins by link name
        self.repos: dict[str, RepoEntry] = {}

        # to make sure we really hit the right path, don't use relative paths
        # but use shngs BASE path attribute
        self.plg_path = os.path.join(self._sh.get_basedir(), 'plugins')
        self.repo_path = os.path.join(self.plg_path, REPO_DIR)
        os.makedirs(self.repo_path, exist_ok=True)

        self.gh_apikey = self.get_parameter_value('app_token')
        self.allow_replace = bool(self.get_parameter_value('allow_replace'))
        self.gh = GitHubHelper(self._sh.shtime, apikey=self.gh_apikey, logger=self.logger)

        self.init_webinterface(WebInterface)

    #
    # methods for handling local repos
    #

    def read_repos_from_dir(self):
        """
        Rebuild the list of installed plugins from the links in the plugins directory.

        Neither GitHub nor an intact worktree is needed for a plugin to be listed.
        """
        self.repos = {}
        for slot in self._links():
            # '<owner>_wt_<branch>/<plugin>', the branch may contain slashes
            worktree, plugin = os.path.split(str(slot.target))
            owner, separator, branch = worktree.partition('_wt_')
            if not (owner and separator and branch and plugin):
                self.logger.debug(f'ignoring {slot.path}, target {slot.target} is not in *_wt_*/plugin form')
                continue

            self.repos[slot.name] = self._make_entry(slot, owner, plugin, branch)
            self.logger.info(f'added plugin {plugin} with name {slot.name} in {slot.path}')

        # all plugins are listed before the first, possibly slow, request to GitHub
        for name, entry in list(self.repos.items()):
            try:
                self.is_repo_clean(name)
            except GPError:
                self.logger.warning(
                    f'state of {name} on GitHub is unknown, branch {entry["branch"]} of {entry["owner"]} deleted?'
                )

        for slot in PluginSlot.all_parked(self.plg_path):
            if slot.state is not SlotState.REPLACED:
                self.logger.warning(
                    f'original plugin {slot.name} is parked in {slot.parked}, but not replaced by an installed plugin. '
                    f'Move it back to {slot.path} or remove it manually'
                )

    def _links(self) -> Iterator[PluginSlot]:
        """iterate over all links from the plugins directory into the repo directory"""
        for name in sorted(os.listdir(self.plg_path)):
            if os.path.islink(os.path.join(self.plg_path, name)) and not name.startswith('.'):
                slot = PluginSlot(self.plg_path, name)
                if slot.target is not None:
                    yield slot

    def _slot(self, name: str) -> PluginSlot:
        """return the slot for the given plugin name, raise GPError if the name is invalid"""
        try:
            return PluginSlot(self.plg_path, name)
        except SlotError as e:
            self.loggerr(str(e))
            raise

    def _make_entry(self, slot: PluginSlot, owner: str, plugin: str, branch: str) -> RepoEntry:
        """return the entry for a plugin; the state on GitHub is not filled in"""
        wt_path = os.path.join(self.repo_path, f'{owner}_wt_{branch}')
        try:
            repo = Repo(wt_path)
        except Exception:
            repo = None
        return {
            'plugin': plugin,
            'owner': owner,
            'branch': branch,
            'gh_repo': 'plugins',
            'url': f'https://github.com/{owner}/plugins.git',
            'repo_path': os.path.join(self.repo_path, owner),
            'wt_path': wt_path,
            'disp_wt_path': os.path.relpath(wt_path, self._sh.get_basedir()),
            'link': str(slot.path),
            'repo': repo,
            'clean': False,
            'lcommit': '',
            'rcommit': '',
            'original': slot.original_version,
        }

    def check_for_repo_name(self, name: str) -> bool:
        """check that name is not in use, raise GPError if it is"""
        if name in self.repos or os.path.lexists(os.path.join(self.plg_path, name)):
            self.loggerr(f'name {name} already taken, delete old plugin first or choose a different name.')
            return False

        return True

    def check_install(self, name: str, plugin: str, rename: bool = False, replace: bool = False) -> PluginSlot:
        """
        Check whether a plugin can be installed under the given name.

        :param name: name of the link to create
        :param plugin: name of the plugin directory in the fork
        :param rename: an existing plugin of that name will be renamed
        :param replace: the plugin takes the place of the original
        :return: slot for the name
        :raises GPError: if it can not be installed
        """
        slot = self._slot(name)
        if replace:
            if not self.allow_replace:
                self.loggerr('replacing original plugins is not enabled, set parameter "allow_replace"')
            if name != plugin:
                self.loggerr(f'plugin {plugin} can only replace {plugin}, not {name}')
            if slot.state is SlotState.CONFLICT:
                self.loggerr(f'{slot.path} exists beside its parked original {slot.parked}, clean up manually first')
        elif not name.startswith('priv_'):
            self.loggerr(f'Name {name} invalid, must start with "priv_"')
        elif not rename:
            self.check_for_repo_name(name)
        return slot

    def create_repo(
        self, name: str, owner: str, plugin: str, branch: str = '', rename: bool = False, replace: bool = False
    ) -> bool:
        """
        Install a plugin from a fork.

        :param name: name of the link to create, ``priv_<name>`` unless replace is set
        :param owner: owner of the fork
        :param plugin: name of the plugin directory in the fork
        :param branch: branch of the fork, defaults to the name of the plugin
        :param rename: rename an existing plugin of that name to ``<name>_<version>``
        :param replace: put the plugin in place of the original, ``remove_plugin()`` puts that back
        :return: True, errors raise
        :raises GPError: if the plugin could not be installed; plugins in use are as they were before
        """
        if not owner or not plugin:
            self.loggerr(
                f'Insufficient parameters, github user {owner} or plugin {plugin} empty, unable to fetch repo, aborting.'
            )
        # if branch is not given, assume that the branch is named like the plugin
        branch = branch or plugin
        if '/' in owner + plugin or any(x.startswith(('.', '-')) or '..' in x for x in (owner, plugin, branch)):
            self.loggerr(f'Invalid characters in owner {owner}, plugin {plugin} or branch {branch}')

        slot = self.check_install(name, plugin, rename, replace)
        entry = self._make_entry(slot, owner, plugin, branch)
        self._refuse_local_work(entry)
        if replace and name in self.repos:
            self.check_remove(name)
        try:
            self._setup_worktree(entry)
            target = os.path.join(REPO_DIR, os.path.relpath(entry['wt_path'], self.repo_path), plugin)
            if not os.path.isfile(os.path.join(self.plg_path, target, 'plugin.yaml')):
                raise SlotError(f'branch {branch} of {owner} does not contain a plugin {plugin}')
            if rename and not replace:
                self._rename_old(name)
            self.logger.debug(f'creating link {slot.path} to {target}...')
            slot.link(target)
        except (GitError, SlotError, OSError, ValueError) as e:
            self._discard_worktree(entry)
            self.loggerr(f'error while installing {plugin} from {owner}/{branch}: {e}')

        previous = self.repos.get(name)
        self.repos[name] = self._make_entry(slot, owner, plugin, branch)
        if previous:
            self._discard_worktree(previous)
        try:
            self.is_repo_clean(name)
        except GPError:
            self.logger.warning(f'{name} is installed, but its state on GitHub is unknown')
        return True

    def _setup_worktree(self, entry: RepoEntry):
        """
        Clone the fork if needed and check out the branch in its worktree, updated to the state on GitHub.

        An existing worktree must not contain local work.
        """
        if os.path.isdir(entry['repo_path']):
            clone = Repo(entry['repo_path'])
            if 'origin' not in clone.remotes:
                raise ValueError(f'repo at {entry["repo_path"]} has no "origin" remote set')
            if clone.remotes.origin.url != entry['url']:
                raise ValueError(f'origin of existing repo is {clone.remotes.origin.url}, expecting {entry["url"]}')
        else:
            self.logger.debug(f'cloning repo at {entry["repo_path"]} from {entry["url"]}...')
            # an interrupted clone must not be taken for a usable one
            partial = f'{entry["repo_path"]}.part'
            if os.path.exists(partial):
                self._rmtree(partial)
            Repo.clone_from(entry['url'], partial)
            os.rename(partial, entry['repo_path'])
            clone = Repo(entry['repo_path'])
            # a branch checked out here could not be checked out in a worktree
            clone.git.checkout('--detach')

        clone.git.fetch('origin')
        clone.git.worktree('prune')
        remote = f'refs/remotes/origin/{entry["branch"]}'
        if os.path.exists(entry['wt_path']):
            Repo(entry['wt_path']).git.checkout('-B', entry['branch'], remote)
        else:
            self.logger.debug(f'creating worktree at {entry["wt_path"]}...')
            clone.git.worktree('add', '--track', '-B', entry['branch'], entry['wt_path'], remote)
        self._mark_published(clone, entry['branch'])

    def _mark_published(self, repo: Repo, branch: str):
        """remember the state on GitHub, so its commits are not taken for local ones after a force-push"""
        repo.git.update_ref(f'{PUBLISHED_REFS}/{branch}', f'refs/remotes/origin/{branch}')

    def _rename_old(self, name: str):
        """rename an existing plugin and its entry to ``<name>_<version>``"""
        path = os.path.join(self.plg_path, name)
        if not os.path.lexists(path):
            return
        version = plugin_version(self._slot(name).path)
        if not version:
            raise SlotError(f'version of {path} not found, not renaming it')
        name_new = f'{name}_{version}'
        path_new = os.path.join(self.plg_path, name_new)
        if os.path.lexists(path_new):
            raise SlotError(f'{path_new} already exists, not renaming {path}')
        os.rename(path, path_new)
        self.logger.debug(f'renamed {path} to {path_new}')
        if name in self.repos:
            self.repos[name_new] = self.repos.pop(name)
            self.repos[name_new]['link'] = path_new

    def _rmtree(self, path: str):
        """remove path tree, also try to remove .DS_Store if present"""
        try:
            rmtree(path)
        except Exception:
            pass

        if os.path.exists(path):
            # if directory wasn't deleted, just silently try again
            try:
                rmtree(path)
            except Exception:
                pass

            if os.path.exists(path):
                # Try again, but finally give up if error persists
                rmtree(path)

    def _worktree_in_use(self, entry: RepoEntry, ignore: str = '') -> bool:
        """tell whether a link other than ignore points into the worktree of the entry"""
        worktree = os.path.relpath(entry['wt_path'], self.repo_path)
        return any(
            slot.target is not None and slot.target.is_relative_to(worktree)
            for slot in self._links()
            if slot.name != ignore
        )

    def _has_local_work(self, path: str, *revisions: str) -> bool:
        """
        Tell whether a repository contains anything that was never on GitHub.

        Needs no connection, and commits count as published even if their branch has been deleted on GitHub.

        :param path: path of the clone or worktree
        :param revisions: git revisions to check for commits
        """
        try:
            repo = Repo(path)
            return repo.is_dirty(untracked_files=True) or bool(
                repo.git.rev_list('--max-count=1', *revisions, '--not', '--remotes', f'--glob={PUBLISHED_REFS}')
            )
        except Exception as e:
            self.logger.warning(f'unable to check {path} for local changes: {e}')
            return True

    def _refuse_local_work(self, entry: RepoEntry):
        """raise GPError if the worktree of the entry contains local work"""
        if os.path.exists(entry['wt_path']) and self._has_local_work(entry['wt_path'], 'HEAD'):
            self.loggerr(
                f'{entry["disp_wt_path"]} contains local changes or commits, or can not be checked. '
                f'Push or discard them there with git, or delete that directory to discard them, then try again.'
            )

    def check_remove(self, name: str):
        """
        Check whether a plugin can be removed or replaced without losing local work.

        A worktree that other plugins use as well is not removed and may contain local work.

        :param name: name of the link
        :raises GPError: if it can not be removed
        """
        if name not in self.repos:
            self.loggerr(f'plugin entry {name} not found.')
        if not self._worktree_in_use(self.repos[name], ignore=name):
            self._refuse_local_work(self.repos[name])

    def _discard_worktree(self, entry: RepoEntry):
        """
        Remove worktree and clone of an entry, as far as they are neither in use nor contain local work.

        Errors are logged only, the plugin itself is already removed.
        """
        if not os.path.isdir(entry['repo_path']) or self._worktree_in_use(entry):
            return
        wt_path = entry['wt_path']
        try:
            clone = Repo(entry['repo_path'])
            if os.path.exists(wt_path):
                if self._has_local_work(wt_path, 'HEAD'):
                    self.logger.warning(f'keeping {wt_path}, it contains local changes')
                    return
                self.logger.debug(f'removing worktree {wt_path}')
                clone.git.worktree('remove', '--force', wt_path)
            # a branch with slashes has its worktree in subdirectories
            parent = os.path.dirname(wt_path)
            while parent != self.repo_path and os.path.isdir(parent) and not os.listdir(parent):
                os.rmdir(parent)
                parent = os.path.dirname(parent)

            clone.git.worktree('prune')
            if entry['branch'] in clone.heads:
                clone.git.branch('-D', entry['branch'])
            worktrees = clone.git.worktree('list', '--porcelain').splitlines()
            if sum(line.startswith('worktree ') for line in worktrees) > 1:
                self.logger.info(f'keeping repo {entry["repo_path"]} as it is still in use')
            elif self._has_local_work(entry['repo_path'], '--branches') or clone.git.stash('list'):
                self.logger.warning(f'keeping repo {entry["repo_path"]}, it contains local changes')
            else:
                self.logger.debug(f'repo {entry["repo_path"]} is no longer used, removing')
                self._rmtree(entry['repo_path'])
        except Exception as e:
            self.logger.warning(f'error while cleaning up {wt_path}: {e}')

    def remove_plugin(self, name: str) -> bool:
        """
        Remove a plugin with its worktree and put the original back if it replaced one.

        Needs no connection to GitHub. Worktree and clone stay if other plugins use them.

        :param name: name of the link
        :return: True, errors raise
        :raises GPError: if there is local work, the link could not be removed or the original not be put back
        """
        self.check_remove(name)
        try:
            restored = self._slot(name).unlink()
        except (SlotError, OSError) as e:
            self.loggerr(f'error while removing plugin {name}: {e}')
            raise
        self.logger.info(f'removed {name}' + (', original plugin is back in place' if restored else ''))
        self._discard_worktree(self.repos.pop(name))
        return True

    #
    # github API methods
    #

    def get_head_commits(self, name: str, exc: bool = False) -> bool:
        """tries to get current local and remote head commits"""

        entry = self.repos[name]
        local = entry['repo']
        if local is None:
            return False

        # get remote and local branch heads
        try:
            entry['lcommit'] = local.head.commit.hexsha
            remote = self.gh.get_repo(entry['owner'], entry['gh_repo'])
            r_branch = remote.get_branch(branch=entry['branch'])
            entry['rcommit'] = r_branch.commit.sha
            return True
        except AttributeError:
            if exc:
                f = self.loggerr
            else:
                f = self.logger.warning
            f(f'error while getting commits for {name}. Rate limit active?')
            return False
        except Exception as e:
            self.loggerr(f'error while getting commits for {name}: {e}')
            return False

    def is_repo_clean(self, name: str, exc: bool = False) -> bool:
        """checks if worktree is clean and local and remote branches are in sync"""
        if name not in self.repos:
            self.loggerr(f'repo {name} not found')
            return False

        entry = self.repos[name]
        local = entry['repo']
        if local is None:
            return False

        published = self.get_head_commits(name, exc)

        # abort if worktree isn't clean
        if local.is_dirty() or local.untracked_files != []:
            self.logger.debug(f'repo {name}: dirty: {local.is_dirty()}, untracked files: {local.untracked_files}')
            self.repos[name]['clean'] = False
            return False

        if not published:
            return False

        clean = entry['lcommit'] == entry['rcommit']
        if not clean:
            try:
                _ = list(local.iter_commits(entry['rcommit']))
                # as clean is excluded, we must be ahead. Possibly out changes are not saved, so stay as "not clean""
                pass
            except GitCommandError:
                # commit not in local, we are not clean and not ahead, so we are behind
                # being beind with clean worktree means nothing gets lost or overwritten. Allow operations
                clean = True

        self.repos[name]['clean'] = clean
        return clean

    def pull_repo(self, name: str) -> bool:
        """pull repo if clean"""
        if not name or name not in self.repos:
            self.loggerr(f'repo {name} invalid or not found')
            return False

        try:
            res = self.is_repo_clean(name)
            if not res:
                raise GPError('worktree not clean')
        except Exception as e:
            self.loggerr(f'error checking repo {name}: {e}')
            return False

        repo = self.repos[name]['repo']
        if repo is None:
            return False
        org = None
        try:
            org = repo.remotes.origin
        except Exception:
            if len(repo.remotes) > 0:
                org = repo.remotes.get('origin')

        if org is None:
            self.loggerr(f'remote "origin" not found in remotes {repo.remotes}')
            return False

        try:
            org.pull(ff_only=True)
            self._mark_published(repo, self.repos[name]['branch'])
            self.get_head_commits(name)
            return True
        except Exception as e:
            self.loggerr(f'error while pulling: {e}')
            return False

    def setup_github(self) -> bool:
        """login to github and set repo"""
        try:
            self.gh.login()
        except Exception as e:
            self.loggerr(f'error while logging in to GitHub: {e}')
            return False

        return self.gh.set_repo()

    def fetch_github_forks(self, fetch: bool = False) -> bool:
        """fetch forks from github API"""
        if self.gh:
            return self.gh.get_forks(fetch=fetch)
        else:
            return False

    def fetch_github_pulls(self, fetch: bool = False) -> bool:
        """fetch PRs from github API"""
        if self.gh:
            return self.gh.get_pulls(fetch=fetch)
        else:
            return False

    def fetch_github_branches_from(self, fork: Union[Repo, None] = None, owner: str = '', fetch: bool = False) -> dict:
        """
        fetch branches for given fork from github API

        if fork is given as fork object, use this
        if owner is given and present in self.forks, use their fork object
        """
        return self.gh.get_branches_from(fork=fork, owner=owner, fetch=fetch)

    def fetch_github_plugins_from(
        self, fork: Union[Repo, None] = None, owner: str = '', branch: str = '', fetch: bool = False
    ) -> list:
        """fetch plugin names for selected fork/branch"""
        return self.gh.get_plugins_from(fork=fork, owner=owner, branch=branch, fetch=fetch)

    def get_github_forks(self, owner: str = '') -> dict:
        """return forks or single fork for given owner"""
        if owner:
            return self.gh.forks.get(owner, {})
        else:
            return self.gh.forks

    def get_github_forklist_sorted(self) -> list:
        """return list of forks, sorted alphabetically, used forks up front"""

        # case insensitive sorted forks
        forks = sorted(self.get_github_forks().keys(), key=lambda x: x.casefold())
        sforkstop = []
        sforks = []

        # existing owners in self.repos
        owners = [v['owner'] for k, v in self.repos.items()]

        for f in forks:
            if f in owners:
                # put at top of list
                sforkstop.append(f)
            else:
                # put in nowmal list below
                sforks.append(f)

        return sforkstop + sforks

    def get_github_pulls(self, number: int = 0) -> dict:
        """return pulls or single pull for given number"""
        if number:
            return self.gh.pulls.get(number, {})
        else:
            return self.gh.pulls

    def can_restore(self, owner: str, branch: str) -> bool:
        """tell whether the githubplugin in the given branch is able to put replaced originals back"""
        fork = self.gh.get_repo(owner, 'plugins')
        if fork is None:
            return False
        try:
            fork.get_contents('githubplugin/slot.py', ref=branch)
            return True
        except GithubException:
            return False

    #
    # methods to run git actions based on github data
    #

    # unused right now, possibly remove?
    def create_repo_from_gh(
        self, number: int = 0, owner: str = '', branch: Union[Repo, str, None] = None, plugin: str = ''
    ) -> bool:
        """
        call init/create methods to download new repo and create worktree

        if number is given, the corresponding PR is used for identifying the branch
        if branch is given, it is used

        if plugin is given, it is used as plugin name. otherwise, we will try to
        deduce it from the PR title or use the branch name
        """
        r_owner = ''
        r_branch = ''
        r_plugin = plugin

        if number:
            # get data from given PR
            pr = self.get_github_pulls(number=number)
            if pr:
                r_owner = pr['owner']
                r_branch = pr['branch']
                # try to be smart about the plugin name
                if not r_plugin:
                    if ':' in pr['title']:
                        r_plugin, _ = pr['title'].split(':', maxsplit=1)
                    elif ' ' in pr['name']:
                        r_plugin, _ = pr['title'].split(' ', maxsplit=1)
                    else:
                        r_plugin = pr['title']
                    if r_plugin.lower().endswith(' plugin'):
                        r_plugin = r_plugin[:-7].strip()

        elif branch is not None and type(branch) is str and owner is not None:
            # just take given data
            r_owner = owner
            r_branch = branch
            if not r_plugin:
                r_plugin = branch

        elif branch is not None:
            # search for branch object in forks.
            # Will not succeed if branches were not fetched for this fork earlier...
            for user in self.gh.forks:
                if 'branches' in self.gh.forks[user]:
                    for b in self.gh.forks[user]['branches']:
                        if self.gh.forks[user]['branches'][b]['branch'] is branch:
                            r_owner = user
                            r_branch = b
                            if not r_plugin:
                                r_plugin = b

        # do some sanity checks on given data
        if not r_owner or not r_branch or not r_plugin:
            self.loggerr(f'unable to identify repo from owner "{r_owner}", branch "{r_branch}" and plugin "{r_plugin}"')
            return False

        if r_owner not in self.gh.forks:
            self.loggerr(f'smarthomeNG/plugins fork by owner {r_owner} not found')
            return False

        if 'branches' in self.gh.forks[r_owner] and r_branch not in self.gh.forks[r_owner]['branches']:
            self.loggerr(
                f'branch {r_branch} not found in cached branches for owner {r_owner}. Maybe re-fetch branches?'
            )

        # default id for plugin (actually not identifying the plugin but the branch...)
        name = f'{r_owner}/{r_branch}'

        return self.create_repo(name, r_owner, r_plugin.lower(), r_branch)

    #
    # general plugin methods
    #

    def run(self):
        self.logger.dbghigh(self.translate("Methode '{method}' aufgerufen", {'method': 'run()'}))
        self.alive = True  # if using asyncio, do not set self.alive here. Set it in the session coroutine

        self.read_repos_from_dir()
        try:
            self.setup_github()
            self.fetch_github_pulls()
            self.fetch_github_forks()
        except Exception as e:
            self.logger.warning(f'GitHub data not available: {e}')

    def stop(self):
        """
        Stop method for the plugin
        """
        self.logger.dbghigh(self.translate("Methode '{method}' aufgerufen", {'method': 'stop()'}))
        self.alive = False  # if using asyncio, do not set self.alive here. Set it in the session coroutine
