from datetime import datetime
from types import SimpleNamespace

import pytest

import plugins.alexarc4shng.alexa_login as alexa_login


@pytest.fixture
def oauth_session(monkeypatch):
    instances = []

    class Login:
        def __init__(self, _domain, _username, _password, _outputpath, **_kwargs):
            self.status = {}
            self.rejected = False
            self.closed = False
            self.calls = 0
            self.access_token = 'dummy-oauth-token'
            self.url = _domain
            self.email = _username
            self.csrf_token = 'dummy-csrf'
            self.csrf_token_created_at = datetime.now().timestamp()
            self.session = SimpleNamespace(
                cookie_jar=SimpleNamespace(filter_cookies=lambda _url: {'csrf': SimpleNamespace(value='dummy-csrf')}),
                closed=False,
            )
            instances.append(self)

        async def login(self):
            self.calls += 1
            self.status = {'captcha_required': True} if self.rejected else {'login_successful': True}

        async def close(self):
            self.closed = True
            self.session.closed = True

    monkeypatch.setattr(alexa_login, 'AlexaLogin', Login)
    session = alexa_login.AlexaSession()
    session.authenticate('alexa.amazon.de', 'test@example.com', 'password', '')
    try:
        yield session, instances
    finally:
        session.close()
