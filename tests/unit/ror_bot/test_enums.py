import pytest

from ror_server_bot.ror_bot.enums import AuthStatus


@pytest.mark.parametrize(('auth', 'expected'), [
    (AuthStatus.NONE, False),
    (AuthStatus.RANKED, False),
    (AuthStatus.BOT, False),
    (AuthStatus.BANNED, False),
    (AuthStatus.ADMIN, True),
    (AuthStatus.MOD, True),
    (AuthStatus.ADMIN | AuthStatus.RANKED, True),
    (AuthStatus.MOD | AuthStatus.RANKED, True),
])
def test_has_any(auth: AuthStatus, expected: bool) -> None:
    assert auth.has_any(AuthStatus.MOD | AuthStatus.ADMIN) is expected


def test_has_any_of_none() -> None:
    assert not AuthStatus.ADMIN.has_any(AuthStatus.NONE)


@pytest.mark.parametrize(('auth', 'expected'), [
    (AuthStatus.NONE, ''),
    (AuthStatus.RANKED, 'R'),
    (AuthStatus.BOT, 'B'),
    (AuthStatus.BANNED, 'X'),
    (AuthStatus.ADMIN, 'A'),
    (AuthStatus.MOD, 'M'),
    (AuthStatus.ADMIN | AuthStatus.RANKED, 'AR'),
    (AuthStatus.MOD | AuthStatus.RANKED, 'MR'),
    (~AuthStatus.NONE, 'AMRBX'),
])
def test_auth_str(auth: AuthStatus, expected: str) -> None:
    assert auth.auth_str == expected
