# !/usr/bin/env python
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #
# Copyright 2023 Michael Wenzel
# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #
#  AVM for SmartHomeNG.  https://github.com/smarthomeNG//
#
#  This plugin is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This plugin is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this plugin. If not, see <http://www.gnu.org/licenses/>.
# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #

"""Actions of the TR-064 interface used to read and set the values"""

# fmt: off
# Action and argument to read a value; '{}' is replaced by the type of the internet connection (IP or PPP)
READ_ACTIONS = {
    # avm_data_type                 (Device                   Service                     Action                             In_Argument        Out_Argument)
    'manufacturer':                 ('InternetGatewayDevice', 'DeviceInfo',               'GetInfo',                         None,              'NewManufacturerName'),
    'product_class':                ('InternetGatewayDevice', 'DeviceInfo',               'GetInfo',                         None,              'NewProductClass'),
    'manufacturer_oui':             ('InternetGatewayDevice', 'DeviceInfo',               'GetInfo',                         None,              'NewManufacturerOUI'),
    'model_name':                   ('InternetGatewayDevice', 'DeviceInfo',               'GetInfo',                         None,              'NewModelName'),
    'description':                  ('InternetGatewayDevice', 'DeviceInfo',               'GetInfo',                         None,              'NewDescription'),
    'uptime':                       ('InternetGatewayDevice', 'DeviceInfo',               'GetInfo',                         None,              'NewUpTime'),
    'serial_number':                ('InternetGatewayDevice', 'DeviceInfo',               'GetInfo',                         None,              'NewSerialNumber'),
    'software_version':             ('InternetGatewayDevice', 'DeviceInfo',               'GetInfo',                         None,              'NewSoftwareVersion'),
    'hardware_version':             ('InternetGatewayDevice', 'DeviceInfo',               'GetInfo',                         None,              'NewHardwareVersion'),
    'device_log':                   ('InternetGatewayDevice', 'DeviceInfo',               'GetDeviceLog',                    None,              'NewDeviceLog'),
    'security_port':                ('InternetGatewayDevice', 'DeviceInfo',               'GetSecurityPort',                 None,              'NewSecurityPort'),
    'myfritz_status':               ('InternetGatewayDevice', 'X_AVM_DE_MyFritz',         'GetInfo',                         None,              'NewEnabled'),
    'tam':                          ('InternetGatewayDevice', 'X_AVM_DE_TAM',             'GetInfo',                         'NewIndex',        'NewEnable'),
    'tam_name':                     ('InternetGatewayDevice', 'X_AVM_DE_TAM',             'GetInfo',                         'NewIndex',        'NewName'),
    'tamlist_url':                  ('InternetGatewayDevice', 'X_AVM_DE_TAM',             'GetMessageList',                  'NewIndex',        'NewURL'),
    'aha_device':                   ('InternetGatewayDevice', 'X_AVM_DE_Homeauto',        'GetSpecificDeviceInfos',          'NewAIN',          'NewSwitchState'),
    'hkr_device':                   ('InternetGatewayDevice', 'X_AVM_DE_Homeauto',        'GetSpecificDeviceInfos',          'NewAIN',          'NewHkrSetVentilStatus'),
    'set_temperature':              ('InternetGatewayDevice', 'X_AVM_DE_Homeauto',        'GetSpecificDeviceInfos',          'NewAIN',          'NewHkrSetTemperature'),
    'temperature':                  ('InternetGatewayDevice', 'X_AVM_DE_Homeauto',        'GetSpecificDeviceInfos',          'NewAIN',          'NewTemperatureCelsius'),
    'set_temperature_reduced':      ('InternetGatewayDevice', 'X_AVM_DE_Homeauto',        'GetSpecificDeviceInfos',          'NewAIN',          'NewHkrReduceTemperature'),
    'set_temperature_comfort':      ('InternetGatewayDevice', 'X_AVM_DE_Homeauto',        'GetSpecificDeviceInfos',          'NewAIN',          'NewHkrComfortTemperature'),
    'firmware_version':             ('InternetGatewayDevice', 'X_AVM_DE_Homeauto',        'GetSpecificDeviceInfos',          'NewAIN',          'NewFirmwareVersion'),
    'number_of_deflections':        ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetNumberOfDeflections',          None,              'NewNumberOfDeflections'),
    'deflection_details':           ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetDeflection',                   'NewDeflectionId', None),
    'deflections_details':          ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetDeflections',                  None,              'NewDeflectionList'),
    'deflection_enable':            ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetDeflection',                   'NewDeflectionId', 'NewEnable'),
    'deflection_type':              ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetDeflection',                   'NewDeflectionId', 'NewType'),
    'deflection_number':            ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetDeflection',                   'NewDeflectionId', 'NewNumber'),
    'deflection_to_number':         ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetDeflection',                   'NewDeflectionId', 'NewDeflectionToNumber'),
    'deflection_mode':              ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetDeflection',                   'NewDeflectionId', 'NewMode'),
    'deflection_outgoing':          ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetDeflection',                   'NewDeflectionId', 'NewOutgoing'),
    'deflection_phonebook_id':      ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetDeflection',                   'NewDeflectionId', 'NewPhonebookID'),
    'calllist_url':                 ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetCallList',                     None,              'NewCallListURL'),
    'phonebook_url':                ('InternetGatewayDevice', 'X_AVM_DE_OnTel',           'GetPhonebook',                    'NewPhonebookID',  'NewPhonebookURL'),
    'call_origin':                  ('InternetGatewayDevice', 'X_VoIP',                   'X_AVM_DE_DialGetConfig',          None,              'NewX_AVM_DE_PhoneName'),
    'phone_name':                   ('InternetGatewayDevice', 'X_VoIP',                   'X_AVM_DE_GetPhonePort',           'NewIndex',        'NewX_AVM_DE_PhoneName'),
    'default_connection_service':   ('InternetGatewayDevice', 'Layer3Forwarding',         'GetDefaultConnectionService',     None,              'NewDefaultConnectionService'),
    'wan_upstream':                 ('WANDevice',             'WANDSLInterfaceConfig',    'GetInfo',                         None,              'NewUpstreamCurrRate'),
    'wan_downstream':               ('WANDevice',             'WANDSLInterfaceConfig',    'GetInfo',                         None,              'NewDownstreamCurrRate'),
    'wan_total_packets_sent':       ('WANDevice',             'WANCommonInterfaceConfig', 'GetTotalPacketsSent',             None,              'NewTotalPacketsSent'),
    'wan_total_packets_received':   ('WANDevice',             'WANCommonInterfaceConfig', 'GetTotalPacketsReceived',         None,              'NewTotalPacketsReceived'),
    'wan_current_packets_sent':     ('WANDevice',             'WANCommonInterfaceConfig', 'GetAddonInfos',                   None,              'NewPacketSendRate'),
    'wan_current_packets_received': ('WANDevice',             'WANCommonInterfaceConfig', 'GetAddonInfos',                   None,              'NewPacketReceiveRate'),
    'wan_total_bytes_sent':         ('WANDevice',             'WANCommonInterfaceConfig', 'GetTotalBytesSent',               None,              'NewTotalBytesSent'),
    'wan_total_bytes_received':     ('WANDevice',             'WANCommonInterfaceConfig', 'GetTotalBytesReceived',           None,              'NewTotalBytesReceived'),
    'wan_current_bytes_sent':       ('WANDevice',             'WANCommonInterfaceConfig', 'GetAddonInfos',                   None,              'NewByteSendRate'),
    'wan_current_bytes_received':   ('WANDevice',             'WANCommonInterfaceConfig', 'GetAddonInfos',                   None,              'NewByteReceiveRate'),
    'wan_link':                     ('WANDevice',             'WANCommonInterfaceConfig', 'GetCommonLinkProperties',         None,              'NewPhysicalLinkStatus'),
    'wlanconfig':                   ('LANDevice',             'WLANConfiguration',        'GetInfo',                         'NewWLAN',         'NewEnable'),
    'wlanconfig_ssid':              ('LANDevice',             'WLANConfiguration',        'GetInfo',                         'NewWLAN',         'NewSSID'),
    'wlan_guest_time_remaining':    ('LANDevice',             'WLANConfiguration',        'X_AVM_DE_GetWLANExtInfo',         'NewWLAN',         'NewX_AVM_DE_TimeRemain'),
    'wlan_associates':              ('LANDevice',             'WLANConfiguration',        'GetTotalAssociations',            'NewWLAN',         'NewTotalAssociations'),
    'wps_status':                   ('LANDevice',             'WLANConfiguration',        'X_AVM_DE_GetWPSInfo',             'NewWLAN',         'NewX_AVM_DE_WPSStatus'),
    'wps_mode':                     ('LANDevice',             'WLANConfiguration',        'X_AVM_DE_GetWPSInfo',             'NewWLAN',         'NewX_AVM_DE_WPSMode'),
    'wps_active':                   ('LANDevice',             'WLANConfiguration',        'X_AVM_DE_GetWPSInfo',             'NewWLAN',         'NewX_AVM_DE_WPSStatus'),
    'wlandevice_url':               ('LANDevice',             'WLANConfiguration',        'X_AVM_DE_GetWLANDeviceListPath',  'NewWLAN',         'NewX_AVM_DE_WLANDeviceListPath'),
    'device_ip':                    ('LANDevice',             'Hosts',                    'GetSpecificHostEntry',            'NewMACAddress',   'NewIPAddress'),
    'device_connection_type':       ('LANDevice',             'Hosts',                    'GetSpecificHostEntry',            'NewMACAddress',   'NewInterfaceType'),
    'device_hostname':              ('LANDevice',             'Hosts',                    'GetSpecificHostEntry',            'NewMACAddress',   'NewHostName'),
    'network_device':               ('LANDevice',             'Hosts',                    'GetSpecificHostEntry',            'NewMACAddress',   'NewActive'),
    'connection_status':            ('LANDevice',             'Hosts',                    'GetSpecificHostEntry',            'NewMACAddress',   'NewActive'),
    'is_host_active':               ('LANDevice',             'Hosts',                    'GetSpecificHostEntry',            'NewMACAddress',   'NewActive'),
    'number_of_hosts':              ('LANDevice',             'Hosts',                    'GetHostNumberOfEntries',          None,              'NewHostNumberOfEntries'),
    'host_info':                    ('LANDevice',             'Hosts',                    'GetSpecificHostEntry',            'NewMACAddress',   None),
    'host_by_index':                ('LANDevice',             'Hosts',                    'GetGenericHostEntry',             'NewIndex',        None),
    'hosts_url':                    ('LANDevice',             'Hosts',                    'X_AVM_DE_GetHostListPath',        None,              'NewX_AVM_DE_HostListPath'),
    'mesh_url':                     ('LANDevice',             'Hosts',                    'X_AVM_DE_GetMeshListPath',        None,              'NewX_AVM_DE_MeshListPath'),
    'wan_connection_status':        ('WANConnectionDevice',   'WAN{}Connection',          'GetInfo',                         None,              'NewConnectionStatus'),
    'wan_connection_error':         ('WANConnectionDevice',   'WAN{}Connection',          'GetInfo',                         None,              'NewLastConnectionError'),
    'wan_is_connected':             ('WANConnectionDevice',   'WAN{}Connection',          'GetInfo',                         None,              'NewConnectionStatus'),
    'wan_uptime':                   ('WANConnectionDevice',   'WAN{}Connection',          'GetInfo',                         None,              'NewUptime'),
    'wan_ip':                       ('WANConnectionDevice',   'WAN{}Connection',          'GetExternalIPAddress',            None,              'NewExternalIPAddress'),
    'wan_ip_v6':                    ('WANConnectionDevice',   'WANIPConnection',          'X_AVM_DE_GetExternalIPv6Address', None,              'NewExternalIPv6Address'),
}

