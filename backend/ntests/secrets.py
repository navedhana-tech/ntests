"""Test logins live in the OS keychain (Windows Credential Manager, macOS Keychain, Secret Service). The app stores only which
field keywords have one. At run time each value goes to the agent as an environment variable, which the site profile names.
Values are never written to a file.

Entries are kept where the Rust app kept them (its `keyring` crate), so logins saved by either app are read by the other: on
Windows a generic credential named `<user>.ntests`, elsewhere service `ntests` and account `<user>`, `<user>` being
`<project id>:<keyword>`."""

import contextlib
import sys

from ntests import Error

SERVICE = 'ntests'


def _user(project_id: str, keyword: str) -> str:
    return f'{project_id}:{keyword.lower()}'


if sys.platform == 'win32':
    from win32ctypes.pywin32 import pywintypes, win32cred

    _NOT_FOUND = 1168  # ERROR_NOT_FOUND

    def _set(user: str, value: str) -> None:
        win32cred.CredWrite({'Type': win32cred.CRED_TYPE_GENERIC, 'TargetName': f'{user}.{SERVICE}', 'UserName': user,
                             'CredentialBlob': value, 'Persist': win32cred.CRED_PERSIST_ENTERPRISE}, 0)

    def _get(user: str) -> str | None:
        try:
            blob = win32cred.CredRead(f'{user}.{SERVICE}', win32cred.CRED_TYPE_GENERIC)['CredentialBlob']
        except pywintypes.error as e:
            if e.winerror == _NOT_FOUND:
                return None
            raise
        return blob.decode('utf-16-le') if isinstance(blob, bytes) else blob

    def _delete(user: str) -> None:
        try:
            win32cred.CredDelete(f'{user}.{SERVICE}', win32cred.CRED_TYPE_GENERIC)
        except pywintypes.error as e:
            if e.winerror != _NOT_FOUND:
                raise
else:
    import keyring
    import keyring.errors

    def _set(user: str, value: str) -> None:
        keyring.set_password(SERVICE, user, value)

    def _get(user: str) -> str | None:
        return keyring.get_password(SERVICE, user)

    def _delete(user: str) -> None:
        with contextlib.suppress(keyring.errors.PasswordDeleteError):
            keyring.delete_password(SERVICE, user)


def _keychain(do, *args):
    try:
        return do(*args)
    except Exception as e:  # the keychain's own errors differ by OS; each is shown as it is
        raise Error('internal', f'Keychain: {e}') from e


def save(project_id: str, keyword: str, value: str) -> None:
    if not keyword.strip() or not value:
        raise Error('invalid', 'A login needs a field keyword and a value.')
    _keychain(_set, _user(project_id, keyword), value)


def read(project_id: str, keyword: str) -> str | None:
    return _keychain(_get, _user(project_id, keyword))


def delete(project_id: str, keyword: str) -> None:
    _keychain(_delete, _user(project_id, keyword))


def env_name(position: int) -> str:
    """The environment variable a login is passed in: fixed per position, so no keyword text ends up in a variable name."""
    return f'NTESTS_LOGIN_{position}'


# Kept like a login, under keywords no field has, so they never fill a form: only the agents' test data reads them
IMAP_PASSWORD, TOTP_SECRET = '~imap password', '~totp secret'
