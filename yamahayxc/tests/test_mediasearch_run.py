"""run_search: query -> media server -> device, against a fake server and a simulated device."""

import logging
from contextlib import contextmanager, nullcontext

import pytest

from plugins.yamahayxc.mediasearch import SearchStatus, YxcListCursor, run_search
from plugins.yamahayxc.mediasearch import cds
from plugins.yamahayxc.mediasearch.cds import CdsClient, CdsSearchFinder, MediaServerError, MediaServerRef
from plugins.yamahayxc.tests.cds_fake import make_library
from plugins.yamahayxc.tests.harness import Entry, FakeBrowse, FakeDevice, FakeNetwork, make_plugin

SERVER = MediaServerRef('NaryaMedia', 'http://media.test:9000/ctl')


def device_entries(server, parent_id):
    """the browse tree the device shows for the server's container, in server order"""
    return [
        Entry(obj.title, device_entries(server, obj.id) if obj.is_container else None)
        for obj in server.children(parent_id)
    ]


def setup(library=None):
    library = library or make_library()
    root = Entry('', [Entry('NaryaMedia', device_entries(library, '0'))])
    device = FakeDevice(browse=FakeBrowse(root))
    network = FakeNetwork({'127.0.0.1': device})
    plugin, _ = make_plugin('items_search.yaml', network)
    finder = CdsSearchFinder(SERVER, CdsClient(SERVER.control_url))
    return library, device, network, plugin, finder


def search(raw_query, library, network, plugin, finder, cancelled=lambda: False):
    with library.active(), network.active():
        return run_search(raw_query, finder, YxcListCursor(plugin, '127.0.0.1'), nullcontext(), cancelled)


def test_album_query_plays_the_album():
    library, device, network, plugin, finder = setup()

    report = search('album: abbey', library, network, plugin, finder)

    assert report.status is SearchStatus.OK
    assert (report.hit.title, report.hit.album) == ('Abbey Road', 'Abbey Road')
    assert device.browse.played == [('play_now', ('NaryaMedia', 'Music', 'Album', 'Abbey Road'))]


def test_track_query_plays_the_track_inside_its_album():
    library, device, network, plugin, finder = setup()

    report = search('title: tiger', library, network, plugin, finder)

    assert report.status is SearchStatus.OK
    assert device.browse.played == [('play', ('NaryaMedia', 'Music', 'Album', 'Greatest Hits', 'Eye of the Tiger'))]


def test_bare_query_prefers_the_exact_title_and_the_album():
    library, device, network, plugin, finder = setup()

    search('help!', library, network, plugin, finder)

    assert device.browse.played == [('play_now', ('NaryaMedia', 'Music', 'Album', 'Help!'))]


def test_nothing_found_plays_nothing():
    library, device, network, plugin, finder = setup()

    report = search('zzzz', library, network, plugin, finder)

    assert report.status is SearchStatus.NO_MATCH
    assert report.hit is None
    assert device.browse.played == []


def test_blank_query_finds_nothing_without_asking_the_server():
    library, device, network, plugin, finder = setup()

    report = search('album:', library, network, plugin, finder)

    assert report.status is SearchStatus.NO_MATCH
    assert library.searches == []


def test_hit_the_device_does_not_list_fails_the_path():
    library, device, network, plugin, finder = setup()
    device.browse.root.children[0].children[0].children.pop(1)  # device lacks the 'Album' view

    report = search('album: abbey', library, network, plugin, finder)

    assert report.status is SearchStatus.PATH_FAILED
    assert report.hit.title == 'Abbey Road'
    assert device.browse.played == []


def test_superseded_search_plays_nothing():
    library, device, network, plugin, finder = setup()

    report = search('album: abbey', library, network, plugin, finder, cancelled=lambda: True)

    assert report.status is SearchStatus.IDLE
    assert device.browse.played == []


def test_unreachable_device_is_an_error():
    library, device, network, plugin, finder = setup()
    device.up = False

    report = search('album: abbey', library, network, plugin, finder)

    assert report.status is SearchStatus.ERROR


def test_unreachable_media_server_raises_for_the_caller_to_rediscover():
    library, device, network, plugin, finder = setup()
    library.control_url = 'http://elsewhere.test/ctl'

    with pytest.raises(MediaServerError):
        search('album: abbey', library, network, plugin, finder)


@contextmanager
def captured_logs():
    """collect the messages the media search modules log at INFO and above"""
    messages = []

    class Collector(logging.Handler):
        def emit(self, record):
            messages.append(record.getMessage())

    logger = logging.getLogger('plugins.yamahayxc.mediasearch')
    handler, old_level = Collector(), logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield messages
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


def test_nothing_found_is_logged_with_the_query():
    library, device, network, plugin, finder = setup()

    with captured_logs() as logs:
        search('zzzz', library, network, plugin, finder)

    assert any("nothing found for 'zzzz'" in message for message in logs)


def test_track_without_album_container_is_logged_with_title_and_album(monkeypatch):
    monkeypatch.setattr(cds, '_MAX_FALLBACK_CHILDREN', 3)
    library = make_library()
    library.add('0$1$8$orphan', '0$1$8', 'Lonely Song', 'object.item.audioItem.musicTrack', 'No Such Album')
    library, device, network, plugin, finder = setup(library)

    with captured_logs() as logs:
        report = search('lonely', library, network, plugin, finder)

    assert report.status is SearchStatus.PATH_FAILED
    assert any("no album container 'No Such Album' lists track 'Lonely Song'" in message for message in logs)
    assert any("'Lonely Song'" in message and 'none could be located' in message for message in logs)


def test_missing_menu_entry_is_logged_with_its_text_and_layer():
    library, device, network, plugin, finder = setup()
    device.browse.root.children[0].children[0].children.pop(1)

    with captured_logs() as logs:
        search('album: abbey', library, network, plugin, finder)

    assert any("no entry 'Album' in layer 2" in message for message in logs)


def test_track_without_album_tag_plays_through_its_folder():
    library = make_library()
    library.add('0$2', '0', 'Folders', 'object.container.storageFolder')
    library.add('0$2$1', '0$2', 'Kinder', 'object.container.storageFolder')
    library.add('0$2$1$0', '0$2$1', 'Lukas aufstehen', 'object.item.audioItem.musicTrack')
    library.add('0$2$1$1', '0$2$1', 'Lukas essen', 'object.item.audioItem.musicTrack')
    library, device, network, plugin, finder = setup(library)

    report = search('luka', library, network, plugin, finder)

    assert report.status is SearchStatus.OK
    assert device.browse.played == [('play', ('NaryaMedia', 'Folders', 'Kinder', 'Lukas aufstehen'))]
