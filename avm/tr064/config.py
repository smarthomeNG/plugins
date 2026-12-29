"""TR-064 configuration."""

__all__ = [
    'TR064_DEVICE_NAMESPACE',
    'TR064_SERVICE_NAMESPACE',
    'TR064_CONTROL_NAMESPACE',
    'IGD_DEVICE_NAMESPACE',
    'IGD_SERVICE_NAMESPACE',
    'IGD_CONTROL_NAMESPACE',
    'REQUEST_TIMEOUT',
]

TR064_DEVICE_NAMESPACE = {'': 'urn:dslforum-org:device-1-0'}

TR064_SERVICE_NAMESPACE = {'': 'urn:dslforum-org:service-1-0'}

TR064_CONTROL_NAMESPACE = {'': 'urn:dslforum-org:control-1-0'}

IGD_DEVICE_NAMESPACE = {'': 'urn:schemas-upnp-org:device-1-0'}

IGD_SERVICE_NAMESPACE = {'': 'urn:schemas-upnp-org:service-1-0'}

IGD_CONTROL_NAMESPACE = {'': 'urn:schemas-upnp-org:service-1-0'}

# time in seconds to wait for the device
REQUEST_TIMEOUT = 10
