"""Items and logics changed at runtime, and reading the values again after a reconnect."""

import struct
from types import SimpleNamespace
from unittest import mock

import pytest

import tests.common as common
from plugins.knx import KNX
from plugins.knx.globals import DPT, ITEM, ITEMS, LOGIC, LOGICS
from plugins.knx.knxd import KNXD
from tests.mock.core import MockSmartHome
from tests.plugin_contract.base import make_plugin_instance

common.register_shng_log_levels()

PARAMETERS = {
    'provider': 'knxd',
    'host': '127.0.0.1',
    'port': 6720,
    'loglevel_knxd_cache_problems': 'INFO',
    'time_ga': '',
    'date_ga': '',
    'send_time': 0,
    'enable_stats': True,
    'log_own_packets': False,
    'busmonitor': 'off',
    'readonly': False,
    'project_file_password': '',
    'use_project_file': False,
    'projectpath': '',
}
OFF, ON = b'\x00\x80', b'\x00\x81'


class KNXUnderTest(KNX):
    """Accepts the parameters as arguments, as make_plugin_instance() passes them."""

    def __init__(self, sh, **parameters):
        super().__init__(sh)


class FakeItem:
    """The parts of an item the plugin uses; counts how often it is set."""

    def __init__(self, path, **conf):
        self.property = SimpleNamespace(path=path)
        self.conf = conf
        self.value = False
        self.updates = 0

    def __call__(self, value=None, caller=None, source=None, dest=None):
        if value is None:
            return self.value
        self.value = value
        self.updates += 1

    def __str__(self):
        return self.property.path

    def type(self):
        return 'bool'

    def remove_method_trigger(self, method):
        pass


class FakeScheduler:
    def __init__(self):
        self.jobs = {}

    def add(self, name, obj, *args, **kwargs):
        self.jobs[name] = obj

    def get(self, name, from_smartplugin=False):
        return self.jobs.get(name)

    def remove(self, name, from_smartplugin=False):
        self.jobs.pop(name, None)


@pytest.fixture
def plugin():
    sh = MockSmartHome()
    sh.scheduler = FakeScheduler()
    with mock.patch('plugins.knx.Tcp_client'):
        plugin = make_plugin_instance(KNXUnderTest, sh, PARAMETERS)
    plugin.sent = []
    plugin._client.send.side_effect = lambda frame: plugin.sent.append(bytes(frame[2:]))
    return plugin


def ga_bytes(ga):
    main, middle, sub = map(int, ga.split('/'))
    return struct.pack('>H', main << 11 | middle << 8 | sub)


def receive(plugin, ga, data, message=KNXD.GROUP_PACKET):
    plugin.handle_knxd_message(struct.pack('>H', message) + b'\x11\x05' + ga_bytes(ga) + data)


def connect(plugin):
    """Connect to knxd; return the requests sent as (message type, group address)."""
    plugin.sent.clear()
    plugin.handle_connect(plugin._client)
    wanted = (KNXD.CACHE_READ, KNXD.CACHE_READ_NOWAIT, KNXD.GROUP_PACKET)
    requests = [(struct.unpack('>H', frame[:2])[0], frame[2:4]) for frame in plugin.sent]
    return [(kind, plugin.decode(ga, 'ga')) for kind, ga in requests if kind in wanted]


def edit(plugin, item, **conf):
    """Change an item like Items.edit_item() does: remove, parse again, run again."""
    plugin.remove_item(item)
    item.conf = conf
    plugin.parse_item(item)
    if not plugin.alive:
        plugin.run()


def test_changed_item_does_not_react_to_its_old_addresses(plugin):
    item = FakeItem('lamp', knx_dpt='1', knx_listen='1/1/2', knx_reply='1/1/3', knx_init='1/1/4', knx_cache='1/1/5')
    plugin.parse_item(item)
    plugin.run()

    edit(plugin, item, knx_dpt='1', knx_listen='1/1/9')
    receive(plugin, '1/1/2', ON)

    assert item.updates == 0
    assert list(plugin.gal) == ['1/1/9']
    assert plugin.gar == {}
    assert connect(plugin) == []


