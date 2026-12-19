#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2020 AndreK                    andre.kohler01@googlemail.com
#########################################################################
#  This file is part of SmartHomeNG.
#
#  Sample plugin for new plugins to run with SmartHomeNG version 1.5.2 and
#  upwards.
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

from lib.module import Modules
from lib.model.smartplugin import SmartPlugin, SmartPluginWebIf, logging
from lib.item import Items
from lib.shtime import Shtime


from datetime import datetime
from io import BytesIO

from subprocess import Popen, PIPE
from threading import RLock
from typing import Any
import json
import sys
import os
import re
import urllib3
import time
import base64
import tempfile
import requests
from urllib.parse import quote, urlencode

import aiohttp
from alexapy.errors import AlexapyError

from .alexa_login import AlexaLoginError, AlexaSession, authenticate


ImportPyOTPError = False
try:
    import pyotp
except Exception:
    ImportPyOTPError = True


class shngObjects(object):
    def __init__(self):
        self.Devices = {}

    def exists(self, id):
        return id in self.Devices

    def get(self, id):
        return self.Devices[id]

    def put(self, newID):
        self.Devices[newID] = Device()

    def all(self):
        return list(self.Devices.values())


class Device(object):
    def __init__(self):
        self.Commands = []


class Cmd(object):
    def __init__(self, id):
        self.id = id
        self.command = ''
        self.ItemValue = ''
        self.EndPoint = ''
        self.Action = ''
        self.Value = ''


##############################################################################
class EchoDevices(object):
    def __init__(self):
        self.devices = {}

    def exists(self, id):
        return id in self.devices

    def get(self, id):
        return self.devices[id]

    def put(self, device):
        self.devices[device.id] = device

    def all(self):
        return list(self.devices.values())

    def get_Device_by_Serial(self, serialNo):
        for device in self.devices:
            if serialNo == self.devices[device].serialNumber:
                return self.devices[device].id


class Echo(object):
    def __init__(self, id):
        self.id = id
        self.name = ''
        self.serialNumber = ''
        self.family = ''
        self.deviceType = ''
        self.deviceOwnerCustomerId = ''
        self.playerinfo = {}
        self.queueinfo = {}


##############################################################################


