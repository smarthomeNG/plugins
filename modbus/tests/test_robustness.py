"""Silent devices, busy answers and shared gateways, over real loopback TCP."""

import time

import pytest

from plugins.modbus.model import Table
from plugins.modbus.tests.sunspec_rig import image, model
from plugins.modbus.tests.test_async_io import Simulator, rig_for, wait_until

FAST = {'timeout': 0.2, 'retries': 0}

ONE_VALUE = """
dev:
    value:
        type: num
        modBusAddress: 0
        modBusDirection: read_write
"""


@pytest.fixture
def simulator():
    server = Simulator()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def started():
    """``started(rig)`` runs its plugin, waits for the connection and stops it at teardown."""
    rigs = []

    def start(rig):
        rigs.append(rig)
        rig.plugin.run()
        wait_until(lambda: rig.plugin.connected)
        return rig

    yield start
    for rig in rigs:
        rig.plugin.stop()


def poll(plugin):
    """One complete read pass."""
    plugin._trigger_async_read()
    wait_until(lambda: plugin._scheduled_read_task is not None and plugin._scheduled_read_task.done())


@pytest.mark.parametrize('retries', [0, 2])
def test_timeout_and_retries_bound_a_request(tmp_path, simulator, started, retries):
    simulator.silent_units.add(7)
    rig = started(rig_for(tmp_path, simulator, items=ONE_VALUE, timeout=0.2, retries=retries))

    begin = time.monotonic()
    poll(rig.plugin)

    assert time.monotonic() - begin < 0.2 * (retries + 1) + 0.8
    assert len(simulator.requests) == retries + 1


THREE_UNITS = """
dev:
    first:
        type: num
        modBusAddress: 0
        modBusUnit: 1
        modBusDirection: read_write
    second:
        type: num
        modBusAddress: 0
        modBusUnit: 2
        modBusDirection: read_write
    third:
        type: num
        modBusAddress: 0
        modBusUnit: 3
        modBusDirection: read_write
"""


def values(rig):
    return [rig.item(f'dev.{name}')() for name in ('first', 'second', 'third')]


def test_silent_unit_leaves_the_others_read_on_the_same_connection(tmp_path, simulator, started):
    simulator.silent_units.add(2)
    rig = started(rig_for(tmp_path, simulator, items=THREE_UNITS, **FAST))

    poll(rig.plugin)
    assert values(rig) == [1234, 0, 1234]

    simulator.registers[0] = 55
    poll(rig.plugin)
    assert values(rig) == [55, 0, 55]
    assert simulator.accepted == 1


@pytest.mark.parametrize('items, silent', [(ONE_VALUE, {7}), (THREE_UNITS, {1, 2, 3})], ids=['only unit', 'all units'])
def test_connection_is_renewed_if_no_unit_answers(tmp_path, simulator, started, items, silent):
    simulator.silent_units.update(silent)
    rig = started(rig_for(tmp_path, simulator, items=items, **FAST))

    poll(rig.plugin)

    wait_until(lambda: simulator.accepted == 2)


def test_write_to_a_silent_unit_keeps_the_connection_of_the_others(tmp_path, simulator, started):
    simulator.silent_units.add(2)
    rig = started(rig_for(tmp_path, simulator, cycle=0, items=THREE_UNITS, **FAST))

    rig.item('dev.second')(5, 'test')
    wait_until(lambda: any('write exception' in x for x in rig.logs.messages()))
    rig.item('dev.third')(6, 'test')

    wait_until(lambda: simulator.registers[0] == 6)
    assert simulator.accepted == 1


SUNSPEC_AND_REGISTER = """
dev:
    value:
        type: num
        modBusAddress: 0
    sun:
        type: num
        modBusSunSpec: 123.WMaxLimPct
        modBusUnit: 2
        modBusDirection: read_write
"""

SUNSPEC_ONLY = """
dev:
    sun:
        type: num
        modBusSunSpec: 103.W
        modBusUnit: 2
"""


def test_silent_sunspec_unit_is_scanned_again_without_stopping_the_others(tmp_path, simulator, started):
    simulator.silent_units.add(2)
    rig = started(rig_for(tmp_path, simulator, items=SUNSPEC_AND_REGISTER, **FAST))

    poll(rig.plugin)
    poll(rig.plugin)

    assert rig.item('dev.value')() == 1234
    assert [unit for unit, _ in simulator.requests].count(2) == 2
    assert simulator.accepted == 1