def test_changed_data_type_is_used(plugin):
    item = FakeItem('lamp', knx_dpt='1', knx_listen='1/1/2')
    plugin.parse_item(item)

    edit(plugin, item, knx_dpt='5', knx_listen='1/1/2')

    assert plugin.gal['1/1/2'][DPT] == '5'


def test_other_item_on_the_same_address_stays(plugin):
    lamp, other = (FakeItem(path, knx_dpt='1', knx_listen='1/1/2') for path in ('lamp', 'other'))
    plugin.parse_item(lamp)
    plugin.parse_item(other)

    plugin.remove_item(lamp)
    receive(plugin, '1/1/2', ON)

    assert plugin.gal['1/1/2'][ITEMS] == [other]
    assert (lamp.updates, other.updates) == (0, 1)


def test_items_are_registered_only_if_they_are_used(plugin):
    used = FakeItem('used', knx_dpt='1', knx_listen='1/1/2')
    unused = FakeItem('unused')
    plugin.parse_item(used)
    plugin.parse_item(unused)

    assert plugin.get_item_list() == [used]


def test_poll_without_data_type_is_reported(plugin):
    with mock.patch.object(plugin.logger, 'warning') as warning:
        plugin.parse_item(FakeItem('window', knx_poll=['1/1/2', 60]))

    assert 'knx_dpt' in warning.call_args.args[0]


def test_polling_ends_with_stop_and_with_the_item(plugin):
    item = FakeItem('window', knx_dpt='1', knx_poll=['1/1/2', 60])
    plugin.parse_item(item)
    jobs = plugin.get_sh().scheduler.jobs
    plugin.run()
    assert len(jobs) == 1

    plugin.stop()
    assert jobs == {}
    plugin._poll(item=item, ga='1/1/2', interval=60)
    assert jobs == {}

    plugin.run()
    assert len(jobs) == 1
    plugin.remove_item(item)
    plugin.run()
    assert jobs == {}


def test_reloaded_logic_replaces_the_old_one(plugin):
    old, new = (mock.Mock(conf={'knx_dpt': '1', 'knx_listen': '1/2/1', 'knx_reply': '1/2/2'}) for _ in range(2))
    old.name = new.name = 'logic1'
    plugin.parse_logic(old)

    plugin.parse_logic(new)
    receive(plugin, '1/2/1', ON)

    assert plugin.gal['1/2/1'][LOGICS] == [new]
    assert plugin.gar['1/2/2'][LOGIC] is new
    old.trigger.assert_not_called()
    new.trigger.assert_called_once()


def test_second_reply_warning_names_the_first_one(plugin):
    item = FakeItem('lamp', knx_dpt='1', knx_reply='1/2/2')
    logic = mock.Mock(conf={'knx_dpt': '1', 'knx_reply': '1/2/2'})
    logic.name = 'logic1'
    plugin.parse_item(item)

    with mock.patch.object(plugin.logger, 'warning') as warning:
        plugin.parse_logic(logic)

    assert warning.call_args.args[0].endswith('already defined for lamp')
    assert plugin.gar['1/2/2'][ITEM] is item


def test_values_are_refreshed_from_the_cache_only_after_a_reconnect(plugin):
    plugin.parse_item(FakeItem('a', knx_dpt='1', knx_cache='1/3/1'))
    plugin.parse_item(FakeItem('b', knx_dpt='1', knx_init='1/3/2'))
    plugin.run()

    assert connect(plugin) == [(KNXD.CACHE_READ, '1/3/1'), (KNXD.GROUP_PACKET, '1/3/2')]
    for _ in range(2):
        assert connect(plugin) == [(KNXD.CACHE_READ_NOWAIT, '1/3/1'), (KNXD.CACHE_READ_NOWAIT, '1/3/2')]
    kinds = [struct.unpack('>H', frame[:2])[0] for frame in plugin.sent]
    assert kinds.index(KNXD.OPEN_GROUPCON) > max(i for i, k in enumerate(kinds) if k == KNXD.CACHE_READ_NOWAIT)


def test_new_item_is_read_and_the_others_are_refreshed(plugin):
    plugin.parse_item(FakeItem('a', knx_dpt='1', knx_cache='1/3/1'))
    plugin.run()
    connect(plugin)

    plugin.parse_item(FakeItem('b', knx_dpt='1', knx_cache='1/3/2'))

    assert connect(plugin) == [(KNXD.CACHE_READ_NOWAIT, '1/3/1'), (KNXD.CACHE_READ, '1/3/2')]