class AlexaRc4shNG(SmartPlugin):
    PLUGIN_VERSION = '2.0.0'
    ALLOW_MULTIINSTANCE = False
    """
    Main class of the Plugin. Does all plugin specific stuff and provides
    the update functions for the items
    """

    def __init__(self, sh, *args, **kwargs):
        super().__init__()
        # get Instances
        self.logger = logging.getLogger(__name__)
        self.sh = self.get_sh()
        self.items = Items.get_instance()
        self.shngObjects = shngObjects()
        self.shtime = Shtime.get_instance()

        # Init values
        self.header = ''
        self.cookie = {}
        self.csrf = 'N/A'
        self.postfields = ''
        self.login_state = False
        self._login_lock = RLock()
        self._credentials_lock = RLock()
        self._volume_locks_lock = RLock()
        self._volume_locks: dict[str, RLock] = {}
        self._alexa_session: AlexaSession | None = None
        self.last_update_time = ''
        self.next_update_time = ''
        self.ImportPyOTPError = False
        # get parameters
        self.cookiefile = self.get_parameter_value('cookiefile')
        self.host = self.get_parameter_value('host')
        self.AlexaEnableItem = self.get_parameter_value('item_2_enable_alexa_rc')
        self.credentials = self.get_parameter_value('alexa_credentials')
        if self.credentials != 'None':
            self.credentials = self.get_parameter_value('alexa_credentials').encode('utf-8')
            self.credentials = base64.decodebytes(self.credentials).decode('utf-8')
        self.LoginUpdateCycle = self.get_parameter_value('login_update_cycle')
        self.mfa_Secret = self.get_parameter_value('mfa_secret')
        self.update_file = self.sh.get_basedir() + '/plugins/alexarc4shng/lastlogin.txt'
        self.rotating_log = []
        # Check if MFA is possible
        if ImportPyOTPError:
            self.logger.warning(
                "Plugin '{}': problem during import of pyotp, you will not be able to use MFA-Authentication".format(
                    self.get_fullname()
                )
            )
            self.ImportPyOTPError = True

        if not self.init_webinterface():
            self._init_complete = False

        return

    def run(self):
        """
        Run method for the plugin
        """
        self.logger.info("Plugin '{}': start method called".format(self.get_fullname()))
        # get additional parameters from files
        self.parse_cookie_file(self.cookiefile)

        # Check login-state - if logged off and credentials are availabel login in
        if os.path.isfile(self.cookiefile):
            self.login_state = self.check_login_state()
        if self.credentials:
            self._check_refresh_login(force=True)

        # Collect all devices
        if self.login_state:
            self.Echos = self.get_devices_by_request()
        else:
            self.Echos = None
        # enable scheduler if Login should be updated automatically

        if self.credentials:
            self.scheduler_add('check_login', self.check_refresh_login, cycle=300)
            # self.scheduler.add('plugins.alexarc4shng.check_login', self.check_refresh_login,cycle=300,from_smartplugin=True)

        if self.ImportPyOTPError:
            logline = str(self.shtime.now())[0:19] + ' no pyOTP installed you can not use MFA'
        else:
            logline = str(self.shtime.now())[0:19] + ' pyOTP installed you can use MFA'
        self._insert_protocoll_entry(logline)

        self.alive = True

        # if you want to create child threads, do not make them daemon = True!
        # They will not shutdown properly. (It's a python bug)

    def stop(self):
        """
        Stop method for the plugin
        """
        self.logger.debug("Plugin '{}': stop method called".format(self.get_fullname()))
        self.scheduler_remove('check_login')
        self.alive = False
        self._close_alexa_session()

    def parse_item(self, item):
        itemFound = False
        i = 1

        myValue = 'alexa_cmd_{}'.format('%0.2d' % (i))
        while myValue in item.conf:
            self.logger.debug("Plugin '{}': parse item: {} Command {}".format(self.get_fullname(), item, myValue))

            CmdItem_ID = item._name
            try:
                myCommand = item.conf[myValue].split(':')

                if not self.shngObjects.exists(CmdItem_ID):
                    self.shngObjects.put(CmdItem_ID)

                actDevice = self.shngObjects.get(CmdItem_ID)
                actDevice.Commands.append(Cmd(myValue))

                actCommand = len(actDevice.Commands) - 1

                actDevice.Commands[actCommand].command = item.conf[myValue]
                myCommand = actDevice.Commands[actCommand].command.split(':')
                self.logger.info("Plugin '{}': parse item: {}".format(self.get_fullname(), item.conf[myValue]))

                actDevice.Commands[actCommand].ItemValue = myCommand[0]
                actDevice.Commands[actCommand].EndPoint = myCommand[1]
                actDevice.Commands[actCommand].Action = myCommand[2]
                actDevice.Commands[actCommand].Value = myCommand[3]
                itemFound = True

            except Exception as err:
                print('Error:', err)
            i += 1
            myValue = 'alexa_cmd_{}'.format('%0.2d' % (i))

        # todo
        # if interesting item for sending values:
        #   return update_item
        if itemFound:
            return self.update_item
        else:
            return None

    def parse_logic(self, logic):
        pass

    def update_item(self, item, caller=None, source=None, dest=None):

        # Item was not changed but double triggered the Upate_Item-Function
        if self.AlexaEnableItem != '':
            AlexaEnabledItem = self.items.return_item(self.AlexaEnableItem)
            if not AlexaEnabledItem():
                return

        if item._type == 'str':
            newValue = str(item())
            oldValue = str(item.prev_value())
        elif item._type == 'num':
            newValue = float(item())
            oldValue = float(item.prev_value())
        else:
            newValue = str(item())
            oldValue = str(item.prev_value())

        # Nur bei Wertänderung, sonst nix wie raus hier
        if oldValue == newValue and not item.property.enforce_updates:
            return
        # End Test

        CmdItem_ID = item._name

        if self.shngObjects.exists(CmdItem_ID):
            self.logger.debug(
                "Plugin '{}': update_item ws called with item '{}' from caller '{}', source '{}' and dest '{}'".format(
                    self.get_fullname(), item, caller, source, dest
                )
            )

            actDevice = self.shngObjects.get(CmdItem_ID)

            for myCommand in actDevice.Commands:
                newValue2Set = myCommand.Value
                comparison = re.fullmatch(r'\s*(<=|>=|=|<|>)(.*)', myCommand.ItemValue, flags=re.DOTALL)
                if comparison is not None:
                    if not isinstance(newValue, float):
                        self.logger.warning(
                            'Numeric Alexa condition %s requires a numeric item: %s.', myCommand.ItemValue, item.id()
                        )
                        return
                    try:
                        myCompValue = float(comparison.group(2).strip().replace(',', '.'))
                    except ValueError:
                        self.logger.warning(
                            'Invalid numeric Alexa condition %s for item %s.', myCommand.ItemValue, item.id()
                        )
                        return
                    matches = {
                        '<=': newValue <= myCompValue,
                        '>=': newValue >= myCompValue,
                        '=': newValue == myCompValue,
                        '<': newValue < myCompValue,
                        '>': newValue > myCompValue,
                    }[comparison.group(1)]
                    if not matches:
                        return
                elif str(item()) != myCommand.ItemValue:
                    continue

                status = self.send_cmd(myCommand.EndPoint, myCommand.Action, newValue2Set)
                if (
                    status is not None
                    and 200 <= status < 300
                    and item._type == 'num'
                    and 'volume' in myCommand.Action.lower()
                ):
                    volume_data = self.Echos.get(myCommand.EndPoint).playerinfo.get('volume', {})
                    volume = volume_data.get('volume') if isinstance(volume_data, dict) else None
                    if isinstance(volume, (int, float)) and not isinstance(volume, bool):
                        # Calling the item would trigger another volume command.
                        item._value = volume
                    else:
                        self.logger.warning('No numeric volume available to update item %s.', item.id())

    # find Value for Key in Json-structure

    def search(self, p, strsearch):
        if type(p) is dict:
            if strsearch in p:
                tokenvalue = p[strsearch]
                if tokenvalue is not None:
                    return tokenvalue
            else:
                for i in p:
                    tokenvalue = self.search(p[i], strsearch)
                    if tokenvalue is not None:
                        return tokenvalue

    # handle Protocoll Entries
    def _insert_protocoll_entry(self, entry):
        if len(self.rotating_log) > 400:
            del self.rotating_log[400:]
        self.rotating_log.insert(0, entry)

    # Check if update of login is needed
    def check_refresh_login(self):
        """Refresh the login when the configured update interval has elapsed."""
        self._check_refresh_login()

    def _check_refresh_login(self, force: bool = False) -> None:
        my_file = self.update_file
        try:
            with open(my_file, 'r') as fp:
                last_update_time = float(fp.readline())
        except FileNotFoundError:
            last_update_time = 0
        except (OSError, ValueError) as error:
            self.logger.warning('Could not read Alexa login timestamp: %s', type(error).__name__)
            last_update_time = 0

        mytime = time.time()
        if force or last_update_time + self.LoginUpdateCycle < mytime:
            self._login_with_alexapy()

            # set actual values for web-interface
            self.last_update_time = datetime.fromtimestamp(mytime).strftime('%Y-%m-%d %H:%M:%S')
            self.next_update_time = datetime.fromtimestamp(mytime + self.LoginUpdateCycle).strftime('%Y-%m-%d %H:%M:%S')
            session = getattr(self, '_alexa_session', None)
            if self.login_state and session is not None and session.is_authenticated():
                self.logger.info('refreshed Login/Cookie: %s' % self.last_update_time)
            else:
                self.logger.warning('Could not refresh Alexa OAuth login')
        else:
            self.last_update_time = datetime.fromtimestamp(last_update_time).strftime('%Y-%m-%d %H:%M:%S')
            self.next_update_time = datetime.fromtimestamp(last_update_time + self.LoginUpdateCycle).strftime(
                '%Y-%m-%d %H:%M:%S'
            )

    def replace_mutated_vowel(self, mValue):
        search = ['ä', 'ö', 'ü', 'ß', 'Ä', 'Ö', 'Ü', '&', 'é', 'á', 'ó', 'ß']
        replace = ['ae', 'oe', 'ue', 'ss', 'Ae', 'Oe', 'Ue', 'und', 'e', 'a', 'o', 'ss']

        counter = 0
        myNewValue = mValue
        try:
            for Replacement in search:
                myNewValue = myNewValue.replace(search[counter], replace[counter])
                counter += 1
        except Exception:
            pass

        return myNewValue

    ##############################################
    # Amazon API - Calls
    ##############################################

    def check_login_state(self):
        """Return whether the committed cookies authenticate with Amazon."""
        _headers, cookies = self._get_request_credentials()
        return self._check_cookie_login_state(cookies)

    def _check_cookie_login_state(self, cookies: dict[str, str]) -> bool:
        try:
            myHeader = {
                'DNT': '1',
                'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10.13; rv:60.0) Gecko/20100101 Firefox/60.0',
                'Connection': 'keep-alive',
            }
            mySession = requests.Session()
            mySession.cookies.update(cookies)
            response = mySession.get(
                'https://' + self.host + '/api/bootstrap?version=0', headers=myHeader, allow_redirects=True
            )

            myContent = response.content.decode()
            myHeader = response.headers
            myDict = json.loads(myContent)
            mySession.close()

            self.logger.info('Status of check_login_state: %d' % response.status_code)

            logline = str(self.shtime.now())[0:19] + ' Status of check_login_state: %d' % response.status_code
            self._insert_protocoll_entry(logline)

            myAuth = myDict['authentication']['authenticated']
            if myAuth:
                self.logger.info('Login-State checked - Result: Logged ON')
                logline = str(self.shtime.now())[0:19] + ' Login-State checked - Result: Logged ON'
                self._insert_protocoll_entry(logline)
                return True
            else:
                self.logger.info('Login-State checked - Result: Logged OFF')
                logline = str(self.shtime.now())[0:19] + ' Login-State checked - Result: Logged OFF'
                self._insert_protocoll_entry(logline)
                return False

        except Exception:
            self.logger.error('Login-State checked - Result: Logged OFF - try to login again')
            return False

    def _get_oauth_lists(self) -> list[dict]:
        try:
            session = getattr(self, '_alexa_session', None)
            if not self.login_state or session is None:
                raise AlexaLoginError(
                    'No active Alexa OAuth session. Log in through the plugin; cookies alone are insufficient.'
                )
            return session.get_lists()
        except AlexaLoginError as error:
            self.logger.error('Could not retrieve Alexa lists: %s', error)
            raise RuntimeError(str(error)) from error
        except (AlexapyError, aiohttp.ClientError, TimeoutError, OSError, ValueError) as error:
            message = f'Alexa OAuth list retrieval failed ({type(error).__name__}).'
            self.logger.error(message)
            raise RuntimeError(message) from error

    def get_list(self, type=''):
        if not self.login_state:
            return []
        myReturnList = []
        myHeader = {
            'Host': 'alexa.amazon.de',
            'User-Agent': 'Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:65.0) Gecko/20100101 Firefox/65.0',
            'Connection': 'keep-alive',
            'Content-Type': 'application/json; charset=UTF-8',
            'Accept-Language': 'en-US,en;q=0.5',
            'Referer': 'https://alexa.amazon.de/spa/index.html',
            'Origin': 'https://alexa.amazon.de',
            'DNT': '1',
        }
        _headers, cookies = self._get_request_credentials()
        mySession = requests.Session()
        mySession.cookies.update(cookies)
        response = mySession.get('https://' + self.host + '/api/namedLists?_=1', headers=myHeader, allow_redirects=True)
        myContent = response.content.decode()
        self.logger.warning('Lists loaded - content : {}'.format(myContent))
        self._insert_protocoll_entry('Lists loaded - content : {}'.format(myContent))

        myLists = json.loads(myContent)
        for mylistItem in myLists['lists']:
            actList = mylistItem['itemId']
            encoded_args = urlencode({'listIds': actList})
            myListUrl = (
                'https://'
                + self.host
                + '/api/namedLists/{0}/items?startTime=&endTime=&completed=&{1}&_=2'.format(actList, encoded_args)
            )
            myListResponse = mySession.get(myListUrl, headers=myHeader, allow_redirects=True)
            myListResponse = myListResponse.content.decode()
            myListResponse = json.loads(myListResponse)
            self.logger.warning('List-Entry loaded : {}'.format(myListResponse))
            self._insert_protocoll_entry('List-Entry loaded : {}'.format(myListResponse))
            for ListEntry in myListResponse['list']:
                if mylistItem['type'] == type:
                    myReturnList.append(
                        {
                            'value': ListEntry['value'].capitalize(),
                            'completed': ListEntry['completed'],
                            'version': ListEntry['version'],
                            'createdDateTime': ListEntry['createdDateTime'],
                            'updatedDateTime': ListEntry['updatedDateTime'],
                        }
                    )

        return myReturnList

    def receive_info_by_request(self, dvName: str, cmdName: str, mValue: Any) -> tuple[int, dict[str, Any]]:
        """Read JSON information for the selected device using a commandlet URL.

        :param dvName: Target device name.
        :param cmdName: Information commandlet name.
        :param mValue: URL placeholder value.
        :return: Successful HTTP status and JSON object.
        """
        if self.Echos is None:
            raise ValueError('No Alexa devices are loaded.')
        actEcho = self.Echos.get(dvName)
        if actEcho is None:
            raise ValueError(f'No Echo named {dvName} was found.')
        _description, path, _payload = self.load_command_let(cmdName)
        myUrl = self.parse_url(
            'https://' + self.host + path,
            mValue,
            actEcho.serialNumber,
            actEcho.family,
            actEcho.deviceType,
            actEcho.deviceOwnerCustomerId,
        )
        headers, cookies = self._get_request_credentials()
        with requests.Session() as session:
            session.cookies.update(cookies)
            response = session.get(myUrl, headers=headers, allow_redirects=False, timeout=30)
            if not 200 <= response.status_code < 300:
                raise RuntimeError(f'Amazon player information request returned HTTP {response.status_code}.')
            try:
                data = response.json()
            except ValueError as err:
                raise RuntimeError('Amazon player information response was not valid JSON.') from err
            if not isinstance(data, dict):
                raise RuntimeError('Amazon player information response was not a JSON object.')
            return response.status_code, data

    def _get_adjusted_volume(self, device_name: str, delta: Any) -> int | float:
        try:
            adjustment = int(str(delta).strip())
        except ValueError as err:
            raise ValueError('VolumeAdj requires a whole-number delta, such as +5 or -5.') from err
        if self.Echos is None:
            raise ValueError('No Alexa devices are loaded.')
        _status, data = self.receive_info_by_request(device_name, 'LoadPlayerInfo', '')
        player_info = data.get('playerInfo')
        if not isinstance(player_info, dict):
            raise RuntimeError('Amazon did not return player information for the current volume.')
        volume_data = player_info.get('volume')
        if not isinstance(volume_data, dict):
            raise RuntimeError('Amazon did not return the current volume.')
        volume = volume_data.get('volume')
        if isinstance(volume, bool) or not isinstance(volume, (int, float)) or not 0 <= volume <= 100:
            raise RuntimeError('Amazon did not return a valid current volume between 0 and 100.')
        self.Echos.get(device_name).playerinfo = player_info
        return max(0, min(100, volume + adjustment))

    def get_last_alexa(self) -> str:
        """Return the Echo name for the latest usable voice command, or raise on failure."""
        try:
            session = getattr(self, '_alexa_session', None)
            if not self.login_state or session is None:
                raise AlexaLoginError(
                    'No active Alexa OAuth session. Log in through the plugin; cookies alone are insufficient.'
                )
            devices = getattr(self, 'Echos', None)
            if devices is None:
                raise AlexaLoginError('The Echo device list is not loaded. Refresh the device list first.')
            serial = session.get_last_device_serial()
            name = devices.get_Device_by_Serial(serial)
            if not isinstance(name, str) or not name.strip():
                raise AlexaLoginError('The last voice-command device is not in the Echo device list. Refresh the list.')
            return name
        except AlexaLoginError as error:
            self.logger.error('Could not retrieve LastAlexa: %s', error)
            raise RuntimeError(str(error)) from error
        except (AlexapyError, aiohttp.ClientError, TimeoutError, OSError, ValueError) as error:
            message = f'LastAlexa voice-history retrieval failed ({type(error).__name__}).'
            self.logger.error(message)
            raise RuntimeError(message) from error

    def _is_last_alexa_query(self, payload: object, url: str) -> bool:
        return isinstance(payload, dict) and (
            payload.get('query') == 'LastAlexa' or (not payload and url.split('?', 1)[0] == '/api/activities')
        )

    def _prepare_command_value(self, value: Any, *, transliterate: bool = True) -> str:
        def resolve_reference(match: re.Match[str]) -> str:
            item_path = match.group(1)
            item = self.items.return_item(item_path)
            if item is None:
                raise ValueError(f'Item {item_path} was not found.')
            text = str(item())
            return text.replace('.', ',') if item._type == 'num' else text

        text = re.sub(r'#([^#]+?)/#', resolve_reference, str(value))
        return self.replace_mutated_vowel(text) if transliterate else text

    def send_cmd(self, dvName, cmdName, mValue, path=None):
        actEcho = None
        try:
            actEcho = self.Echos.get(dvName)
        except Exception:
            self.logger.warning('found no Echo with Name : {}'.format(dvName))
            self._insert_protocoll_entry('found no Echo with Name : {}'.format(dvName))
            return
        if actEcho is None:
            self.logger.warning('found no Echo with Name : {}'.format(dvName))
            self._insert_protocoll_entry('found no Echo with Name : {}'.format(dvName))
            return

        try:
            _description, myUrl, myDict = self.load_command_let(cmdName, path)
        except (OSError, ValueError, RuntimeError, requests.RequestException) as err:
            self.logger.warning('Could not prepare command %s: %s', cmdName, err)
            self._insert_protocoll_entry(f'Could not prepare command {cmdName}: {err}')
            return

        if myDict.get('type') == 'VolumeLevelCommand':
            with self._volume_locks_lock:
                lock = self._volume_locks.get(actEcho.serialNumber)
                if lock is None:
                    lock = RLock()
                    self._volume_locks[actEcho.serialNumber] = lock
            with lock:
                return self._send_command_payload(actEcho, dvName, cmdName, mValue, myUrl, myDict)
        return self._send_command_payload(actEcho, dvName, cmdName, mValue, myUrl, myDict)

    def _send_command_payload(
        self, actEcho: Echo, dvName: str, cmdName: str, mValue: Any, myUrl: str, myDict: dict[str, Any]
    ) -> int | None:
        volume_level = None

        try:
            if self._is_last_alexa_query(myDict, myUrl):
                raise ValueError('LastAlexa is a read-only query. Use get_last_alexa() or the web Test button.')
            sequence = myDict.get('sequenceJson')
            if isinstance(sequence, str):
                sequence = json.loads(sequence)
            node = sequence.get('startNode') if isinstance(sequence, dict) else None
            music_search = isinstance(node, dict) and node.get('type') == 'Alexa.Music.PlaySearchPhrase'
            mValue = self._prepare_command_value(mValue, transliterate=not music_search)
            if music_search and not mValue.strip():
                raise ValueError('Enter a station name or music search phrase.')
            if myUrl.startswith('/api/tunein/queue-and-play?') and 'guideId=<mValue>' in myUrl:
                mValue = mValue.strip().lower()
                if not re.fullmatch(r's[0-9]+', mValue):
                    raise ValueError('Enter a TuneIn station ID such as s96141; use TuneInNew for a station name.')
            relative_volume = myDict.get('type') == 'VolumeLevelCommand' and (
                'volumeDelta' in myDict
                or ('volumeadj' in cmdName.lower() and myDict.get('volumeLevel') in ('<nValue>', '<mValue>'))
            )
            if relative_volume and myDict.get('volumeLevel') == '<nValue>':
                mValue = str(int(mValue))
            postfields = self.parse_json(
                myDict, mValue, actEcho.serialNumber, actEcho.family, actEcho.deviceType, actEcho.deviceOwnerCustomerId
            )
            if myDict.get('type') == 'VolumeLevelCommand':
                fields = json.loads(postfields)
                if relative_volume:
                    delta = fields.pop('volumeDelta', fields.get('volumeLevel'))
                    fields['volumeLevel'] = self._get_adjusted_volume(dvName, delta)

                volume_level = fields.get('volumeLevel')
                postfields = json.dumps(fields, allow_nan=False)
        except (OSError, ValueError, RuntimeError, requests.RequestException) as err:
            self.logger.warning('Could not prepare command %s: %s', cmdName, err)
            self._insert_protocoll_entry(f'Could not prepare command {cmdName}: {err}')
            return
        # complete the URL
        myUrl = 'https://' + self.host + myUrl

        # replace the placeholders in URL
        myUrl = self.parse_url(
            myUrl, mValue, actEcho.serialNumber, actEcho.family, actEcho.deviceType, actEcho.deviceOwnerCustomerId
        )

        # replace the placeholders in Payload
        myHeaders, cookies = self._get_request_credentials()

        logline = str(self.shtime.now())[0:19] + ' sending command to "{}" payload {}'.format(dvName, postfields)
        self._insert_protocoll_entry(logline)

        try:
            myStatus, myRespHeader, myRespCookie, myContent = self.send_post_request(
                myUrl, myHeaders, cookies, postfields
            )
        except requests.RequestException as err:
            self.logger.warning('Could not send command %s: %s', cmdName, err)
            self._insert_protocoll_entry(f'Could not send command {cmdName}: {err}')
            return

        myResult = myStatus

        logline = str(self.shtime.now())[0:19] + ' Result of sending Command : {}'.format(myResult)
        self._insert_protocoll_entry(logline)

        if 200 <= myResult < 300:
            self.logger.info('Status of send_cmd: %d' % myResult)
            if isinstance(volume_level, (int, float)) and not isinstance(volume_level, bool):
                volume_data = actEcho.playerinfo.get('volume')
                if not isinstance(volume_data, dict):
                    volume_data = {}
                volume_data['volume'] = volume_level
                actEcho.playerinfo['volume'] = volume_data

        else:
            self.logger.warning('itemStatus of send_cmd: {}: {}'.format(myResult, myContent))
            self._insert_protocoll_entry(f'Command {cmdName} failed (HTTP {myResult}): {myContent}')

        return myResult

    def get_devices_by_request(self):
        try:
            myHeader = {
                'DNT': '1',
                'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10.13; rv:60.0) Gecko/20100101 Firefox/60.0',
                'Connection': 'keep-alive',
            }
            _headers, cookies = self._get_request_credentials()
            mySession = requests.Session()
            mySession.cookies.update(cookies)
            response = mySession.get(
                'https://alexa.amazon.de/api/devices-v2/device?cached=false', headers=myHeader, allow_redirects=True
            )

            myContent = response.content.decode()
            myHeader = response.headers
            myDict = json.loads(myContent)
            mySession.close()
            myDevices = EchoDevices()

            self.logger.info('Status of get_devices_by_request: %d' % response.status_code)

        except Exception as err:
            self.logger.error('Error while getting Devices: %s' % err)
            return None

        for device in myDict['devices']:
            # if deviceFamily == 'WHA' or deviceFamily == 'VOX' or deviceFamily == 'FIRE_TV' or deviceFamily == 'TABLET':
            #    continue
            try:
                actName = device['accountName']
                myDevices.put(Echo(actName))

                actDevice = myDevices.get(actName)
                actDevice.serialNumber = device['serialNumber']
                actDevice.deviceType = device['deviceType']
                actDevice.family = device['deviceFamily']
                actDevice.name = device['accountName']
                actDevice.deviceOwnerCustomerId = device['deviceOwnerCustomerId']
            except Exception as err:
                self.logger.debug('Error while getting Devices: %s' % err)
                myDevices = None

        return myDevices

    def read_cookie_file(self, cookiefile):
        CookieFile = ''
        try:
            with open(cookiefile, 'r') as fp:
                for line in fp:
                    CookieFile += line
            fp.close()
        except Exception:
            self.logger.debug('Cookiefile could not be opened %s' % cookiefile)

        return CookieFile

    def parse_cookie_file(self, cookiefile):
        """Load cookiefile and publish its cookies and CSRF token atomically.

        :param cookiefile: Path to the Netscape cookie file.
        :return: The loaded CSRF token.
        """
        cookies, csrf = self._read_cookie_file(cookiefile)
        self._publish_credentials(cookies, csrf)
        return csrf

    def _read_cookie_file(self, cookiefile: str) -> tuple[dict[str, str], str]:
        cookies: dict[str, str] = {}
        csrf = 'N/A'
        try:
            with open(cookiefile, 'r') as fp:
                for line in fp:
                    if line.find('amazon.de') < 0:
                        continue

                    lineFields = line.strip().split('\t')
                    if len(lineFields) >= 7:
                        if lineFields[2] == '/':
                            cookies[lineFields[5]] = lineFields[6]

                        if lineFields[5] == 'csrf':
                            csrf = lineFields[6]
            fp.close()
        except Exception:
            self.logger.debug('Cookiefile could not be opened %s' % cookiefile)

        return cookies, csrf

    def parse_url(
        self, myDummy: str, mValue: Any, serialNumber: str, familiy: str, deviceType: str, deviceOwnerCustomerId: str
    ) -> str:
        """Replace URL placeholders with percent-encoded values.

        :param myDummy: URL template.
        :param mValue: Value to substitute.
        :param serialNumber: Target device serial number.
        :param familiy: Target device family.
        :param deviceType: Target device type.
        :param deviceOwnerCustomerId: Target device owner.
        :return: URL with encoded placeholder values.
        """
        myDummy = myDummy.strip()
        myDummy = myDummy.replace('"<nValue>"', quote(str(mValue), safe=''))
        replacements = {
            '<mValue>': str(mValue),
            '<nValue>': str(mValue),
            '<serialNumber>': serialNumber,
            '<familiy>': familiy,
            '<deviceType>': deviceType,
            '<deviceOwnerCustomerId>': deviceOwnerCustomerId,
        }
        for placeholder, replacement in replacements.items():
            myDummy = myDummy.replace(placeholder, quote(replacement, safe=''))
        return myDummy

    def parse_json(
        self,
        myDict: dict[str, Any],
        mValue: Any,
        serialNumber: str,
        familiy: str,
        deviceType: str,
        deviceOwnerCustomerId: str,
    ) -> str:
        """Replace command placeholders and encode only sequenceJson as a JSON string.

        :param myDict: Command payload.
        :param mValue: Value to substitute.
        :param serialNumber: Target device serial number.
        :param familiy: Target device family.
        :param deviceType: Target device type.
        :param deviceOwnerCustomerId: Target device owner.
        :return: Serialized JSON request body.
        """
        replacements = {
            '<mValue>': str(mValue),
            '<nValue>': str(mValue),
            '<serialNumber>': serialNumber,
            '<familiy>': familiy,
            '<deviceType>': deviceType,
            '<deviceOwnerCustomerId>': deviceOwnerCustomerId,
        }

        def substitute(value: Any) -> Any:
            if isinstance(value, dict):
                return {key: substitute(child) for key, child in value.items()}
            if isinstance(value, list):
                return [substitute(child) for child in value]
            if isinstance(value, str):
                if value == '<nValue>':
                    number = json.loads(str(mValue))
                    if isinstance(number, bool) or not isinstance(number, (int, float)):
                        raise ValueError('The <nValue> placeholder requires a number.')
                    return number
                for placeholder, replacement in replacements.items():
                    value = value.replace(placeholder, replacement)
            return value

        payload = dict(myDict)
        if isinstance(payload.get('sequenceJson'), str):
            payload['sequenceJson'] = json.loads(payload['sequenceJson'])
        payload = substitute(payload)
        if isinstance(payload.get('sequenceJson'), dict):
            payload['sequenceJson'] = json.dumps(payload['sequenceJson'], allow_nan=False)
        return json.dumps(payload, sort_keys=True, allow_nan=False)

    def create_request_header(self):
        with self._credentials_lock:
            csrf = self.csrf
        myheaders = {
            'Host': self.host,
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10.13; rv:60.0) Gecko/20100101 Firefox/60.0',
            'Accept': '*/*',
            'Accept-Encoding': 'deflate, gzip',
            'DNT': '1',
            'Content-Type': 'application/json; charset=UTF-8',
            'Accept-Language': 'de,nl-BE;q=0.8,en-US;q=0.5,en;q=0.3',
            'Referer': 'https://' + self.host + '/spa/index.html',
            'Origin': 'https://' + self.host,
            'csrf': csrf,
            'Cache-Control': 'no-cache',
        }
        return myheaders

    def _get_request_credentials(self) -> tuple[dict[str, str], dict[str, str]]:
        with self._credentials_lock:
            return self.create_request_header(), dict(self.cookie)

    def _publish_credentials(self, cookies: dict[str, str], csrf: str) -> None:
        with self._credentials_lock:
            self.cookie = dict(cookies)
            self.csrf = csrf

    def load_command_let(self, cmdName, path=None):
        if path is None:
            path = os.path.join(self.sh.get_basedir(), 'plugins', 'alexarc4shng', 'cmd')
        fields = {}
        with open(os.path.join(path, cmdName + '.cmd'), encoding='utf-8') as file:
            for line in file:
                key, separator, value = line.rstrip('\r\n').partition('|')
                if separator:
                    fields[key] = value
        if not fields.get('apiurl') or 'json' not in fields:
            raise ValueError(f'Commandlet {cmdName} requires apiurl and json fields.')
        payload = json.loads(fields['json'])
        if not isinstance(payload, dict):
            raise ValueError(f'Commandlet {cmdName} requires a JSON object.')
        return fields.get('description', ''), fields['apiurl'], payload

    def load_cmd_list(self):
        retValue = []

        files = os.listdir(self.sh.get_basedir() + '/plugins/alexarc4shng/cmd/')
        for line in files:
            try:
                line = line.split('.')
                if line[1] == 'cmd':
                    newCmd = {'Name': line[0]}
                    retValue.append(newCmd)
            except Exception:
                pass

        return json.dumps(retValue)

    def check_json(self, payload):
        try:
            json.loads(payload)
            return 'Json OK'
        except Exception as err:
            return 'Json - Not OK - ' + err.args[0]

    def delete_cmd_let(self, name):
        result = ''
        try:
            os.remove(self.sh.get_basedir() + '/plugins/alexarc4shng/cmd/' + name + '.cmd')
            result = 'Status:OK\n'
            result += 'value1:File deleted\n'
        except Exception as err:
            result = 'Status:failure\n'
            result += 'value1:Error - ' + err.args[1] + '\n'

        ##################
        # prepare Response
        ##################
        myResult = result.splitlines()
        myResponse = []
        newEntry = dict()
        for line in myResult:
            myFields = line.split(':')
            newEntry[myFields[0]] = myFields[1]

        myResponse.append(newEntry)
        ##################
        return json.dumps(myResponse, sort_keys=True)

    def test_cmd_let(self, selectedDevice, txtValue, txtDescription, txt_payload, txtApiUrl):
        JsonResult = self.check_json(txt_payload)
        if JsonResult != 'Json OK':
            return json.dumps([{'Status': 'failure', 'value1': JsonResult}])
        if self._is_last_alexa_query(json.loads(txt_payload), txtApiUrl):
            try:
                name = self.get_last_alexa()
            except RuntimeError as error:
                return json.dumps([{'Status': 'failure', 'value1': str(error)}])
            return json.dumps([{'Status': 'OK', 'value1': f'Last Alexa: {name}'}])
        try:
            with tempfile.TemporaryDirectory(prefix='alexarc4shng-command-') as directory:
                saved = self.save_cmd_let('test', txtDescription, txt_payload, txtApiUrl, directory)
                if json.loads(saved)[0]['Status'] != 'OK':
                    return saved
                retVal = self.send_cmd(selectedDevice, 'test', txtValue, directory)
        except (OSError, ValueError, requests.RequestException) as err:
            self.logger.warning('Could not test command: %s', err)
            return json.dumps([{'Status': 'failure', 'value1': str(err)}])
        success = isinstance(retVal, int) and 200 <= retVal < 300
        message = f'HTTP {retVal}' if retVal is not None else 'No command was sent; see Communication Protocol.'
        return json.dumps([{'Status': 'OK' if success else 'failure', 'value1': message}])

    def load_cmd_2_webIf(self, txtCmdName):
        try:
            myDescription, myUrl, myDict = self.load_command_let(txtCmdName, None)
        except (OSError, ValueError) as err:
            self.logger.warning('Could not load commandlet %s: %s', txtCmdName, err)
            return json.dumps([{'Status': 'failure', 'value1': str(err)}])
        return json.dumps(
            [{'Status': 'OK', 'Description': myDescription, 'myUrl': myUrl, 'payload': json.dumps(myDict)}],
            sort_keys=True,
        )

    def save_cmd_let(self, name, description, payload, ApiURL, path=None):
        if path is None:
            path = self.sh.get_basedir() + '/plugins/alexarc4shng/cmd/'

        result = ''
        if ApiURL[0:1] != '/':
            ApiURL = '/' + ApiURL

        JsonResult = self.check_json(payload)
        if JsonResult != 'Json OK':
            result = 'Status:failure\n'
            result += 'value1:' + JsonResult + '\n'

        else:
            try:
                myDict = json.loads(payload)
                myDump = json.dumps(myDict)
                description = description.replace('\r', ' ')
                description = description.replace('\n', ' ')
                with open(os.path.join(path, name + '.cmd'), 'w', encoding='utf-8') as file:
                    file.write('apiurl|' + ApiURL + '\n')
                    file.write('description|' + description + '\n')
                    file.write('json|' + myDump + '\n')

                result = 'Status:OK\n'
                result += 'value1:' + JsonResult + '\n'
                result += 'value2:Saved Commandlet\n'
            except (OSError, ValueError) as err:
                self.logger.warning('Could not save commandlet %s: %s', name, err)
                return json.dumps([{'Status': 'failure', 'value1': str(err)}])

        ##################
        # prepare Response
        ##################
        myResult = result.splitlines()
        myResponse = []
        newEntry = dict()
        for line in myResult:
            myFields = line.split(':')
            newEntry[myFields[0]] = myFields[1]

        myResponse.append(newEntry)
        ##################
        return json.dumps(myResponse, sort_keys=True)

    def send_get_request(self, url='', myHeader='', Cookie=''):
        mySession = requests.Session()
        mySession.cookies.update(Cookie)
        response = mySession.get(url, headers=myHeader, allow_redirects=True)
        return response.status_code, response.headers, response.cookies, response.content.decode(), response.url

    def send_post_request(self, url='', myHeader='', Cookie='', postdata=''):
        with requests.Session() as mySession:
            mySession.cookies.update(Cookie)
            response = mySession.post(url, headers=myHeader, data=postdata, allow_redirects=True, timeout=30)
            return response.status_code, response.headers, mySession.cookies, response.content.decode()

    def parse_response_cookie_2_txt(self, cookie, CollectingTxtCookie):
        for c in cookie:
            if c.domain != '':
                CollectingTxtCookie += (
                    c.domain
                    + '\t'
                    + str(c.domain_specified)
                    + '\t'
                    + c.path
                    + '\t'
                    + str(c.secure)
                    + '\t'
                    + str(c.expires)
                    + '\t'
                    + c.name
                    + '\t'
                    + c.value
                    + '\r\n'
                )
        return CollectingTxtCookie

    def parse_response_cookie(self, cookie, CollectingCookie):
        for c in cookie:
            CollectingCookie[c.name] = c.value
        return CollectingCookie

    def collect_postdata(self, content):
        content = str(content.replace('hidden', '\r\nhidden'))
        postdata = {}
        myFile = content.splitlines()
        for myLine in myFile:
            if 'hidden' in myLine:
                data = re.findall(r'hidden.*name="([^"]+).*value="([^"]+).*/', myLine)
                if len(data) > 0:
                    postdata[data[0][0]] = data[0][1]

        postdata['showPasswordChecked'] = 'false'
        return postdata

    def _login_with_alexapy(self) -> list[str]:
        with self._login_lock:
            return self._login_with_alexapy_locked()

    def _login_with_alexapy_locked(self) -> list[str]:
        def preserve_existing_session() -> None:
            with self._credentials_lock:
                has_cookie = bool(self.cookie)
            self.login_state = has_cookie and self.check_login_state()
            if self.login_state:
                self.logger.warning('Alexa login refresh failed; retaining the validated existing session')

        if not self.credentials or ':' not in self.credentials:
            preserve_existing_session()
            self.logger.warning('Alexa credentials are missing or invalid')
            return ['Alexa credentials are missing or invalid.']

        username, password = self.credentials.split(':', 1)
        if not username.strip() or not password:
            preserve_existing_session()
            self.logger.warning('Alexa credentials are missing or invalid')
            return ['Alexa credentials are missing or invalid.']
        previous_session = getattr(self, '_alexa_session', None)
        candidate_session = AlexaSession()
        committed = False
        try:
            try:
                cookies = authenticate(self.host, username, password, self.mfa_Secret or '', candidate_session)
            except AlexaLoginError as err:
                self.logger.warning('Alexa login failed: %s', err)
                preserve_existing_session()
                return [str(err)]
            except (AlexapyError, aiohttp.ClientError, TimeoutError, OSError, ValueError) as err:
                self.logger.error('Alexa login failed: %s', type(err).__name__)
                preserve_existing_session()
                return ['Alexa login failed. Check the plugin log for the error type.']

            if not self._check_cookie_login_state(cookies):
                preserve_existing_session()
                return ['Amazon did not validate the Alexa session.']

            temporary_path = None
            try:
                directory = os.path.dirname(os.path.abspath(self.cookiefile))
                with tempfile.NamedTemporaryFile(
                    mode='w', encoding='utf-8', dir=directory, delete=False
                ) as cookie_file:
                    temporary_path = cookie_file.name
                    cookie_file.write('# AlexaRc4shNG HTTP Cookie File\n')
                    for name, value in cookies.items():
                        if any(char in name or char in value for char in '\t\r\n'):
                            raise ValueError('Invalid characters in Alexa cookie')
                        cookie_file.write(f'{self.host}\tFALSE\t/\tTRUE\t0\t{name}\t{value}\n')
                os.replace(temporary_path, self.cookiefile)
                temporary_path = None
            except (OSError, ValueError) as err:
                preserve_existing_session()
                self.logger.error('Could not save Alexa cookies: %s', type(err).__name__)
                return ['Could not save Alexa cookies. Check the plugin log.']
            finally:
                if temporary_path is not None:
                    try:
                        os.unlink(temporary_path)
                    except OSError as err:
                        self.logger.warning('Could not remove temporary Alexa cookie file: %s', err)

            with self._credentials_lock:
                self._publish_credentials(cookies, cookies['csrf'])
                self.login_state = True
                self._alexa_session = candidate_session
                committed = True
            try:
                with open(self.update_file, 'w', encoding='utf-8') as update_file:
                    update_file.write(f'{time.time()}\n')
            except OSError as err:
                self.logger.error('Could not write Alexa login update file: %s', err)
            self.logger.info('Alexa login succeeded')
            return ['login state : True']
        finally:
            if not committed:
                self._close_oauth_session(candidate_session)
            elif previous_session is not None:
                self._close_oauth_session(previous_session)

    def _close_oauth_session(self, session: AlexaSession) -> None:
        try:
            session.close()
        except (TimeoutError, OSError, RuntimeError) as error:
            self.logger.error('Could not close Alexa OAuth session: %s', type(error).__name__)

    def _close_alexa_session(self) -> None:
        with self._login_lock:
            session = getattr(self, '_alexa_session', None)
            if session is not None:
                try:
                    self._close_oauth_session(session)
                finally:
                    self._alexa_session = None

    def auto_login_by_request(self):
        if self.credentials == '':
            return False
        if self.credentials != '':
            dummy = self.credentials.split(':')
            user = dummy[0]
            pwd = dummy[1]
        myResults = []
        myCollectionTxtCookie = ''
        myCollectionCookie = {}

        def finish_login_attempt() -> list[str]:
            for entry in myResults:
                logline = str(self.shtime.now())[0:19] + ' ' + entry
                self._insert_protocoll_entry(logline)
            return myResults

        ####################################################
        # Start Step 1 - get Page without Post-Fields
        ####################################################
        myHeaders = {
            'Accept-Language': 'de,en-US;q=0.7,en;q=0.3',
            'DNT': '1',
            'Upgrade-Insecure-Requests': '1',
            'Connection': 'keep-alive',
            'Content-Type': 'text/plain;charset=UTF-8',
            'User-Agent': 'Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:65.0) Gecko/20100101 Firefox/65.0',
            'Accept-Encoding': 'gzip, deflate, br',
        }
        myStatus, myRespHeader, myRespCookie, myContent, myLocation = self.send_get_request(
            'https://' + self.host + '/spa/index.html', myHeaders
        )
        myCollectionTxtCookie = self.parse_response_cookie_2_txt(myRespCookie, myCollectionTxtCookie)
        myCollectionCookie = self.parse_response_cookie(myRespCookie, myCollectionCookie)
        PostData = self.collect_postdata(myContent)

        actSessionID = myRespCookie['session-id']

        self.logger.info('Status of Auto-Login First Step: %d' % myStatus)
        myResults.append('HTTP : ' + str(myStatus) + '- Step 1 - get Session-ID')
        ####################################################
        # Start Step 2 - login with form
        ####################################################
        myHeaders = {
            'User-Agent': 'Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:65.0) Gecko/20100101 Firefox/65.0',
            'Accept-Language': 'de,en-US;q=0.7,en;q=0.3',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'DNT': '1',
            'Upgrade-Insecure-Requests': '1',
            'Connection': 'keep-alive',
            'Content-Type': 'application/x-www-form-urlencoded',
            'Accept-Encoding': 'gzip, deflate, br',
            'Referer': myLocation,
        }
        newUrl = 'https://www.amazon.de' + '/ap/signin/' + actSessionID

        myStatus, myRespHeader, myRespCookie, myContent = self.send_post_request(
            newUrl, myHeaders, myCollectionCookie, PostData
        )
        myCollectionTxtCookie = self.parse_response_cookie_2_txt(myRespCookie, myCollectionTxtCookie)
        myCollectionCookie = self.parse_response_cookie(myRespCookie, myCollectionCookie)
        PostData = self.collect_postdata(myContent)

        # actSessionID = myRespCookie['session-id']

        self.logger.info('Status of Auto-Login Second Step: %d' % myStatus)
        myResults.append('HTTP : ' + str(myStatus) + '- Step 2 - login blank to get referer')
        if myStatus != 200:
            self.logger.error('Auto-login step 2 failed with HTTP status %d', myStatus)
            self.login_state = False
            return finish_login_attempt()

        ####################################################
        # Start Step 3 - login with form
        ####################################################
        myHeaders = {
            'User-Agent': 'Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:65.0) Gecko/20100101 Firefox/65.0',
            'Accept-Language': 'de,en-US;q=0.7,en;q=0.3',
            'Accept': '*/*',
            'DNT': '1',
            'Accept-Encoding': 'gzip, deflate, br',
            'Connection': 'keep-alive',
            'Upgrade-Insecure-Requests': '1',
            'Content-Type': 'application/x-www-form-urlencoded',
            'Host': 'www.amazon.de',
            'Referer': 'https://www.amazon.de/ap/signin/' + actSessionID,
        }

        newUrl = 'https://www.amazon.de/ap/signin'

        PostData['email'] = user
        PostData['password'] = pwd

        # If MFA Secret is Set - try with MFA
        if self.mfa_Secret and not self.ImportPyOTPError:
            self.logger.info("Plugin '{}': Try to login via MFA".format(self.get_fullname()))
            self.mfa_Secret = self.mfa_Secret.replace(' ', '')
            totp = pyotp.TOTP(self.mfa_Secret)
            mfaCode = totp.now()
            PostData['password'] += mfaCode
            myResults.append('MFA  : use MFA/OTP')

        myStatus, myRespHeader, myRespCookie, myContent = self.send_post_request(
            newUrl, myHeaders, myCollectionCookie, PostData
        )
        myCollectionTxtCookie = self.parse_response_cookie_2_txt(myRespCookie, myCollectionTxtCookie)
        myCollectionCookie = self.parse_response_cookie(myRespCookie, myCollectionCookie)
        PostData = self.collect_postdata(myContent)

        self.logger.info('Status of Auto-Login third Step: %d' % myStatus)

        myResults.append('HTTP : ' + str(myStatus) + '- Step 3 - login with credentials')
        if myStatus != 200:
            self.logger.error('Auto-login step 3 failed with HTTP status %d', myStatus)
            self.login_state = False
            return finish_login_attempt()

        #################################################################
        ## done - third Step - logged in now go an get the goal (csrf)
        #################################################################

        myHeaders = {
            'User-Agent': 'Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:65.0) Gecko/20100101 Firefox/65.0',
            'Accept-Language': 'de,en-US;q=0.7,en;q=0.3',
            'DNT': '1',
            'Connection': 'keep-alive',
            'Accept-Encoding': 'gzip, deflate',
            'Referer': 'https://' + self.host + '/spa/index.html',
            'Origin': 'https://' + self.host,
        }
        Url = 'https://' + self.host + '/templates/oobe/d-device-pick.handlebars'
        # Url = 'https://'+self.host+'/api/language'

        myStatus, myRespHeader, myRespCookie, myContent, myLocation = self.send_get_request(
            Url, myHeaders, myCollectionCookie
        )
        myCollectionTxtCookie = self.parse_response_cookie_2_txt(myRespCookie, myCollectionTxtCookie)
        myCollectionCookie = self.parse_response_cookie(myRespCookie, myCollectionCookie)

        myResults.append('HTTP : ' + str(myStatus) + '- Step 4 - get csrf')
        self.logger.info('Status of Auto-Login fourth Step: %d' % myStatus)
        if myStatus != 200:
            self.logger.error('Auto-login step 4 failed with HTTP status %d', myStatus)
            self.login_state = False
            return finish_login_attempt()

        ####################################################
        # check the csrf
        ####################################################
        myCsrf = self.search(myCollectionCookie, 'csrf')
        if myCsrf is not None:
            myResults.append('check CSRF- Step 5 - got good csrf')
            self.logger.info('Status of Auto-Login fifth Step - got CSRF: %s' % myCsrf)
        else:
            myResults.append('check CSRF- Step 5 - got no CSRF')
            self.logger.info('Status of Auto-Login fifth Step - got no CSRF')

        ####################################################
        # validate the new cookie before replacing the current cookie file
        ####################################################
        self.login_state = self._check_cookie_login_state(myCollectionCookie)
        if not self.login_state:
            myResults.append('login state : False')
            self.logger.error('Auto-login session validation failed')
            return finish_login_attempt()

        try:
            with open(self.cookiefile, 'w') as myFile:
                myFile.write('# AlexaRc4shNG HTTP Cookie File' + '\r\n')
                myFile.write('# https://www.smarthomeng.de/user/' + '\r\n')
                myFile.write('# This file was generated by alexarc4shng@smarthomeNG! Edit at your own risk.' + '\r\n')
                myFile.write('# ---------------------------------------------------------------------------\r\n')
                for line in myCollectionTxtCookie.splitlines():
                    myFile.write(line + '\r\n')
        except OSError as err:
            self.login_state = False
            self.logger.error('Could not write Alexa cookie file %s: %s', self.cookiefile, err)
            myResults.append('cookieFile- Step 6 - error while writing new cookie-File')

            return finish_login_attempt()

        myResults.append('cookieFile- Step 6 - creation done')
        self._publish_credentials(myCollectionCookie, myCsrf or 'N/A')

        mytime = time.time()
        try:
            with open(self.update_file, 'w') as update_file:
                update_file.write(str(mytime) + '\r\n')
        except OSError as err:
            self.logger.error('Could not write Alexa login update file %s: %s', self.update_file, err)

        myResults.append('login state : True')
        return finish_login_attempt()

    def log_off(self):
        """Log out remotely and always close the local OAuth session."""
        with self._login_lock:
            try:
                myUrl = 'https://' + self.host + '/logout'
                myHeaders = {
                    'DNT': '1',
                    'Connection': 'keep-alive',
                    'User-Agent': 'Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:65.0) Gecko/20100101 Firefox/65.0',
                }
                _headers, cookies = self._get_request_credentials()
                with requests.Session() as session:
                    session.cookies.update(cookies)
                    response = session.get(myUrl, headers=myHeaders, allow_redirects=True, timeout=30)
                    myStatus = response.status_code

                self.logger.info('Status of log_off: {}'.format(myStatus))
                if myStatus == 200:
                    logline = str(self.shtime.now())[0:19] + ' successfully logged off'
                    self._insert_protocoll_entry(logline)
                    return 'HTTP - ' + str(myStatus) + ' successfully logged off'
                self.logger.warning('Alexa logout returned HTTP %s', myStatus)
                return 'HTTP - ' + str(myStatus) + ' Error while logging off'
            finally:
                self.login_state = False
                self._close_alexa_session()

    ##############################################
    # Web-Interface
    ##############################################

    def init_webinterface(self):
        """ "
        Initialize the web interface for this plugin

        This method is only needed if the plugin is implementing a web interface
        """
        try:
            self.mod_http = Modules.get_instance().get_module('http')  # try/except to handle disabled http module
        except Exception:
            self.mod_http = None
        if self.mod_http is None:
            self.logger.error("Plugin '{}': Not initializing the web interface".format(self.get_shortname()))
            return False

        # set application configuration for cherrypy
        webif_dir = self.path_join(self.get_plugin_dir(), 'webif')
        config = {
            '/': {'tools.staticdir.root': webif_dir},
            '/static': {'tools.staticdir.on': True, 'tools.staticdir.dir': 'static'},
        }

        # Register the web interface as a cherrypy app
        self.mod_http.register_webif(
            WebInterface(webif_dir, self),
            self.get_shortname(),
            config,
            self.get_classname(),
            self.get_instance_name(),
            description='',
        )

        return True