def test_write_to_an_unscanned_sunspec_unit_is_reported(tmp_path, simulator, started):
    simulator.silent_units.add(2)
    rig = started(rig_for(tmp_path, simulator, cycle=0, items=SUNSPEC_AND_REGISTER, **FAST))

    rig.item('dev.sun')(5, 'test')

    wait_until(lambda: any('write skipped' in x and 'unit 2' in x for x in rig.logs.messages()))


def write_once(rig, simulator, value=5):
    """Write ``value`` to dev.value and wait for the write task to end."""
    rig.item('dev.value')(value, 'test')
    wait_until(lambda: simulator.requests and not rig.plugin._write_tasks)


@pytest.mark.parametrize('code', [6, 10, 11], ids=['busy', 'no gateway path', 'target did not respond'])
def test_write_is_repeated_after_a_transient_error(tmp_path, simulator, started, code):
    simulator.write_errors = [code]
    rig = started(rig_for(tmp_path, simulator, cycle=0, items=ONE_VALUE))

    write_once(rig, simulator)

    assert simulator.registers[0] == 5
    assert len(simulator.requests) == 2
    assert not [x for x in rig.logs.messages() if 'write error' in x]


@pytest.mark.parametrize(
    'errors, requests',
    [([11, 11, 11], 3), ([2], 1), ([4], 1)],
    ids=['keeps failing', 'illegal address', 'device failure'],
)
def test_failing_write_is_reported_once_and_keeps_the_connection(tmp_path, simulator, started, errors, requests):
    simulator.write_errors = list(errors)
    rig = started(rig_for(tmp_path, simulator, cycle=0, items=ONE_VALUE))

    write_once(rig, simulator)

    assert len(simulator.requests) == requests
    assert simulator.registers[0] == 1234
    assert len([x for x in rig.logs.messages() if x.startswith('write error')]) == 1
    assert rig.plugin.connected
    assert simulator.accepted == 1


def test_a_retry_does_not_overwrite_a_newer_value(tmp_path, simulator, started):
    simulator.write_errors = [6]
    rig = started(rig_for(tmp_path, simulator, cycle=0, items=ONE_VALUE))
    rig.plugin._write_retry_pause = 0.5

    rig.item('dev.value')(5, 'test')
    wait_until(lambda: simulator.requests)
    rig.item('dev.value')(8, 'test')
    wait_until(lambda: len(simulator.requests) == 3 and not rig.plugin._write_tasks)

    assert simulator.registers[0] == 8


def test_write_without_connection_is_reported(tmp_path, simulator):
    rig = rig_for(tmp_path, simulator, cycle=0, items=ONE_VALUE)
    try:
        rig.plugin.run()
        wait_until(lambda: rig.plugin.connected)
        rig.plugin.connected = False

        sent = rig.plugin.run_asyncio_coro(rig.plugin._send(Table.HOLDING_REGISTER, 7, 0, [1]))

        assert sent is False
        assert any('write skipped' in x for x in rig.logs.messages())
    finally:
        rig.plugin.stop()


# unit 2 holds two blocks, the first of two items
BEHIND_GATEWAY = """
dev:
    first:
        type: num
        modBusAddress: 0
        modBusUnit: 1
    second:
        type: num
        modBusAddress: 0
        modBusUnit: 2
    next_to_second:
        type: num
        modBusAddress: 1
        modBusUnit: 2
    apart_from_second:
        type: num
        modBusAddress: 10
        modBusUnit: 2
    third:
        type: num
        modBusAddress: 0
        modBusUnit: 3
"""


def requests_to(simulator, unit):
    return [asked for asked, _ in simulator.requests].count(unit)


@pytest.mark.parametrize('code', [10, 11], ids=['no gateway path', 'target did not respond'])
def test_unit_the_gateway_cannot_reach_is_asked_once_per_pass(tmp_path, simulator, started, code):
    simulator.gateway_errors = {2: code}
    rig = started(rig_for(tmp_path, simulator, items=BEHIND_GATEWAY))

    poll(rig.plugin)
    assert requests_to(simulator, 2) == 1
    assert values(rig) == [1234, 0, 1234]

    del simulator.gateway_errors[2]
    poll(rig.plugin)
    assert values(rig) == [1234, 1234, 1234]
    assert simulator.accepted == 1