def test_refresh_sets_only_changed_items_and_triggers_no_logic(plugin):
    item = FakeItem('a', knx_dpt='1', knx_cache='1/3/1')
    logic = mock.Mock(conf={'knx_dpt': '1', 'knx_listen': '1/3/1'})
    plugin.parse_item(item)
    plugin.parse_logic(logic)
    plugin.run()
    connect(plugin)
    receive(plugin, '1/3/1', OFF, KNXD.CACHE_READ)
    logic.reset_mock()
    connect(plugin)

    receive(plugin, '1/3/1', OFF, KNXD.CACHE_READ_NOWAIT)
    assert item.updates == 1
    receive(plugin, '1/3/1', ON, KNXD.CACHE_READ_NOWAIT)

    assert (item.updates, item.value) == (2, True)
    logic.trigger.assert_not_called()


def test_refresh_without_cache_value_keeps_the_item(plugin):
    item = FakeItem('a', knx_dpt='1', knx_cache='1/3/1')
    plugin.parse_item(item)
    plugin.run()
    connect(plugin)
    receive(plugin, '1/3/1', ON, KNXD.CACHE_READ)
    connect(plugin)

    receive(plugin, '1/3/1', b'', KNXD.CACHE_READ_NOWAIT)

    assert item.value is True
    assert plugin._cache_ga_response_no_value == []


@pytest.mark.parametrize('attribute', ['knx_cache', 'knx_init'])
def test_removed_item_is_not_read_for_a_listening_one(plugin, attribute):
    item = FakeItem('a', knx_dpt='1', **{attribute: '1/3/1'})
    plugin.parse_item(item)
    plugin.parse_item(FakeItem('listener', knx_dpt='1', knx_listen='1/3/1'))
    plugin.run()

    plugin.remove_item(item)
    plugin.run()

    assert connect(plugin) == []


@pytest.mark.parametrize('attribute', ['knx_cache', 'knx_init'])
def test_removed_item_is_not_refreshed_for_a_listening_one(plugin, attribute):
    item = FakeItem('a', knx_dpt='1', **{attribute: '1/3/1'})
    plugin.parse_item(item)
    plugin.parse_item(FakeItem('listener', knx_dpt='1', knx_listen='1/3/1'))
    plugin.run()
    connect(plugin)

    plugin.remove_item(item)
    plugin.run()

    assert connect(plugin) == []
    assert plugin.get_unsatisfied_cache_read_ga() == []


def test_address_of_two_items_is_read_while_one_of_them_is_left(plugin):
    first, second = (FakeItem(path, knx_dpt='1', knx_cache='1/3/1') for path in ('first', 'second'))
    plugin.parse_item(first)
    plugin.parse_item(second)
    plugin.run()

    plugin.remove_item(first)
    plugin.run()

    assert connect(plugin) == [(KNXD.CACHE_READ, '1/3/1')]


def test_value_missing_so_far_is_initial_even_after_a_new_item(plugin):
    item = FakeItem('a', knx_dpt='1', knx_cache='1/3/1')
    logic = mock.Mock(conf={'knx_dpt': '1', 'knx_listen': '1/3/1'})
    plugin.parse_item(item)
    plugin.parse_logic(logic)
    plugin.run()
    connect(plugin)
    plugin.parse_item(FakeItem('b', knx_dpt='1', knx_cache='1/3/2'))
    connect(plugin)

    assert plugin.get_unsatisfied_cache_read_ga() == ['1/3/1', '1/3/2']
    receive(plugin, '1/3/1', OFF, KNXD.CACHE_READ_NOWAIT)

    assert item.updates == 1
    logic.trigger.assert_called_once()


def test_statistics_can_be_switched_at_runtime(plugin):
    plugin.disable_stats()
    receive(plugin, '1/1/2', ON)
    assert plugin.stats_ga == {}

    plugin.enable_stats = True
    receive(plugin, '1/1/2', ON)

    assert plugin.stats_ga['1/1/2']['write'] == 1
