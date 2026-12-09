"""Ephemeral RSA-OAEP via system OpenSSL, without a pip dependency.

Private keys stay in memory and anonymous file descriptors. Neither credentials
nor key material are passed in command arguments or written to named files.
"""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time


class PhoneError(Exception):
    pass


class PhoneKey:
    def __init__(self, stopped=None):
        self.stopped = stopped or threading.Event()
        self.executable = shutil.which('openssl')
        if not self.executable:
            raise PhoneError('openssl_missing')
        self.private = self._run(['genpkey', '-algorithm', 'RSA', '-pkeyopt',
                                  'rsa_keygen_bits:3072'], timeout=60)
        self.public = self._run(['pkey', '-pubout', '-outform', 'DER'], self.private)
        self.fingerprint = hashlib.sha256(self.public).hexdigest()

    def _run(self, args, data=None, *, timeout=10, pass_fds=()):
        try:
            with subprocess.Popen([self.executable, *args], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  pass_fds=pass_fds) as process:
                deadline = time.monotonic() + timeout
                while True:
                    if self.stopped.is_set() or time.monotonic() >= deadline:
                        process.kill()
                        process.communicate()
                        raise PhoneError('crypto_failed')
                    try:
                        output, _ = process.communicate(data, timeout=0.1)
                        if process.returncode:
                            raise PhoneError('crypto_failed')
                        return output
                    except subprocess.TimeoutExpired:
                        data = None
        except (OSError, subprocess.SubprocessError):
            raise PhoneError('crypto_failed') from None

    def decrypt(self, data):
        if not self.private or len(data) != 384:
            raise PhoneError('invalid_message')
        # TemporaryFile is anonymous on Linux; its descriptor is the only path
        # visible to the child. Prefer memfd to avoid even an anonymous disk file.
        stream = os.fdopen(os.memfd_create('pomera-pair-key', os.MFD_CLOEXEC), 'w+b') \
            if hasattr(os, 'memfd_create') else tempfile.TemporaryFile()
        with stream:
            stream.write(self.private)
            stream.flush()
            stream.seek(0)
            fd = stream.fileno()
            value = self._run(['pkeyutl', '-decrypt', '-inkey', '/proc/self/fd/' + str(fd),
                               '-pkeyopt', 'rsa_padding_mode:oaep',
                               '-pkeyopt', 'rsa_oaep_md:sha256',
                               '-pkeyopt', 'rsa_mgf1_md:sha256'], data, pass_fds=(fd,))
        try:
            return json.loads(value)
        except (ValueError, UnicodeError):
            raise PhoneError('invalid_message') from None

    def close(self):
        self.private = b''

    def public_info(self):
        return {'key': base64.b64encode(self.public).decode('ascii')}
