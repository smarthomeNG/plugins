#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2012-2013 Marcus Popp                         marcus@popp.mx
#  Copyright 2016- Christian Strassburg               c.strassburg@gmx.de
#  Copyright 2017- Serge Wagener                     serge@wagener.family
#  Copyright 2017-2022 Bernd Meiners                Bernd.Meiners@mail.de
#########################################################################
#  This file is part of SmartHomeNG.py.
#  Visit:  https://github.com/smarthomeNG/
#          https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  SmartHomeNG.py is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG.py is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG.py. If not, see <http://www.gnu.org/licenses/>.
#########################################################################

import logging
import struct
import binascii
import random
import time
import pathlib

from lib.network import Tcp_client
from lib.utils import Utils
from lib.item import Items
from lib.model.smartplugin import SmartPlugin
from lib.shtime import Shtime

from . import dpts
from . import knxproj
from .cachereads import CacheReadTracker
from .connection import CacheReadConnection, KnxdFrameReader, frame_packet
from .knxd import KNXD
from .globals import (
    DPT,
    FLAG_KNXREAD,
    FLAG_KNXRESPONSE,
    FLAG_KNXWRITE,
    FLAG_RESERVED,
    ITEM,
    ITEMS,
    KNXD_CACHEREAD_DELAY,
    KNXD_CACHEREAD_RETRY_DELAYS,
    KNXD_CACHEREAD_TIMEOUT,
    KNX_CACHE,
    KNX_DATA_MASK,
    KNX_DPT,
    KNX_DTP,
    KNX_FLAG_MASK,
    KNX_INIT,
    KNX_LISTEN,
    KNX_POLL,
    KNX_REPLY,
    KNX_SEND,
    KNX_SOURCE_INIT,
    KNX_STATUS,
    LOGIC,
    LOGICS,
)
from .webif import WebInterface


