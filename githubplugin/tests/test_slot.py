"""PluginSlot on real directories and symlinks."""

import os
from pathlib import Path

import pytest

from plugins.githubplugin.slot import PluginSlot, SlotError, SlotState


def make_plugin(directory: Path, version: str) -> Path:
    """create a minimal plugin directory"""
    directory.mkdir(parents=True)
    (directory / 'plugin.yaml').write_text(f'plugin:\n    version: {version}\n')
    return directory


@pytest.fixture
def plugins(tmp_path) -> Path:
    """plugins directory with an original 'foo' and two PR worktrees containing 'foo'"""
    root = tmp_path / 'plugins'
    make_plugin(root / 'foo', '1.0.0')
    make_plugin(root / 'priv_repos' / 'alice_wt_foo' / 'foo', '1.1.0')
    make_plugin(root / 'priv_repos' / 'bob_wt_fix' / 'foo', '1.2.0')
    return root


ALICE = 'priv_repos/alice_wt_foo/foo'
BOB = 'priv_repos/bob_wt_fix/foo'


def version(slot: PluginSlot) -> str:
    return (slot.path / 'plugin.yaml').read_text().split()[-1]


def test_replace_and_restore_keeps_local_edits_of_the_original(plugins):
    (plugins / 'foo' / 'local.txt').write_text('mine')
    slot = PluginSlot(plugins, 'foo')
    assert slot.state is SlotState.ORIGINAL

    slot.link(ALICE)
    assert slot.state is SlotState.REPLACED
    assert version(slot) == '1.1.0'
    assert slot.original_version == '1.0.0'

    assert slot.unlink() is True
    assert slot.state is SlotState.ORIGINAL
    assert version(slot) == '1.0.0'
    assert (slot.path / 'local.txt').read_text() == 'mine'
    assert not slot.parked.exists()


def test_second_replacement_keeps_the_first_original(plugins):
    slot = PluginSlot(plugins, 'foo')
    slot.link(ALICE)
    slot.link(BOB)
    assert version(slot) == '1.2.0'
    slot.unlink()
    assert version(slot) == '1.0.0'


def test_slot_without_original(plugins):
    slot = PluginSlot(plugins, 'priv_foo')
    assert slot.state is SlotState.EMPTY
    slot.link(ALICE)
    assert slot.state is SlotState.LINKED
    assert slot.original_version == ''
    assert slot.unlink() is False
    assert slot.state is SlotState.EMPTY


def test_failed_link_puts_the_original_back(plugins, monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError('no symlinks here')

    monkeypatch.setattr(os, 'symlink', refuse)
    slot = PluginSlot(plugins, 'foo')
    with pytest.raises(OSError):
        slot.link(ALICE)
    assert slot.state is SlotState.ORIGINAL
    assert version(slot) == '1.0.0'


def test_missing_target_changes_nothing(plugins):
    slot = PluginSlot(plugins, 'foo')
    with pytest.raises(SlotError):
        slot.link('priv_repos/alice_wt_foo/bar')
    assert slot.state is SlotState.ORIGINAL


def test_original_reappearing_beside_the_parked_one_is_never_touched(plugins):
    """git restore / reset --hard puts the tracked directory back in place of the link"""
    slot = PluginSlot(plugins, 'foo')
    slot.link(ALICE)
    slot.path.unlink()
    make_plugin(slot.path, '1.0.1')

    assert slot.state is SlotState.CONFLICT
    with pytest.raises(SlotError):
        slot.link(BOB)
    with pytest.raises(SlotError):
        slot.unlink()
    assert version(slot) == '1.0.1'
    assert slot.original_version == '1.0.0'


def test_parked_original_survives_a_manually_deleted_link(plugins):
    slot = PluginSlot(plugins, 'foo')
    slot.link(ALICE)
    slot.path.unlink()
    assert slot.state is SlotState.PARKED
    slot.link(BOB)
    slot.unlink()
    assert version(slot) == '1.0.0'


def test_link_to_deleted_worktree_can_still_be_restored(plugins):
    slot = PluginSlot(plugins, 'foo')
    slot.link(ALICE)
    (plugins / ALICE / 'plugin.yaml').unlink()
    (plugins / ALICE).rmdir()
    assert slot.state is SlotState.REPLACED
    slot.unlink()
    assert version(slot) == '1.0.0'


def test_foreign_symlink_counts_as_original(plugins, tmp_path):
    make_plugin(tmp_path / 'elsewhere', '0.9.0')
    (plugins / 'bar').symlink_to(tmp_path / 'elsewhere')
    slot = PluginSlot(plugins, 'bar')
    assert slot.state is SlotState.ORIGINAL
    slot.link(ALICE)
    slot.unlink()
    assert version(slot) == '0.9.0'


@pytest.mark.parametrize('name', ['', '.', '..', 'a/b', '../foo', 'priv_repos', '.git'])
def test_illegal_names(plugins, name):
    with pytest.raises(SlotError):
        PluginSlot(plugins, name)


def test_parked_lists_all_parked_originals(plugins):
    PluginSlot(plugins, 'foo').link(ALICE)
    assert [slot.name for slot in PluginSlot.all_parked(plugins)] == ['foo']
