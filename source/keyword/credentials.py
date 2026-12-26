"""Keyword API settings stored in the project .env file."""

import ctypes
import json
import os
from contextlib import suppress
from ctypes import wintypes
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from dotenv import dotenv_values, set_key, unset_key

import config


FIELDS = {
    'search': (('Client ID', 'client_id', config.CRAWLER_ENV_VARS[0]),
               ('Client Secret', 'client_secret', config.CRAWLER_ENV_VARS[1])),
    'ad': (('Customer ID', 'customer_id', 'NAVER_AD_CUSTOMER_ID'),
           ('API Key', 'api_key', 'NAVER_AD_API_KEY'),
           ('Secret Key', 'secret_key', 'NAVER_AD_SECRET_KEY')),
}

_TARGET_PREFIX = 'crawl_autowrite/keyword-api/'
_CRED_TYPE_GENERIC = 1
_ERROR_NOT_FOUND = 1168
_ENV_WRITE_LOCK = Lock()


class CredentialStoreError(Exception):
    """A failure accessing or decoding the operating system credential store."""


class _Credential(ctypes.Structure):
    _fields_ = [
        ('Flags', wintypes.DWORD), ('Type', wintypes.DWORD),
        ('TargetName', wintypes.LPWSTR), ('Comment', wintypes.LPWSTR),
        ('LastWritten', wintypes.FILETIME), ('CredentialBlobSize', wintypes.DWORD),
        ('CredentialBlob', ctypes.c_void_p), ('Persist', wintypes.DWORD),
        ('AttributeCount', wintypes.DWORD), ('Attributes', ctypes.c_void_p),
        ('TargetAlias', wintypes.LPWSTR), ('UserName', wintypes.LPWSTR),
    ]


class _WindowsCredentialStore:
    def __init__(self):
        if os.name != 'nt':
            raise CredentialStoreError('Windows 자격 증명 관리자를 사용할 수 없습니다.')
        try:
            api = ctypes.WinDLL('Advapi32.dll', use_last_error=True)
            credential_pointer = ctypes.POINTER(_Credential)
            api.CredReadW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                      ctypes.POINTER(credential_pointer))
            api.CredReadW.restype = wintypes.BOOL
            api.CredFree.argtypes = (ctypes.c_void_p,)
            api.CredFree.restype = None
        except (OSError, AttributeError):
            raise CredentialStoreError('Windows 자격 증명 관리자를 사용할 수 없습니다.') from None
        self._api = api

    def read(self, target):
        credential = ctypes.POINTER(_Credential)()
        if not self._api.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(credential)):
            if ctypes.get_last_error() == _ERROR_NOT_FOUND:
                return None
            raise CredentialStoreError('저장된 자격 증명을 읽지 못했습니다.')
        try:
            record = credential.contents
            return ctypes.string_at(record.CredentialBlob, record.CredentialBlobSize)
        finally:
            self._api.CredFree(credential)

def validate_credentials(service, values) -> tuple[str, ...]:
    if not isinstance(values, (tuple, list)) or len(values) != len(FIELDS[service]):
        raise ValueError('모든 항목을 입력해 주세요.')
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError('모든 항목을 입력해 주세요.')
    clean = tuple(value.strip() for value in values)
    if any(not value.isascii() or not value.isprintable() for value in clean):
        raise ValueError('API 인증 정보에 사용할 수 없는 문자가 있습니다.')
    if service == 'ad' and not clean[0].isdigit():
        raise ValueError('Customer ID는 숫자로 입력해 주세요.')
    return clean


def _target(service):
    if service not in FIELDS:
        raise ValueError('지원하지 않는 키워드 API입니다.')
    return _TARGET_PREFIX + ('naver-api-hub' if service == 'search' else service)


def read_legacy_saved(service) -> tuple[str, ...] | None:
    if os.name != 'nt':
        return None
    payload = _WindowsCredentialStore().read(_target(service))
    if payload is None:
        return None
    try:
        return validate_credentials(service, json.loads(payload))
    except ValueError:
        raise CredentialStoreError('저장된 자격 증명의 형식을 확인할 수 없습니다.') from None


def _env_names(service):
    return tuple(name for _, _, name in FIELDS[service])


def _configured_values(service, source) -> tuple[str, ...] | None:
    try:
        return validate_credentials(service, tuple(source.get(name) for name in _env_names(service)))
    except ValueError:
        return None


def read_saved(service) -> tuple[str, ...] | None:
    try:
        data = dotenv_values(config.KEYWORD_ENV_PATH, interpolate=False, encoding='utf-8-sig')
    except (OSError, UnicodeError):
        raise CredentialStoreError('.env 파일을 읽지 못했습니다.') from None
    return _configured_values(service, data)


def environment_credentials(service) -> tuple[str, ...] | None:
    names = _env_names(service)
    if any(name in os.environ for name in names):
        return _configured_values(service, os.environ)
    try:
        data = dotenv_values(config.CRAWLER_DIR / '.env', interpolate=False, encoding='utf-8-sig')
    except (OSError, UnicodeError):
        return None
    return _configured_values(service, data)


def load_credentials(service) -> tuple[str, ...] | None:
    return read_saved(service) or environment_credentials(service) or read_legacy_saved(service)


def crawler_environment() -> dict[str, str] | None:
    try:
        saved = load_credentials('search')
    except CredentialStoreError:
        return None  # The crawler can still read its own environment configuration.
    if saved is None:
        return None
    return {**os.environ, **dict(zip(config.CRAWLER_ENV_VARS, saved))}


def save_credentials(service, values):
    _update_env(service, validate_credentials(service, values))


def delete_credentials(service):
    _update_env(service, None)


def _update_env(service, values):
    path = config.KEYWORD_ENV_PATH
    names = _env_names(service)
    with _ENV_WRITE_LOCK:
        temporary = None
        try:
            try:
                original = path.read_bytes()
            except FileNotFoundError:
                if values is None:
                    return
                original = b''
            encoding = 'utf-8-sig' if original.startswith(b'\xef\xbb\xbf') else 'utf-8'
            with NamedTemporaryFile(dir=path.parent, prefix='.env.', delete=False) as pending:
                temporary = Path(pending.name)
                pending.write(original)
            if values is None:
                present = dotenv_values(temporary, interpolate=False, encoding=encoding)
                for name in names:
                    if name in present:
                        unset_key(temporary, name, encoding=encoding)
            else:
                for name, value in zip(names, values):
                    set_key(temporary, name, value, encoding=encoding)
            os.replace(temporary, path)
        except (OSError, UnicodeError, ValueError):
            raise CredentialStoreError('.env 파일에 API 설정을 저장하지 못했습니다.') from None
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)