# Action to set a value or to start a function
SET_ACTIONS = {
    # command          (Device                   Service              Action)
    'set_call_origin': ('InternetGatewayDevice', 'X_VoIP',            'X_AVM_DE_DialSetConfig'),
    'set_tam':         ('InternetGatewayDevice', 'X_AVM_DE_TAM',      'SetEnable'),
    'set_aha_device':  ('InternetGatewayDevice', 'X_AVM_DE_Homeauto', 'SetSwitch'),
    'set_deflection':  ('InternetGatewayDevice', 'X_AVM_DE_OnTel',    'SetDeflectionEnable'),
    'set_wlan':        ('LANDevice',             'WLANConfiguration', 'SetEnable'),
    'set_wps':         ('LANDevice',             'WLANConfiguration', 'X_AVM_DE_SetWPSEnable'),
    'reboot':          ('InternetGatewayDevice', 'DeviceConfig',      'Reboot'),
    'wol':             ('LANDevice',             'Hosts',             'X_AVM_DE_WakeOnLANByMACAddress'),
    'reconnect_ppp':   ('WANConnectionDevice',   'WANPPPConnection',  'ForceTermination'),
    'reconnect_ipp':   ('WANConnectionDevice',   'WANIPConnection',   'ForceTermination'),
    'start_call':      ('InternetGatewayDevice', 'X_VoIP',            'X_AVM_DE_DialNumber'),
    'cancel_call':     ('InternetGatewayDevice', 'X_VoIP',            'X_AVM_DE_DialHangup'),
}
# fmt: on

