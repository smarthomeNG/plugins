#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2017 Sebastian Helms                    yamahayxc@shelms.de
#  based on original yamaha plugin by Raoul Thill
#########################################################################
#  This file is part of SmartHomeNG.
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
#########################################################################


import requests
import secrets
import socket
import json
import inspect
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, NamedTuple
from lib.model.smartplugin import SmartPlugin
from lib.network import Udp_server

from .webif import WebInterface
from .structadvice import ready_made, recommend, render_config
from .dabstations import DabPlayInfo, Settle, StationCache, WalkState, YxcDabLink, tune, walk
from .hostworkers import HostWorkers
from .mediasearch import SearchReport, SearchStatus, YxcListCursor, run_search
from .mediasearch.cds import CdsClient, CdsSearchFinder, MediaServerError, resolve_server, ssdp_locations


# a bare host name or IP address, no port, path or scheme
_HOST_NAME = re.compile(r'[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?')


class _CmdSpec(NamedTuple):
    """
    one entry per update_item()-dispatchable yamahayxc_cmd, interpreted by
    YamahaYXC._dispatch_cmd_build() - see that method for exactly how each
    field is used. 'build' is always a real bound method, never a lambda -
    either an existing self._build_cmd_X (for the common check+build shape)
    or a small dedicated self._handle_X method for the handful of cmds that
    need more than that (stateful tuner cmds, the link_* orchestrators,
    passthru, volume_percent).
    """

    build: Callable
    label: str = ''
    func_check: str | None = None
    list_check: str | None = None
    clamp_range: str | None = None
    full_context: bool = False


@dataclass(frozen=True)
class _DabJob:
    """a running DAB walk or tune job: its kind ('walk'/'tune') and the event that asks it to stop"""

    kind: str
    cancel: threading.Event = field(default_factory=threading.Event)


# func_list values (per getFeatures) that indicate some DSP capability -
# used by YamahaYXC._update_zone_flags() to derive the 'dsp_available'
# indicator. Matches the func_check strings already established for these
# cmds in _yamaha_cmd_specs. 'sound_program' isn't here - its availability
# signal is a non-empty sound_program_list, not a func_list entry (see
# _update_zone_flags()).
_DSP_FUNC_NAMES = {'surround_3d', 'direct', 'pure_direct', 'enhancer', 'tone_control', 'equalizer', 'balance'}

# response_code -> description, per spec section "10. Response Code List".
# Every YXC response carries this field; 0 means success, anything else means
# the device rejected the request (and returns no other data). Used by
# _submit_payload() to surface rejections - a written cmd could fail on the
# device (e.g. code 5 'Guarded' because the device is mid-operation) with
# nothing in the log to show it otherwise.
_YXC_RESPONSE_CODES = {
    0: 'Successful request',
    1: 'Initializing',
    2: 'Internal Error',
    3: "Invalid Request (method didn't exist or wasn't appropriate)",
    4: 'Invalid Parameter (out of range, invalid characters etc.)',
    5: 'Guarded (unable to setup in current status)',
    6: 'Time Out',
    99: 'Firmware Updating',
    100: 'Access Error',
    101: 'Other Errors',
    102: 'Wrong User Name',
    103: 'Wrong Password',
    104: 'Account Expired',
    105: 'Account Disconnected/Gone Off/Shut Down',
    106: 'Account Number Reached to the Limit',
    107: 'Server Maintenance',
    108: 'Invalid Account',
    109: 'License Error',
    110: 'Read Only Mode',
    111: 'Max Stations',
    112: 'Access Denied',
    113: 'Need to specify the additional destination Playlist',
    114: 'Need to create a new Playlist',
    115: 'Simultaneous logins has reached the upper limit',
    200: 'Linking in progress',
    201: 'Unlinking in progress',
}