def test_an_unreachable_only_unit_keeps_the_connection_to_the_gateway(tmp_path, simulator, started):
    simulator.gateway_errors = {7: 11}
    rig = started(rig_for(tmp_path, simulator, items=ONE_VALUE))

    poll(rig.plugin)
    poll(rig.plugin)

    assert len(simulator.requests) == 2
    assert rig.plugin.connected
    assert simulator.accepted == 1


@pytest.mark.parametrize('items', [SUNSPEC_AND_REGISTER, SUNSPEC_ONLY], ids=['with registers', 'SunSpec only'])
def test_unreachable_sunspec_unit_is_scanned_again(tmp_path, simulator, started, items):
    simulator.gateway_errors = {2: 11}
    rig = started(rig_for(tmp_path, simulator, items=items))

    poll(rig.plugin)
    poll(rig.plugin)

    assert requests_to(simulator, 2) == 2
    assert rig.plugin.connected
    assert simulator.accepted == 1


def test_sunspec_listing_of_an_unreachable_unit_says_so(tmp_path, simulator, started):
    simulator.gateway_errors = {2: 11}
    rig = started(rig_for(tmp_path, simulator, items=ONE_VALUE))

    listing = rig.plugin.run_asyncio_coro(rig.plugin.scan_sunspec(2))

    assert 'cannot reach unit 2' in listing.error


REGISTER_AND_SUNSPEC_ON_ONE_UNIT = """
dev:
    value:
        type: num
        modBusAddress: 0
        modBusUnit: 2
    sun:
        type: num
        modBusSunSpec: 103.W
        modBusUnit: 2
"""


@pytest.mark.parametrize(
    'items, unit',
    [(SUNSPEC_ONLY, 2), (REGISTER_AND_SUNSPEC_ON_ONE_UNIT, 2), (ONE_VALUE, 7)],
    ids=['SunSpec only', 'registers of a skipped unit', 'registers only'],
)
def test_continuous_mode_pauses_after_a_pass_that_read_nothing(tmp_path, simulator, started, items, unit):
    simulator.gateway_errors = {unit: 10}
    started(rig_for(tmp_path, simulator, cycle=-1, items=items))
    wait_until(lambda: simulator.requests)

    time.sleep(0.5)

    assert len(simulator.requests) <= 2


WRITTEN_AND_SILENT = """
dev:
    switch:
        type: num
        %s
        modBusUnit: 1
        modBusDirection: write
    silent:
        type: num
        %s
        modBusUnit: 2
"""


@pytest.mark.parametrize(
    'written, read',
    [('modBusSunSpec: 123.Conn', 'modBusSunSpec: 103.W'), ('modBusSunSpec: 123.Conn', 'modBusAddress: 0')],
    ids=['silent SunSpec unit', 'silent register unit'],
)
def test_a_scanned_unit_that_is_not_read_keeps_the_connection(tmp_path, simulator, started, written, read):
    simulator.size = 65536
    simulator.registers = image(40000, model(123, [0] * 24))
    simulator.silent_units.add(2)
    rig = started(rig_for(tmp_path, simulator, items=WRITTEN_AND_SILENT % (written, read), **FAST))

    for _pass in range(3):
        wait_until(lambda: rig.plugin.connected)
        poll(rig.plugin)

    assert simulator.accepted == 1


def test_a_written_unit_that_is_not_read_keeps_the_connection(tmp_path, simulator, started):
    simulator.silent_units.add(2)
    items = WRITTEN_AND_SILENT % ('modBusAddress: 0', 'modBusAddress: 0')
    rig = started(rig_for(tmp_path, simulator, items=items, **FAST))
    rig.item('dev.switch')(1, 'test')
    wait_until(lambda: simulator.requests and not rig.plugin._write_tasks)

    for _pass in range(3):
        wait_until(lambda: rig.plugin.connected)
        poll(rig.plugin)

    assert simulator.accepted == 1


def test_connection_is_renewed_if_units_that_answered_all_go_silent(tmp_path, simulator, started):
    rig = started(rig_for(tmp_path, simulator, items=THREE_UNITS, **FAST))
    poll(rig.plugin)

    simulator.silent_units.update({1, 2, 3})
    poll(rig.plugin)

    wait_until(lambda: simulator.accepted == 2)