# ------------------------------------------
#    Webinterface of the plugin
# ------------------------------------------

import cherrypy
from jinja2 import Environment, FileSystemLoader


class WebInterface(SmartPluginWebIf):
    def __init__(self, webif_dir, plugin):
        """
        Initialization of instance of class WebInterface

        :param webif_dir: directory where the webinterface of the plugin resides
        :param plugin: instance of the plugin
        :type webif_dir: str
        :type plugin: object
        """
        self.logger = logging.getLogger(__name__)
        self.webif_dir = webif_dir
        self.plugin = plugin
        self.tplenv = self.init_template_environment()

    def render_template(self, tmpl_name, **kwargs):
        """

        Render a template and add vars needed gobally (for navigation, etc.)

        :param tmpl_name: Name of the template file to be rendered
        :param **kwargs: keyworded arguments to use while rendering

        :return: contents of the template after beeing rendered

        """
        tmpl = self.tplenv.get_template(tmpl_name)
        return tmpl.render(
            plugin_shortname=self.plugin.get_shortname(),
            plugin_version=self.plugin.get_version(),
            plugin_info=self.plugin.get_info(),
            p=self.plugin,
            **kwargs,
        )

    def set_cookie_pic(self, CookieOK=False):
        dstFile = self.plugin.sh.get_basedir() + '/plugins/alexarc4shng/webif/static/img/plugin_logo.png'
        srcGood = self.plugin.sh.get_basedir() + '/plugins/alexarc4shng/webif/static/img/alexa_cookie_good.png'
        srcBad = self.plugin.sh.get_basedir() + '/plugins/alexarc4shng/webif/static/img/alexa_cookie_bad.png'
        if os.path.isfile(dstFile):
            os.remove(dstFile)
        if CookieOK:
            if os.path.isfile(srcGood):
                os.popen('cp ' + srcGood + ' ' + dstFile)
        else:
            if os.path.isfile(srcBad):
                os.popen('cp ' + srcBad + ' ' + dstFile)

    @cherrypy.expose
    def index(self, reload=None):
        """
        Build index.html for cherrypy

        Render the template and return the html file to be delivered to the browser

        :return: contents of the template after beeing rendered
        """

        if self.plugin.login_state:
            self.set_cookie_pic(True)
        else:
            self.set_cookie_pic(False)

        log_file = ''
        for line in self.plugin.rotating_log:
            log_file += str(line) + '\n'

        myDevices = self.get_device_list()
        alexa_device_count = len(myDevices)

        login_info = (
            self.plugin.last_update_time
            + '<font color="green"><strong> ('
            + self.plugin.next_update_time
            + ')</strong>'
        )

        if self.plugin.cookiefile != '':
            cookie_txt = self.plugin.read_cookie_file(self.plugin.cookiefile)
        else:
            cookie_txt = ''
        oauth_session = getattr(self.plugin, '_alexa_session', None)
        return self.render_template(
            'index.html',
            device_list=myDevices,
            csrf_cookie=self.plugin.csrf,
            alexa_device_count=alexa_device_count,
            time_auto_login=login_info,
            log_file=log_file,
            cookie_txt=cookie_txt,
            pyotp_import_error=self.plugin.ImportPyOTPError,
            login_state=bool(self.plugin.login_state),
            oauth_available=oauth_session is not None and oauth_session.is_authenticated(),
            mfa_configured=bool((self.plugin.mfa_Secret or '').strip()),
        )

    @cherrypy.expose
    def get_lists_html(self) -> bytes:
        """Return both Alexa lists as JSON, or an explicit retrieval error for the web UI."""
        cherrypy.response.headers['Content-Type'] = 'application/json'
        cherrypy.response.headers['Cache-Control'] = 'no-store'
        try:
            lists = self.plugin._get_oauth_lists()
        except RuntimeError as error:
            return json.dumps({'success': False, 'error': str(error)}).encode('utf-8')
        return json.dumps({'success': True, 'lists': lists}).encode('utf-8')

    @cherrypy.expose
    def handle_mfa_html(self, data=None):
        txt_Result = {}
        myCommand = json.loads(data)
        myOrder = myCommand['Key']
        if myOrder == 'Step1':
            myUser = myCommand['data']['User']
            myPwd = myCommand['data']['Pwd']
            myResult = self.store_credentials_html('', myPwd, myUser, False, '', False)

            txt_Result['Status'] = 'OK'
            txt_Result['Step'] = myOrder
            txt_Result['data'] = {'Result': myResult}

        elif myOrder == 'Step3':
            myMFA = myCommand['data']['MFA']
            myMFA = myMFA.replace(' ', '')
            if len(myMFA) != 52:
                txt_Result['Status'] = 'ERROR'
                txt_Result['Step'] = myOrder
                txt_Result['data'] = {'Message': 'MFA - code has not correct length (should be 52)<br>Try again'}
            else:
                try:
                    totp = pyotp.TOTP(myMFA)
                    mfaCode = totp.now()
                    txt_Result['Status'] = 'OK'
                    txt_Result['Step'] = myOrder
                    txt_Result['data'] = {'OTPCode': mfaCode}
                except Exception:
                    txt_Result['Status'] = 'ERROR'
                    txt_Result['Step'] = myOrder
                    txt_Result['data'] = {
                        'Message': 'OTP could not calculated something seems to be wrong with the MFA<br>Try again'
                    }

        elif myOrder == 'Step5':
            myMFA = myCommand['data']['MFA']
            myMFA = myMFA.replace(' ', '')
            myUser = myCommand['data']['User']
            myPwd = myCommand['data']['Pwd']
            myResult = self.store_credentials_html('', myPwd, myUser, True, myMFA, False)
            if 'stored new config to filesystem' in myResult:
                txt_Result['Status'] = 'OK'
                txt_Result['Step'] = myOrder
                txt_Result['data'] = {'Result': myResult}
            else:
                txt_Result['Status'] = 'ERROR'
                txt_Result['Step'] = myOrder
                txt_Result['data'] = {'Message': 'could not store Credentials + MFA to /etc/plugin.yaml'}

        elif myOrder == 'Step6':
            if myCommand['data']['command'] == 'login':
                myResult = self.plugin._login_with_alexapy()
                txt_Result['Step'] = myOrder
                if myResult == ['login state : True']:
                    txt_Result['Status'] = 'OK'
                    txt_Result['data'] = {'Result': {'LoginState': True}}
                else:
                    error_detail = ''
                    if isinstance(myResult, list) and myResult:
                        error_detail = ' ' + myResult[-1]
                    txt_Result['Status'] = 'ERROR'
                    txt_Result['data'] = {
                        'Message': 'Amazon login failed. Check the plugin log for details.' + error_detail
                    }

        return json.dumps(txt_Result)

    @cherrypy.expose
    def log_off_html(self, txt_Result=None):
        txt_Result = self.plugin.log_off()
        return json.dumps(txt_Result)

    @cherrypy.expose
    def log_in_html(self, txt_Result=None):
        txt_Result = self.plugin._login_with_alexapy()
        return json.dumps(txt_Result)

    @cherrypy.expose
    def handle_buttons_html(
        self,
        txtValue=None,
        selectedDevice=None,
        txtButton=None,
        txt_payload=None,
        txtCmdName=None,
        txtApiUrl=None,
        txtDescription=None,
    ):
        if txtButton == 'BtnSave':
            result = self.plugin.save_cmd_let(txtCmdName, txtDescription, txt_payload, txtApiUrl)
        elif txtButton == 'BtnCheck':
            pass
        elif txtButton == 'BtnLoad':
            result = self.plugin.load_cmd_2_webIf(txtCmdName)
            pass
        elif txtButton == 'BtnTest':
            result = self.plugin.test_cmd_let(selectedDevice, txtValue, txtDescription, txt_payload, txtApiUrl)
        elif txtButton == 'BtnDelete':
            result = self.plugin.delete_cmd_let(txtCmdName)
        else:
            pass

        # return self.render_template("index.html",txtresult=result)
        return result

    @cherrypy.expose
    def build_cmd_list_html(self, reload=None):
        myCommands = self.plugin.load_cmd_list()
        return myCommands

    def get_device_list(self):
        if self.plugin.login_state:
            self.plugin.Echos = self.plugin.get_devices_by_request()

        Device_items = []
        try:
            myDevices = self.plugin.Echos.devices
            for actDevice in myDevices:
                newEntry = dict()
                Echo2Add = self.plugin.Echos.devices.get(actDevice)
                newEntry['name'] = Echo2Add.id
                newEntry['serialNumber'] = Echo2Add.serialNumber
                newEntry['family'] = Echo2Add.family
                newEntry['deviceType'] = Echo2Add.deviceType
                newEntry['deviceOwnerCustomerId'] = Echo2Add.deviceOwnerCustomerId
                Device_items.append(newEntry)

        except Exception as err:
            self.logger.debug('No devices found: {}'.format(err))

        return Device_items

    @cherrypy.expose
    def store_credentials_html(self, encoded='', pwd='', user='', store_2_config=None, mfa='', login=False):
        txt_Result = []
        myCredentials = user + ':' + pwd
        byte_credentials = base64.b64encode(myCredentials.encode('utf-8'))
        encoded = byte_credentials.decode('utf-8')
        txt_Result.append('encoded:' + encoded)
        txt_Result.append('Encoding done')
        conf_file = self.plugin.sh.get_basedir() + '/etc/plugin.yaml'
        if store_2_config:
            new_conf = ''
            with open(conf_file, 'r') as myFile:
                for line in myFile:
                    if line.find('alexa_credentials') > 0:
                        line = '    alexa_credentials: ' + encoded + '\r\n'
                    if line.find('mfa_secret') > 0:
                        line = '    mfa_secret: ' + mfa + '\r\n'
                    new_conf += line
            myFile.close()
            txt_Result.append('replaced credentials in temporary file')
            with open(conf_file, 'w') as myFile:
                for line in new_conf.splitlines():
                    myFile.write(line + '\r\n')
            myFile.close()
            txt_Result.append('stored new config to filesystem')
            self.plugin.credentials = myCredentials
            self.plugin.mfa_Secret = mfa.replace(' ', '')
        if login:
            if mfa != '' and not self.plugin.ImportPyOTPError:
                # Try to login asap with MFA
                self.plugin.mfa_Secret = mfa
            else:
                self.plugin.mfa_Secret = ''

            txt_Result_Login = self.plugin._login_with_alexapy()
            for entry in txt_Result_Login:
                txt_Result.append(entry)

        return json.dumps(txt_Result)

    @cherrypy.expose
    def storecookie_html(self, cookie_txt=None):
        txt_Result = {}
        myLines = bytes(cookie_txt, 'utf-8').decode('unicode_escape').replace('"', '').splitlines()
        #
        # Problem - different Handling of Cookies by Browser

        file = open('/tmp/cookie.txt', 'w')
        for line in myLines:
            if line != '':
                file.write(line + '\r\n')
        file.close()
        cookies, value1 = self.plugin._read_cookie_file('/tmp/cookie.txt')
        login_state = self.plugin._check_cookie_login_state(cookies)

        if login_state:
            self.set_cookie_pic(True)
        else:
            self.set_cookie_pic(False)

        if not login_state:
            # Cookies not found give back an error

            """
            tmpl = self.tplenv.get_template('index.html')
            return tmpl.render(plugin_shortname=self.plugin.get_shortname(), plugin_version=self.plugin.get_version(),
                           plugin_info=self.plugin.get_info(), p=self.plugin,
                           txt_Result='<font color="red"><i class="fas fa-exclamation-triangle"></i> Cookies are not saved missing csrf',
                           cookie_txt=cookie_txt,
                           csrf_cookie=value1)
            """
            txt_Result['data'] = {'Result': False}
            return json.dumps(txt_Result)

        # Store the Cookie-file for permanent use
        file = open(self.plugin.cookiefile, 'w')
        for line in myLines:
            file.write(line + '\r\n')
        file.close()

        self.plugin._publish_credentials(cookies, value1)
        self.plugin.login_state = True

        """
        tmpl = self.tplenv.get_template('index.html')
        return tmpl.render(plugin_shortname=self.plugin.get_shortname(), plugin_version=self.plugin.get_version(),
                           plugin_info=self.plugin.get_info(), p=self.plugin,
                           txt_Result='<font color="green"> <strong><i class="far fa-check-circle"></i> Cookies were saved - everything OK<strong>',
                           cookie_txt=cookie_txt,
                           csrf_cookie=value1,
                           device_list=myDevices,
                           alexa_device_count=alexa_device_count)
        """
        txt_Result['data'] = {'Result': True}
        return json.dumps(txt_Result)