class YamahaYXC(SmartPlugin):
    """
    This is the main plugin class YamahaYXC to control YXC-compatible devices.
    """

    PLUGIN_VERSION = '2.4.1'
    ALLOW_MULTIINSTANCE = False
    # one instance manages many hosts: an item change must not stop them all
    STOP_ON_ITEM_CHANGE = False

    #
    # public functions
    #

    def __init__(self, smarthome, **kwargs):
        """
        Default init function
        """
        super().__init__(**kwargs)
        self._sh = smarthome
        self.logger.info('Init YamahaYXC')

        # valid commands for use in item configuration 'yamahayxc_cmd = ...'
        self._yamaha_cmds = [
            'state',
            'power',
            # device-level (not zone-scoped) reachability indicators - see
            # _note_reachable()/_note_unreachable()/poll_device(). Pushed
            # directly from this plugin's own bookkeeping, never read from a
            # getStatus/getPlayInfo response - see _yamaha_ignore_cmds_upd.
            'reachable',
            'last_seen',
            'input',
            'playback',
            'preset',
            # manageMcPlaylist type=play - not in official YXC spec, like browse_playlist_*
            'mc_playlist',
            'volume',
            'mute',
            'track',
            'artist',
            # repeat/shuffle mode, netusb-global like playback/track/artist -
            # getPlayInfo already returns these on every poll (repeat/shuffle
            # plus their own _available lists), see setRepeat/setShuffle
            'repeat',
            'shuffle',
            'repeat_available',
            'shuffle_available',
            # play_queue_type, netusb-global like repeat/shuffle above -
            # getPlayInfo's field is spec-documented as "Reserved" but a real
            # device does populate it (observed value: "user")
            'queue_type',
            'sleep',
            'total_time',
            'play_time',
            'albumart',
            'alarm_on',
            'alarm_time',
            'alarm_beep',
            'passthru',
            'tuner_band',
            'tuner_freq',
            'tuner_seek',
            'tuner_tuned',
            'tuner_station',
            'tuner_ensemble',
            'tuner_dls',
            'tuner_preset',
            'tuner_preset_store',
            'tuner_preset_clear',
            'tuner_preset_switch',
            'tuner_dab_service',
            'tuner_dab_scan',
            'tuner_auto_preset',
            'tuner_auto_preset_available',
            'tuner_dab_status',
            'tuner_dab_scan_progress',
            'tuner_dab_station_count',
            'tuner_dab_walk',
            'tuner_dab_tune',
            'tuner_dab_services',
            'tuner_dab_walk_state',
            'tuner_dab_walk_progress',
            'tuner_stations',
            'sound_program',
            'surround_3d',
            'direct',
            'pure_direct',
            'enhancer',
            'tone_control_mode',
            'tone_bass',
            'tone_treble',
            'equalizer_mode',
            'eq_low',
            'eq_mid',
            'eq_high',
            'balance',
            'link_control',
            'link_audio_delay',
            'link_audio_quality',
            'link_role',
            'link_group_id',
            'link_group_name',
            'link_server_zone',
            'link_audio_dropout',
            'link_join',
            'link_leave',
            'link_add_client',
            'link_remove_client',
            'link_disband',
            # derived/computed Link convenience cmds, see _update_link_state()
            'link_linked',
            'link_devices',
            'link_hosts',
            # capability (getFeatures-derived) read-only commands, see
            # _yamaha_range_cmds below
            'volume_min',
            'volume_max',
            'volume_step',
            'tone_bass_min',
            'tone_bass_max',
            'tone_bass_step',
            'tone_treble_min',
            'tone_treble_max',
            'tone_treble_step',
            'eq_low_min',
            'eq_low_max',
            'eq_low_step',
            'eq_mid_min',
            'eq_mid_max',
            'eq_mid_step',
            'eq_high_min',
            'eq_high_max',
            'eq_high_step',
            'balance_min',
            'balance_max',
            'balance_step',
            'volume_percent',
            'input_sources',
            'input_names',
            'sound_program_values',
            'tone_control_mode_values',
            'equalizer_mode_values',
            'link_control_values',
            'link_audio_delay_values',
            'link_audio_quality_values',
            # tuner capability (getFeatures-derived) read-only commands, see
            # _update_tuner_capability_items()/_push_tuner_freq_range() below.
            # tuner_band_values is NOT tuner.func_list verbatim - that field
            # also carries 'rds' (RDS decoding available while on fm, not a
            # selectable band per setBand's own spec, which only accepts
            # am/fm/dab) - it's func_list filtered down to actually settable
            # bands. tuner_freq_min/max/step are band-dependent (am and fm
            # have different ranges) and get re-pushed on every band change,
            # unlike the zone range cmds above which are static per host/zone.
            'tuner_band_values',
            'tuner_freq_min',
            'tuner_freq_max',
            'tuner_freq_step',
            'tuner_preset_max',
            # zone-discovery/DSP-availability indicators, pushed by
            # _update_zone_flags() from getFeatures data (never read from
            # getStatus) - let a visu show/hide zone2/3/4 or DSP controls
            # instead of guessing. See zone2/3/4 and dsp's 'available' item.
            'zone_present',
            'dsp_available',
            # explicit refresh triggers, see update_item()'s trailing
            # cmd-routed refresh dispatch. 'state' (full-host refresh) is
            # the pre-existing one; these add scoped equivalents so the
            # per-category structs each have their own manual-poll item.
            'update_dsp',
            'update_netusb',
            'update_tuner',
            'update_link',
            # diagnostic introspection - dumps of this plugin's own internal
            # bookkeeping dicts, not part of the YXC protocol. See
            # _update_debug_items(). debug_features/debug_dev_zone are
            # per-zone, the rest are per-host (global).
            'debug_refresh',
            'debug_features',
            'debug_dev_zone',
            'debug_tuner_features',
            'debug_dev_global',
            'debug_dev_tuner',
            'debug_dev_link',
            # UPnP/USB/DLNA content browsing (getListInfo/setListControl) -
            # device-global, single shared navigation cursor (not per-client,
            # not per-zone - see _update_browse_state()). browse_play always
            # targets 'main' zone for now (v1 scope). See _handle_browse_page/
            # _build_cmd_browse_select/_build_cmd_browse_play/
            # _build_cmd_browse_return/_update_browse_state().
            'browse_list',
            'browse_menu_name',
            'browse_menu_layer',
            'browse_max_line',
            'browse_index',
            'browse_playing_index',
            'browse_busy',
            'browse_page',
            'browse_select',
            'browse_play',
            'browse_return',
            # per-track "..." context menu actions (manageList type=play_now/
            # play_next/add_to_queue/add_to_mc_playlist) - NOT in the official
            # YXC spec (its documented manageList 'type' enum only covers
            # streaming-service bookmarking), reverse-engineered from a packet
            # capture of the real MusicCast iOS app. See _build_cmd_manage_list()/
            # _handle_browse_playlist_add()/user_doc.rst.
            'browse_play_now',
            'browse_play_next',
            'browse_queue_add',
            'browse_playlist_bank',
            'browse_playlist_add',
            # named MusicCast playlist management (getMcPlaylistName/
            # setMcPlaylistName/clearMcPlaylist) - same undocumented-territory
            # caveat, same packet capture. rename/clear both target the bank
            # selected via browse_playlist_bank, like browse_playlist_add.
            'browse_playlist_names',
            'browse_playlist_rename',
            'browse_playlist_clear',
            # netusb play queue management (getPlayQueue/managePlayQueue/
            # copyPlayQueue/clearPlayQueue) - like browse_play_now etc., NOT
            # in the official YXC spec at all (doesn't even appear as
            # "Reserved" the way play_queue/play_queue_type do), reverse-
            # engineered from the same app packet capture. Indices here are
            # positions in the *queue* (getPlayQueue's track_info), a
            # separate index space from browse.list/browse.select/browse.play
            # (positions in the currently browsed folder) - don't mix them up.
            # queue_save_playlist shares browse_playlist_bank's remembered
            # target bank (see _handle_queue_save_playlist()).
            'queue_list',
            'queue_max_line',
            'queue_playing_index',
            'queue_play',
            'queue_delete',
            'queue_save_playlist',
            'queue_clear',
            'queue_update',
            # media search (see mediasearch/): search_play takes the query, search_status/search_result publish the outcome
            'search_play',
            'search_status',
            'search_result',
        ]

        # capability (getFeatures-derived, read-only) list-valued cmds ->
        # feature dict key holding the whole list (unlike _yamaha_range_cmds
        # below, no min/max/step indexing - the full list is the value).
        # Every zone-scoped writable cmd that has a matching getFeatures
        # *_list gets one of these - _update_list_items() is fully generic,
        # no per-entry code needed beyond this mapping. Some spec-defined
        # *_list fields (surr_decoder_type_list, cursor_list, menu_list,
        # audio_select_list) have no entry here because this plugin doesn't
        # implement the matching writable cmd at all yet.
        self._yamaha_list_cmds = {
            'input_sources': 'input_list',
            'input_names': 'input_list',
            'sound_program_values': 'sound_program_list',
            'tone_control_mode_values': 'tone_control_mode_list',
            'equalizer_mode_values': 'equalizer_mode_list',
            'link_control_values': 'link_control_list',
            'link_audio_delay_values': 'link_audio_delay_list',
            'link_audio_quality_values': 'link_audio_quality_list',
        }

        # capability (getFeatures-derived, read-only) cmds -> (feature range
        # key, index into the (min, max, step) tuple stored under that key
        # in self._yamaha_features[host][zone], see _update_features()).
        # tone_bass/tone_treble share 'tone_control_range' and eq_low/eq_mid/
        # eq_high share 'equalizer_range' per spec (one range for the whole
        # group), exposed under each value item individually so each has its
        # own local min/max/step sub-items.
        self._yamaha_range_cmds = {
            'volume_min': ('volume_range', 0),
            'volume_max': ('volume_range', 1),
            'volume_step': ('volume_range', 2),
            'tone_bass_min': ('tone_control_range', 0),
            'tone_bass_max': ('tone_control_range', 1),
            'tone_bass_step': ('tone_control_range', 2),
            'tone_treble_min': ('tone_control_range', 0),
            'tone_treble_max': ('tone_control_range', 1),
            'tone_treble_step': ('tone_control_range', 2),
            'eq_low_min': ('equalizer_range', 0),
            'eq_low_max': ('equalizer_range', 1),
            'eq_low_step': ('equalizer_range', 2),
            'eq_mid_min': ('equalizer_range', 0),
            'eq_mid_max': ('equalizer_range', 1),
            'eq_mid_step': ('equalizer_range', 2),
            'eq_high_min': ('equalizer_range', 0),
            'eq_high_max': ('equalizer_range', 1),
            'eq_high_step': ('equalizer_range', 2),
            'balance_min': ('balance_range', 0),
            'balance_max': ('balance_range', 1),
            'balance_step': ('balance_range', 2),
        }

        # commands to ignore when checking for return values
        # these commands don't get / can't process (simple) return values
        self._yamaha_ignore_cmds_upd = (
            [
                'state',
                'preset',
                'mc_playlist',
                'alarm_on',
                'alarm_time',
                'alarm_beep',
                'link_join',
                'link_leave',
                'link_add_client',
                'link_remove_client',
                'link_disband',
                # link_role is pushed with the group_id=0 => 'none' override
                # applied, not the raw getDistributionInfo value directly;
                # link_linked/link_devices/link_hosts are fully derived -
                # see _update_link_state()/_update_link_hosts_item()
                'link_role',
                'link_linked',
                'link_devices',
                'link_hosts',
                # volume_percent is derived from 'volume' + volume_range, not
                # read from getStatus directly - see _push_volume_percent()
                'volume_percent',
                # explicit refresh triggers - write-only, nothing to read back
                'update_dsp',
                'update_netusb',
                'update_tuner',
                'update_link',
                # debug items are pushed directly by _update_debug_items(),
                # never read from a getStatus/getPlayInfo/etc response
                'debug_refresh',
                'debug_features',
                'debug_dev_zone',
                'debug_tuner_features',
                'debug_dev_global',
                'debug_dev_tuner',
                'debug_dev_link',
                # capability cmds come from getFeatures, not getStatus - never
                # look them up in a getStatus response
                'zone_present',
                'dsp_available',
                # reachability cmds are pushed directly by
                # _note_reachable()/_note_unreachable(), never read from a
                # getStatus/getPlayInfo response
                'reachable',
                'last_seen',
                # passthru is write-only (raw item value IS the outgoing
                # payload, see _handle_passthru) - no device response field
                # ever corresponds to it, so every getStatus/push lookup was
                # guaranteed to miss and log a spurious debug line
                'passthru',
                # browse.* items are pushed directly by _update_browse_state()
                # (getListInfo, not getStatus/getPlayInfo) or are write-only
                # triggers - never looked up in a getPlayInfo response
                'browse_list',
                'browse_menu_name',
                'browse_menu_layer',
                'browse_max_line',
                'browse_index',
                'browse_playing_index',
                'browse_busy',
                'browse_page',
                'browse_select',
                'browse_play',
                'browse_return',
                'browse_play_now',
                'browse_play_next',
                'browse_queue_add',
                'browse_playlist_bank',
                'browse_playlist_add',
                'browse_playlist_names',
                'browse_playlist_rename',
                'browse_playlist_clear',
                # queue.* items (except queue_type, sourced from getPlayInfo
                # like repeat/shuffle) are pushed directly by
                # _update_queue_state() (getPlayQueue, a different endpoint
                # than getPlayInfo) or are write-only triggers - never
                # looked up in a getPlayInfo response
                'queue_list',
                'queue_max_line',
                'queue_playing_index',
                'queue_play',
                'queue_delete',
                'queue_save_playlist',
                'queue_clear',
                'queue_update',
                # search.* items are pushed by the search worker, never read from a device response
                'search_play',
                'search_status',
                'search_result',
            ]
            + list(self._yamaha_range_cmds)
            + list(self._yamaha_list_cmds)
        )

        # cmds whose value sits inside a nested object in the zone getStatus
        # response, e.g. state['tone_control']['bass'], instead of a flat
        # state[cmd] - see _get_value_from_response()
        self._yamaha_nested_cmds = {
            'tone_control_mode': ('tone_control', 'mode'),
            'tone_bass': ('tone_control', 'bass'),
            'tone_treble': ('tone_control', 'treble'),
            'equalizer_mode': ('equalizer', 'mode'),
            'eq_low': ('equalizer', 'low'),
            'eq_mid': ('equalizer', 'mid'),
            'eq_high': ('equalizer', 'high'),
        }

        # cmds whose name differs from the flat response field it reads -
        # see _get_value_from_response()
        self._yamaha_flat_rename_cmds = {
            'albumart': 'albumart_url',
            'link_role': 'role',
            'link_group_id': 'group_id',
            'link_group_name': 'group_name',
            'link_server_zone': 'server_zone',
            'link_audio_dropout': 'audio_dropout',
        }

        # cmds whose value is scoped to a single zone (v1/{zone}/... endpoints,
        # zone push notifications) vs. shared across all zones of a device
        # (netusb playback, clock/alarm, passthru) - see parse_item()
        self._yamaha_zone_cmds = (
            {
                'state',
                'power',
                'input',
                'volume',
                'volume_percent',
                'mute',
                'sleep',
                'sound_program',
                'surround_3d',
                'direct',
                'pure_direct',
                'enhancer',
                'tone_control_mode',
                'tone_bass',
                'tone_treble',
                'equalizer_mode',
                'eq_low',
                'eq_mid',
                'eq_high',
                'balance',
                'link_control',
                'link_audio_delay',
                'link_audio_quality',
                'update_dsp',
                'debug_features',
                'debug_dev_zone',
                'zone_present',
                'dsp_available',
            }
            | set(self._yamaha_range_cmds)
            | set(self._yamaha_list_cmds)
        )
        # tuner is a single global resource per device, like netusb, but has its
        # own response shape (nested am/fm/rds, not a flat cmd: value dict), so
        # it gets its own storage/update path (scope 'tuner') instead of scope 'global'
        self._yamaha_tuner_cmds = {
            'tuner_band',
            'tuner_freq',
            'tuner_seek',
            'tuner_tuned',
            'tuner_station',
            'tuner_ensemble',
            'tuner_dls',
            'tuner_preset',
            'tuner_preset_store',
            'tuner_preset_clear',
            'tuner_preset_switch',
            'tuner_dab_service',
            'tuner_dab_scan',
            'tuner_auto_preset',
            'tuner_auto_preset_available',
            'tuner_dab_status',
            'tuner_dab_scan_progress',
            'tuner_dab_station_count',
            'tuner_dab_walk',
            'tuner_dab_tune',
            'tuner_dab_services',
            'tuner_dab_walk_state',
            'tuner_dab_walk_progress',
            'tuner_stations',
            'update_tuner',
            'tuner_band_values',
            'tuner_freq_min',
            'tuner_freq_max',
            'tuner_freq_step',
            'tuner_preset_max',
        }
        # dist/Link (multi-room grouping) is a single global resource per
        # device, like tuner - a device has one role/group at a time, not one
        # per zone (setLinkControl/setLinkAudioDelay/setLinkAudioQuality are
        # the exception, see _yamaha_zone_cmds above). Own storage/update path
        # since dist/getDistributionInfo is a distinct resource from netusb.
        self._yamaha_link_cmds = {
            'link_role',
            'link_group_id',
            'link_group_name',
            'link_server_zone',
            'link_audio_dropout',
            'link_join',
            'link_leave',
            'link_add_client',
            'link_remove_client',
            'link_disband',
            'update_link',
            'link_linked',
            'link_devices',
            'link_hosts',
        }
        # alarm/clock cmds are stored under scope 'global' like netusb (both
        # are host-global, not zone-scoped), but read back through a
        # separate function (_update_alarm_state() vs _update_global_state())
        # - split out as its own set so update_item() can route the
        # post-write refresh to the right one instead of guessing
        self._yamaha_alarm_cmds = {'alarm_on', 'alarm_time', 'alarm_beep'}
        # pure momentary-action cmds: writing True runs the action, any
        # other value is ignored (no payload built, no refresh triggered),
        # and the item resets itself back to False once the action has run
        # (see update_item()) - so a simple bool/checkbox UI doesn't need
        # to be manually toggled off before it can be triggered again.
        # Deliberately excludes link_join/link_add_client/link_remove_client
        # - those carry a target host as their value, not a bare trigger.
        self._yamaha_trigger_cmds = {
            'state',
            'update_dsp',
            'update_netusb',
            'update_tuner',
            'update_link',
            'debug_refresh',
            'link_leave',
            'link_disband',
            'browse_return',
            'browse_playlist_clear',
            'queue_save_playlist',
            'queue_clear',
            'queue_update',
        }
        self._yamaha_global_cmds = (
            set(self._yamaha_cmds)
            - self._yamaha_zone_cmds
            - self._yamaha_tuner_cmds
            - self._yamaha_link_cmds
            - self._yamaha_alarm_cmds
        )

        # dispatch table used by _dispatch_cmd_build() (called from
        # update_item() to build an outgoing payload for a written cmd).
        # Cmds absent here have no payload-building step at all (pure
        # refresh triggers, debug/capability read-only cmds).
        self._yamaha_cmd_specs = {
            'power': _CmdSpec(build=self._build_cmd_power, label='power', func_check='power'),
            'volume': _CmdSpec(
                build=self._build_cmd_volume, label='volume', func_check='volume', clamp_range='volume_range'
            ),
            'volume_percent': _CmdSpec(build=self._handle_volume_percent, full_context=True),
            'mute': _CmdSpec(build=self._build_cmd_mute, label='mute', func_check='mute'),
            'input': _CmdSpec(build=self._build_cmd_input, label='input', list_check='input_list'),
            'playback': _CmdSpec(build=self._build_cmd_playback),
            # repeat_available/shuffle_available have no spec entry - read-only,
            # like track/artist, populated straight off getPlayInfo
            'repeat': _CmdSpec(build=self._build_cmd_repeat, label='repeat'),
            'shuffle': _CmdSpec(build=self._build_cmd_shuffle, label='shuffle'),
            'preset': _CmdSpec(build=self._build_cmd_preset),
            'mc_playlist': _CmdSpec(build=self._build_cmd_mc_playlist),
            'sleep': _CmdSpec(build=self._build_cmd_sleep, label='sleep', func_check='sleep'),
            'sound_program': _CmdSpec(
                build=self._build_cmd_sound_program, label='sound program', list_check='sound_program_list'
            ),
            'surround_3d': _CmdSpec(build=self._build_cmd_surround_3d, label='3D surround', func_check='surround_3d'),
            'direct': _CmdSpec(build=self._build_cmd_direct, label='direct', func_check='direct'),
            'pure_direct': _CmdSpec(build=self._build_cmd_pure_direct, label='pure direct', func_check='pure_direct'),
            'enhancer': _CmdSpec(build=self._build_cmd_enhancer, label='enhancer', func_check='enhancer'),
            'tone_control_mode': _CmdSpec(
                build=self._build_cmd_tone_control_mode, label='tone control', func_check='tone_control'
            ),
            'tone_bass': _CmdSpec(
                build=self._build_cmd_tone_bass,
                label='tone control',
                func_check='tone_control',
                clamp_range='tone_control_range',
            ),
            'tone_treble': _CmdSpec(
                build=self._build_cmd_tone_treble,
                label='tone control',
                func_check='tone_control',
                clamp_range='tone_control_range',
            ),
            'equalizer_mode': _CmdSpec(build=self._build_cmd_equalizer_mode, label='equalizer', func_check='equalizer'),
            'eq_low': _CmdSpec(
                build=self._build_cmd_eq_low, label='equalizer', func_check='equalizer', clamp_range='equalizer_range'
            ),
            'eq_mid': _CmdSpec(
                build=self._build_cmd_eq_mid, label='equalizer', func_check='equalizer', clamp_range='equalizer_range'
            ),
            'eq_high': _CmdSpec(
                build=self._build_cmd_eq_high, label='equalizer', func_check='equalizer', clamp_range='equalizer_range'
            ),
            'balance': _CmdSpec(
                build=self._build_cmd_balance, label='balance', func_check='balance', clamp_range='balance_range'
            ),
            'link_control': _CmdSpec(
                build=self._build_cmd_link_control, label='link control', list_check='link_control_list'
            ),
            'link_audio_delay': _CmdSpec(
                build=self._build_cmd_link_audio_delay, label='link audio delay', list_check='link_audio_delay_list'
            ),
            'link_audio_quality': _CmdSpec(
                build=self._build_cmd_link_audio_quality,
                label='link audio quality',
                list_check='link_audio_quality_list',
            ),
            'link_group_name': _CmdSpec(build=self._build_cmd_dist_set_group_name),
            'link_join': _CmdSpec(build=self._link_join, full_context=True),
            'link_leave': _CmdSpec(build=self._handle_link_leave, full_context=True),
            'link_add_client': _CmdSpec(build=self._link_add_client, full_context=True),
            'link_remove_client': _CmdSpec(build=self._link_remove_client, full_context=True),
            'link_disband': _CmdSpec(build=self._handle_link_disband, full_context=True),
            'alarm_on': _CmdSpec(build=self._build_cmd_alarm_on),
            'alarm_time': _CmdSpec(build=self._build_cmd_alarm_time),
            'alarm_beep': _CmdSpec(build=self._build_cmd_alarm_beep),
            'passthru': _CmdSpec(build=self._handle_passthru, full_context=True),
            'tuner_band': _CmdSpec(build=self._handle_tuner_band, full_context=True),
            'tuner_freq': _CmdSpec(build=self._handle_tuner_freq, full_context=True),
            'tuner_seek': _CmdSpec(build=self._handle_tuner_seek, full_context=True),
            'tuner_preset': _CmdSpec(build=self._handle_tuner_preset, full_context=True),
            'tuner_preset_store': _CmdSpec(build=self._build_cmd_tuner_store_preset),
            'tuner_preset_clear': _CmdSpec(build=self._handle_tuner_preset_clear, full_context=True),
            'tuner_preset_switch': _CmdSpec(build=self._build_cmd_tuner_switch_preset),
            'tuner_dab_service': _CmdSpec(build=self._build_cmd_tuner_dab_service),
            'tuner_dab_scan': _CmdSpec(build=self._handle_tuner_dab_scan, full_context=True),
            'tuner_auto_preset': _CmdSpec(build=self._handle_tuner_auto_preset, full_context=True),
            'tuner_dab_walk': _CmdSpec(build=self._handle_tuner_dab_walk, full_context=True),
            'tuner_dab_tune': _CmdSpec(build=self._handle_tuner_dab_tune, full_context=True),
            # UPnP/USB/DLNA content browsing - see _yamaha_cmds' browse_*
            # comment. browse_page needs full_context (calls
            # _update_browse_state() itself, with getListInfo's own longer
            # timeout, instead of going through the generic build->submit
            # path); select/play/return are plain builds, their follow-up
            # list refresh is routed explicitly in update_item() instead
            # (setListControl itself is a normal-speed call, only the
            # getListInfo refresh after it needs the long timeout).
            'browse_page': _CmdSpec(build=self._handle_browse_page, full_context=True),
            'browse_select': _CmdSpec(build=self._build_cmd_browse_select, label='browse select'),
            'browse_play': _CmdSpec(build=self._build_cmd_browse_play, label='browse play'),
            'browse_return': _CmdSpec(build=self._build_cmd_browse_return, label='browse return'),
            # manageList context-menu actions - full_context since each needs
            # its own long timeout (see _yamaha_manage_http_timeout) and
            # submits+returns None itself, same reasoning as browse_page.
            # browse_playlist_bank makes no network call at all (pure local
            # memory, see _handle_browse_playlist_bank()).
            'browse_play_now': _CmdSpec(build=self._handle_browse_play_now, full_context=True),
            'browse_play_next': _CmdSpec(build=self._handle_browse_play_next, full_context=True),
            'browse_queue_add': _CmdSpec(build=self._handle_browse_queue_add, full_context=True),
            'browse_playlist_bank': _CmdSpec(build=self._handle_browse_playlist_bank, full_context=True),
            'browse_playlist_add': _CmdSpec(build=self._handle_browse_playlist_add, full_context=True),
            # named MusicCast playlist management - full_context for the same
            # reason as browse_playlist_add (need host for the bank lookup).
            # browse_playlist_names has no entry - read-only, pushed by
            # _update_playlist_names().
            'browse_playlist_rename': _CmdSpec(build=self._handle_browse_playlist_rename, full_context=True),
            'browse_playlist_clear': _CmdSpec(build=self._handle_browse_playlist_clear, full_context=True),
            # play queue management - queue_play/queue_delete are plain
            # builds (normal-speed calls, like browse_select/browse_play);
            # queue_save_playlist is full_context since it needs host to
            # look up the remembered playlist bank (see
            # _handle_queue_save_playlist()). queue_update has no entry at
            # all - pure refresh trigger, routed directly in update_item(),
            # same as update_netusb/update_dsp/etc.
            'queue_play': _CmdSpec(build=self._build_cmd_queue_play, label='queue play'),
            'queue_delete': _CmdSpec(build=self._build_cmd_queue_delete, label='queue delete'),
            'queue_clear': _CmdSpec(build=self._build_cmd_queue_clear, label='queue clear'),
            'queue_save_playlist': _CmdSpec(build=self._handle_queue_save_playlist, full_context=True),
            # media search: only queues the request, search_status/search_result are pushed by the worker
            'search_play': _CmdSpec(build=self._handle_search_play, full_context=True),
        }
        # cheap startup guard against self._yamaha_cmd_specs/_yamaha_zone_cmds
        # drifting apart (e.g. a build target's real signature no longer
        # matching what _dispatch_cmd_build() would call it with) - fails
        # loud at plugin load instead of a runtime TypeError on the first
        # affected write. Checked as a range, not an exact count, since
        # several _build_cmd_X targets have an optional trailing
        # cmd='PUT' parameter _dispatch_cmd_build() never passes.
        for cmd, spec in self._yamaha_cmd_specs.items():
            expected_params = 3 if spec.full_context else (2 if cmd in self._yamaha_zone_cmds else 1)
            params = inspect.signature(spec.build).parameters
            required_params = sum(1 for p in params.values() if p.default is inspect.Parameter.empty)
            if not required_params <= expected_params <= len(params):
                raise AssertionError(
                    f"_yamaha_cmd_specs['{cmd}'].build ({spec.build.__name__}) needs "
                    f'{required_params}-{len(params)} arg(s), _dispatch_cmd_build() passes {expected_params}'
                )

        # items are tracked by SmartPlugin under mappings (scope, host, zone, cmd), see parse_item()
        # resolved IP -> originally configured yamahayxc_host string, so log
        # messages can show a hostname the user actually typed instead of
        # just the resolved IP they may not recognize. See _register_host_label()/
        # _host_label().
        self._yamaha_host_labels = {}
        # store last known tuner band per host ('am'/'fm'), needed to build setFreq/
        # recallPreset/clearPreset URLs for tuner_freq/tuner_seek/tuner_preset* items,
        # since those don't carry the band themselves. Defaults to 'fm' if never polled.
        self._yamaha_tuner_band = {}
        # store last selected MusicCast playlist bank per host, needed by
        # browse_playlist_add (manageList type=add_to_mc_playlist) since the
        # 'bank' isn't carried by the item itself - see browse_playlist_bank/
        # _handle_browse_playlist_bank()/_handle_browse_playlist_add(). Same
        # remember-then-use pattern as _yamaha_tuner_band. No default: unlike
        # tuner band there's no sane fallback, a bank must be picked first.
        self._yamaha_playlist_bank = {}
        # store which master host a link_join call joined, per client host - needed
        # by link_leave to also tell the master to remove this client, since
        # getDistributionInfo doesn't report the server's IP back to a client.
        # Best-effort only: lost on plugin restart, or if joined via the app/other means.
        self._yamaha_link_master = {}
        # simple incrementing counter used as the startDistribution 'num' parameter.
        # The spec documents this only as "Link distribution number on current
        # MusicCast Network" without defining its semantics precisely; this is a
        # best-effort interpretation (assumed to need a value that changes between
        # distribution (re)starts), unverified against real hardware.
        self._yamaha_link_distribution_num = 0
        # store discovered device capabilities per host, keyed by zone:
        # _yamaha_features[host][zone] = {'func_list': set, 'input_list': set, 'volume_range': (min, max, step) or None}
        # populated from getFeatures in _update_features(); left empty (validation skipped) if unreachable
        self._yamaha_features = {}
        # discovered tuner capabilities per host, see _update_features()
        self._yamaha_tuner_features = {}
        # the raw getFeatures/getDeviceInfo answers per host, for the web interface
        self._yamaha_features_raw = {}
        self._yamaha_device_info = {}
        # input id -> name stored on the device (getNameText) per host
        self._yamaha_name_texts = {}

        # reachability bookkeeping, updated at the _submit_payload() choke
        # point (every HTTP call - poll, write, on-demand refresh - counts
        # as evidence) - see _note_reachable()/_note_unreachable().
        # _yamaha_reachable[host]: True/False, absent until first contact attempt
        self._yamaha_reachable = {}
        # _yamaha_last_seen[host]: time.time() of last successful contact
        self._yamaha_last_seen = {}
        # _yamaha_fail_count[host]: consecutive failed requests, capped at 2
        # (the unreachable threshold) - see _note_unreachable()
        self._yamaha_fail_count = {}
        # periodic reachability poll interval (seconds) - see poll_device()/run()
        self._cycle = self.get_parameter_value('cycle')

        # one single-thread executor per host processes its push notifications, see _data_received()
        self._notification_workers = HostWorkers('yamahayxc')
        # media search: configured server ('' = off), lazily resolved finder, SSDP lookup, one worker per host
        self._media_server_setting = (self.get_parameter_value('media_server') or '').strip()
        self._media_finder = None
        self._media_finder_lock = threading.Lock()
        self._media_locations = ssdp_locations
        self._search_workers = HostWorkers('yamahayxc-search')
        # latest search request number per host; an outdated running search stops at its next layer
        self._search_generation = {}
        # per host: serializes the device-global browse cursor between browse_* writes and search replays
        self._cursor_locks = {}
        # DAB service walk/tune jobs: one worker and at most one running job per host, a name/list cache per host
        self._tuner_workers = HostWorkers('yamahayxc-tuner')
        self._dab_jobs = {}
        self._dab_caches = {}
        # band each host's tuner_stations list was last built for
        self._stations_band = {}
        self._dab_lock = threading.Lock()
        self._dab_settle = Settle()
        # last total_time per host, the reference for play_time percent
        self._yamaha_total_time = {}
        # dropped together once a host's last item is gone, see _forget_unused_hosts()
        self._per_host_state = (
            self._yamaha_host_labels,
            self._yamaha_tuner_band,
            self._yamaha_playlist_bank,
            self._yamaha_link_master,
            self._yamaha_features,
            self._yamaha_tuner_features,
            self._yamaha_features_raw,
            self._yamaha_device_info,
            self._yamaha_name_texts,
            self._yamaha_reachable,
            self._yamaha_last_seen,
            self._yamaha_fail_count,
            self._yamaha_total_time,
            self._search_generation,
            self._cursor_locks,
            self._dab_jobs,
            self._dab_caches,
            self._stations_band,
        )

        self.srv_port = 41100
        # HTTP request timeout for _submit_payload(). Without one, requests
        # blocks indefinitely on an unreachable host (no RST, e.g. powered
        # off) - and since _initialize() processes hosts synchronously in a
        # loop, one unreachable device would stall getFeatures/getStatus for
        # every other configured device behind it at startup.
        self._yamaha_http_timeout = 5
        # getListInfo (netusb browse) is spec-documented as potentially
        # blocking the device for up to 30s (large USB/UPnP libraries) -
        # needs its own, much longer timeout than every other request. See
        # _update_browse_state()/_submit_payload()'s timeout parameter.
        self._yamaha_browse_http_timeout = 30
        # manageList (play_now/play_next/add_to_queue/add_to_mc_playlist) - the
        # real app always sends timeout=60000 (see _build_cmd_manage_list()),
        # matched here so our own HTTP client doesn't give up before the device
        # would (a cloud-service playlist add can genuinely be slow).
        self._yamaha_manage_http_timeout = 60
        self.sock = None
        self.init_webinterface(WebInterface)

    def run(self):
        """
        Default run function

        Initializes class and starts the UDP listener (lib.network.Udp_server
        manages its own background thread/event loop; run() doesn't block).
        Incoming notifications are dispatched to _data_received().

        Also starts the periodic reachability poll (poll_device()) - push
        notifications are event-driven (only sent on an actual state change,
        and only for up to ~10 minutes after the last HTTP request to the
        device, per _data_received()'s docstring) so they're not a reliable
        liveness signal on their own; this is the only thing that actually
        detects a device that's gone dark, e.g. an outdoor speaker losing
        power - see _note_reachable()/_note_unreachable().
        """
        self._sh.trigger(self.get_fullname(), self._initialize)
        self.logger.info('YamahaYXC starting listener')
        self.alive = True
        self.sock = Udp_server(self.srv_port)
        self.sock.set_callbacks(data_received=self._data_received)
        self.sock.start()
        if not self.sock.listening():
            self.logger.error('YamahaYXC UDP listener failed to start on port {}'.format(self.srv_port))
        self.scheduler_add('poll_device', self.poll_device, cycle=self._cycle)

    def stop(self):
        """
        Default stop function

        Stops the poll schedule, the listener and the notification workers and shuts down plugin
        """
        self.alive = False
        self.scheduler_remove_all()
        self._notification_workers.stop()
        self._search_workers.stop()
        self._cancel_all_dab_jobs()
        self._tuner_workers.stop()
        if self.sock:
            self.sock.close()
            self.sock = None

    def _data_received(self, addr, data):
        """
        callback for lib.network.Udp_server - queue one push notification

        Runs on the UDP listener's thread, which delivers the notifications
        of all devices, while processing one may need HTTP refreshes of up to
        the request timeout. So the work is handed to the single-thread
        worker of the sending host: notifications of one host are processed
        in order, a slow or dead device only stalls its own queue.
        """
        host = addr[0]
        if not self.alive:
            return
        if host not in self._hosts():
            self.logger.debug(f'Received notify from unknown host {self._host_label(host)}')
            return
        try:
            self._notification_workers.submit(host, self._handle_notification, addr, data)
        except RuntimeError:
            self.logger.debug(f'plugin stopping, dropped notify from {self._host_label(host)}')

    def _handle_notification(self, addr, data):
        """worker entry point: process one notification, logging instead of raising"""
        if not self.alive:
            return
        try:
            self._process_notification(addr, data)
        except Exception as e:
            self.logger.warning(f'error processing notification from {addr}: {e}')

    def _process_notification(self, addr, data):
        """
        parse and dispatch one push notification - see _data_received()

        data is already UTF-8-decoded text (Udp_server's contract). addr is
        (remote_ip, remote_port); dispatches item updates and triggers
        targeted state refreshes based on notification content.
        """
        host = addr[0]

        # connected device sends updates every second for
        # about 10 minutes without further interaction
        # self.logger.debug(
        #     "Yamaha unicast received from {}: {}".format(host, data))
        data = json.loads(data)

        # zone data arrives under separate top-level keys per zone
        # ('main' / 'zone2' / 'zone3' / 'zone4'), each shaped the same
        # way - handle each zone independently so multiple zones on
        # the same host don't clobber each other
        for zone in self._zones(host):
            zone_data = data.get(zone)
            if not zone_data:
                continue
            zone_items = self._cmd_items('zone', host, zone)
            for cmd in self._yamaha_zone_cmds:
                if cmd in zone_data:
                    try:
                        notify_val = self._convert_value_yxc_to_plugin(zone_data[cmd], cmd, host)
                        for item in zone_items.get(cmd, []):
                            item(notify_val, self.get_fullname())
                        if cmd == 'volume':
                            self._push_volume_percent(host, zone, notify_val, zone_items)
                    except Exception:
                        pass
            if zone_data.get('status_updated') or zone_data.get('signal_info_updated'):
                self._update_zone_state(host, zone)

        # netusb data is shared across all zones of a device
        netusb_data = data.get('netusb')
        global_items = self._cmd_items('global', host)
        if netusb_data and global_items:
            for cmd in self._total_time_first(self._yamaha_global_cmds):
                if cmd in netusb_data:
                    try:
                        notify_val = self._convert_value_yxc_to_plugin(netusb_data[cmd], cmd, host)
                        for item in global_items.get(cmd, []):
                            item(notify_val, self.get_fullname())
                    except Exception:
                        pass

            # device told us new info is available?
            if netusb_data.get('play_info_updated'):
                # pull (full) status update from device
                self._update_global_state(host)

            # log possible play errors
            if netusb_data.get('play_error', 0) > 0:
                self.logger.info(
                    'Received netusb error {} from host {}'.format(netusb_data['play_error'], self._host_label(host))
                )

        # input names were edited on the device (e.g. in the MusicCast app): re-read and republish them
        system_data = data.get('system')
        if system_data and system_data.get('name_text_updated'):
            self._update_name_texts(host)
            self._update_list_items(host, self._yamaha_features.get(host, {}))

        # tuner push data only carries "something changed" flags, not
        # values directly (per spec) - re-poll getPlayInfo on change
        tuner_data = data.get('tuner')
        if tuner_data and self._cmd_items('tuner', host):
            if tuner_data.get('play_info_updated') or tuner_data.get('preset_info_updated'):
                self._update_tuner_state(host)
            if tuner_data.get('preset_info_updated'):
                self._update_tuner_stations(host)

        # dist push data only carries a "something changed" flag - re-poll
        # getDistributionInfo on change (e.g. after group creation completes)
        dist_data = data.get('dist')
        if dist_data and self._cmd_items('link', host):
            if dist_data.get('dist_info_updated'):
                self._update_link_state(host)

    def parse_item(self, item):
        """
        parse all items at startup

        This function is called by the SmartPlugin manager in sh.py for every
        item. If item config "yamahayxc_cmd" is present, the item is registered
        with SmartPlugin's item tracking (add_item()) together with its resolved
        host and zone: the mapping (scope, host, zone, cmd) is the lookup key for
        pushing values to it (see _cmd_items()/_items_for()), the config data
        {cmd, host, zone, scope} is what update_item() reads back on a write.
        Returns update function for the item (update_item())
        """
        if item.property.path == self._pause_item_path:
            return super().parse_item(item)

        if not self.has_iattr(item.conf, 'yamahayxc_cmd'):
            return None

        yamaha_cmd = self.get_iattr_value(item.conf, 'yamahayxc_cmd').lower()
        if yamaha_cmd not in self._yamaha_cmds:
            self.logger.warning('{} not in valid commands: {}'.format(yamaha_cmd, self._yamaha_cmds))
            return None

        configured_name = self._configured_host(item)
        yamaha_host = socket.gethostbyname(configured_name)
        scope = self._cmd_scope(yamaha_cmd)
        yamaha_zone = self._lookup_zone(item, required=scope == 'zone')
        config = {'cmd': yamaha_cmd, 'host': yamaha_host, 'zone': yamaha_zone, 'scope': scope}
        if not self.add_item(
            item, config_data_dict=config, mapping=self._mapping_for(yamaha_host, yamaha_zone, yamaha_cmd)
        ):
            return None
        self._register_host_label(yamaha_host, configured_name)

        return self.update_item

    def unparse_item(self, item):
        """
        drop per-host bookkeeping for hosts that no longer have any item

        Called by SmartPlugin.remove_item() (live item deletion/edit via the admin
        UI and plugin unload) after the item has already been removed from the
        core's item tracking, so a host is gone exactly when no mapping with items
        is left for it - an item tree is removed deepest-first, so that is the case
        once the item carrying yamahayxc_host and all its children are gone.
        """
        self._forget_unused_hosts()

    def _forget_unused_hosts(self):
        """
        drop all per-host bookkeeping (self._per_host_state) of hosts without
        registered items, then push the refreshed link_hosts list live to every
        host that still has one - a removed host's own link_hosts item is gone
        along with the rest of its item tree
        """
        known_hosts = self._hosts()
        forgotten = False
        for state in self._per_host_state:
            for host in [host for host in state if host not in known_hosts]:
                del state[host]
                forgotten = True
        self._notification_workers.stop(keep_hosts=known_hosts)
        self._search_workers.stop(keep_hosts=known_hosts)
        if forgotten:
            self._update_all_link_hosts_items()

    # item registry

    def _cmd_scope(self, cmd):
        """return the storage scope of cmd: 'zone', 'tuner', 'link' or 'global' (netusb/clock/passthru/reachability)"""
        if cmd in self._yamaha_zone_cmds:
            return 'zone'
        if cmd in self._yamaha_tuner_cmds:
            return 'tuner'
        if cmd in self._yamaha_link_cmds:
            return 'link'
        return 'global'

    def _mapping_for(self, host, zone, cmd):
        """return the item-tracking mapping (scope, host, zone, cmd) for cmd on host - zone only counts for zone-scoped cmds"""
        scope = self._cmd_scope(cmd)
        return (scope, host, zone if scope == 'zone' else None, cmd)

    def _items_for(self, host, zone, cmd):
        """return a snapshot list of the items registered for cmd on host/zone"""
        return list(self.get_items_for_mapping(self._mapping_for(host, zone, cmd)))

    def _registered_mappings(self):
        """
        yield (mapping, items) for every mapping that still has items

        SmartPlugin leaves a mapping's key behind with an empty list when its
        last item is removed, so emptiness has to be checked here. items is a
        snapshot, safe to iterate while items are added or removed concurrently.
        """
        for mapping in self.get_mappings():
            items = self.get_items_for_mapping(mapping)
            if items:
                yield mapping, list(items)

    def _cmd_items(self, scope, host, zone=None):
        """return {cmd: [item, ...]} for all items registered under scope on host (and zone, for scope 'zone')"""
        return {
            cmd: items
            for (m_scope, m_host, m_zone, cmd), items in self._registered_mappings()
            if m_scope == scope and m_host == host and m_zone == zone
        }

    def _zones(self, host):
        """return the sorted names of all zones with registered items on host"""
        return sorted(
            {
                m_zone
                for (m_scope, m_host, m_zone, _), _items in self._registered_mappings()
                if m_scope == 'zone' and m_host == host
            }
        )

    def _hosts(self):
        """return the set of all hosts with registered items"""
        return {m_host for (_scope, m_host, _zone, _cmd), _items in self._registered_mappings()}

    def bound_items(self):
        """return one dict per item bound to a device cmd: path, cmd, host, zone, value and last update/change times"""
        entries = []
        for (_scope, host, zone, cmd), items in self._registered_mappings():
            for item in items:
                entries.append(
                    {
                        'path': item.property.path,
                        'cmd': cmd,
                        'host': self._host_label(host),
                        'zone': zone or '',
                        'value': item(),
                        'last_update': item.property.last_update.isoformat(),
                        'last_change': item.property.last_change.isoformat(),
                    }
                )
        return sorted(entries, key=lambda entry: entry['path'])

    def devices_overview(self, known_structs):
        """
        return one dict per host with registered items, for the web interface

        host/label/reachable/last_seen, the raw device_info and features the device
        reported ({} if unknown) and the struct advice derived from the features
        (known_structs: names of the plugin's item structs, to match the model name)
        """
        overview = []
        for host in sorted(self._hosts()):
            features = self._yamaha_features_raw.get(host, {})
            info = self._yamaha_device_info.get(host, {})
            overview.append(
                {
                    'host': host,
                    'label': self._host_label(host),
                    'reachable': self._yamaha_reachable.get(host),
                    'last_seen': self._yamaha_last_seen.get(host),
                    'device_info': info,
                    'features': features,
                    'advice': self._struct_advice(self._host_label(host), info, features, known_structs),
                }
            )
        return overview

    def query_device(self, host, known_structs):
        """
        ask a device that is not configured for its getDeviceInfo/getFeatures and derive its struct advice

        Plain read-only GETs without the notification subscription headers
        _submit_payload() adds, and only for a bare host name. Returns the
        result dict (device_info/features/advice, see devices_overview()) or
        {'error': message}.
        """
        host = host.strip()
        if not _HOST_NAME.fullmatch(host):
            return {'error': 'invalid host'}
        try:
            info = self._get_json(host, self._build_cmd_get_device_info())
            features = self._get_json(host, self._build_cmd_get_features())
        except Exception:
            return {'error': f'no answer from {host}'}
        if info.get('response_code') or features.get('response_code'):
            return {'error': f'{host} refused the request'}
        return {
            'host': host,
            'device_info': info,
            'features': features,
            'advice': self._struct_advice(host, info, features, known_structs),
        }

    @staticmethod
    def _struct_advice(host, info, features, known_structs):
        """return the struct advice for a device as a dict: structs, widget_features, ready_made struct and item config"""
        advice = recommend(features)
        matched = ready_made(info.get('model_name', ''), known_structs)
        return {
            'structs': list(advice.structs),
            'widget_features': list(advice.widget_features),
            'ready_made': matched,
            'config': render_config(host, advice, matched),
        }

    def _get_json(self, host, path):
        """GET path from host without any plugin headers and return the parsed JSON answer"""
        response = requests.request(
            'GET', 'http://{}/YamahaExtendedControl/{}'.format(host, path), timeout=self._yamaha_http_timeout
        )
        return json.loads(response.text)

    def update_item(self, item, caller=None, source=None, dest=None):
        """
        recall function if item is modified in sh.py

        Only for "write" commands: calls function to build cmd string
        for given item and runs network query to execute cmd
        In any case a refresh is triggered afterwards to update sh.py items,
        scoped to whatever category yamaha_cmd belongs to (see the
        cmd-routed dispatch at the end of this method)
        """
        if self._handle_pause_item(item, caller):
            return None
        if caller == self.get_fullname():
            return None
        if not self.alive:
            self.logger.warning(
                f'Received item update for item {item.property.path}, but plugin is not running. Ignoring...'
            )
            return None

        config = self.get_item_config(item)
        yamaha_cmd, yamaha_host, yamaha_zone = config['cmd'], config['host'], config['zone']

        # graduated dbg* levels trace the item -> command -> device round trip, dbghigh coarsest
        self.logger.dbghigh(
            'item changed: {} = {} -> cmd {} on {}/{}'.format(
                item.property.path, item(), yamaha_cmd, self._host_label(yamaha_host), yamaha_zone
            )
        )

        if yamaha_cmd in self._yamaha_trigger_cmds and item() is not True:
            return None

        if yamaha_cmd.startswith('browse_'):
            # the device has one browse cursor: wait for a running media search replay to finish
            with self._cursor_lock(yamaha_host):
                self._apply_cmd(yamaha_cmd, item, yamaha_host, yamaha_zone)
        else:
            self._apply_cmd(yamaha_cmd, item, yamaha_host, yamaha_zone)
        return None

    def _apply_cmd(self, yamaha_cmd, item, yamaha_host, yamaha_zone):
        """send the payload for a written cmd and refresh the scope it belongs to, see update_item()"""
        yamaha_payload = self._dispatch_cmd_build(yamaha_cmd, item, yamaha_host, yamaha_zone)
        if yamaha_payload:
            self.logger.dbgmed('command sent: {} -> {}'.format(yamaha_cmd, yamaha_payload))
            self._submit_payload(yamaha_host, yamaha_payload)

        # refresh only the scope the cmd belongs to; explicit refresh triggers are routed first
        if yamaha_cmd == 'state':
            self._update_state(yamaha_host)
        elif yamaha_cmd == 'update_dsp':
            self._update_zone_state(yamaha_host, yamaha_zone)
        elif yamaha_cmd == 'update_netusb':
            self._update_global_state(yamaha_host)
            # playlist names have no polling of their own, they refresh with update_netusb
            self._update_playlist_names(yamaha_host)
        elif yamaha_cmd == 'update_tuner':
            self._update_tuner_state(yamaha_host)
        elif yamaha_cmd == 'update_link':
            self._update_link_state(yamaha_host)
        elif yamaha_cmd == 'debug_refresh':
            self._update_debug_items(yamaha_host)
        elif yamaha_cmd in ('browse_select', 'browse_play', 'browse_return'):
            # re-fetch from the top of the layer the cursor moved to/from, see _update_browse_state()
            self._update_browse_state(yamaha_host, index=0)
        elif yamaha_cmd == 'browse_page':
            # _handle_browse_page() already fetched the page with getListInfo's longer timeout
            pass
        elif yamaha_cmd in ('queue_play', 'queue_delete', 'queue_clear', 'queue_update'):
            # queue_play changes playing_index, the others the queue contents
            self._update_queue_state(yamaha_host)
        elif yamaha_cmd == 'queue_save_playlist':
            # copies the queue elsewhere, doesn't change it - nothing to refresh
            pass
        elif yamaha_cmd == 'search_play':
            # _handle_search_play() only queued the request
            pass
        elif yamaha_cmd in self._yamaha_zone_cmds:
            self._update_zone_state(yamaha_host, yamaha_zone)
        elif yamaha_cmd in self._yamaha_alarm_cmds:
            self._update_alarm_state(yamaha_host)
        elif yamaha_cmd in self._yamaha_global_cmds:
            self._update_global_state(yamaha_host)
        elif yamaha_cmd in self._yamaha_tuner_cmds:
            self._update_tuner_state(yamaha_host)
        elif yamaha_cmd in self._yamaha_link_cmds:
            self._update_link_state(yamaha_host)

        if yamaha_cmd in self._yamaha_trigger_cmds:
            item(False, self.get_fullname())

    def _dispatch_cmd_build(self, yamaha_cmd, item, yamaha_host, yamaha_zone):
        """
        build the outgoing payload for yamaha_cmd, or None if there's
        nothing to submit (unsupported/invalid on this host/zone, or the
        cmd has no payload-building step at all - a pure refresh trigger,
        for instance)

        Looks up yamaha_cmd's _CmdSpec in self._yamaha_cmd_specs (built
        once in __init__) and interprets it:
        - full_context specs (the handful of genuinely special cmds -
          stateful tuner cmds, the link_* orchestrators, passthru,
          volume_percent) are called directly as
          build(item, yamaha_host, yamaha_zone) and handle everything
          themselves, including their own check/warn logic where relevant.
        - every other spec goes through the shared check -> clamp -> build
          pipeline: an optional func_check (self._zone_func_allowed) or
          list_check (self._zone_list_allowed) gates the write, an
          optional clamp_range (self._clamp_zone_range) adjusts the value,
          then build() is called with (value, zone) or just (value)
          depending on whether yamaha_cmd is zone-scoped
          (self._yamaha_zone_cmds, already computed for refresh routing -
          reused here instead of a redundant per-entry flag).
        """
        spec = self._yamaha_cmd_specs.get(yamaha_cmd)
        if spec is None:
            return None
        if spec.full_context:
            return spec.build(item, yamaha_host, yamaha_zone)

        value = item()
        label = spec.label or yamaha_cmd
        if spec.func_check and not self._zone_func_allowed(yamaha_host, yamaha_zone, spec.func_check):
            self.logger.warning(
                f'{label} not supported on {self._host_label(yamaha_host)} zone {yamaha_zone}, ignoring'
            )
            return None
        if spec.list_check and not self._zone_list_allowed(yamaha_host, yamaha_zone, spec.list_check, value):
            self.logger.warning(
                f'{label} {value} not valid on {self._host_label(yamaha_host)} zone {yamaha_zone}, ignoring'
            )
            return None
        if spec.clamp_range:
            value = self._clamp_zone_range(yamaha_host, yamaha_zone, spec.clamp_range, value)

        if yamaha_cmd in self._yamaha_zone_cmds:
            return spec.build(value, yamaha_zone)
        return spec.build(value)

    # shape-E dispatch targets: cmds that need more than the shared
    # check -> clamp -> build pipeline _dispatch_cmd_build() provides for
    # everything else. Each has the uniform (item, host, zone) signature
    # full_context specs are called with.

    def _handle_passthru(self, item, host, zone):
        """dispatch target for 'passthru' - the raw item value IS the payload, no builder function exists"""
        return item()

    def _handle_volume_percent(self, item, host, zone):
        """
        dispatch target for 'volume_percent' - shares volume's func_check
        and _build_cmd_volume, but needs the percent->native conversion
        (which can fail with its own distinct info-level message when the
        range isn't known yet) instead of a plain check+clamp+build
        """
        if not self._zone_func_allowed(host, zone, 'volume'):
            self.logger.warning(f'volume not supported on {self._host_label(host)} zone {zone}, ignoring')
            return None
        native = self._percent_to_native_volume(host, zone, item())
        if native is None:
            self.logger.info(
                f'volume range unknown for {self._host_label(host)} zone {zone}, cannot convert volume_percent'
            )
            return None
        return self._build_cmd_volume(native, zone)

    def _handle_browse_page(self, item, host, zone):
        """
        dispatch target for 'browse_page' - snaps the written offset down
        to the nearest multiple of 8 (getListInfo's own indexing
        granularity per spec) and fetches that page directly via
        _update_browse_state(), instead of going through the generic
        build-then-submit path: getListInfo needs its own, much longer
        timeout than the plugin's normal default (up to 30s, spec-documented
        as blocking the device meanwhile), which the generic post-write
        submit call in update_item() has no way to know about.

        Returns None either way - there is never a separate payload left
        for update_item() to submit afterward, and update_item()'s own
        refresh-dispatch is short-circuited for 'browse_page' too (see
        there) since the fetch already happened here.
        """
        index = max(0, int(item()) // 8 * 8)
        self._update_browse_state(host, index=index)
        return None

    def _handle_browse_play_now(self, item, host, zone):
        """
        dispatch target for 'browse_play_now' - manageList type=play_now,
        immediately plays list entry <item()> (absolute index), interrupting
        whatever is currently playing. full_context so it can use the longer
        _yamaha_manage_http_timeout (see _build_cmd_manage_list()) instead of
        the generic post-write submit's short default.
        """
        self._submit_payload(
            host, self._build_cmd_manage_list('play_now', int(item())), timeout=self._yamaha_manage_http_timeout
        )
        return None

    def _handle_browse_play_next(self, item, host, zone):
        """dispatch target for 'browse_play_next' - manageList type=play_next, queues list entry <item()> to play right after the current track"""
        self._submit_payload(
            host, self._build_cmd_manage_list('play_next', int(item())), timeout=self._yamaha_manage_http_timeout
        )
        return None

    def _handle_browse_queue_add(self, item, host, zone):
        """dispatch target for 'browse_queue_add' - manageList type=add_to_queue, appends list entry <item()> to the end of the play queue"""
        self._submit_payload(
            host, self._build_cmd_manage_list('add_to_queue', int(item())), timeout=self._yamaha_manage_http_timeout
        )
        return None

    def _handle_browse_playlist_bank(self, item, host, zone):
        """
        dispatch target for 'browse_playlist_bank' - remembers which of the
        device's (up to 5) named MusicCast playlists browse_playlist_add
        should target next, since manageList's 'bank' isn't carried by the
        add-item write itself. Purely local bookkeeping, no network call -
        same remember-then-use pattern as _handle_tuner_band(), but unlike
        tuner band there's no sane default, so browse_playlist_add refuses
        to fire until this has been written at least once (see there).
        """
        self._yamaha_playlist_bank[host] = item()
        return None

    def _handle_browse_playlist_add(self, item, host, zone):
        """dispatch target for 'browse_playlist_add' - manageList type=add_to_mc_playlist, adds list entry <item()> to the playlist selected via browse_playlist_bank"""
        bank = self._yamaha_playlist_bank.get(host)
        if bank is None:
            self.logger.warning(
                f'browse: no playlist selected via browse.playlist_bank for {self._host_label(host)}, cannot add to playlist'
            )
            return None
        self._submit_payload(
            host,
            self._build_cmd_manage_list('add_to_mc_playlist', int(item()), bank=bank),
            timeout=self._yamaha_manage_http_timeout,
        )
        return None

    def _handle_browse_playlist_rename(self, item, host, zone):
        """
        dispatch target for 'browse_playlist_rename' - setMcPlaylistName,
        renames the playlist selected via browse_playlist_bank to item()'s
        value, then refreshes browse.playlist_names so the new name shows
        up without a separate manual update.
        """
        bank = self._yamaha_playlist_bank.get(host)
        if bank is None:
            self.logger.warning(
                f'browse: no playlist selected via browse.playlist_bank for {self._host_label(host)}, cannot rename playlist'
            )
            return None
        self._submit_payload(host, self._build_cmd_playlist_rename(bank, item()))
        self._update_playlist_names(host)
        return None

    def _handle_browse_playlist_clear(self, item, host, zone):
        """dispatch target for 'browse_playlist_clear' - clearMcPlaylist, empties the playlist selected via browse_playlist_bank (name unaffected). value unused (bare trigger)."""
        bank = self._yamaha_playlist_bank.get(host)
        if bank is None:
            self.logger.warning(
                f'browse: no playlist selected via browse.playlist_bank for {self._host_label(host)}, cannot clear playlist'
            )
            return None
        self._submit_payload(host, 'v1/netusb/clearMcPlaylist?bank={}'.format(bank))
        return None

    def _handle_queue_save_playlist(self, item, host, zone):
        """
        dispatch target for 'queue_save_playlist' - copyPlayQueue, saves the
        *entire current queue* as one of the device's named MusicCast
        playlists. Shares browse_playlist_bank's remembered target bank
        with browse_playlist_add - different action (this snapshots the
        whole queue; browse_playlist_add adds one browsed entry) but both
        need the same "which playlist" selection, no reason to duplicate it.
        value unused (bare trigger, like browse_return/queue_clear).
        """
        bank = self._yamaha_playlist_bank.get(host)
        if bank is None:
            self.logger.warning(
                f'queue: no playlist selected via browse.playlist_bank for {self._host_label(host)}, cannot save queue'
            )
            return None
        self._submit_payload(host, 'v1/netusb/copyPlayQueue?bank={}'.format(bank))
        return None

    def _handle_tuner_band(self, item, host, zone):
        """
        dispatch target for 'tuner_band' - besides building the payload,
        remembers the selected band in self._yamaha_tuner_band[host] as a
        side effect, since tuner_freq/seek/preset*/preset_clear all need
        it as implicit context (see _handle_tuner_freq() etc. below) and
        don't carry it themselves
        """
        if not self._tuner_func_allowed(host, item()):
            self.logger.warning(f'tuner band {item()} not supported on {self._host_label(host)}, ignoring')
            return None
        self._yamaha_tuner_band[host] = item()
        return self._build_cmd_tuner_set_band(item())

    def _handle_tuner_freq(self, item, host, zone):
        """dispatch target for 'tuner_freq' - band comes from _yamaha_tuner_band, not the item itself"""
        band = self._yamaha_tuner_band.get(host, 'fm')
        clamped = self._clamp_tuner_freq(host, band, item())
        return self._build_cmd_tuner_set_freq_direct(band, clamped)

    def _handle_tuner_seek(self, item, host, zone):
        """dispatch target for 'tuner_seek' - band comes from _yamaha_tuner_band, not the item itself"""
        band = self._yamaha_tuner_band.get(host, 'fm')
        return self._build_cmd_tuner_seek(band, item())

    def _handle_tuner_preset(self, item, host, zone):
        """dispatch target for 'tuner_preset' - band comes from _yamaha_tuner_band, not the item itself"""
        band = self._yamaha_tuner_band.get(host, 'fm')
        return self._build_cmd_tuner_recall_preset(self._tuner_preset_band(host, band), item())

    def _handle_tuner_preset_clear(self, item, host, zone):
        """dispatch target for 'tuner_preset_clear' - band comes from _yamaha_tuner_band, not the item itself"""
        band = self._yamaha_tuner_band.get(host, 'fm')
        return self._build_cmd_tuner_clear_preset(self._tuner_preset_band(host, band), item())

    def _handle_tuner_dab_walk(self, item, host, zone):
        """dispatch target for 'tuner_dab_walk': a true value walks the DAB service list, false aborts the running job"""
        if item():
            self._start_dab_job(host, 'walk')
        else:
            self._cancel_dab_job(host)
        return None

    def _handle_tuner_dab_scan(self, item, host, zone):
        """dispatch target for 'tuner_dab_scan': a true value starts the DAB initial scan (invalidating the service list), false cancels it"""
        if not item():
            return 'v1/tuner/cancelDabInitialScan'
        self._dab_cache(host).invalidate()
        self._push_dab_services(host)
        return 'v1/tuner/startDabInitialScan'

    def _handle_tuner_auto_preset(self, item, host, zone):
        """dispatch target for 'tuner_auto_preset': a true value starts the FM auto preset, false cancels it"""
        if not self._tuner_func_allowed(host, 'fm_auto_preset'):
            self.logger.warning(f'FM auto preset not supported on {self._host_label(host)}, ignoring')
            return None
        return 'v1/tuner/{}AutoPreset?band=fm'.format('start' if item() else 'cancel')

    def _handle_tuner_dab_tune(self, item, host, zone):
        """dispatch target for 'tuner_dab_tune': an index into the walked service list tunes to it, -1 aborts the running job"""
        index = int(item())
        if index < 0:
            self._cancel_dab_job(host)
        elif not (index < len(self._dab_cache(host).services) and self._start_dab_job(host, 'tune', index)):
            self.logger.warning(f'DAB tune to service {index} on {self._host_label(host)} not possible, ignoring')
            self._push_dab(host, 'tuner_dab_tune', -1)
        return None

    def _update_tuner_stations(self, host):
        """publish the current band's presets on host's 'tuner_stations' items: slot, band, number (kHz or DAB service id), name"""
        items = self._items_for(host, None, 'tuner_stations')
        band = self._yamaha_tuner_band.get(host)
        if not items or band not in ('am', 'fm', 'dab'):
            return
        state = self._submit_payload(host, self._build_cmd_tuner_get_preset_info(self._tuner_preset_band(host, band)))
        if not state:
            return
        cache = self._dab_cache(host)
        stations = [
            {
                'slot': slot,
                'band': preset['band'],
                'number': preset['number'],
                'name': preset.get('text', '').strip()
                or (cache.name_of(preset['number']) if preset['band'] == 'dab' else ''),
            }
            for slot, preset in enumerate(state.get('preset_info', []), start=1)
            if preset.get('band') != 'unknown'
        ]
        self._stations_band[host] = band
        for item in items:
            item(stations, self.get_fullname())

    def _observe_dab(self, host, dab):
        """feed the current DAB service from a getPlayInfo 'dab' block to host's cache, republishing the list if that emptied it"""
        if 'id' not in dab:
            return
        cache = self._dab_cache(host)
        had_services = bool(cache.services)
        cache.observe(DabPlayInfo(dab['id'], dab.get('service_label', ''), dab.get('total_station_num', 0)))
        if had_services and not cache.services:
            self._push_dab_services(host)

    def _dab_cache(self, host):
        """return host's StationCache, created on first use"""
        return self._dab_caches.setdefault(host, StationCache())

    def _start_dab_job(self, host, kind, index=None):
        """run a DAB 'walk' or 'tune' job for host on its tuner worker; False if one is already running or the plugin is stopping"""
        job = _DabJob(kind)
        with self._dab_lock:
            if host in self._dab_jobs:
                return False
            self._dab_jobs[host] = job
        try:
            self._tuner_workers.submit(host, self._dab_job_worker, host, job, index)
        except RuntimeError:
            with self._dab_lock:
                self._dab_jobs.pop(host, None)
            return False
        return True

    def _cancel_dab_job(self, host):
        """ask host's running DAB job, if any, to stop at its next step"""
        with self._dab_lock:
            job = self._dab_jobs.get(host)
        if job:
            job.cancel.set()

    def _cancel_all_dab_jobs(self):
        """ask every running DAB job to stop"""
        with self._dab_lock:
            jobs = list(self._dab_jobs.values())
        for job in jobs:
            job.cancel.set()

    def _dab_job_worker(self, host, job, index):
        """worker entry point: run one DAB job, publishing progress, the service list and the final state"""
        cache = self._dab_cache(host)
        link = YxcDabLink(self, host)
        self._push_dab(host, 'tuner_dab_walk_state', WalkState.WALKING if job.kind == 'walk' else WalkState.TUNING)
        self._push_dab(host, 'tuner_dab_walk_progress', 0)

        def progress(percent):
            self._push_dab(host, 'tuner_dab_walk_progress', percent)

        try:
            if job.kind == 'walk':
                result = walk(link, job.cancel, progress, self._dab_settle)
                state = result.state
                if state is WalkState.DONE:
                    cache.publish(result.services, result.total)
                    self._push_dab_services(host)
                    self._update_tuner_stations(host)
            else:
                state = tune(link, cache.services, index, job.cancel, progress, self._dab_settle)
        except Exception as e:
            self.logger.error(f'DAB {job.kind} on {self._host_label(host)} failed: {e}')
            state = WalkState.ERROR
        with self._dab_lock:
            self._dab_jobs.pop(host, None)
        if state is WalkState.DONE:
            self._push_dab(host, 'tuner_dab_walk_progress', 100)
        self._push_dab(host, 'tuner_dab_walk_state', state)
        self._push_dab(host, 'tuner_dab_walk', False)
        self._push_dab(host, 'tuner_dab_tune', -1)

    def _push_dab(self, host, cmd, value):
        """publish value on host's items for the DAB job cmd"""
        for dab_item in self._items_for(host, None, cmd):
            dab_item(value, self.get_fullname())

    def _push_dab_services(self, host):
        """publish host's walked DAB service list on its 'tuner_dab_services' items"""
        services = [
            {'index': index, 'id': service.id, 'name': service.name}
            for index, service in enumerate(self._dab_cache(host).services)
        ]
        self._push_dab(host, 'tuner_dab_services', services)

    def _handle_link_leave(self, item, host, zone):
        """dispatch target for 'link_leave' - adapts _link_leave()'s (host, zone) signature to the uniform full_context call shape"""
        self._link_leave(host, zone)
        return None

    def _handle_link_disband(self, item, host, zone):
        """dispatch target for 'link_disband' - adapts _link_disband()'s (host, zone) signature to the uniform full_context call shape"""
        self._link_disband(host, zone)
        return None

    def _handle_search_play(self, item, host, zone):
        """dispatch target for 'search_play' - queues item() as a media search for host, see search_play()"""
        self.search_play(host, item())
        return None

    # media search

    def search_play(self, host, query):
        """
        search the configured media server for query and play the best match on host

        host is the configured device host (name or IP). Usable from logics. Returns
        False if the request was refused (feature off, unknown host), True if it was
        queued: the search runs asynchronously, search.status and search.result
        report the outcome. A newer request for the same host supersedes a running
        one. Query syntax: see mediasearch/query.py.
        """
        try:
            host = socket.gethostbyname(host)
        except OSError:
            host = None
        if host not in self._hosts():
            self.logger.warning('media search: unknown host, ignoring')
            return False
        if not self._media_server_setting:
            self.logger.warning(f'media search: no media_server configured, ignoring (host {self._host_label(host)})')
            self._push_search(host, SearchReport(SearchStatus.DISABLED, None))
            return False
        generation = self._search_generation.get(host, 0) + 1
        self._search_generation[host] = generation
        self._push_search(host, SearchReport(SearchStatus.BUSY, None), keep_result=True)
        try:
            self._search_workers.submit(host, self._search_worker, host, str(query), generation)
        except RuntimeError:
            self.logger.debug(f'plugin stopping, dropped media search for {self._host_label(host)}')
            return False
        return True

    def _cursor_lock(self, host):
        """return the lock guarding host's device-global browse cursor"""
        return self._cursor_locks.setdefault(host, threading.RLock())

    def _search_worker(self, host, query, generation):
        """worker entry point: run one search, publishing the outcome unless a newer request superseded it"""
        if not self.alive:
            return

        def superseded():
            return not self.alive or self._search_generation.get(host) != generation

        if superseded():
            return
        try:
            report = self._search_and_play(host, query, superseded)
        except MediaServerError as e:
            self.logger.warning(f'media search: media server failed: {e}')
            report = SearchReport(SearchStatus.ERROR, None)
        except Exception as e:
            self.logger.error(f'media search failed: {e}')
            report = SearchReport(SearchStatus.ERROR, None)
        if not superseded():
            played = f' ({report.hit.kind} {report.hit.title!r})' if report.hit else ''
            self.logger.info(f'media search {query!r} on {self._host_label(host)}: {report.status}{played}')
            self._push_search(host, report)

    def _search_and_play(self, host, query, superseded):
        """run the search against the media server, rediscovering the server once if it fails"""
        cursor = YxcListCursor(self, host)
        for attempt in (0, 1):
            finder = self._get_media_finder()
            try:
                return run_search(query, finder, cursor, self._cursor_lock(host), superseded)
            except MediaServerError:
                self._drop_media_finder(finder)
                if attempt:
                    raise

    def _get_media_finder(self):
        """return the finder for the configured media server, resolving the server on first use"""
        with self._media_finder_lock:
            if self._media_finder is None:
                server = resolve_server(self._media_server_setting, locations=lambda: self._media_locations())
                self.logger.info(f'media search: using media server {server.friendly_name} at {server.control_url}')
                self._media_finder = CdsSearchFinder(server, CdsClient(server.control_url))
            return self._media_finder

    def _drop_media_finder(self, finder):
        """forget finder so the next search resolves the media server again"""
        with self._media_finder_lock:
            if self._media_finder is finder:
                self._media_finder = None

    def _push_search(self, host, report, keep_result=False):
        """publish report on host's search.status and search.result items"""
        for item in self._items_for(host, None, 'search_status'):
            item(str(report.status), self.get_fullname())
        if keep_result:
            return
        hit = report.hit
        result = (
            {'type': str(hit.kind), 'title': hit.title, 'album': hit.album, 'path': [step.text for step in hit.path]}
            if hit and report.status is SearchStatus.OK
            else {}
        )
        for item in self._items_for(host, None, 'search_result'):
            item(result, self.get_fullname())

    #
    # initialization functions
    #

    def _initialize(self):
        """
        Default initialization function

        Calls _update_features and _update_state for all hosts with registered items
        """
        self.logger.info('YamahaYXC now initializing current state')
        # available_devices is pure plugin bookkeeping (configured hosts),
        # not device state - seed it immediately, independent of any
        # network round trip, instead of waiting for the first link action
        # or push notification to populate it. Still needed even though
        # _update_state() below now pushes real items too: if a host is
        # unreachable at startup, _update_link_state() bails out before
        # ever reaching its own _update_link_hosts_item() call, so a
        # host's available_devices would otherwise stay empty until that
        # host comes back and something else triggers a refresh.
        self._update_all_link_hosts_items()
        for yamaha_host in sorted(self._hosts()):
            self.logger.info('Initializing items for host: {}'.format(self._host_label(yamaha_host)))
            self._resync_host(yamaha_host)
            initial = SearchStatus.IDLE if self._media_server_setting else SearchStatus.DISABLED
            self._push_search(yamaha_host, SearchReport(initial, None))

    def _resync_host(self, host, require_features=False):
        """
        re-read capabilities and state of host and refresh its items

        Capabilities come first, same order as at startup: _update_state()
        doesn't touch capability lists (input_sources etc.) at all. Failures
        are logged instead of raised, so one misbehaving device can't keep
        the remaining hosts from being initialized. With require_features
        the state is only refreshed if the capabilities are known after
        the fetch, so a host that still doesn't answer costs a single request.
        """
        try:
            self._update_features(host)
            if require_features and host not in self._yamaha_features:
                return
            self._update_state(host)
            self._update_debug_items(host)
        except Exception:
            self.logger.exception('refreshing host {} failed'.format(self._host_label(host)))

    def poll_device(self):
        """
        periodic reachability probe, scheduled in run() via scheduler_add(cycle=self._cycle)

        Runs unconditionally every cycle regardless of recent push traffic -
        see run()'s docstring for why push activity alone can't be trusted
        as a liveness signal. Only polls hosts that actually have a
        'reachable' item registered (no point probing a host nobody asked
        to monitor), and only fetches getStatus for a single zone - a
        minimal probe, not a full refresh. The returned state is discarded;
        _submit_payload() already recorded reachability as a side effect of
        the attempt (see _note_reachable()/_note_unreachable()), and a full
        item resync only happens on an actual down->up recovery transition
        (_note_reachable()), not on every routine successful poll - pushing
        every zone/global item on every cycle would make enforce_updates
        items (power, volume, ...) refire every cycle even when nothing on
        the device changed.

        A host whose capabilities are still unknown (its getFeatures at
        startup failed or was rejected) is resynced here as soon as it
        answers usably, unless it is flagged unreachable: that recovery
        resyncs it anyway.
        """
        if not self.alive:
            return
        for yamaha_host in sorted(self._hosts()):
            self._probe_host(yamaha_host)
            if yamaha_host not in self._yamaha_features and self._yamaha_reachable.get(yamaha_host) is not False:
                self._resync_host(yamaha_host, require_features=True)

    def _probe_host(self, yamaha_host):
        """request main zone's (else any zone's) getStatus from host if it has a 'reachable' item, see poll_device()"""
        if not self._items_for(yamaha_host, None, 'reachable'):
            return
        zones = self._zones(yamaha_host)
        zone = 'main' if 'main' in zones else next(iter(zones), None)
        if zone is None:
            self.logger.debug(
                f'poll_device: no zone configured for {self._host_label(yamaha_host)}, cannot probe reachability'
            )
            return
        self._submit_payload(yamaha_host, self._build_cmd_get_state(zone))

    def _configured_host(self, item):
        """
        get the host name/IP configured for submitted item

        Item.find_attribute() (SmartHomeNG core, lib/item/_internal/
        _pathresolution.py) walks up the item tree to the nearest item
        (self or an ancestor) carrying yamahayxc_host - needed because cmd
        items aren't necessarily direct children of the item carrying
        yamahayxc_host/yamahayxc_zone; capability sub-items (e.g.
        volume_min/volume_max/volume_percent nested under volume) sit one
        level further down. Its silent ''-on-not-found default is turned
        back into a loud failure here - socket.gethostbyname('') can silently
        resolve to the local machine on some resolvers rather than erroring,
        which would be a far more confusing failure than a clear KeyError
        pointing at the offending item.
        """
        configured_name = item.find_attribute('yamahayxc_host')
        if not configured_name:
            raise KeyError('yamahayxc_host not found in any ancestor of {}'.format(item.property.path))
        return configured_name

    def _register_host_label(self, resolved_ip, configured_name):
        """
        remember a host's originally configured name against its resolved
        IP (see _host_label()/_yamaha_host_labels), and push the changed
        link_hosts list - the counterpart to _forget_unused_hosts()

        The live push is gated on self.alive: during the initial item tree
        load (parse_item() for the whole config, before run()/_initialize()),
        self.alive is still False, so this stays silent and _initialize()'s
        own seed pass does one clean push once loading is done - it would
        otherwise fire once per newly-discovered host while still mid-load,
        pushing a different partial host list to already-parsed items each
        time. Once alive, a host added or renamed via a live item edit/create
        (see lib/item/items.py's edit_item()/create_item()) pushes the update
        immediately instead of waiting for the next network round trip.
        """
        if self._yamaha_host_labels.get(resolved_ip) == configured_name:
            return
        self._yamaha_host_labels[resolved_ip] = configured_name
        if self.alive:
            self._update_all_link_hosts_items()

    def _host_label(self, host):
        """
        return a log-friendly label for a resolved host IP

        includes the originally configured hostname if one is known and
        differs from the IP (e.g. 'rx-av (192.168.2.130)') - a user who
        configured yamahayxc_host as a hostname may not recognize the bare
        IP in a log message. Falls back to just the IP if no name is known
        (e.g. before this host's first item has been parsed) or if the
        configured value already was the IP.
        """
        name = self._yamaha_host_labels.get(host)
        if name and name != host:
            return '{} ({})'.format(name, host)
        return host

    def _lookup_zone(self, item, required=True):
        """
        get zone config for item

        see _configured_host() for why Item.find_attribute() is used. Only
        zone-scoped cmds need a zone; for every other cmd a missing zone falls
        back to plugin.yaml's default for yamahayxc_zone ('main') instead of
        failing, so such items work outside of a zone node.
        """
        yamaha_zone = item.find_attribute('yamahayxc_zone')
        if not yamaha_zone:
            if required:
                raise KeyError('yamahayxc_zone not found in any ancestor of {}'.format(item.property.path))
            return 'main'
        return yamaha_zone

    def _update_features(self, host):
        """
        query getFeatures for host and store per-zone and tuner capabilities

        parses zone().func_list (valid commands), zone().input_list/
        sound_program_list/tone_control_mode_list/equalizer_mode_list/
        link_control_list/link_audio_delay_list/link_audio_quality_list
        (valid values for each of those writable cmds - see
        self._yamaha_list_cmds/_update_list_items()) and zone().range_step
        (min/max/step for the ranged parameters this plugin writes: volume,
        tone_control - covers both bass and treble, equalizer - covers
        low/mid/high, balance) into self._yamaha_features[host][zone], and
        tuner.func_list (valid bands), tuner.range_step ('am'/'fm'
        min/max/step) and tuner.preset.type into
        self._yamaha_tuner_features[host].
        An answer is only taken over if it is a successful one that lists
        zones. Anything else (no answer, a rejection like response_code 5
        while the device is busy, an empty body) leaves the capabilities
        stored so far untouched, or unset if there are none yet - then
        validation is skipped (fails open) rather than blocking all
        commands for that host.
        """
        data = self._submit_payload(host, self._build_cmd_get_features())
        if not isinstance(data, dict) or data.get('response_code') != 0 or not data.get('zone'):
            self.logger.info(
                'Could not retrieve features for host {}, keeping previous capabilities'.format(self._host_label(host))
            )
            return

        self._yamaha_features_raw[host] = data
        self._update_device_info(host)
        self._update_name_texts(host)

        zones = {}
        for zone in data.get('zone', []):
            zone_id = zone.get('id')
            if zone_id is None:
                continue
            ranges = {}
            for range_step in zone.get('range_step', []):
                range_id = range_step.get('id')
                if range_id in ('volume', 'tone_control', 'equalizer', 'balance'):
                    ranges[range_id + '_range'] = (range_step.get('min'), range_step.get('max'), range_step.get('step'))
            zones[zone_id] = {
                'func_list': set(zone.get('func_list', [])),
                'input_list': set(zone.get('input_list', [])),
                'sound_program_list': set(zone.get('sound_program_list', [])),
                'tone_control_mode_list': set(zone.get('tone_control_mode_list', [])),
                'equalizer_mode_list': set(zone.get('equalizer_mode_list', [])),
                'link_control_list': set(zone.get('link_control_list', [])),
                'link_audio_delay_list': set(zone.get('link_audio_delay_list', [])),
                'link_audio_quality_list': set(zone.get('link_audio_quality_list', [])),
                'volume_range': ranges.get('volume_range'),
                'tone_control_range': ranges.get('tone_control_range'),
                'equalizer_range': ranges.get('equalizer_range'),
                'balance_range': ranges.get('balance_range'),
            }
        self._yamaha_features[host] = zones
        self._update_range_items(host, zones)
        self._update_list_items(host, zones)
        self._update_zone_flags(host, zones)

        tuner = data.get('tuner')
        if tuner:
            am_range = fm_range = None
            for range_step in tuner.get('range_step', []):
                if range_step.get('id') == 'am':
                    am_range = (range_step.get('min'), range_step.get('max'), range_step.get('step'))
                elif range_step.get('id') == 'fm':
                    fm_range = (range_step.get('min'), range_step.get('max'), range_step.get('step'))
            self._yamaha_tuner_features[host] = {
                'func_list': set(tuner.get('func_list', [])),
                'am_range': am_range,
                'fm_range': fm_range,
                'preset_type': tuner.get('preset', {}).get('type'),
                'preset_count': tuner.get('preset', {}).get('num'),
            }
        else:
            self._yamaha_tuner_features.pop(host, None)
        self._update_tuner_band_values_item(host)
        self._update_tuner_preset_max_item(host)
        self._update_tuner_auto_preset_available_item(host)

    def _update_name_texts(self, host):
        """store the input names set on host (getNameText) if the answer is a successful one"""
        data = self._submit_payload(host, self._build_cmd_get_name_text())
        if isinstance(data, dict) and data.get('response_code') == 0:
            self._yamaha_name_texts[host] = {
                entry['id']: str(entry.get('text', '')).strip() for entry in data.get('input_list', []) if 'id' in entry
            }

    def _update_device_info(self, host):
        """store host's getDeviceInfo answer if it is a successful one"""
        info = self._submit_payload(host, self._build_cmd_get_device_info())
        if isinstance(info, dict) and info.get('response_code') == 0:
            self._yamaha_device_info[host] = info

    def _update_range_items(self, host, zones):
        """
        push discovered min/max/step values to registered capability items

        Called once per _update_features() run (capabilities don't change at
        runtime). Silently skips items whose range is unknown/unsupported
        for that host/zone (fails open, same convention as the rest of the
        getFeatures handling) instead of pushing a placeholder value.
        """
        for zone_id in self._zones(host):
            zone_items = self._cmd_items('zone', host, zone_id)
            features = zones.get(zone_id)
            for yamaha_cmd, items in zone_items.items():
                if yamaha_cmd not in self._yamaha_range_cmds:
                    continue
                range_key, idx = self._yamaha_range_cmds[yamaha_cmd]
                range_tuple = features.get(range_key) if features else None
                if range_tuple is None or range_tuple[idx] is None:
                    continue
                for item in items:
                    item(range_tuple[idx], self.get_fullname())

    def _update_list_items(self, host, zones):
        """
        push discovered list-valued capabilities (e.g. input_sources) to
        registered capability items

        Same convention as _update_range_items(): called once per
        _update_features() run, skips items whose feature list is unknown
        for that host/zone rather than pushing an empty placeholder.
        """
        for zone_id in self._zones(host):
            zone_items = self._cmd_items('zone', host, zone_id)
            features = zones.get(zone_id)
            for yamaha_cmd, items in zone_items.items():
                if yamaha_cmd not in self._yamaha_list_cmds:
                    continue
                feature_key = self._yamaha_list_cmds[yamaha_cmd]
                feature_list = features.get(feature_key) if features else None
                if feature_list is None:
                    continue
                for item in items:
                    if yamaha_cmd in ('input_sources', 'input_names'):
                        choices = self._input_choices(
                            item, feature_list, host, zone_id, log=yamaha_cmd == 'input_sources'
                        )
                        value = [choice[1 if yamaha_cmd == 'input_names' else 0] for choice in choices]
                    else:
                        value = sorted(feature_list)
                    item(value, self.get_fullname())

    @staticmethod
    def _inherited_attribute(item, attr):
        """
        return attr from item or its nearest ancestor that has it, '' if none does

        Walks up by hand and stops at the item tree's root, which has no conf: Item.find_attribute()
        can run past the top of the tree for an attribute that no ancestor carries.
        """
        current = item
        while hasattr(current, 'conf'):
            if attr in current.conf:
                return current.conf[attr]
            current = current.return_parent()
        return ''

    @staticmethod
    def _parse_input_selection(configured):
        """
        return {input id: configured name ('' if none)} from a yamahayxc_inputs value

        The value is a list (or comma separated string) whose entries are an id, 'id=name' or a
        single-key mapping {id: name}; item yaml can not hold a mapping as an attribute value, it
        would become a child item. A dict is taken as {id: name} as well.
        """
        if isinstance(configured, dict):
            pairs = list(configured.items())
        else:
            entries = configured.split(',') if isinstance(configured, str) else list(configured or [])
            pairs = []
            for entry in entries:
                if isinstance(entry, dict):
                    pairs.extend(entry.items())
                else:
                    input_id, _, name = str(entry).partition('=')
                    pairs.append((input_id, name))
        selection = {str(input_id).strip().lower(): str(name or '').strip() for input_id, name in pairs}
        selection.pop('', None)
        return selection

    def _input_choices(self, item, available, host, zone_id, log=False):
        """
        return the (input id, display name) pairs item should offer, sorted by id

        The inputs are the zone's available ones, narrowed to the item's yamahayxc_inputs (inherited
        from the nearest ancestor that has it), see _parse_input_selection(); all available inputs if
        that names none of them. Names the device does not offer
        are logged if log is set. A display name is the configured one, else the name set on the
        device, else the capitalized id; commas are replaced because smartVISU splits its labels there.
        """
        configured = self._inherited_attribute(item, 'yamahayxc_inputs')
        overrides = self._parse_input_selection(configured)
        unknown = sorted(set(overrides) - set(available))
        if unknown and log:
            self.logger.info(
                'yamahayxc_inputs of {}: {} not offered by {}/{}, ignored'.format(
                    item.property.path, ', '.join(unknown), self._host_label(host), zone_id
                )
            )
        shown = sorted(set(overrides) & set(available)) or sorted(available)
        device_names = self._yamaha_name_texts.get(host, {})
        return [
            (
                input_id,
                ' '.join(
                    (overrides.get(input_id, '').strip() or device_names.get(input_id) or input_id.capitalize())
                    .replace(',', ' ')
                    .split()
                ),
            )
            for input_id in shown
        ]

    def _update_tuner_band_values_item(self, host):
        """
        push discovered valid tuner bands to the registered 'tuner_band_values' item

        Called once per _update_features() run, same convention as
        _update_list_items(). NOT tuner.func_list verbatim - that field also
        reports 'rds' (RDS decoding available while tuned to fm) alongside
        the actual selectable bands, but setBand only accepts am/fm/dab per
        spec - so this filters func_list down to that settable subset.
        Silently skips (leaves the item at its last value) if tuner
        capabilities are unknown for this host.
        """
        features = self._yamaha_tuner_features.get(host)
        if features is None:
            return
        bands = sorted(features['func_list'] & {'am', 'fm', 'dab'})
        for item in self._items_for(host, None, 'tuner_band_values'):
            item(bands, self.get_fullname())

    def _update_tuner_auto_preset_available_item(self, host):
        """
        push whether the tuner can run an FM auto preset to the registered 'tuner_auto_preset_available' item

        Called once per _update_features() run. Skips (leaves the item at its
        last value) if the tuner capabilities are unknown for this host.
        """
        features = self._yamaha_tuner_features.get(host)
        if features is None:
            return
        for item in self._items_for(host, None, 'tuner_auto_preset_available'):
            item('fm_auto_preset' in features['func_list'], self.get_fullname())

    def _update_tuner_preset_max_item(self, host):
        """
        push the device's tuner preset count to the registered 'tuner_preset_max' item

        Called once per _update_features() run. Skips (leaves the item at its
        last value) if the tuner or its preset count is unknown for this host.
        """
        features = self._yamaha_tuner_features.get(host)
        count = features.get('preset_count') if features else None
        if count is None:
            return
        for item in self._items_for(host, None, 'tuner_preset_max'):
            item(count, self.get_fullname())

    def _update_zone_flags(self, host, zones):
        """
        push 'zone_present'/'dsp_available' to registered capability items

        Same convention as _update_range_items()/_update_list_items():
        called once per _update_features() run, only touches zones with at
        least one registered item. Unlike those two, both indicators
        always get a value (default False) rather than being skipped when
        the zone is unknown - "unknown" and "genuinely absent" collapse to
        the same False here, since these are presence signals, not
        capability data that's meaningless without a real value.

        'zone_present': True iff zone_id is a key in zones, i.e. *this*
        getFeatures call actually reported it - correctly False for a zone
        the user configured items for but that doesn't exist on the
        device, not just "zone has no registered items" (which wouldn't
        even reach this loop).

        'dsp_available': True iff the zone's func_list intersects
        _DSP_FUNC_NAMES, or its sound_program_list is non-empty -
        sound_program's own availability signal is a non-empty list (see
        _zone_list_allowed()/_yamaha_cmd_specs['sound_program']), not a
        func_list entry, so both are checked.
        """
        for zone_id in self._zones(host):
            zone_items = self._cmd_items('zone', host, zone_id)
            features = zones.get(zone_id)
            present = features is not None
            dsp_available = bool(
                features and (features['func_list'] & _DSP_FUNC_NAMES or features['sound_program_list'])
            )

            for item in zone_items.get('zone_present', []):
                item(present, self.get_fullname())
            for item in zone_items.get('dsp_available', []):
                item(dsp_available, self.get_fullname())

    def _jsonify(self, obj):
        """
        recursively convert sets/tuples to lists so a value is safe to push
        into a dict-typed debug item (sets aren't JSON-serializable, and
        show up oddly in the admin UI's dict view)

        Item objects are handled by callers directly (converted to their
        path string), not here.
        """
        if isinstance(obj, dict):
            return {key: self._jsonify(value) for key, value in obj.items()}
        if isinstance(obj, set):
            return [self._jsonify(value) for value in sorted(obj, key=str)]
        if isinstance(obj, (tuple, list)):
            return [self._jsonify(value) for value in obj]
        return obj

    def _update_debug_items(self, host):
        """
        push snapshots of this plugin's own internal bookkeeping dicts to
        registered debug items (struct yamahayxc.debug) - diagnostic only,
        no part of the YXC protocol.

        debug_features/debug_dev_zone are per-zone; debug_tuner_features/
        debug_dev_global/debug_dev_tuner/debug_dev_link are per-host
        (global). Registered items (not the cmd_dict values themselves,
        which are Item objects) are converted to their item path string, so
        the pushed value stays JSON/dict-friendly.
        """
        for zone in self._zones(host):
            zone_items = self._cmd_items('zone', host, zone)
            features_items = zone_items.get('debug_features')
            if features_items:
                value = self._jsonify(self._yamaha_features.get(host, {}).get(zone, {}))
                for item in features_items:
                    item(value, self.get_fullname())

            dev_zone_items = zone_items.get('debug_dev_zone')
            if dev_zone_items:
                value = {cmd: [it.property.path for it in items] for cmd, items in zone_items.items()}
                for item in dev_zone_items:
                    item(value, self.get_fullname())

        global_items = self._cmd_items('global', host)

        tuner_features_items = global_items.get('debug_tuner_features')
        if tuner_features_items:
            value = self._jsonify(self._yamaha_tuner_features.get(host, {}))
            for item in tuner_features_items:
                item(value, self.get_fullname())

        dev_global_items = global_items.get('debug_dev_global')
        if dev_global_items:
            value = {cmd: [it.property.path for it in items] for cmd, items in global_items.items()}
            for item in dev_global_items:
                item(value, self.get_fullname())

        dev_tuner_items = global_items.get('debug_dev_tuner')
        if dev_tuner_items:
            tuner_items = self._cmd_items('tuner', host)
            value = {cmd: [it.property.path for it in items] for cmd, items in tuner_items.items()}
            for item in dev_tuner_items:
                item(value, self.get_fullname())

        dev_link_items = global_items.get('debug_dev_link')
        if dev_link_items:
            link_items = self._cmd_items('link', host)
            value = {cmd: [it.property.path for it in items] for cmd, items in link_items.items()}
            for item in dev_link_items:
                item(value, self.get_fullname())

    def _get_zone_features(self, host, zone):
        """
        return discovered feature dict for host/zone, or None if unknown

        None means either getFeatures hasn't been called yet / failed, or the
        configured zone isn't reported by the device. Callers must treat None
        as "skip validation", not as "zone invalid".
        """
        return self._yamaha_features.get(host, {}).get(zone)

    def _zone_func_allowed(self, host, zone, func):
        """
        return whether func is listed in the zone's discovered func_list

        fails open (returns True) if capabilities are unknown for host/zone
        """
        features = self._get_zone_features(host, zone)
        if features is None:
            return True
        return func in features['func_list']

    def _zone_list_allowed(self, host, zone, list_key, value):
        """
        return whether value is listed in the zone's discovered list_key (e.g.
        'input_list', 'sound_program_list')

        fails open (returns True) if capabilities are unknown for host/zone
        """
        features = self._get_zone_features(host, zone)
        if features is None:
            return True
        return value in features[list_key]

    def _zone_input_allowed(self, host, zone, value):
        """return whether value is listed in the zone's discovered input_list"""
        return self._zone_list_allowed(host, zone, 'input_list', value)

    def _zone_sound_program_allowed(self, host, zone, value):
        """return whether value is listed in the zone's discovered sound_program_list"""
        return self._zone_list_allowed(host, zone, 'sound_program_list', value)

    def _zone_cmd_value(self, host, zone, cmd):
        """
        return the current value of the first item registered for
        host/zone/cmd (e.g. main zone's 'input'), or None if nothing is
        registered

        Used by the browse_* handlers: getListInfo needs an 'input' value,
        but browsing has no zone context of its own (device-global, single
        shared cursor - see _yamaha_cmds' browse_* comment), so main zone's
        current input is read this way instead.
        """
        items = self._items_for(host, zone, cmd)
        return items[0]() if items else None

    def _clamp_zone_range(self, host, zone, range_key, value):
        """
        clamp value to the zone's discovered min/max for range_key (e.g.
        'volume_range', 'tone_control_range', 'equalizer_range',
        'balance_range'), snapped to step

        returns value unchanged if capabilities/range are unknown for host/zone
        """
        features = self._get_zone_features(host, zone)
        if features is None or features[range_key] is None:
            return value
        range_min, range_max, range_step = features[range_key]
        if range_min is None or range_max is None:
            return value
        clamped = max(range_min, min(range_max, value))
        if range_step:
            clamped = range_min + round((clamped - range_min) / range_step) * range_step
        return clamped

    def _native_to_percent(self, host, zone, value):
        """
        convert a native volume value to 0..100, using the zone's
        discovered volume_range

        returns None if the range is unknown or degenerate (min == max) -
        callers must treat None as "can't scale yet", not as 0%
        """
        features = self._get_zone_features(host, zone)
        if features is None or features.get('volume_range') is None:
            return None
        range_min, range_max, _ = features['volume_range']
        if range_min is None or range_max is None or range_max == range_min:
            return None
        return round((value - range_min) / (range_max - range_min) * 100)

    def _percent_to_native_volume(self, host, zone, percent):
        """
        convert a 0..100 percent value to the zone's native volume range,
        clamped/step-snapped via _clamp_zone_range()

        returns None if the range is unknown - percent has nothing to scale
        against yet (e.g. getFeatures hasn't completed for this host)
        """
        features = self._get_zone_features(host, zone)
        if features is None or features.get('volume_range') is None:
            return None
        range_min, range_max, _ = features['volume_range']
        if range_min is None or range_max is None:
            return None
        native = range_min + (percent / 100) * (range_max - range_min)
        return self._clamp_zone_range(host, zone, 'volume_range', native)

    def _push_volume_percent(self, host, zone, native_value, zone_items):
        """
        derive and push the zone's volume_percent item (if configured) from
        a freshly-read native volume value

        Shared by _update_zone_state()'s getStatus polling loop and
        _data_received()'s push-notification handler, so both read paths
        keep volume_percent in sync with 'volume' the same way instead of
        duplicating the conversion.
        """
        percent_items = zone_items.get('volume_percent')
        if not percent_items:
            return
        percent = self._native_to_percent(host, zone, native_value)
        if percent is not None:
            for item in percent_items:
                item(percent, self.get_fullname())

    def _tuner_func_allowed(self, host, func):
        """
        return whether func (e.g. 'am'/'fm') is listed in the tuner's discovered func_list

        fails open (returns True) if capabilities/tuner are unknown for host
        """
        features = self._yamaha_tuner_features.get(host)
        if features is None:
            return True
        return func in features['func_list']

    def _tuner_preset_band(self, host, band):
        """
        return the band value to use for tuner preset ops (recallPreset/clearPreset)

        per spec, this must be 'common' if the device's preset type is common
        across bands, otherwise the actual band. Falls back to band unchanged
        if capabilities/tuner are unknown for host.
        """
        features = self._yamaha_tuner_features.get(host)
        if features is None:
            return band
        return 'common' if features.get('preset_type') == 'common' else band

    def _clamp_tuner_freq(self, host, band, value):
        """
        clamp value to the tuner's discovered am/fm min/max, snapped to step

        returns value unchanged if capabilities/range are unknown for host/band
        """
        features = self._yamaha_tuner_features.get(host)
        if features is None:
            return value
        band_range = features.get('{}_range'.format(band))
        if not band_range:
            return value
        freq_min, freq_max, freq_step = band_range
        if freq_min is None or freq_max is None:
            return value
        clamped = max(freq_min, min(freq_max, value))
        if freq_step:
            clamped = freq_min + round((clamped - freq_min) / freq_step) * freq_step
        return clamped

    def _push_tuner_freq_range(self, host, band):
        """
        push the given band's min/max/step to the registered tuner_freq_min/
        max/step items

        Unlike zone ranges (pushed once from _update_features(), static per
        host/zone), the tuner frequency range depends on which band is
        currently tuned (am and fm have different ranges) - called from
        _update_tuner_state() every time the current band becomes known
        (regular poll or post-write refresh), not just at capability
        discovery time. Silently skips if capabilities/range are unknown for
        this host/band (fails open, same convention as _clamp_tuner_freq()).
        """
        features = self._yamaha_tuner_features.get(host)
        band_range = features.get('{}_range'.format(band)) if features else None
        if not band_range:
            return
        tuner_items = self._cmd_items('tuner', host)
        for yamaha_cmd, idx in (('tuner_freq_min', 0), ('tuner_freq_max', 1), ('tuner_freq_step', 2)):
            if band_range[idx] is None:
                continue
            for item in tuner_items.get(yamaha_cmd, []):
                item(band_range[idx], self.get_fullname())

    #
    # process not individually accessible items
    #

    def _update_state(self, yamaha_host, update_items=True):
        """
        refresh full state for yamaha_host

        polls getStatus for every zone configured on this host, getPlayInfo
        (netusb, shared across zones) and the alarm clock settings. Each zone
        must be polled and updated independently, so multiple zones on the
        same host (e.g. main + zone2 on one receiver) don't clobber each
        other.
        """
        for zone in self._zones(yamaha_host):
            self._update_zone_state(yamaha_host, zone, update_items)

        if self._cmd_items('global', yamaha_host):
            self._update_global_state(yamaha_host, update_items)

        if self._cmd_items('tuner', yamaha_host):
            self._update_tuner_state(yamaha_host, update_items)

        if self._cmd_items('link', yamaha_host):
            self._update_link_state(yamaha_host, update_items)

        self._update_alarm_state(yamaha_host, update_items)

    def _update_zone_state(self, yamaha_host, zone, update_items=True):
        """
        retrieve status for a single zone via getStatus and update its items

        Return None prematurely if no network response was received
        Silently ignores invalid (None) values for commands
        """
        state = self._submit_payload(yamaha_host, self._build_cmd_get_state(zone))
        if state is None:
            return None

        if update_items:
            zone_items = self._cmd_items('zone', yamaha_host, zone)
            for yamaha_cmd, items in zone_items.items():
                if yamaha_cmd not in self._yamaha_ignore_cmds_upd:
                    value = self._get_value_from_response(state, yamaha_cmd, yamaha_host)
                    if value is not None:
                        for item in items:
                            item(value, self.get_fullname())
                        if yamaha_cmd == 'volume':
                            self._push_volume_percent(yamaha_host, zone, value, zone_items)

        return state

    def _update_global_state(self, yamaha_host, update_items=True):
        """
        retrieve netusb playback status via getPlayInfo and update host-global items

        netusb is a single shared source per device, not scoped to a zone
        Return None prematurely if no network response was received
        Silently ignores invalid (None) values for commands
        """
        state = self._submit_payload(yamaha_host, self._build_cmd_get_play_state())
        if state is None:
            return None

        if update_items:
            global_items = self._cmd_items('global', yamaha_host)
            for yamaha_cmd in self._total_time_first(global_items):
                if yamaha_cmd not in self._yamaha_ignore_cmds_upd:
                    value = self._get_value_from_response(state, yamaha_cmd, yamaha_host)
                    if value is not None:
                        for item in global_items[yamaha_cmd]:
                            item(value, self.get_fullname())

        return state

    @staticmethod
    def _total_time_first(cmds):
        """return cmds as a list with total_time first - play_time is converted relative to it"""
        return sorted(cmds, key=lambda cmd: cmd != 'total_time')

    def _update_browse_state(self, yamaha_host, index=0, update_items=True):
        """
        retrieve the netusb content list at index (an offset into the
        device's current, shared navigation position - see _yamaha_cmds'
        browse_* comment) via getListInfo, and push it to registered
        browse.* items.

        Called directly by _handle_browse_page(), and by update_item()'s
        refresh dispatch for browse_select/browse_play/browse_return
        (always with index=0 - re-fetching from the top of whatever layer
        the cursor just moved to/from, matching the spec's own worked
        example, which always re-fetches after a select/play/return rather
        than trying to preserve a prior page position that may no longer
        even exist at the new layer).

        getListInfo is spec-documented as blocking the device for up to
        30s, with no other command accepted meanwhile - uses a dedicated,
        much longer timeout than the plugin's normal default, and sets
        browse.busy for the duration so a Visu can show a spinner / hold
        off other controls.

        Uses main zone's current 'input' (see _zone_cmd_value()) - browsing
        has no zone context of its own (device-global, single shared
        cursor), main is used throughout for now (v1 scope).

        Return None prematurely if no network response was received, or if
        main zone's current input is unknown (nothing to browse yet).
        """
        global_items = self._cmd_items('global', yamaha_host)
        busy_items = global_items.get('browse_busy', [])
        for item in busy_items:
            item(True, self.get_fullname())

        input_value = self._zone_cmd_value(yamaha_host, 'main', 'input')
        if not input_value:
            self.logger.warning(f'browse: no known input for {self._host_label(yamaha_host)} main zone, cannot browse')
            for item in busy_items:
                item(False, self.get_fullname())
            return None

        browse_payload = self._build_cmd_browse_list(input_value, index)
        self.logger.dbgmed(
            'command sent: browse_page -> {} (index {}, input {})'.format(browse_payload, index, input_value)
        )
        state = self._submit_payload(yamaha_host, browse_payload, timeout=self._yamaha_browse_http_timeout)

        for item in busy_items:
            item(False, self.get_fullname())

        if state is None:
            return None

        if update_items:
            field_map = {
                'browse_list': 'list_info',
                'browse_menu_name': 'menu_name',
                'browse_menu_layer': 'menu_layer',
                'browse_max_line': 'max_line',
                'browse_index': 'index',
                'browse_playing_index': 'playing_index',
            }
            for yamaha_cmd, state_key in field_map.items():
                items = global_items.get(yamaha_cmd)
                if items and state_key in state:
                    for item in items:
                        item(state[state_key], self.get_fullname())

        return state

    def _update_queue_state(self, yamaha_host, update_items=True):
        """
        retrieve the netusb play queue via getPlayQueue and push it to
        registered queue.* items.

        NOT part of the official YXC spec at all - unlike browse
        (getListInfo/setListControl, at least referenced by name), the play
        queue endpoints don't appear in the spec text under any name;
        getStatus's 'play_queue' object and getPlayInfo's 'play_queue_type'
        field are the only hints it exists, both marked "Reserved".
        Reverse-engineered from a packet capture of the real MusicCast iOS
        app, see user_doc.rst.

        Unlike getListInfo (browse, fixed 8-per-page), a single call with
        index=0 and no size parameter returned every entry of a 21-track
        queue at once in the observed capture - no pagination is
        implemented here since the real app didn't appear to use any either;
        unconfirmed behavior for much longer queues.

        Return None prematurely if no network response was received.
        """
        global_items = self._cmd_items('global', yamaha_host)
        state = self._submit_payload(yamaha_host, self._build_cmd_get_queue())
        if state is None:
            return None

        if update_items:
            field_map = {
                'queue_list': 'track_info',
                'queue_max_line': 'max_line',
                'queue_playing_index': 'playing_index',
            }
            for yamaha_cmd, state_key in field_map.items():
                items = global_items.get(yamaha_cmd)
                if items and state_key in state:
                    for item in items:
                        item(state[state_key], self.get_fullname())

        return state

    def _update_playlist_names(self, yamaha_host, update_items=True):
        """
        retrieve the names of the device's (up to 5) named MusicCast
        playlists via getMcPlaylistName and push to browse.playlist_names.

        NOT part of the official YXC spec (like queue.*, doesn't even
        appear as "Reserved") - reverse-engineered from a packet capture of
        the real MusicCast iOS app; name_list[0] is bank 1.

        Not polled on its own schedule (playlist names rarely change) -
        refreshed after browse.playlist_rename, and via the existing
        update_netusb refresh trigger (see update_item()).

        Return None prematurely if no network response was received.
        """
        global_items = self._cmd_items('global', yamaha_host)
        state = self._submit_payload(yamaha_host, 'v1/netusb/getMcPlaylistName')
        if state is None:
            return None

        if update_items:
            items = global_items.get('browse_playlist_names')
            if items and 'name_list' in state:
                for item in items:
                    item(state['name_list'], self.get_fullname())

        return state

    def _update_tuner_state(self, yamaha_host, update_items=True):
        """
        retrieve tuner status via getPlayInfo and update tuner items

        tuner is a single shared resource per device, like netusb, but its
        response is nested per band ('am'/'fm'/'dab', see _extract_tuner_value)
        instead of a flat cmd: value dict, so it can't reuse
        _get_value_from_response(). Also remembers the current band in
        self._yamaha_tuner_band, needed to build write URLs for tuner_freq/
        tuner_seek/tuner_preset* items.
        Return None prematurely if no network response was received
        """
        state = self._submit_payload(yamaha_host, self._build_cmd_get_tuner_state())
        if state is None:
            return None

        band = state.get('band')
        if band:
            self._yamaha_tuner_band[yamaha_host] = band
            self._push_tuner_freq_range(yamaha_host, band)
        if band == 'dab':
            self._observe_dab(yamaha_host, state.get('dab', {}))

        if update_items:
            tuner_items = self._cmd_items('tuner', yamaha_host)
            for yamaha_cmd, items in tuner_items.items():
                value = self._extract_tuner_value(state, yamaha_cmd)
                if value is not None:
                    for item in items:
                        item(value, self.get_fullname())
            if band in ('am', 'fm', 'dab') and self._stations_band.get(yamaha_host) != band:
                self._update_tuner_stations(yamaha_host)

        return state

    def _extract_tuner_value(self, state, cmd):
        """
        extract a tuner item's value from a getPlayInfo response

        tuner_freq/tuner_tuned only exist for am/fm (the dab block's own 'freq'
        is a channel frequency that setFreq cannot take); tuner_station is the
        RDS program service on fm, the service label on dab. The dab-only
        tuner_ensemble/tuner_dls/tuner_dab_status read as '' and the scan
        progress/station count as 0 on any other band. tuner_preset
        reads the active band's current preset number (0: none).

        returns None for write-only cmds (preset store/clear/switch, seek) -
        they have nothing to read back, same convention as
        _yamaha_ignore_cmds_upd for the flat-dict cmds. Also returns None
        (by falling through) for tuner_band_values/tuner_freq_min/max/step -
        those are getFeatures-derived, not part of a getPlayInfo response,
        and are pushed separately by _update_tuner_band_values_item()/
        _push_tuner_freq_range() instead.
        """
        band = state.get('band')
        band_data = state.get(band, {}) if band in ('am', 'fm', 'dab') else {}
        dab_data = band_data if band == 'dab' else {}
        if cmd == 'tuner_band':
            return band
        elif cmd == 'tuner_preset':
            return band_data.get('preset')
        elif cmd == 'tuner_freq':
            return None if band == 'dab' else band_data.get('freq')
        elif cmd == 'tuner_tuned':
            return None if band == 'dab' else band_data.get('tuned')
        elif cmd == 'tuner_station':
            if band == 'dab':
                return dab_data.get('service_label', '').strip()
            rds = state.get('rds')
            return rds.get('program_service', '') if rds else ''
        elif cmd == 'tuner_ensemble':
            return dab_data.get('ensemble_label', '').strip()
        elif cmd == 'tuner_dls':
            return dab_data.get('dls', '').strip()
        elif cmd == 'tuner_dab_status':
            return dab_data.get('status', '')
        elif cmd == 'tuner_auto_preset':
            return bool(state.get('auto_preset'))
        elif cmd == 'tuner_dab_scan':
            return dab_data.get('status') == 'initial_scan'
        elif cmd == 'tuner_dab_scan_progress':
            return dab_data.get('initial_scan_progress', 0)
        elif cmd == 'tuner_dab_station_count':
            return dab_data.get('total_station_num', 0)
        return None

    def _update_link_state(self, yamaha_host, update_items=True):
        """
        retrieve dist/Link status via getDistributionInfo and update link items

        response fields (group_id/group_name/server_zone/audio_dropout) are
        flat, so this reuses _get_value_from_response() like
        _update_zone_state()/_update_global_state(). 'role' is excluded from
        that generic loop (see _yamaha_ignore_cmds_upd) and pushed here with
        a group_id=0 => 'none' override instead of the raw device value -
        per the YXC Advanced spec, group_id is reset to all-zeros on
        disconnect but role has been observed lagging behind that on real
        hardware. link_linked/link_devices are fully derived, not raw
        response fields at all.
        Return None prematurely if no network response was received
        """
        state = self._submit_payload(yamaha_host, self._build_cmd_get_link_state())
        if state is None:
            return None

        if update_items:
            link_items = self._cmd_items('link', yamaha_host)
            for yamaha_cmd, items in link_items.items():
                if yamaha_cmd not in self._yamaha_ignore_cmds_upd:
                    value = self._get_value_from_response(state, yamaha_cmd, yamaha_host)
                    if value is not None:
                        for item in items:
                            item(value, self.get_fullname())

            linked = self._link_is_grouped(state.get('group_id'))

            linked_items = link_items.get('link_linked')
            if linked_items:
                for item in linked_items:
                    item(linked, self.get_fullname())

            role_items = link_items.get('link_role')
            if role_items:
                role_value = state.get('role', 'none') if linked else 'none'
                for item in role_items:
                    item(role_value, self.get_fullname())

            devices_items = link_items.get('link_devices')
            if devices_items:
                devices_value = self._extract_link_devices(state)
                for item in devices_items:
                    item(devices_value, self.get_fullname())

            self._update_link_hosts_item(yamaha_host)

        return state

    def _link_is_grouped(self, group_id):
        """
        return whether group_id represents a real (non-empty, non-zero)
        Link group

        Per the YXC Advanced spec, group_id is reset to all-zero hex
        ("000...") when a device cancels its Link role - a plain truthiness
        or non-empty check isn't enough, that all-zero string is truthy.
        """
        if not group_id:
            return False
        try:
            return int(group_id, 16) != 0
        except (TypeError, ValueError):
            return bool(group_id)

    def _extract_link_devices(self, state):
        """
        extract currently registered client IP addresses from a
        getDistributionInfo response

        Per spec, 'client_list' is an array of {ip_address, data_type}
        objects (not the flat IP-string array setServerInfo's own
        client_list parameter takes to write it - the read and write shapes
        differ), and is only populated when this host's role is 'server' -
        a client device's own getDistributionInfo won't list its
        groupmates, only the server tracks the roster.
        """
        client_list = state.get('client_list') or []
        return sorted({entry.get('ip_address') for entry in client_list if entry.get('ip_address')})

    def _update_link_hosts_item(self, host):
        """
        push the list of all hosts this plugin instance currently knows
        about (i.e. has at least one configured item for) to the
        link_hosts item, if registered for this host

        Purely a plugin-bookkeeping convenience (e.g. for a visu dropdown
        picking a client.join/server.add_device target) - not derived from
        any device response, so it can (and does, see _initialize()) get
        populated before any network round trip. Uses the originally
        configured name/IP (see _yamaha_host_labels), not internal
        resolved-IP-only bookkeeping.
        """
        items = self._items_for(host, None, 'link_hosts')
        if not items:
            return
        value = sorted(set(self._yamaha_host_labels.values()))
        for item in items:
            item(value, self.get_fullname())

    def _update_all_link_hosts_items(self):
        """push the current link_hosts list to every host that has a link_hosts item"""
        for host in self._hosts():
            self._update_link_hosts_item(host)

    #
    # dist/Link (multi-room grouping) orchestration
    #
    # UNVERIFIED against real multi-device hardware - see the module-level TODO
    # note at the top of this file. Each of these fires a fixed sequence of
    # calls per the YXC Advanced spec's application notes (section 9.1) and
    # does not wait for the device-side "linking/unlinking in progress"
    # (response codes 200/201) to complete; the next state poll or push
    # notification is relied on to reflect the eventual result.
    #

    def _link_join(self, item, yamaha_host, yamaha_zone):
        """
        orchestrate this host/zone joining (or creating) a Link group led by
        the host given in item's value

        Sequence (spec 9.1.2 "Making a Group" / 9.1.4 "Adding a client"):
          1. query the target master's current dist status
          2. if it's already a server, reuse its group_id/server_zone;
             otherwise generate a new group_id and default the new server's
             zone to 'main' (this call only carries the master's host, not a
             zone there - same class of limitation as recallPreset's hardcoded
             zone=main elsewhere in this plugin)
          3. setClientInfo on self (this host/zone)
          4. setServerInfo(type=add) on the master, adding self as a client
          5. startDistribution on the master
        Tracks the master in self._yamaha_link_master so link_leave can find
        it again later.
        """
        master_value = item()
        if not master_value:
            self.logger.warning('link_join needs a target host value, got {!r}'.format(master_value))
            return
        try:
            master_host = socket.gethostbyname(master_value)
        except Exception:
            self.logger.warning('link_join: could not resolve host {!r}'.format(master_value))
            return

        master_info = self._submit_payload(master_host, self._build_cmd_get_link_state())
        if master_info is None:
            self.logger.warning('link_join: master {} not reachable'.format(self._host_label(master_host)))
            return

        if master_info.get('role') == 'server':
            group_id = master_info.get('group_id')
            master_zone = master_info.get('server_zone', 'main')
        else:
            group_id = secrets.token_hex(16).upper()
            master_zone = 'main'

        self._submit_payload(yamaha_host, self._build_cmd_dist_set_client_info(group_id, [yamaha_zone]))
        self._submit_payload(
            master_host, self._build_cmd_dist_set_server_info(group_id, master_zone, 'add', [yamaha_host])
        )
        self._yamaha_link_distribution_num += 1
        self._submit_payload(master_host, self._build_cmd_dist_start_distribution(self._yamaha_link_distribution_num))

        self._yamaha_link_master[yamaha_host] = master_host
        if self._cmd_items('link', master_host):
            self._update_link_state(master_host)

    def _link_leave(self, yamaha_host, yamaha_zone):
        """
        orchestrate this host/zone leaving its current Link group

        Clears this host's own client info. If link_join tracked which master
        this host joined, also removes it from that master's client list.
        Best-effort: if the master isn't tracked (plugin restarted since
        joining, or the join happened via the app/other means), only the
        local clear happens - use link_remove_client on the master to clean
        up manually in that case.
        """
        self._submit_payload(yamaha_host, self._build_cmd_dist_set_client_info('', [yamaha_zone]))

        master_host = self._yamaha_link_master.pop(yamaha_host, None)
        if not master_host:
            self.logger.info(
                'link_leave: no tracked master for {}, only cleared local client info'.format(
                    self._host_label(yamaha_host)
                )
            )
            return

        master_info = self._submit_payload(master_host, self._build_cmd_get_link_state())
        if master_info and master_info.get('role') == 'server':
            self._submit_payload(
                master_host,
                self._build_cmd_dist_set_server_info(
                    master_info.get('group_id'), master_info.get('server_zone', 'main'), 'remove', [yamaha_host]
                ),
            )
            self._yamaha_link_distribution_num += 1
            self._submit_payload(
                master_host, self._build_cmd_dist_start_distribution(self._yamaha_link_distribution_num)
            )
            if self._cmd_items('link', master_host):
                self._update_link_state(master_host)

    def _link_add_client(self, item, yamaha_host, yamaha_zone):
        """
        orchestrate adding a client to the group this host/zone leads

        self must already be (or become) the server: reads its own group_id
        if already a server, otherwise generates a new one. The target
        client's own zone defaults to 'main' (item's value only carries the
        client host, not a zone there).
        """
        client_value = item()
        if not client_value:
            self.logger.warning('link_add_client needs a target host value, got {!r}'.format(client_value))
            return
        try:
            client_host = socket.gethostbyname(client_value)
        except Exception:
            self.logger.warning('link_add_client: could not resolve host {!r}'.format(client_value))
            return

        self_info = self._submit_payload(yamaha_host, self._build_cmd_get_link_state())
        if self_info and self_info.get('role') == 'server':
            group_id = self_info.get('group_id')
        else:
            group_id = secrets.token_hex(16).upper()

        self._submit_payload(client_host, self._build_cmd_dist_set_client_info(group_id, ['main']))
        self._submit_payload(
            yamaha_host, self._build_cmd_dist_set_server_info(group_id, yamaha_zone, 'add', [client_host])
        )
        self._yamaha_link_distribution_num += 1
        self._submit_payload(yamaha_host, self._build_cmd_dist_start_distribution(self._yamaha_link_distribution_num))

        self._yamaha_link_master[client_host] = yamaha_host
        if self._cmd_items('link', client_host):
            self._update_link_state(client_host)

    def _link_remove_client(self, item, yamaha_host, yamaha_zone):
        """orchestrate removing a client from the group this host/zone leads"""
        client_value = item()
        if not client_value:
            self.logger.warning('link_remove_client needs a target host value, got {!r}'.format(client_value))
            return
        try:
            client_host = socket.gethostbyname(client_value)
        except Exception:
            self.logger.warning('link_remove_client: could not resolve host {!r}'.format(client_value))
            return

        self._submit_payload(client_host, self._build_cmd_dist_set_client_info('', ['main']))

        self_info = self._submit_payload(yamaha_host, self._build_cmd_get_link_state())
        if self_info and self_info.get('role') == 'server':
            self._submit_payload(
                yamaha_host,
                self._build_cmd_dist_set_server_info(self_info.get('group_id'), yamaha_zone, 'remove', [client_host]),
            )
            self._yamaha_link_distribution_num += 1
            self._submit_payload(
                yamaha_host, self._build_cmd_dist_start_distribution(self._yamaha_link_distribution_num)
            )

        self._yamaha_link_master.pop(client_host, None)
        if self._cmd_items('link', client_host):
            self._update_link_state(client_host)

    def _link_disband(self, yamaha_host, yamaha_zone):
        """cancel this host's server role entirely, tearing down the whole group"""
        self._submit_payload(yamaha_host, self._build_cmd_dist_set_server_info('', yamaha_zone, None, None))

    def _update_alarm_state(self, yamaha_host, update_items=True):
        """
        parses alarm status from query response 'state'

        as alarm configuration is too complex to mirror in item configuration,
        this is excluded from the loop in _update_state()
        As alarm handling might be expanded later, this is a separate function.
        At the moment it will only be called from _update_state()

        Only queries the device if host has at least one alarm item, and
        pushes just the values the response actually carries (alarm layout
        differs between devices).
        """
        alarm_items = {
            cmd: items
            for cmd, items in self._cmd_items('global', yamaha_host).items()
            if cmd in self._yamaha_alarm_cmds
        }
        if not alarm_items:
            return None

        state = self._submit_payload(yamaha_host, self._build_cmd_get_alarm_state())
        alarm = state.get('alarm') if state else None
        if not isinstance(alarm, dict):
            return None

        if update_items:
            oneday = alarm.get('oneday') or {}
            values = {
                'alarm_on': alarm.get('alarm_on'),
                'alarm_time': oneday.get('time'),
                'alarm_beep': oneday.get('beep'),
            }
            for yamaha_cmd, items in alarm_items.items():
                if values[yamaha_cmd] is None:
                    continue
                value = self._convert_value_yxc_to_plugin(values[yamaha_cmd], yamaha_cmd, yamaha_host)
                for item in items:
                    item(value, self.get_fullname())

        return state

    #
    # handle and format data values
    #

    def _get_value_from_response(self, state, cmd, host):
        """
        return value for selected command from response data

        tries to extract value for requested cmd
        returns None if state is None (network error), if cmd is missing
        from the response, or if value conversion fails: some zone fields
        (surround_3d/pure_direct/tone.balance/equalizer.low/mid/high) can be
        transiently absent from getStatus right after power-on, before the
        device has settled - observed on real hardware, not just a
        theoretical config/coding-error case.
        Skipping (like every other "unknown/unsupported" case in this file)
        is correct here - the caller already treats None as "nothing to
        push this round", the same field typically appears on the next poll.
        """
        if state is None:
            return None
        cmd = self._yamaha_flat_rename_cmds.get(cmd, cmd)
        try:
            if cmd in self._yamaha_nested_cmds:
                parent_key, sub_key = self._yamaha_nested_cmds[cmd]
                value = state[parent_key][sub_key]
            else:
                value = state[cmd]
        except Exception:
            self.logger.debug(
                '{} not present in response from {}, skipping this round: {}'.format(cmd, self._host_label(host), state)
            )
            return None
        return self._convert_value_yxc_to_plugin(value, cmd, host)

    def _convert_value_yxc_to_plugin(self, value, cmd, host):
        """
        convert network values to python format and
        return processed value depending on command

        formats and returns value from raw input value
        Needs valid cmd and value, no checking for None value
        called by self._return_value and self.run (push notify loop)
        """
        if cmd == 'input':
            return value
        elif cmd == 'volume':
            return int(value)
        elif cmd == 'mute':
            return str(value).lower() == 'true'
        elif cmd == 'power':
            if value == 'standby':
                return False
            elif value == 'on':
                return True
            return value
        elif cmd == 'playback':
            return value
        elif cmd in ('repeat', 'shuffle', 'repeat_available', 'shuffle_available', 'queue_type'):
            return value
        elif cmd == 'sleep':
            return value
        elif cmd == 'track':
            return value
        elif cmd == 'artist':
            return value
        elif cmd == 'play_time':
            total = self._yamaha_total_time.get(host, 0)
            return int(100 * value / total) if total else -1
        elif cmd == 'total_time':
            self._yamaha_total_time[host] = int(value)
            return int(value)
        elif cmd == 'albumart_url':
            value = 'http://{}{}'.format(host, value)
            return value
        elif cmd == 'alarm_on':
            # see the 'mute' branch above - same str()-normalising fix for
            # the same native-bool-vs-string-literal risk.
            return str(value).lower() == 'true'
        elif cmd == 'alarm_time':
            return value
        elif cmd == 'alarm_beep':
            return str(value).lower() == 'true'
        elif cmd == 'sound_program':
            return value
        elif cmd in ('surround_3d', 'direct', 'pure_direct', 'enhancer'):
            # per spec these are native JSON booleans (unlike mute/alarm_* above,
            # which observed real devices encode as "true"/"false" strings) -
            # untested against real hardware, following the documented type
            return value
        elif cmd == 'tone_control_mode' or cmd == 'equalizer_mode':
            return value
        elif cmd in ('tone_bass', 'tone_treble', 'eq_low', 'eq_mid', 'eq_high', 'balance'):
            return int(value)
        elif cmd in ('role', 'group_id', 'group_name', 'server_zone'):
            return value
        elif cmd == 'audio_dropout':
            # per spec a native JSON boolean - untested against real hardware
            return value
        elif cmd in ('link_control', 'link_audio_delay', 'link_audio_quality'):
            return value

    #
    # send network commands and receive responses
    #

    def _note_reachable(self, host):
        """
        record a successful contact with host

        Called from _submit_payload() on every request that got a transport-
        level response - not just poll_device()'s probes, writes and
        on-demand refreshes count as evidence too, since they all funnel
        through the same choke point.

        Clears the failure streak immediately: a single success fully
        un-flags a host, deliberately asymmetric to the 2-failure threshold
        needed to flag one unreachable in the first place (see
        _note_unreachable()) - a lost increment/false recovery here is
        self-correcting on the very next failed attempt, no harm in being
        quick to trust a success.

        last_seen is pushed on every call (a fresh timestamp is always new
        information); 'reachable' and the recovery log line are only
        pushed/fired on a genuine down->up transition, not on every routine
        successful call while already known reachable - and only a
        transition from a *confirmed* down state triggers the full
        _resync_host() refresh, not the very first contact ever (that's
        discovery, not recovery) - a device that changed its available
        inputs while offline would otherwise keep a stale capability list.
        """
        was_reachable = self._yamaha_reachable.get(host)
        self._yamaha_fail_count[host] = 0
        self._yamaha_reachable[host] = True
        self._yamaha_last_seen[host] = time.time()
        self._push_last_seen(host)
        if was_reachable is not True:
            self._push_reachable(host)
            if was_reachable is False:
                self.logger.info(f'{self._host_label(host)} is reachable again')
                self._resync_host(host)

    def _note_unreachable(self, host):
        """
        record a failed contact attempt with host

        Called from _submit_payload()'s exception handlers (transport-level
        failure only - a device that answers but rejects the request, e.g.
        response_code != 0, already proved it's reachable and never reaches
        this path). Flips to unreachable only after 2 consecutive failures -
        a single dropped packet shouldn't flag a device down - and only
        logs/pushes once, on that transition, not on every subsequent failed
        poll while still down (see _submit_payload()'s own "Device not
        answering" info log, gated the same way against repeat-logging).
        Capped at 2 rather than counting indefinitely - nothing needs the
        exact count once already flagged, and an uncapped counter would just
        grow for as long as the device stays down.
        """
        count = min(self._yamaha_fail_count.get(host, 0) + 1, 2)
        self._yamaha_fail_count[host] = count
        if count >= 2 and self._yamaha_reachable.get(host) is not False:
            self._yamaha_reachable[host] = False
            self._push_reachable(host)
            self.logger.warning(f'{self._host_label(host)} is not reachable (device not answering)')

    def _push_reachable(self, host):
        """push current reachability state to every registered 'reachable' item for host"""
        for item in self._items_for(host, None, 'reachable'):
            item(self._yamaha_reachable.get(host, False), self.get_fullname())

    def _push_last_seen(self, host):
        """push current last_seen timestamp to every registered 'last_seen' item for host"""
        for item in self._items_for(host, None, 'last_seen'):
            item(self._yamaha_last_seen.get(host, 0), self.get_fullname())

    def _submit_payload(self, host, payload, timeout=None):
        """
        send cmd string to device and return response data as dict

        returns None on network error (no connection, device not plugged in?)
        always subscribes to unicast notification service
        log message "No payload received" probably indicates coding error or
        improper use of cmd 'passthru'

        Every transport-level attempt here (success or failure) feeds
        _note_reachable()/_note_unreachable() - see those for the
        reachability/staleness bookkeeping this drives.

        payload can be
        - a string, will then be sent via HTTP GET
        - a list, will be sent via HTTP POST, needs
          payload[0] as URL, payload[1] as POST data
          Careful: POST data needs to be in proper JSON format
          MusicCast devices are quite picky about double quotes;
          single-quoted data is rewarded with errors!

        timeout overrides self._yamaha_http_timeout for this call only -
        used by _update_browse_state() (getListInfo can block the device
        for up to 30s per spec)

        return data is None or a dict with json response data
        """
        if not payload:
            self.logger.warning("No payload received. Used 'passthru' without argument?")
            return None
        request = self._payload_to_request(payload)
        if request is None:
            self.logger.warning('Unsupported payload {!r}, ignoring'.format(payload))
            return None
        method, path, data = request

        url = 'http://{}/YamahaExtendedControl/{}'.format(host, path)
        headers = {'X-AppName': 'MusicCast/{}'.format(self.PLUGIN_VERSION), 'X-AppPort': '{}'.format(self.srv_port)}
        try:
            res = requests.request(
                method,
                url,
                data=data,
                headers=headers,
                timeout=self._yamaha_http_timeout if timeout is None else timeout,
            )
            response = res.text
        except Exception:
            if self._yamaha_reachable.get(host) is not False:
                self.logger.info('Device not answering: {}.'.format(self._host_label(host)))
            self._note_unreachable(host)
            response = None
        else:
            self._note_reachable(host)
        # raw HTTP body - the finest-grained checkpoint, "all in" only
        self.logger.debug('raw response from {}: {}'.format(self._host_label(host), response))

        try:
            jdata = json.loads(response)
        except Exception:
            self.logger.debug('Invalid data received (not JSON). Data discarded.')
            jdata = None

        if isinstance(jdata, dict):
            code = jdata.get('response_code')
            self.logger.dbglow('response parsed from {}: {}'.format(self._host_label(host), jdata))
            if code:
                self.logger.warning(
                    '{} rejected request: response_code {} ({}) for {}'.format(
                        self._host_label(host), code, _YXC_RESPONSE_CODES.get(code, 'unknown code'), payload
                    )
                )

        return jdata

    @staticmethod
    def _payload_to_request(payload):
        """
        split a cmd payload into (http_method, url_path, post_data), or None
        if payload has no supported shape (see _submit_payload() for the
        accepted forms)
        """
        if isinstance(payload, str):
            return 'GET', payload, None
        if isinstance(payload, (list, tuple)) and len(payload) >= 2:
            return 'POST', payload[0], payload[1]
        return None

    #
    # functions to create network commands
    #

    def _build_cmd_enable(self, endpoint, zone, value):
        """return cmd string for a zone endpoint taking an enable=true/false parameter, e.g. setMute"""
        return 'v1/{}/{}?enable={}'.format(zone, endpoint, 'true' if value else 'false')

    def _build_cmd_power(self, value, zone, cmd='PUT'):
        """
        return cmd string for "set power"

        value is boolean:
            True means "power on"
            False means "standby"
        """
        return 'v1/{}/setPower?power={}'.format(zone, 'on' if value else 'standby')

    def _build_cmd_input(self, value, zone, cmd='PUT'):
        """
        return cmd string for "set input"

        value is string and device-dependent, e.g.
            - tuner
            - cd
            - bluetooth
            - net_radio (internet radio stream)
            - server (UPNP client)
        """
        cmd = 'v1/{}/setInput?input={}'.format(zone, value)
        return cmd

    def _build_cmd_volume(self, value, zone, cmd='PUT'):
        """
        return cmd string for "set volume"

        volume is numeric from 0..60
        """
        cmd = 'v1/{}/setVolume?volume={}'.format(zone, value)
        return cmd

    def _build_cmd_mute(self, value, zone, cmd='PUT'):
        """
        return cmd string for "set mute"
        """
        return self._build_cmd_enable('setMute', zone, value)

    def _build_cmd_playback(self, value, cmd='PUT'):
        """
        return cmd string for "set playback"

        value is string and can be (for netusb)
            - play
            - stop
            - pause
            - play_pause (toggle)
            - previous
            - next
            - fast_reverse_start
            - fast_reverse_stop
            - fast_forward_start
            - fast_forward_stop
        """
        cmd = 'v1/netusb/setPlayback?playback={}'.format(value)
        return cmd

    def _build_cmd_repeat(self, value, cmd='PUT'):
        """
        return cmd string for "set repeat"

        value is string, one of: off / one / all
        valid values not cross-checked against repeat_available (that list
        is netusb-global from getPlayInfo, not zone-scoped getFeatures data
        like the other list_check cmds use - left unvalidated for now)
        """
        cmd = 'v1/netusb/setRepeat?mode={}'.format(value)
        return cmd

    def _build_cmd_shuffle(self, value, cmd='PUT'):
        """
        return cmd string for "set shuffle"

        value is string, one of: off / on / songs / albums
        see _build_cmd_repeat() - shuffle_available likewise unvalidated
        """
        cmd = 'v1/netusb/setShuffle?mode={}'.format(value)
        return cmd

    def _build_cmd_get_name_text(self):
        """return cmd string for "get name texts" -> the names of zones, inputs and sound programs as set on the device"""
        return 'v1/system/getNameText'

    def _build_cmd_get_device_info(self):
        """return cmd string for "get device info" -> model name, firmware and API versions"""
        return 'v1/system/getDeviceInfo'

    def _build_cmd_get_features(self):
        """
        return cmd string for "get features" -> get device/zone capabilities

        host-level call (not zone-specific), returns capabilities for all
        zones of the device in one response
        """
        cmd = 'v1/system/getFeatures'
        return cmd

    def _build_cmd_get_state(self, zone):
        """
        return cmd string for "get status" -> get general status for zone
        """
        cmd = 'v1/{}/getStatus'.format(zone)
        return cmd

    def _build_cmd_get_play_state(self):
        """
        return cmd string for "get playstatus" -> get playing status

        at the moment only netusb zone is supported, no other device to test
        """
        cmd = 'v1/netusb/getPlayInfo'
        return cmd

    def _build_cmd_browse_list(self, input_value, index, size=8):
        """
        return cmd string for "get list info" -> get netusb browse list

        index must be a multiple of 8 per spec (getListInfo, YXC API Spec
        Basic v2.0 7.9) - callers are expected to have already snapped it
        (see _handle_browse_page()); not re-validated here since
        _update_browse_state() also calls this directly with a known-good
        index=0.
        """
        return 'v1/netusb/getListInfo?input={}&index={}&size={}&lang=en'.format(input_value, index, size)

    def _build_cmd_browse_select(self, value):
        """return cmd string for "list control: select" -> descend into list entry <value> (absolute index)"""
        return 'v1/netusb/setListControl?list_id=main&type=select&index={}'.format(int(value))

    def _build_cmd_browse_play(self, value):
        """
        return cmd string for "list control: play" -> play list entry <value> (absolute index)

        always targets zone 'main' (v1 scope - browsing itself has no zone
        context of its own, see _yamaha_cmds' browse_* comment)
        """
        return 'v1/netusb/setListControl?list_id=main&type=play&index={}&zone=main'.format(int(value))

    def _build_cmd_browse_return(self, value):
        """return cmd string for "list control: return" -> move up one menu layer. value unused (bare trigger)."""
        return 'v1/netusb/setListControl?list_id=main&type=return'

    def _build_cmd_manage_list(self, action, index, bank=None):
        """
        return cmd string for netusb manageList - per-track "..." context
        menu actions (play now / play next / add to queue / add to
        MusicCast playlist).

        NOT part of the official YXC spec: managePlay/manageList's
        documented 'type' enum (YXC API Spec Basic v2.0, 7.21/7.22) only
        covers streaming-service bookmarking (add_bookmark/add_track/...),
        nothing matching these. action/param shapes below are
        reverse-engineered from a packet capture of the real MusicCast iOS
        app's "..." menu instead - see user_doc.rst. Matches the capability
        bits documented in getListInfo's per-entry 'attribute' field (b[23]
        Play Now / b[24] Play Next / b[25] Add Play Queue / b[26] Add
        MusicCast Playlist), just not the request side.

        index is the absolute list position (browse.index + position in
        browse.list, same convention as browse.select/browse.play).

        bank selects which of the device's named playlists to add to
        (add_to_mc_playlist only - see browse_playlist_bank); every other
        action instead sends zone=main like browse.play (also unvalidated,
        also v1 scope - see _build_cmd_browse_play()). Matches exactly what
        the real app sends: zone for play_now/play_next/add_to_queue, bank
        (not zone) for add_to_mc_playlist, never both.

        timeout is the *device's* own processing budget for this call (per
        spec, 0-60000ms) - matched 1:1 with self._yamaha_manage_http_timeout,
        the HTTP client-side timeout callers pass to _submit_payload(), so
        neither side gives up before the other would.
        """
        if bank is not None:
            return 'v1/netusb/manageList?list_id=main&type={}&index={}&bank={}&timeout={}'.format(
                action, index, bank, self._yamaha_manage_http_timeout * 1000
            )
        return 'v1/netusb/manageList?list_id=main&type={}&index={}&zone=main&timeout={}'.format(
            action, index, self._yamaha_manage_http_timeout * 1000
        )

    def _build_cmd_get_queue(self):
        """return cmd string for "get play queue" -> get netusb play queue contents (getPlayQueue). Not in the official spec, see _update_queue_state()."""
        return 'v1/netusb/getPlayQueue?index=0'

    def _build_cmd_queue_play(self, value):
        """return cmd string for "play queue: play" -> jump to and play queue entry <value> (absolute queue index, zone main). Not in the official spec, see _update_queue_state()."""
        return 'v1/netusb/managePlayQueue?type=play&index={}&zone=main'.format(int(value))

    def _build_cmd_queue_delete(self, value):
        """return cmd string for "play queue: remove" -> remove queue entry <value> (absolute queue index). Not in the official spec, see _update_queue_state()."""
        return 'v1/netusb/managePlayQueue?type=remove&index={}'.format(int(value))

    def _build_cmd_queue_clear(self, value):
        """return cmd string for "clear play queue". value unused (bare trigger). Not in the official spec, see _update_queue_state()."""
        return 'v1/netusb/clearPlayQueue'

    def _build_cmd_playlist_rename(self, bank, name):
        """
        return [url, json_data] for "set MusicCast playlist name"
        (setMcPlaylistName) -> rename playlist <bank> to <name>.

        Not in the official spec, see _update_playlist_names(). POST body,
        not query params (matches the captured request) - JSON via
        json.dumps like every other POST builder in this file (MusicCast
        devices reportedly reject single-quoted JSON).
        """
        cmd = 'v1/netusb/setMcPlaylistName'
        data = json.dumps({'bank': bank, 'name': name})
        return [cmd, data]

    def _build_cmd_get_alarm_state(self):
        """
        return cmd string for "get alarm status" -> get alarm clock info

        cmd will return empty result if alarm not supported
        """
        cmd = 'v1/clock/getSettings'
        return cmd

    def _build_cmd_preset(self, value):
        """
        return cmd string for "set preset"

        value is integer preset index (1..)

        at the moment only netusb zone is supported (see above)
        """
        cmd = 'v1/netusb/recallPreset?zone=main&num={}'.format(value)
        return cmd

    def _build_cmd_mc_playlist(self, value):
        """
        return cmd string for "play MusicCast playlist"

        value is playlist bank (1..5), playback starts at the first entry;
        other values are rejected with a warning (returns None, nothing sent)
        """
        bank = int(value)
        if not 1 <= bank <= 5:
            self.logger.warning(f'mc_playlist: invalid playlist bank {value}, valid values are 1-5, ignoring')
            return None
        return 'v1/netusb/manageMcPlaylist?bank={}&type=play&index=0&zone=main'.format(bank)

    def _build_cmd_sleep(self, value, zone, cmd='PUT'):
        """
        return cmd string for "set sleep"

        volume is numeric 0 / 30 / 60 / 90 / 120 (minutes)
        """
        cmd = 'v1/{}/setSleep?sleep={}'.format(zone, value)
        return cmd

    def _build_cmd_sound_program(self, value, zone):
        """
        return cmd string for "set sound program"

        value is string, e.g. 'munich' / 'vienna' / 'straight' / ... (device-dependent)
        """
        cmd = 'v1/{}/setSoundProgram?program={}'.format(zone, value)
        return cmd

    def _build_cmd_surround_3d(self, value, zone):
        """
        return cmd string for "set 3D surround"
        """
        return self._build_cmd_enable('set3dSurround', zone, value)

    def _build_cmd_direct(self, value, zone):
        """
        return cmd string for "set direct"
        """
        return self._build_cmd_enable('setDirect', zone, value)

    def _build_cmd_pure_direct(self, value, zone):
        """
        return cmd string for "set pure direct"
        """
        return self._build_cmd_enable('setPureDirect', zone, value)

    def _build_cmd_enhancer(self, value, zone):
        """
        return cmd string for "set enhancer"
        """
        return self._build_cmd_enable('setEnhancer', zone, value)

    def _build_cmd_tone_control_mode(self, value, zone):
        """
        return cmd string for "set tone control mode"

        value is string, e.g. 'manual' / 'auto' / 'bypass' (device-dependent)
        """
        cmd = 'v1/{}/setToneControl?mode={}'.format(zone, value)
        return cmd

    def _build_cmd_tone_bass(self, value, zone):
        """
        return cmd string for "set tone control bass"

        only takes effect when tone control mode is 'manual'
        """
        cmd = 'v1/{}/setToneControl?bass={}'.format(zone, value)
        return cmd

    def _build_cmd_tone_treble(self, value, zone):
        """
        return cmd string for "set tone control treble"

        only takes effect when tone control mode is 'manual'
        """
        cmd = 'v1/{}/setToneControl?treble={}'.format(zone, value)
        return cmd

    def _build_cmd_equalizer_mode(self, value, zone):
        """
        return cmd string for "set equalizer mode"

        value is string, e.g. 'manual' / 'auto' / 'bypass' (device-dependent)
        """
        cmd = 'v1/{}/setEqualizer?mode={}'.format(zone, value)
        return cmd

    def _build_cmd_eq_low(self, value, zone):
        """
        return cmd string for "set equalizer low"

        only takes effect when equalizer mode is 'manual'
        """
        cmd = 'v1/{}/setEqualizer?low={}'.format(zone, value)
        return cmd

    def _build_cmd_eq_mid(self, value, zone):
        """
        return cmd string for "set equalizer mid"

        only takes effect when equalizer mode is 'manual'
        """
        cmd = 'v1/{}/setEqualizer?mid={}'.format(zone, value)
        return cmd

    def _build_cmd_eq_high(self, value, zone):
        """
        return cmd string for "set equalizer high"

        only takes effect when equalizer mode is 'manual'
        """
        cmd = 'v1/{}/setEqualizer?high={}'.format(zone, value)
        return cmd

    def _build_cmd_balance(self, value, zone):
        """
        return cmd string for "set L/R balance"

        value is negative for left, positive for right
        """
        cmd = 'v1/{}/setBalance?value={}'.format(zone, value)
        return cmd

    def _build_cmd_link_control(self, value, zone):
        """
        return cmd string for "set link control"

        value is string, e.g. 'normal' / 'stability_boost' (device-dependent)
        """
        cmd = 'v1/{}/setLinkControl?control={}'.format(zone, value)
        return cmd

    def _build_cmd_link_audio_delay(self, value, zone):
        """
        return cmd string for "set link audio delay"

        value is string, e.g. 'lip_sync' / 'audio_sync_on' / 'audio_sync_off' / 'balanced'
        """
        cmd = 'v1/{}/setLinkAudioDelay?delay={}'.format(zone, value)
        return cmd

    def _build_cmd_link_audio_quality(self, value, zone):
        """
        return cmd string for "set link audio quality"

        value is string, e.g. 'compressed' / 'uncompressed'
        """
        cmd = 'v1/{}/setLinkAudioQuality?mode={}'.format(zone, value)
        return cmd

    def _build_cmd_alarm_on(self, value, cmd='PUT'):
        """
        return cmd string for "switch alarm on/off"

        value is bool
        """
        cmd = 'v1/clock/setAlarmSettings'
        data = json.dumps({'alarm_on': 'true' if value else 'false'})
        return [cmd, data]

    def _build_cmd_alarm_time(self, value, cmd='PUT'):
        """
        return cmd string for "set alarm_time"

        value is string in 4 digit 24 hour time, e.g. "1430"
        """
        cmd = 'v1/clock/setAlarmSettings'
        data = json.dumps({'detail': {'day': 'oneday', 'time': value}})
        return [cmd, data]

    def _build_cmd_alarm_beep(self, value, cmd='PUT'):
        """
        return cmd string for "set alarm beep"

        value is bool
        """
        cmd = 'v1/clock/setAlarmSettings'
        data = json.dumps({'detail': {'day': 'oneday', 'beep': 'true' if value else 'false'}})
        return [cmd, data]

    def _build_cmd_get_tuner_state(self):
        """
        return cmd string for "get tuner playinfo" -> get band/freq/station info

        tuner is a single shared resource per device, not scoped to a zone
        """
        cmd = 'v1/tuner/getPlayInfo'
        return cmd

    def _build_cmd_tuner_set_band(self, value):
        """
        return cmd string for "set tuner band"

        value is string, "am" or "fm"
        """
        cmd = 'v1/tuner/setBand?band={}'.format(value)
        return cmd

    def _build_cmd_tuner_set_freq_direct(self, band, value):
        """
        return cmd string for "set tuner frequency" (direct tuning)

        value is frequency in kHz
        """
        cmd = 'v1/tuner/setFreq?band={}&tuning=direct&num={}'.format(band, value)
        return cmd

    def _build_cmd_tuner_seek(self, band, value):
        """
        return cmd string for "seek tuner frequency"

        value is one of "up" / "down" / "cancel" / "auto_up" / "auto_down" /
        "tp_up" / "tp_down" (RDS traffic program only)
        """
        cmd = 'v1/tuner/setFreq?band={}&tuning={}'.format(band, value)
        return cmd

    def _build_cmd_tuner_recall_preset(self, band, num):
        """
        return cmd string for "recall tuner preset"

        always recalls into zone=main - same pre-existing limitation as
        _build_cmd_preset() for netusb, no per-zone tuner preset support
        """
        cmd = 'v1/tuner/recallPreset?zone=main&band={}&num={}'.format(band, num)
        return cmd

    def _build_cmd_tuner_store_preset(self, num):
        """
        return cmd string for "store current tuner station to preset"
        """
        cmd = 'v1/tuner/storePreset?num={}'.format(num)
        return cmd

    def _build_cmd_tuner_clear_preset(self, band, num):
        """
        return cmd string for "clear tuner preset"
        """
        cmd = 'v1/tuner/clearPreset?band={}&num={}'.format(band, num)
        return cmd

    def _build_cmd_tuner_switch_preset(self, value):
        """
        return cmd string for "switch to next/previous tuner preset"

        value is "next" or "previous"
        """
        cmd = 'v1/tuner/switchPreset?dir={}'.format(value)
        return cmd

    def _build_cmd_tuner_get_preset_info(self, band):
        """return cmd string for "get the presets of band" ('common' on devices with one preset list for all bands)"""
        return 'v1/tuner/getPresetInfo?band={}'.format(band)

    def _build_cmd_tuner_dab_service(self, value):
        """
        return cmd string for "select next/previous DAB service"

        value is "next" or "previous"
        """
        cmd = 'v1/tuner/setDabService?dir={}'.format(value)
        return cmd

    def _build_cmd_get_link_state(self):
        """
        return cmd string for "get distribution info" -> get dist/Link role/group status

        host-global call (not zone-specific): a device has one Link role/group
        at a time, not one per zone
        """
        cmd = 'v1/dist/getDistributionInfo'
        return cmd

    def _build_cmd_dist_set_client_info(self, group_id, zones):
        """
        return [url, json_data] for "set Link distributed client"

        group_id is a 32-hex-digit string, or '' to cancel this host being a
        client. zones is a list of zone IDs to become clients (e.g. ['main'])
        """
        cmd = 'v1/dist/setClientInfo'
        data = json.dumps({'group_id': group_id, 'zone': zones})
        return [cmd, data]

    def _build_cmd_dist_set_server_info(self, group_id, zone, op_type, client_list):
        """
        return [url, json_data] for "set Link distribution server (master)"

        group_id is a 32-hex-digit string, or '' to cancel this host being a
        server (tears down the whole group). op_type is 'add'/'remove' to
        add/remove clients in client_list, or None to omit both (used when
        just setting/canceling the server role without touching the client list)
        """
        cmd = 'v1/dist/setServerInfo'
        data = {'group_id': group_id, 'zone': zone}
        if op_type is not None:
            data['type'] = op_type
        if client_list is not None:
            data['client_list'] = client_list
        return [cmd, json.dumps(data)]

    def _build_cmd_dist_start_distribution(self, num):
        """
        return cmd string for "start Link distribution"

        num is a "Link distribution number on current MusicCast Network" per
        spec - exact semantics aren't fully defined there; see module-level
        TODO note and _yamaha_link_distribution_num
        """
        cmd = 'v1/dist/startDistribution?num={}'.format(num)
        return cmd

    def _build_cmd_dist_set_group_name(self, name):
        """
        return [url, json_data] for "set Link group name"

        name is UTF-8, max 128 bytes. Group name is reserved in volatile
        memory only (not persisted across device reboot, per spec)
        """
        cmd = 'v1/dist/setGroupName'
        data = json.dumps({'name': name})
        return [cmd, data]
