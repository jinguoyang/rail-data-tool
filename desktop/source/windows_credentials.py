"""Store optional SSH authentication secrets in Windows Credential Manager."""
import ctypes
from ctypes import wintypes
import os

CREDENTIAL_TYPE_GENERIC = 1
CREDENTIAL_PERSIST_LOCAL_MACHINE = 2
NOT_FOUND = 1168


class Credential(ctypes.Structure):
    _fields_ = [
        ('Flags', wintypes.DWORD), ('Type', wintypes.DWORD), ('TargetName', wintypes.LPWSTR),
        ('Comment', wintypes.LPWSTR), ('LastWritten', wintypes.FILETIME),
        ('CredentialBlobSize', wintypes.DWORD), ('CredentialBlob', ctypes.POINTER(ctypes.c_ubyte)),
        ('Persist', wintypes.DWORD), ('AttributeCount', wintypes.DWORD), ('Attributes', ctypes.c_void_p),
        ('TargetAlias', wintypes.LPWSTR), ('UserName', wintypes.LPWSTR),
    ]


def api():
    if os.name != 'nt':
        raise OSError('SSH 密码和私钥口令仅支持 Windows 凭据管理器')
    library = ctypes.WinDLL('advapi32', use_last_error=True)
    library.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
    library.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.POINTER(ctypes.POINTER(Credential))]
    library.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    library.CredFree.argtypes = [ctypes.c_void_p]
    return library


def target(site):
    return 'RailDataTool/SSH/' + site


def save(site, secret):
    if not secret:
        raise ValueError('请输入 SSH 密码或私钥口令')
    library = api()
    payload = secret.encode('utf-16-le')
    if len(payload) > 2560:
        raise ValueError('SSH 凭据过长')
    buffer = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
    value = Credential()
    value.Type = CREDENTIAL_TYPE_GENERIC
    value.TargetName = target(site)
    value.CredentialBlobSize = len(payload)
    value.CredentialBlob = buffer
    value.Persist = CREDENTIAL_PERSIST_LOCAL_MACHINE
    if not library.CredWriteW(ctypes.byref(value), 0):
        raise ctypes.WinError(ctypes.get_last_error())


def read(site):
    library = api()
    pointer = ctypes.POINTER(Credential)()
    if not library.CredReadW(target(site), CREDENTIAL_TYPE_GENERIC, 0, ctypes.byref(pointer)):
        error = ctypes.get_last_error()
        if error == NOT_FOUND:
            raise ValueError('请在Agent管理中保存此Agent的 SSH 密码或私钥口令')
        raise ctypes.WinError(error)
    try:
        value = pointer.contents
        return ctypes.string_at(value.CredentialBlob, value.CredentialBlobSize).decode('utf-16-le')
    finally:
        library.CredFree(pointer)


def delete(site):
    library = api()
    if not library.CredDeleteW(target(site), CREDENTIAL_TYPE_GENERIC, 0):
        error = ctypes.get_last_error()
        if error != NOT_FOUND:
            raise ctypes.WinError(error)