# Method and arguments to read values, which need more than one request; the last value tells, if the result is cached
READ_METHODS = {
    'tam_total_message_number': ('get_tam_message_count', {'count_type': 'total'}, True),
    'tam_new_message_number': ('get_tam_message_count', {'count_type': 'new'}, True),
    'tam_old_message_number': ('get_tam_message_count', {'count_type': 'old'}, True),
    'wlan_total_associates': ('wlan_devices_count', {}, False),
    'hosts_info': ('get_hosts_dict', {}, True),
    'hosts_count': ('get_hosts_count', {}, True),
    'mesh_topology': ('get_mesh_topology', {}, False),
    'device_vpn': ('get_host_vpn', {}, True),
}

# Counters of 32 bit, which start at 0 again after 4 GiB; the IGD description delivers them with 64 bit by this argument
COUNTERS_64BIT = {
    'wan_total_bytes_sent': 'NewX_AVM_DE_TotalBytesSent64',
    'wan_total_bytes_received': 'NewX_AVM_DE_TotalBytesReceived64',
}

# Values given in 0.1°C
TENTH_DEGREES = ('set_temperature', 'temperature', 'set_temperature_reduced', 'set_temperature_comfort')

# Response, which means True
TRUE_RESPONSES = {
    'wan_is_connected': 'Connected',
    'wan_link': 'Up',
    'wps_active': 'active',
    'wlanconfig': '1',
    'tam': '1',
    'deflection_enable': '1',
    'myfritz_status': '1',
}