class KNX(SmartPlugin):
    PLUGIN_VERSION = '2.0.2'

    # tags actually used by the plugin are shown here
    # can be used later for backend item editing purposes, to check valid item attributes
    ITEM_TAG = [KNX_DPT, KNX_STATUS, KNX_SEND, KNX_REPLY, KNX_LISTEN, KNX_INIT, KNX_CACHE, KNX_POLL]
    ITEM_TAG_PLUS = [KNX_DTP]

    # provider for KNX service
    PROVIDER_KNXD = 'knxd'
    PROVIDER_KNXIP = 'IP Interface'
    PROVIDER_KNXMC = 'IP Router'

    def __init__(self, smarthome):
        """Initializes the plugin."""

        # call init code of parent class (SmartPlugin)
        super().__init__()

        self.provider = self.get_parameter_value('provider')
        self.host = self.get_parameter_value('host')
        self.port = self.get_parameter_value('port')
        self.loglevel_knxd_cache_problems = self.get_parameter_value('loglevel_knxd_cache_problems')

        name = 'plugins.' + self.get_fullname()
        self._client = Tcp_client(
            name=name, host=self.host, port=self.port, binary=True, autoreconnect=True, connect_cycle=5, retry_cycle=30
        )
        self._frames = KnxdFrameReader(self.handle_knxd_message, self._log_knxd_framing_error)
        self._client.set_callbacks(
            connected=self.handle_connect, data_received=self._frames.feed
        )  # , disconnected=disconnected_callback, data_received=receive_callback

        if self.logger.isEnabledFor(logging.DEBUG):
            self.logger.debug('init knx')
        self.shtime = Shtime.get_instance()

        self.gal = {}  # group addresses to listen to {DPT: dpt, ITEMS: [item 1, item 2, ..., item n], LOGICS: [ logic 1, logic 2, ..., logic n]}
        self.gar = {}  # group addresses to reply if requested from knx, {DPT: dpt, ITEM: item, LOGIC: None}
        self._init_ga = []
        self._init_awaiting = set()  # group addresses with a knx_init read whose response is still due
        self._cache_ga = []  # group addresses which should be initalized by the knxd cache
        self._initialized_ga = []  # knx_cache and knx_init group addresses requested once, refreshed on reconnect
        self._init_owners = {}  # items which asked to initialize from a group address by knx_init {item: ga}
        self._cache_owners = {}  # the same for knx_cache
        self._warned_no_group_cache = False  # warn only once about knxd rejecting cache requests
        self._cache_reads = CacheReadTracker(KNXD_CACHEREAD_RETRY_DELAYS)  # group addresses without a cache value yet
        self._cache_ga_response_no_value = []  # group adresses for which a response from knxd did not provide a value

        self.time_ga = self.get_parameter_value('time_ga')
        self.date_ga = self.get_parameter_value('date_ga')
        self._send_time_do = self.get_parameter_value('send_time')
        self._bm_separatefile = False
        self._bm_format = 'BM: {1} set {2} to {3}'
        self._bm_format_send = 'BM: Sending value {3} for GA {2}'
        self._bm_format_poll = 'BM: Polling value for GA {2}'
        self._startup_polling = {}

        # following needed for statistics
        self.enable_stats = self.get_parameter_value('enable_stats')
        self.stats_ga = {}  # statistics for used group addresses on the BUS
        self.stats_pa = {}  # statistics for used group addresses on the BUS
        self.stats_last_read = None  # last read request from KNX
        self.stats_last_write = None  # last write from KNX
        self.stats_last_response = None  # last response from KNX
        self.stats_last_action = None  # the most recent action
        self._log_own_packets = self.get_parameter_value('log_own_packets')
        # following is for a special logger called busmonitor
        busmonitor = self.get_parameter_value('busmonitor')

        if busmonitor.lower() in ['on', 'true']:
            self._busmonitor = self.logger.info
        elif busmonitor.lower() in ['off', 'false']:
            self._busmonitor = self.logger.debug
        elif busmonitor.lower() == 'logger':
            self._bm_separatefile = True
            self._bm_format = '{0};{1};{2};{3}'
            self._bm_format_send = '{0};{1};{2};{3}'
            self._bm_format_poll = '{0};{1};{2}'
            self._busmonitor = logging.getLogger('knx_busmonitor').info
            self.logger.info(self.translate("Using busmonitor (L) = '{}'").format(busmonitor))
        else:
            self.logger.warning(
                self.translate("Invalid value '{}' configured for parameter 'busmonitor', using 'false'").format(
                    busmonitor
                )
            )
            self._busmonitor = self.logger.debug

        self.readonly = self.get_parameter_value('readonly')
        if self.readonly:
            self.logger.warning(self.translate('!!! KNX Plugin in READONLY mode !!!'))

        # extension to use knx project files from ETS5
        self.project_file_password = self.get_parameter_value('project_file_password')
        self.knxproj_ga = {}
        self.use_project_file = self.get_parameter_value('use_project_file')

        if self.use_project_file:
            # don't bother people without project files
            self.base_project_filename = 'projectfile'
            self.projectpath = pathlib.Path(self.get_parameter_value('projectpath'))
            if self.projectpath.is_absolute():
                self.projectpath = self.projectpath / self.base_project_filename
                self.logger.warning(self.translate('Given path is absolute, using {}').format(self.projectpath))
            else:
                self.projectpath = (
                    pathlib.Path(self.get_sh().resolve_var_path(str(self.projectpath))) / self.base_project_filename
                )
                self.logger.info(self.translate('Given path is relative, using {path}', {'path': self.projectpath}))

            self._parse_projectfile()

        self.init_webinterface(WebInterface)
        return

    def _parse_projectfile(self):
        self._check_projectfile_destination()
        if self.projectpath.is_file():
            self.knxproj_ga = knxproj.parse_projectfile(self.projectpath, self.project_file_password)

    def _check_projectfile_destination(self):
        if not self.projectpath.exists():
            self.logger.warning(self.translate('File at given path {} does not exist').format(self.projectpath))
            if not self.projectpath.parent.exists():
                self.logger.warning(self.translate('try to create directory {}').format(self.projectpath.parent))
                try:
                    self.projectpath.parent.mkdir(parents=True, exist_ok=True)
                    self.logger.warning(self.translate('directory {} was created').format(self.projectpath.parent))
                except Exception:
                    self.logger.warning(self.translate('could not create directory {}').format(self.projectpath.parent))

    def _send(self, data):
        if not self.alive:
            # do not send anything while plugin is not really running
            self.logger.warning(self.translate('send called while self.alive is False, will NOT send anything to KNX'))
            return

        if len(data) < 2 or len(data) > 0xFFFF:
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug(self.translate('Illegal data size: {}').format(repr(data)))
            return False
        self._client.send(frame_packet(data))

    def groupwrite(self, ga, payload, dpt, flag='write'):
        pkt = bytearray([0, KNXD.GROUP_PACKET])
        try:
            pkt.extend(self.encode(ga, 'ga'))
        except Exception:
            self.logger.warning('groupwrite: ' + self.translate('problem encoding ga: {}').format(ga))
            return
        pkt.extend([0])
        try:
            pkt.extend(self.encode(payload, dpt))
        except Exception:
            self.logger.warning(self.translate('problem encoding payload {} for dpt {}').format(payload, dpt))
            return
        if flag == 'write':
            flag = FLAG_KNXWRITE
        elif flag == 'response':
            flag = FLAG_KNXRESPONSE
        else:
            self.logger.warning(
                self.translate(
                    'groupwrite telegram for {} with unknown flag: {}. Please choose beetween write and response.'
                ).format(ga, flag)
            )
            return
        pkt[5] = flag | pkt[5]
        if self.readonly:
            self.logger.info(
                self.translate('groupwrite telegram for: {} - Value: {} not sent. Plugin in READONLY mode.').format(
                    ga, payload
                )
            )
        elif not self.alive:
            self.logger.info(
                self.translate('groupwrite telegram for: {} - Value: {} not sent. Plugin not alive.').format(
                    ga, payload
                )
            )
        else:
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug(self.translate('groupwrite telegram for: {} - Value: {} sent.').format(ga, payload))
            self._send(pkt)

    def _cacheread_request(self, ga, msg_type=KNXD.CACHE_READ):
        """
        Build the knxd request reading ``ga`` from the group cache; None if ``ga`` cannot be encoded

        ``CACHE_READ`` makes knxd read ``ga`` from the bus if the cache has no value, ``CACHE_READ_NOWAIT``
        only returns what the cache holds.
        """
        pkt = bytearray([0, msg_type])
        try:
            pkt.extend(self.encode(ga, 'ga'))
        except Exception:
            self.logger.warning('_cacheread: ' + self.translate('problem encoding ga: {}').format(ga))
            return None
        pkt.extend([0, 0])
        return pkt

    def _cacheread(self, ga):
        pkt = self._cacheread_request(ga)
        if pkt is None:
            return
        if not self.alive:
            self.logger.info(self.translate('not reading knxd cache for ga {} because plugin is not alive.').format(ga))
        else:
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug(self.translate('reading knxd cache for ga: {}').format(ga))
            self._send(pkt)

    def _cacheread_all(self, gas):
        """Request the given group addresses from the knxd cache, one after another"""
        for ga in gas:
            self._cacheread(ga)
            # wait a little to not overdrive the knxd unless there is a fix
            time.sleep(KNXD_CACHEREAD_DELAY)

    def _cacheread_on_own_connection(self, gas):
        """Look up the given group addresses in the knxd cache over a short-lived connection, without bus reads"""
        if not self.alive:
            self.logger.info(
                self.translate('not reading knxd cache for ga {} because plugin is not alive.').format(', '.join(gas))
            )
            return
        requests = [self._cacheread_request(ga, KNXD.CACHE_READ_NOWAIT) for ga in gas]
        requests = [pkt for pkt in requests if pkt is not None]
        try:
            replies = CacheReadConnection(self.host, self.port, self.handle_knxd_message).read(
                requests, KNXD_CACHEREAD_TIMEOUT, pause=KNXD_CACHEREAD_DELAY
            )
        except OSError as e:
            self.logger.warning(self.translate('knxd cache read connection failed: {}').format(e))
            return
        if replies < len(requests):
            self.logger.log(
                self._cache_problem_loglevel(),
                self.translate('knxd answered {} of {} cache reads').format(replies, len(requests)),
            )

    def _cache_problem_loglevel(self):
        """Numeric log level configured by ``loglevel_knxd_cache_problems``"""
        loglevel = logging.getLevelName(self.loglevel_knxd_cache_problems)
        if not isinstance(loglevel, int):
            loglevel = logging.getLevelName(loglevel)
        return loglevel

    def _cacheread_retry_jobname(self):
        return f'KNX[{self.get_instance_name()}] cache read retry'

    def _schedule_cacheread_retry(self):
        """Schedule the next round of re-reading group addresses the knxd cache had no value for"""
        delay = self._cache_reads.next_retry_delay()
        if delay is None:
            unanswered = self._cache_reads.pending
            if unanswered:
                self.logger.log(
                    self._cache_problem_loglevel(),
                    self.translate('no knxd cache value for group addresses {} after all retries').format(
                        ', '.join(unanswered)
                    ),
                )
            return
        self.scheduler_add(
            self._cacheread_retry_jobname(),
            self._cacheread_retry,
            next=self.shtime.add_seconds(self.shtime.now(), delay),
        )

    def _cacheread_retry(self):
        """Scheduler job: look up unanswered cache group addresses again and plan the next round"""
        if not self.alive:
            return
        gas = self._cache_reads.take_retry()
        if gas:
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug(self.translate('retrying knxd cache read for ga: {}').format(', '.join(gas)))
            self._cacheread_on_own_connection(gas)
        self._schedule_cacheread_retry()

    def groupread(self, ga):
        pkt = bytearray([0, KNXD.GROUP_PACKET])
        try:
            pkt.extend(self.encode(ga, 'ga'))
        except Exception:
            self.logger.warning('groupread: ' + self.translate('problem encoding ga: {}').format(ga))
            return
        pkt.extend([0, FLAG_KNXREAD])
        if not self.alive:
            self.logger.info(self.translate('not reading knxd group for ga {} because plugin is not alive.').format(ga))
        else:
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug(self.translate('reading knxd group for ga: {}').format(ga))
            self._send(pkt)

    def _poll(self, **kwargs):
        if ITEM in kwargs:
            item = kwargs[ITEM]
        else:
            item = 'unknown item'
        if not self.alive:
            # a job which was already running while the plugin was stopped must not schedule itself again
            return
        if 'ga' in kwargs:
            self.groupread(kwargs['ga'])
            if self._log_own_packets is True:
                self._busmonitor(self._bm_format_poll.format(self.get_instance_name(), 'POLL', kwargs['ga']))
        else:
            self.logger.warning(self.translate('problem polling {}, no known ga').format(item))

        if 'interval' in kwargs and 'ga' in kwargs:
            try:
                ga = kwargs['ga']
                interval = int(kwargs['interval'])
                next = self.shtime.add_seconds(self.shtime.now(), interval)
                self.scheduler_add(
                    f'KNX poll {item}',
                    self._poll,
                    value={
                        'caller': self.get_shortname(),
                        'instance': self.get_instance_name(),
                        ITEM: item,
                        'ga': ga,
                        'interval': interval,
                    },
                    next=next,
                )
            except Exception as ex:
                self.logger.error(f'_poll function got an error {ex}')

    def _send_time(self):
        self.send_time(self.time_ga, self.date_ga)

    def send_time(self, time_ga=None, date_ga=None):
        now = self.shtime.now()
        if time_ga:
            self.groupwrite(time_ga, now, '10')
        if date_ga:
            self.groupwrite(date_ga, now.date(), '11')

    def handle_connect(self, client):
        """
        Callback function to set up internals after a connection to knxd was established

        :param client: the calling client for adaption purposes
        :type client: TCP_client
        """
        if not self.alive:
            self.logger.warning(self.translate('handle_connect called while self.alive is False'))

        # let the knxd use its group address cache
        enable_cache = bytearray([0, KNXD.CACHE_ENABLE])
        self._send(enable_cache)

        # set next kind of data to expect from connection
        self._frames.reset()

        # values may have changed on the bus while there was no connection
        self._refresh_from_cache()

        # read the group addresses with the knx_cache attribute which have not been
        # requested yet: all on first connect, later those of new or changed items
        if self._cache_ga != []:
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug(self.translate('reading knxd cache'))
            self._cacheread_all(self._cache_reads.start(self._cache_ga))
            self._mark_initialized(self._cache_ga)
            self._cache_ga = []
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug(self.translate('finished reading knxd cache'))
            self._schedule_cacheread_retry()

        # let knxd create a new group monitor and send the read requests
        # for all group addresses which have the knx_read  attribute
        if self.logger.isEnabledFor(logging.DEBUG):
            self.logger.debug(self.translate('enable group monitor'))

        init = bytearray([0, KNXD.OPEN_GROUPCON, 0, 0, 0])
        self._send(init)
        client.terminator = 2
        if self._init_ga != []:
            if client.connected():
                if self.logger.isEnabledFor(logging.DEBUG):
                    self.logger.debug(self.translate('knxd init read for {} ga').format(len(self._init_ga)))
                self._init_awaiting.update(self._init_ga)
                for ga in self._init_ga:
                    self.groupread(ga)
                self._mark_initialized(self._init_ga)
                self._init_ga = []
                if self.logger.isEnabledFor(logging.DEBUG):
                    self.logger.debug(self.translate('finished knxd init read'))

    def _mark_initialized(self, gas):
        """Remember group addresses whose initial value was requested, to refresh them on the next connect"""
        self._initialized_ga = list(dict.fromkeys(self._initialized_ga + gas))

    def _refresh_from_cache(self):
        """
        Look up the group addresses requested on an earlier connect in the knxd cache again, without bus reads

        Has to be called before the group connection is opened. Addresses knxd has no value for keep their value.
        """
        for ga in self._initialized_ga:
            if ga in self._cache_ga or ga in self._init_ga:
                continue  # is about to be read anyway
            pkt = self._cacheread_request(ga, KNXD.CACHE_READ_NOWAIT)
            if pkt is not None:
                self._send(pkt)

    def encode(self, data, dpt):
        return dpts.encode[str(dpt)](data)

    def decode(self, data, dpt):
        return dpts.decode[str(dpt)](data)

    def _dpt2_to_bus(self, value, dpt, item):
        """
        Convert an item's DPT2 value into the [control, value] list DPT2 (en2) expects.

        Applies to '2' and all of its 2.xxx control subtypes (2.001 DPT_Switch_Control
        through 2.012 DPT_Invert_Control - see dpts.py's encode table), which all share
        en2's wire encoding and only differ in the semantic meaning of the two bits.
        Item type 'num' unpacks a priority number (0-3); item type 'dict' unpacks a
        {'control': bool, 'value': bool} mapping; any other item type (typically 'list')
        is passed through unchanged.
        """
        if dpts.encode.get(str(dpt)) is not dpts.en2:
            return value
        if item.type() == 'num' and not isinstance(value, (list, tuple)):
            num = int(value) & 0x03
            value = [(num >> 1) & 0x01, num & 0x01]
        elif item.type() == 'dict' and isinstance(value, dict):
            value = [int(bool(value.get('control'))), int(bool(value.get('value')))]
        return value

    def _dpt2_from_bus(self, value, dpt, item):
        """
        Convert a decoded DPT2 [control, value] list into the item's representation.

        Applies to '2' and all of its 2.xxx control subtypes (see _dpt2_to_bus). Item
        type 'num' packs it into a priority number (0-3); item type 'dict' packs it into
        a {'control': bool, 'value': bool} mapping; any other item type (typically
        'list') is passed through unchanged.
        """
        if dpts.decode.get(str(dpt)) is not dpts.de2 or not isinstance(value, (list, tuple)):
            return value
        if item.type() == 'num':
            value = (value[0] << 1) | value[1]
        elif item.type() == 'dict':
            value = {'control': bool(value[0]), 'value': bool(value[1])}
        return value

    def _log_knxd_framing_error(self, description):
        self.logger.error(f'KNX[{self.get_instance_name()}]: {description}')

    def handle_knxd_message(self, data):
        """
        inspects a message from knxd (eibd)

        :param data: complete message from knxd as bytearray, without its length prefix

        a message from knxd consists of
        2 byte knxd message type   --> see eibtypes.h
        followed by eventually a knx telegram of at least 6 bytes if valid

        The length prefix is stripped by ``KnxdFrameReader`` before this method is called.
        """
        # expecting the type of the following knxd telegram as an unsigned short integer
        knxd_msg_type = struct.unpack('>H', data[0:2])[0]

        # knxd
        if knxd_msg_type not in [KNXD.GROUP_PACKET, KNXD.CACHE_READ, KNXD.CACHE_READ_NOWAIT]:
            self.handle_other_knxd_messages(knxd_msg_type, data[2:])
            return

        knx_data = data[2:]

        # parse rest of data in assumption of a valid knx telegram
        """
        knx telegram consists of at least 6 bytes
            2 byte source as physical address
            2 byte destination as group address
            2 byte command/data
            n byte data optional, only indicated by length
        """

        is_cache_reply = knxd_msg_type in (KNXD.CACHE_READ, KNXD.CACHE_READ_NOWAIT)
        if is_cache_reply:
            self._cache_reads.note_reply()

        # knxd answers a cache read it has no value for with only the 4 bytes source and destination address
        if len(knx_data) < 6:
            if is_cache_reply and len(knx_data) == 4:
                dst = self.decode(knx_data[2:4], 'ga')
                if knxd_msg_type == KNXD.CACHE_READ_NOWAIT and dst not in self._cache_reads.pending:
                    # refresh after a reconnect, the items keep their values
                    if self.logger.isEnabledFor(logging.DEBUG):
                        self.logger.debug(f'cache refresh: knxd has no value for ga {dst}')
                    return
                self._cache_ga_response_no_value.append(dst)
                self.logger.log(self._cache_problem_loglevel(), f'cache miss: knxd has no value for ga {dst}')
            else:
                msg_name = KNXD.MessageDescriptions.get(knxd_msg_type, knxd_msg_type)
                self.logger.warning(
                    f'ignoring truncated knxd message {msg_name}, {len(knx_data)} bytes [{binascii.hexlify(knx_data).decode()}]'
                )
            return

        # test if flags provide normal knx telegram data or if they are special
        if len(knx_data) >= 6 and (knx_data[4] & 0x03 or (knx_data[5] & KNX_FLAG_MASK) == FLAG_RESERVED):
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug('Unknown Application Protocol Data Unit')
            return

        src = self.decode(knx_data[0:2], 'pa')
        dst = self.decode(knx_data[2:4], 'ga')

        flg = knx_data[5] & KNX_FLAG_MASK
        if flg == FLAG_KNXWRITE:
            flg = 'write'
        elif flg == FLAG_KNXREAD:
            flg = 'read'
        elif flg == FLAG_KNXRESPONSE:
            flg = 'response'
        else:
            self.logger.warning('Unknown flag: {:02x} src: {} dest: {}'.format(flg, src, dst))
            return

        if len(knx_data) == 6:
            payload = bytearray([knx_data[5] & KNX_DATA_MASK])  # 0x3f
        else:
            payload = knx_data[6:]

        if len(payload) == 0:
            # this is an error!!!
            payloadstr = binascii.hexlify(payload).decode()
            msg = f'KNXD message {KNXD.MessageDescriptions[knxd_msg_type]} from {src} for GA {dst} received but payload {payloadstr} has not enough data'
            self.logger.warning(msg)
            return

        if self.enable_stats:
            # update statistics on used group addresses
            if dst not in self.stats_ga:
                self.stats_ga[dst] = {}

            if flg not in self.stats_ga[dst]:
                self.stats_ga[dst][flg] = 1
            else:
                self.stats_ga[dst][flg] = self.stats_ga[dst][flg] + 1
            self.stats_ga[dst]['last_' + flg] = self.shtime.now()

            # update statistics on used physical addresses
            if src not in self.stats_pa:
                self.stats_pa[src] = {}

            if flg not in self.stats_pa[src]:
                self.stats_pa[src][flg] = 1
            else:
                self.stats_pa[src][flg] = self.stats_pa[src][flg] + 1
            self.stats_pa[src]['last_' + flg] = self.shtime.now()

        # further inspect what to do next
        if flg == 'write' or flg == 'response':
            listeners = self.gal.get(dst)
            if listeners is None:  # neither item nor logic to update
                self._busmonitor(
                    self._bm_format.format(self.get_instance_name(), src, dst, binascii.hexlify(payload).decode())
                )
                return
            dpt = listeners[DPT]
            try:
                val = self.decode(payload, dpt)
            except Exception as e:
                self.logger.exception(
                    "Problem decoding frame from {} to {} with '{}' and DPT {}. Exception: {}".format(
                        src, dst, binascii.hexlify(payload).decode(), dpt, e
                    )
                )
                return
            if val is not None:
                self._busmonitor(self._bm_format.format(self.get_instance_name(), src, dst, val))
                # print "in:  {0}".format(self.decode(payload, 'hex'))
                # out = ''
                # for i in self.encode(val, dpt):
                #    out += " {0:x}".format(i)
                # print "out:{0}".format(out)

                was_waiting_for_cache = self._cache_reads.answered(dst)
                # a cache value nobody waits for is a refresh after a reconnect: no news if the item has it already
                is_refresh = knxd_msg_type == KNXD.CACHE_READ_NOWAIT and not was_waiting_for_cache
                is_init_response = flg == 'response' and dst in self._init_awaiting
                self._init_awaiting.discard(dst)
                is_initial_value = (
                    knxd_msg_type in (KNXD.CACHE_READ, KNXD.CACHE_READ_NOWAIT)
                    or is_init_response
                    or (flg == 'response' and was_waiting_for_cache)
                )
                way = '' if knxd_msg_type != KNXD.CACHE_READ else ' (from knxd Cache)'
                if self.logger.isEnabledFor(logging.DEBUG):
                    self.logger.debug(
                        "{} request from {} to {} with '{}' and DPT {}{}".format(
                            flg, src, dst, binascii.hexlify(payload).decode(), dpt, way
                        )
                    )
                src_wrk = self.get_instance_name()
                if src_wrk != '':
                    src_wrk += ':'
                src_wrk += src + ':ga=' + dst
                if is_initial_value:
                    src_wrk += f':{KNX_SOURCE_INIT}'
                for item in listeners[ITEMS]:
                    item_val = self._dpt2_from_bus(val, dpt, item)
                    if is_refresh and item() == item_val:
                        continue
                    if self.logger.isEnabledFor(logging.DEBUG):
                        self.logger.debug(
                            "Set Item '{}' to value '{}' caller='{}', source='{}', dest='{}'".format(
                                item, item_val, self.get_shortname(), src, dst
                            )
                        )
                    item(item_val, self.get_shortname(), src_wrk, dst)
                for logic in [] if is_refresh else listeners[LOGICS]:
                    if self.logger.isEnabledFor(logging.DEBUG):
                        self.logger.debug(
                            "Trigger Logic '{}' from caller='{}', source='{}', value '{}', dest='{}'".format(
                                logic, self.get_shortname(), src_wrk, val, dst
                            )
                        )
                    logic.trigger(self.get_shortname(), src_wrk, val, dst)
            else:
                self.logger.warning(
                    "Wrong payload '{2}' for ga '{1}' with dpt '{0}'.".format(
                        dpt, dst, binascii.hexlify(payload).decode()
                    )
                )
            if self.enable_stats:
                if flg == 'write':
                    self.stats_last_write = self.shtime.now()
                else:
                    self.stats_last_response = self.shtime.now()
        elif flg == 'read':
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug("Device with physical address '{}' requests read for ga '{}'".format(src, dst))
            if self.enable_stats:
                self.stats_last_read = self.shtime.now()
            replier = self.gar.get(dst)
            if replier is not None:  # read item
                if replier[ITEM] is not None:
                    item = replier[ITEM]
                    dpt = self.get_iattr_value(item.conf, KNX_DPT)
                    val = self._dpt2_to_bus(item(), dpt, item)
                    if self.logger.isEnabledFor(logging.DEBUG):
                        self.logger.debug(
                            "groupwrite value '{}' to ga '{}' as DPT '{}' as response".format(val, dst, dpt)
                        )
                    if self._log_own_packets is True:
                        self._busmonitor(self._bm_format.format(self.get_instance_name(), src, dst, val))
                    self.groupwrite(dst, val, dpt, 'response')
                if replier[LOGIC] is not None:
                    src_wrk = self.get_instance_name()
                    if src_wrk != '':
                        src_wrk += ':'
                    src_wrk += src + ':ga=' + dst
                    if self.logger.isEnabledFor(logging.DEBUG):
                        self.logger.debug(
                            "Trigger Logic '{}' from caller='{}', source='{}', dest='{}'".format(
                                replier[LOGIC], self.get_shortname(), src_wrk, dst
                            )
                        )
                    replier[LOGIC].trigger(self.get_shortname(), src_wrk, None, dst)

    def handle_other_knxd_messages(self, knxd_msg_type, data):
        """to approach a two way communication we need to know more about the other messages"""
        if len(data) > 0:
            payloadstr = f' with data {binascii.hexlify(data).decode()}'
        else:
            payloadstr = ' no further data'
        if knxd_msg_type in KNXD.MessageDescriptions:
            msg = f'KNXD message {KNXD.MessageDescriptions[knxd_msg_type]} received {payloadstr}'
        else:
            msg = f'KNXD message UNKNOWN received with data {payloadstr}'

        if self.logger.isEnabledFor(logging.DEBUG):
            self.logger.debug(msg)

        if (
            knxd_msg_type == KNXD.INVALID_REQUEST
            and self._cache_reads.pending
            and not self._cache_reads.replied
            and not self._warned_no_group_cache
        ):
            self._warned_no_group_cache = True
            self.logger.warning(
                self.translate(
                    'knxd rejected a request and has answered no knx_cache read, it probably has no group cache (knxd.ini: cache = <section> in [main])'
                )
            )

    def run(self):
        """
        Run method for the plugin
        """
        if self.logger.isEnabledFor(logging.DEBUG):
            self.logger.debug("Plugin '{}': run method called".format(self.get_fullname()))
        self.alive = True
        self._client.connect()
        # moved from __init__() for proper restart behaviour
        for item in self._startup_polling:
            _ga = self._startup_polling[item].get('ga')
            _interval = self._startup_polling[item].get('interval')
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug("KNX Startup Poll for item '{}': ga {}, interval {}".format(item, _ga, _interval))
            self._poll(**{ITEM: item, 'ga': _ga, 'interval': _interval})

        if self._send_time_do:
            self.scheduler_add(
                'KNX[{0}] time'.format(self.get_instance_name()), self._send_time, prio=5, cycle=int(self._send_time_do)
            )

    def stop(self):
        """
        Stop method for the plugin
        """
        if self.logger.isEnabledFor(logging.DEBUG):
            self.logger.debug("Plugin '{}': stop method called".format(self.get_fullname()))
        self.alive = False
        self.scheduler_remove_all()
        self._client.close()

    def parse_item(self, item):
        """
        Plugin parse_item method. Is called when the plugin is initialized.
        The plugin can, corresponding to its attribute keywords, decide what to do with
        the item in future, like adding it to an internal array for future reference
        :param item:    The item to process.
        :return:        If the plugin needs to be informed of an items change you should return a call back function
                        like the function update_item down below. An example when this is needed is the knx plugin
                        where parse_item returns the update_item function when the attribute knx_send is found.
                        This means that when the items value is about to be updated, the call back function is called
                        with the item, caller, source and dest as arguments and in case of the knx plugin the value
                        can be sent to the knx with a knx write function within the knx plugin.
        """
        if self.has_iattr(item.conf, KNX_DTP):
            self.logger.error('Ignoring {}: please change knx_dtp to knx_dpt.'.format(item))
            return None
        if self.has_iattr(item.conf, KNX_DPT):
            dpt = self.get_iattr_value(item.conf, KNX_DPT)
            if dpt not in dpts.decode:
                self.logger.warning('Ignoring {} unknown dpt: {}'.format(item, dpt))
                return None
        elif (
            self.has_iattr(item.conf, KNX_STATUS)
            or self.has_iattr(item.conf, KNX_SEND)
            or self.has_iattr(item.conf, KNX_REPLY)
            or self.has_iattr(item.conf, KNX_LISTEN)
            or self.has_iattr(item.conf, KNX_INIT)
            or self.has_iattr(item.conf, KNX_CACHE)
            or self.has_iattr(item.conf, KNX_POLL)
        ):
            self.logger.warning('Ignoring {}: please add knx_dpt.'.format(item))
            return None
        else:
            return None
        if self.logger.isEnabledFor(logging.DEBUG):
            self.logger.debug('Item {} is mapped to KNX Instance {}'.format(item, self.get_instance_name()))
        # the core calls unparse_item() only for registered items
        self.add_item(item, config_data_dict={KNX_DPT: dpt})

        if self.has_iattr(item.conf, KNX_LISTEN):
            knx_listen = self.get_iattr_value(item.conf, KNX_LISTEN)
            if isinstance(knx_listen, str):
                knx_listen = [knx_listen]
            for ga in knx_listen:
                if self.logger.isEnabledFor(logging.DEBUG):
                    self.logger.debug('{} listen on {}'.format(item, ga))
                if ga not in self.gal:
                    self.gal[ga] = {DPT: dpt, ITEMS: [item], LOGICS: []}
                else:
                    if item not in self.gal[ga][ITEMS]:
                        self.gal[ga][ITEMS].append(item)

        if self.has_iattr(item.conf, KNX_INIT):
            ga = self.get_iattr_value(item.conf, KNX_INIT)
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug('{} listen on and init with {}'.format(item, ga))
            if Utils.get_type(ga) == 'list':
                self.logger.warning(
                    '{} Problem while doing knx_init: Multiple GA specified in item definition, using first GA ({}) for reading value'.format(
                        item.property.path, ga
                    )
                )
                ga = ga[0]
            if ga not in self.gal:
                self.gal[ga] = {DPT: dpt, ITEMS: [item], LOGICS: []}
            else:
                if item not in self.gal[ga][ITEMS]:
                    self.gal[ga][ITEMS].append(item)
            self._init_ga.append(ga)
            self._init_owners[item] = ga

        if self.has_iattr(item.conf, KNX_CACHE):
            ga = self.get_iattr_value(item.conf, KNX_CACHE)
            if self.logger.isEnabledFor(logging.DEBUG):
                self.logger.debug('{} listen on and init with cache {}'.format(item, ga))
            if Utils.get_type(ga) == 'list':
                self.logger.warning(
                    '{} Problem while reading KNX cache: Multiple GA specified in item definition, using first GA ({}) for reading cache'.format(
                        item.property.path, ga
                    )
                )
                ga = ga[0]
            if ga not in self.gal:
                self.gal[ga] = {DPT: dpt, ITEMS: [item], LOGICS: []}
            else:
                if item not in self.gal[ga][ITEMS]:
                    self.gal[ga][ITEMS].append(item)
            if ga != '':
                self._cache_ga.append(ga)
                self._cache_owners[item] = ga

        if self.has_iattr(item.conf, KNX_REPLY):
            knx_reply = self.get_iattr_value(item.conf, KNX_REPLY)
            if isinstance(knx_reply, str):
                knx_reply = [knx_reply]
            for ga in knx_reply:
                if self.logger.isEnabledFor(logging.DEBUG):
                    self.logger.debug('{} reply to {}'.format(item, ga))
                if ga not in self.gar:
                    self.gar[ga] = {DPT: dpt, ITEM: item, LOGIC: None}
                else:
                    self.logger.warning(
                        '{} knx_reply ({}) already defined for {}'.format(item.property.path, ga, self.gar[ga][ITEM])
                    )

        if self.has_iattr(item.conf, KNX_SEND):
            if isinstance(self.get_iattr_value(item.conf, KNX_SEND), str):
                self.set_attr_value(item.conf, KNX_SEND, [self.get_iattr_value(item.conf, KNX_SEND)])

        if self.has_iattr(item.conf, KNX_STATUS):
            if isinstance(self.get_iattr_value(item.conf, KNX_STATUS), str):
                self.set_attr_value(item.conf, KNX_STATUS, [self.get_iattr_value(item.conf, KNX_STATUS)])

        if self.has_iattr(item.conf, KNX_POLL):
            knx_poll = self.get_iattr_value(item.conf, KNX_POLL)
            if isinstance(knx_poll, str):
                knx_poll = [knx_poll]
            if len(knx_poll) == 2:
                poll_ga = knx_poll[0]
                poll_interval = float(knx_poll[1])

                self.logger.info('Item {} is polled on GA {} every {} seconds'.format(item, poll_ga, poll_interval))
                self._startup_polling.update({item: {'ga': poll_ga, 'interval': poll_interval}})
            else:
                self.logger.warning(
                    'Ignoring knx_poll for item {}: We need two parameters, one for the GA and one for the polling interval.'.format(
                        item
                    )
                )
                pass

        if self.has_iattr(item.conf, KNX_STATUS) or self.has_iattr(item.conf, KNX_SEND):
            return self.update_item

        return None

    def unparse_item(self, item):
        """
        Forget all group addresses of an item, called when the item is removed or before it is parsed again

        :param item: The item to forget.
        """
        self._forget(ITEM, ITEMS, lambda known: known is item)
        self._startup_polling.pop(item, None)

        # other items may still listen to a group address, but only these ask to initialize from it
        self._init_owners.pop(item, None)
        self._cache_owners.pop(item, None)
        init_gas = set(self._init_owners.values())
        cache_gas = set(self._cache_owners.values())
        self._init_ga = [ga for ga in self._init_ga if ga in init_gas]
        self._cache_ga = [ga for ga in self._cache_ga if ga in cache_gas]
        self._initialized_ga = [ga for ga in self._initialized_ga if ga in init_gas | cache_gas]
        self._init_awaiting &= init_gas
        self._cache_reads.keep(cache_gas)

    def _forget(self, single, multiple, matches):
        """
        Remove an item or a logic from the group addresses to listen and to reply to

        The lists are replaced and not changed, because a telegram may be handled in another thread meanwhile.

        :param single: key of the object in ``self.gar``, ITEM or LOGIC
        :param multiple: key of the objects in ``self.gal``, ITEMS or LOGICS
        :param matches: function telling if a known object is the one to remove
        """
        for ga, listeners in list(self.gal.items()):
            if any(matches(known) for known in listeners[multiple]):
                listeners[multiple] = [known for known in listeners[multiple] if not matches(known)]
                if not listeners[ITEMS] and not listeners[LOGICS]:
                    del self.gal[ga]
        for ga, replier in list(self.gar.items()):
            if replier[single] is not None and matches(replier[single]):
                del self.gar[ga]

    def parse_logic(self, logic):
        """
        Plugin parse_logic method, is called again with a new object when a logic is reloaded
        """
        self._forget(LOGIC, LOGICS, lambda known: known.name == logic.name)

        if KNX_DPT in logic.conf:
            dpt = logic.conf[KNX_DPT]
            if dpt not in dpts.decode:
                self.logger.warning('Ignoring {} unknown dpt: {}'.format(logic, dpt))
                return None
        else:
            return None

        if self.logger.isEnabledFor(logging.DEBUG):
            self.logger.debug('Logic {} is mapped to KNX Instance {}'.format(logic, self.get_instance_name()))

        if KNX_LISTEN in logic.conf:
            knx_listen = logic.conf[KNX_LISTEN]
            if isinstance(knx_listen, str):
                knx_listen = [knx_listen]
            for ga in knx_listen:
                if self.logger.isEnabledFor(logging.DEBUG):
                    self.logger.debug('{} listen on {}'.format(logic, ga))
                if ga not in self.gal:
                    self.gal[ga] = {DPT: dpt, ITEMS: [], LOGICS: [logic]}
                else:
                    self.gal[ga][LOGICS].append(logic)

        if KNX_REPLY in logic.conf:
            knx_reply = logic.conf[KNX_REPLY]
            if isinstance(knx_reply, str):
                knx_reply = [knx_reply]
            for ga in knx_reply:
                if self.logger.isEnabledFor(logging.DEBUG):
                    self.logger.debug('{} reply to {}'.format(logic, ga))
                if ga in self.gar:
                    if self.gar[ga][LOGIC] is None:
                        obj = self.gar[ga][ITEM]
                    else:
                        obj = self.gar[ga][LOGIC]
                    self.logger.warning('{} knx_reply ({}) already defined for {}'.format(logic, ga, obj))
                else:
                    self.gar[ga] = {DPT: dpt, ITEM: None, LOGIC: logic}

    def update_item(self, item, caller=None, source=None, dest=None):
        """
        Item has been updated

        This method is called, if the value of an item has been updated by SmartHomeNG.
        It should write the changed value out to the device (hardware/interface) that
        is managed by this plugin.

        :param item: item to be updated towards the plugin
        :param caller: if given it represents the callers name
        :param source: if given it represents the source
        :param dest: if given it represents the dest
        """
        if self.alive:
            dpt = self.get_iattr_value(item.conf, KNX_DPT)
            if self.has_iattr(item.conf, KNX_SEND):
                if caller != self.get_shortname():
                    for ga in self.get_iattr_value(item.conf, KNX_SEND):
                        _value = self._dpt2_to_bus(item(), dpt, item)
                        if self._log_own_packets is True:
                            self._busmonitor(self._bm_format_send.format(self.get_instance_name(), 'SEND', ga, _value))
                        self.groupwrite(ga, _value, dpt)
            if self.has_iattr(item.conf, KNX_STATUS):
                for ga in self.get_iattr_value(item.conf, KNX_STATUS):  # send status update
                    if ga != dest:
                        _value = self._dpt2_to_bus(item(), dpt, item)
                        if self._log_own_packets is True:
                            self._busmonitor(
                                self._bm_format_send.format(self.get_instance_name(), 'STATUS', ga, _value)
                            )
                        self.groupwrite(ga, _value, dpt)

    # ------------------------------------------
    #    Statistics functions for KNX
    # ------------------------------------------

    """
    The statistics functions were introduced to watch what is happening on the KNX.
    Mainly it is recorded which physical device sends data by write or response or requests data
    by read operation.
    Whenever such a telegram is received, it is recorded
    - which physical device sended the request (originator)
    - which kind of request (read, write, response)
    - target group address affected
    - a counter for the specific kind of request (read, write, response) is increased.

    With an additional logic these statistics can be requested from the plugin and examined for
    - unknown group addresses which are not known to either ETS or to SmartHomeNG
    - unknown physical addresses which are new and unexpected
    - adresses that do not react upon requests
    - adresses that can't satisfy cache requests
    """

    def disable_stats(self):
        """
        Disables the tracking of KNX telegrams during runtime of SmartHomeNG,
        setting the attribute ``enable_stats`` to True enables it again.
        It might be a good idea to clear your stats afterwards with clear_stats()
        """
        self.enable_stats = False

    def clear_stats(self):
        """
        clear all statistic values
        """
        self.clear_stats_ga()
        self.clear_stats_pa()

    def clear_stats_ga(self):
        """
        clear statistic values for group addresses
        """
        if len(self.stats_ga):
            for ga in self.stats_ga:
                self.stats_ga[ga] = {}

    def clear_stats_pa(self):
        """
        clear statistic values for physical addresses
        """
        if len(self.stats_pa):
            for ga in self.stats_pa:
                self.stats_pa[ga] = {}

    def get_stats_ga(self):
        """
        returns a dict with following structure
        ```
        stats_ga = {
            ga1: {
                'read': n - read,  # counter of read requests from KNX
                'write': n - write,  # counter of write operations from KNX
                'response': n - response,  # counter of response operations from KNX
                'last_read': datetime,  # the respective datetime object of read,
                'last_write': datetime,  # write
                'last_response': datetime,
            },  # and response
            ga2: {...},
        }
        ```
        :return: dict
        """
        return self.stats_ga

    def get_stats_pa(self):
        """
        returns a dict with following structure
        ```
        stats_pa = {
            pa1: {
                'read': n - read,  # counter of read requests from KNX
                'write': n - write,  # counter of write operations from KNX
                'response': n - response,  # counter of response operations from KNX
                'last_read': datetime,  # the respective datetime object of read,
                'last_write': datetime,  # write
                'last_response': datetime,
            },  # and response
            pa2: {...},
        }
        ```
        :return: dict
        """
        return self.stats_pa

    def get_stats_last_read(self):
        """
        return the time of the last read request on KNX
        :return: datetime of last time read
        """
        return self.stats_last_read

    def get_stats_last_write(self):
        """
        return the time of the last write request on KNX
        :return: datetime of last time write
        """
        return self.stats_last_write

    def get_stats_last_response(self):
        """
        return the time of the last response on KNX
        :return: datetime of last response write
        """
        return self.stats_last_response

    def get_stats_last_action(self):
        """
        gives back the last point in time when a telegram from KNX arrived
        :return: datetime of last time
        """
        ar = [self.stats_last_response, self.stats_last_write, self.stats_last_read]
        while None in ar:
            ar.remove(None)
        if ar == []:
            return None
        else:
            return max(ar)

    def get_unsatisfied_cache_read_ga(self):
        """
        At start all items that have a knx_cache attribute will be queried to knxd
        it could however happen, that not all of these queries are satisfied with a response,
        either of a knx failure, an internatl knxd problem or absent devices
        So ideally no reminding ga should be left after a delay time of startup
        :return: list of group addresses that did not receive a cache read response
        """
        return self._cache_reads.pending
