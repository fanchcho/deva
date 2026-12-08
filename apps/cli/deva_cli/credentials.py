"""Read Electron 33 safeStorage credentials through the current user's OS store.

No plaintext is persisted, put in command arguments, or included in errors.
The non-secret descriptor is written by desktop before its Linux app-name change.
"""
import base64
import ctypes
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys


class CredentialError(RuntimeError):
    pass


def command_output(argv, missing_ok=False):
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise CredentialError("system credential service unavailable or timed out") from None
    if result.returncode:
        if missing_ok and result.returncode == 44:  # macOS errSecItemNotFound
            return None
        raise CredentialError("system credential access denied or entry unavailable")
    return result.stdout.removesuffix(b"\n")


def system_password(app_name, backend):
    if sys.platform == "darwin":
        for account in (app_name + " Key", app_name):
            value = command_output(["security", "find-generic-password", "-s", app_name + " Safe Storage",
                                    "-a", account, "-w"], missing_ok=True)
            if value:
                return value
        raise CredentialError("desktop Keychain entry not found")
    if backend in ("kwallet", "kwallet5", "kwallet6"):
        # Use the same D-Bus methods and Chromium folder as Electron 33.
        executable = next((p for n in ("qdbus6", "qdbus-qt6", "qdbus", "qdbus-qt5")
                           if (p := shutil.which(n))), None)
        if not executable:
            raise CredentialError("KWallet access requires qdbus6 or qdbus")
        suffix = backend.removeprefix("kwallet")
        prefix = [executable, "org.kde.kwalletd" + suffix, "/modules/kwalletd" + suffix]
        wallet = command_output([*prefix, "org.kde.KWallet.networkWallet"]).decode()
        handle = command_output([*prefix, "org.kde.KWallet.open", wallet, "0", app_name]).decode()
        if not handle.isdigit():
            raise CredentialError("KWallet could not be opened")
        return command_output([*prefix, "org.kde.KWallet.readPassword", handle,
                               "Chromium Keys", "Chromium Safe Storage", app_name])
    if backend != "gnome_libsecret":
        raise CredentialError("unsupported desktop credential backend")
    return command_output(["secret-tool", "lookup", "application", app_name])


def unprotect(data):
    """DPAPI current-user decryption; LocalFree owns the returned allocation."""
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt.CryptUnprotectData.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    crypt.CryptUnprotectData.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source, target = Blob(len(data), buffer), Blob()
    if not crypt.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise CredentialError("DPAPI decryption failed for the current OS user")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(target.data)


class Credentials:
    def __init__(self, desktop, user_data=None, app_name=None):
        self.desktop, self.user_data, self.app_name = desktop, user_data, app_name

    def context(self):
        try:
            meta = self.desktop.read("credentials-context.json")
        except FileNotFoundError:
            meta = {}
        if meta.get("platform", sys.platform) != {"win32": "win32", "darwin": "darwin"}.get(sys.platform, "linux"):
            raise CredentialError("desktop credentials belong to another operating system")
        name = self.app_name or meta.get("appName") or "@deva/desktop"
        backend = meta.get("backend")
        if not backend:
            kde = any(w in os.environ.get("XDG_CURRENT_DESKTOP", "").lower() for w in ("kde", "plasma"))
            backend = ("kwallet5" if os.environ.get("KDE_SESSION_VERSION") == "5" else "kwallet6") if kde else "gnome_libsecret"
        return name, backend, self.user_data or meta.get("userData")

    def get(self, key):
        try:
            encoded = self.desktop.read("secrets.json").get(key)
        except FileNotFoundError:
            return None
        if not encoded:
            return None
        try:
            data = base64.b64decode(encoded, validate=True)
            return self.decrypt(data).decode("utf-8")
        except CredentialError:
            raise
        except Exception:
            raise CredentialError("desktop credential could not be decrypted; check OS user and desktop profile") from None

    def decrypt(self, data):
        name, backend, user_data = self.context()
        try:
            from cryptography.hazmat.primitives import padding
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError:
            raise CredentialError("desktop credentials require pip install './apps/cli[credentials]'") from None
        if sys.platform == "win32":
            if not data.startswith(b"v10"):
                return unprotect(data)
            if not user_data:
                raise CredentialError("Windows credentials require --desktop-user-data pointing to Electron userData")
            import json
            local_state = json.loads((Path(user_data) / "Local State").read_text(encoding="utf-8"))
            encrypted_key = base64.b64decode(local_state["os_crypt"]["encrypted_key"], validate=True)
            if not encrypted_key.startswith(b"DPAPI"):
                raise CredentialError("unsupported Electron Local State key format")
            key = unprotect(encrypted_key[5:])
            return AESGCM(key).decrypt(data[3:15], data[15:], None)
        if sys.platform not in ("linux", "darwin") or data[:3] not in (b"v10", b"v11"):
            raise CredentialError("unsupported safeStorage ciphertext format")
        if sys.platform == "darwin" and data[:3] != b"v10":
            raise CredentialError("unsupported macOS safeStorage ciphertext format")
        password = b"peanuts" if sys.platform == "linux" and data[:3] == b"v10" else system_password(name, backend)
        if not password:
            raise CredentialError("system credential store returned no key")
        key = hashlib.pbkdf2_hmac("sha1", password, b"saltysalt", 1003 if sys.platform == "darwin" else 1, 16)
        decryptor = Cipher(algorithms.AES(key), modes.CBC(b" " * 16)).decryptor()
        padded = decryptor.update(data[3:]) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        return unpadder.update(padded) + unpadder.finalize()
