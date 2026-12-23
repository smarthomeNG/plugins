from .action import alexa

DEFAULT_RANGE = (True, False)


@alexa(
    'turnOn',
    'TurnOnRequest',
    'TurnOnConfirmation',
    '',
    [],
    '2',
    item_attributes=('alexa_item_turn_on', 'alexa_item_turn_off'),
)
def turn_on(self, payload):
    items = self.items(payload['appliance']['applianceId'])

    for item in items:
        on, off = self.item_range(item, DEFAULT_RANGE)
        self.logger.info('Alexa: turnOn({}, {})'.format(item.property.path, on))
        if on is not None:
            item(on)

    return self.respond()


@alexa(
    'turnOff',
    'TurnOffRequest',
    'TurnOffConfirmation',
    '',
    [],
    '2',
    item_attributes=('alexa_item_turn_on', 'alexa_item_turn_off'),
)
def turn_off(self, payload):
    items = self.items(payload['appliance']['applianceId'])

    for item in items:
        on, off = self.item_range(item, DEFAULT_RANGE)
        self.logger.info('Alexa: turnOff({}, {})'.format(item.property.path, off))
        if off is not None:
            item(off)

    return self.respond()
