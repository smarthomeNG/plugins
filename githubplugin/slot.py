#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2026-      Sebastian Helms           Morg @ knx-user-forum
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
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

"""
A plugin directory that a link into ``priv_repos`` can take the place of, and get back.

This module knows files and links only, neither git nor GitHub.
"""

import os
from enum import Enum
from pathlib import Path

from lib.shyaml import yaml_load

REPO_DIR = 'priv_repos'
"""directory below ``plugins`` with the repositories and worktrees"""

PARK_DIR = '_originals'
"""directory below ``REPO_DIR`` with the replaced originals; GitHub logins cannot start with an underscore"""


class SlotError(Exception):
    """The slot is not in a state that allows the operation; nothing was changed."""


class SlotState(Enum):
    """What occupies a plugin directory name; derived from the file system only."""

    EMPTY = 'empty'  # nothing there
    ORIGINAL = 'original'  # a plugin that was not installed by the githubplugin
    LINKED = 'linked'  # link into priv_repos, nothing was replaced
    REPLACED = 'replaced'  # link into priv_repos, original is parked
    PARKED = 'parked'  # original is parked, but the link is gone
    CONFLICT = 'conflict'  # original is parked, but another plugin took its place


def plugin_version(plugin_dir: Path) -> str:
    """return the version from the plugin.yaml in the given directory, '' if there is none"""
    metadata = yaml_load(str(plugin_dir / 'plugin.yaml'), ignore_notfound=True) or {}
    return str((metadata.get('plugin') or {}).get('version', ''))


class PluginSlot:
    """
    One name in the plugins directory.

    ``link()`` puts a link to a plugin in ``priv_repos`` there and parks an original that is in the way,
    ``unlink()`` is the exact inverse. The original is moved, never copied or deleted, so local changes to
    it survive.

    :param plugins_dir: absolute path of the plugins directory
    :param name: name of the plugin directory or link
    :raises SlotError: if name is not a plain directory name
    """

    def __init__(self, plugins_dir: str | Path, name: str):
        if not name or name.startswith('.') or '/' in name or os.sep in name or name == REPO_DIR:
            raise SlotError(f'invalid plugin name "{name}"')
        self.name = name
        self.plugins_dir = Path(plugins_dir)
        self.path = self.plugins_dir / name
        self.parked = self.plugins_dir / REPO_DIR / PARK_DIR / name

    @classmethod
    def all_parked(cls, plugins_dir: str | Path) -> list['PluginSlot']:
        """return the slots of all parked originals, sorted by name"""
        park_dir = Path(plugins_dir) / REPO_DIR / PARK_DIR
        if not park_dir.is_dir():
            return []
        return [cls(plugins_dir, name) for name in sorted(os.listdir(park_dir)) if not name.startswith('.')]

    @property
    def target(self) -> Path | None:
        """path the link points to, relative to ``REPO_DIR``; None if there is no link into ``REPO_DIR``"""
        if not self.path.is_symlink():
            return None
        try:
            return (self.plugins_dir / os.readlink(self.path)).relative_to(self.plugins_dir / REPO_DIR)
        except ValueError:
            return None

    @property
    def state(self) -> SlotState:
        """current state of the slot"""
        parked = os.path.lexists(self.parked)
        if self.target is not None:
            return SlotState.REPLACED if parked else SlotState.LINKED
        if os.path.lexists(self.path):
            return SlotState.CONFLICT if parked else SlotState.ORIGINAL
        return SlotState.PARKED if parked else SlotState.EMPTY

    @property
    def original_version(self) -> str:
        """version of the parked original, '' if none is parked"""
        return plugin_version(self.parked)

    def link(self, target: str):
        """
        Link the slot to a plugin, parking an original that is in the way.

        :param target: path of the plugin directory, relative to the plugins directory
        :raises SlotError: if the target is no plugin, or a parked original has been superseded by another one
        :raises OSError: if the file system refuses; the slot is as it was before
        """
        if not (self.plugins_dir / target / 'plugin.yaml').is_file():
            raise SlotError(f'{target} is not a plugin')
        state = self.state
        if state is SlotState.CONFLICT:
            raise SlotError(self._conflict())

        if state in (SlotState.LINKED, SlotState.REPLACED):
            previous = os.readlink(self.path)
            self.path.unlink()
            self._symlink_or(target, lambda: os.symlink(previous, self.path))
        elif state is SlotState.ORIGINAL:
            self.parked.parent.mkdir(parents=True, exist_ok=True)
            os.rename(self.path, self.parked)
            self._symlink_or(target, lambda: os.rename(self.parked, self.path))
        else:
            os.symlink(target, self.path)

    def unlink(self) -> bool:
        """
        Remove the link and put a parked original back.

        :return: True if an original was put back
        :raises SlotError: if there is no link into ``REPO_DIR``
        :raises OSError: if the file system refuses; the slot is as it was before
        """
        state = self.state
        if state is SlotState.CONFLICT:
            raise SlotError(self._conflict())
        if state not in (SlotState.LINKED, SlotState.REPLACED):
            raise SlotError(f'{self.path} is not a link to a plugin in {REPO_DIR}')

        previous = os.readlink(self.path)
        self.path.unlink()
        if state is SlotState.LINKED:
            return False
        try:
            os.rename(self.parked, self.path)
        except OSError:
            os.symlink(previous, self.path)
            raise
        return True

    def _symlink_or(self, target: str, undo):
        """create the link, call undo and re-raise if that fails"""
        try:
            os.symlink(target, self.path)
        except OSError:
            undo()
            raise

    def _conflict(self) -> str:
        return f'{self.path} exists beside its parked original {self.parked}, remove or move one of them manually'
