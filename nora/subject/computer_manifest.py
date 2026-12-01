"""Private proxy authority shared by eval computer provisioning and the runner."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import socket
import stat
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from nora.domain.computer import is_eval_computer_scope
from nora.subject.eval_evidence import EvidenceError

LOOPBACK = "127.0.0.1"
TARGET_HEADER = "X-Nora-Eval-Target"
BROWSER_PROXY_START = "http://nora-eval-proxy.invalid/"
_CA_NAME = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Nora eval run CA")])


def computer_run_directory(scope: str) -> Path:
    if not is_eval_computer_scope(scope):
        raise EvidenceError("expected a reserved eval computer scope")
    state = Path(os.environ.get("NORA_COMPUTER_STATE_DIR",
                               str(Path.home() / ".local/state/nora-computer")))
    return state / "eval-runs" / scope


def new_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def certificate(name: str, key: ec.EllipticCurvePrivateKey) -> x509.CertificateBuilder:
    now = datetime.now(UTC)
    return (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1)))


def private_key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


@dataclass(frozen=True, slots=True)
class ComputerManifest:
    scope: str
    port: int
    directory: Path
    ca: x509.Certificate
    key: ec.EllipticCurvePrivateKey
    request_token: str = field(repr=False)
    browser_token: str = field(repr=False)

    @property
    def command_authorization(self) -> str:
        encoded = base64.b64encode(f"eval:{self.request_token}".encode()).decode()
        return f"Basic {encoded}"

    @property
    def browser_authorization(self) -> str:
        encoded = base64.b64encode(f"browser:{self.browser_token}".encode()).decode()
        return f"Basic {encoded}"

    @property
    def ca_path(self) -> Path:
        return self.directory / "ca.pem"

    @property
    def spki(self) -> str:
        der = self.ca.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        return base64.b64encode(hashlib.sha256(der).digest()).decode("ascii")

    @classmethod
    def create(cls, scope: str) -> ComputerManifest:
        directory = computer_run_directory(scope)
        directory.mkdir(mode=0o700, parents=True)
        try:
            with socket.socket() as reservation:
                reservation.bind((LOOPBACK, 0))
                port = reservation.getsockname()[1]
            key = new_key()
            builder = certificate("Nora eval run CA", key)
            ca = (builder.issuer_name(_CA_NAME)
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                               critical=False)
                .add_extension(x509.KeyUsage(
                    digital_signature=False, content_commitment=False, key_encipherment=False,
                    data_encipherment=False, key_agreement=False, key_cert_sign=True,
                    crl_sign=True, encipher_only=False, decipher_only=False,
                ), critical=True)
                .sign(key, hashes.SHA256()))
            manifest = cls(scope, port, directory, ca, key, secrets.token_hex(32),
                           secrets.token_hex(32))
            _write(directory / "ca-key.pem", private_key_pem(key))
            _write(manifest.ca_path, ca.public_bytes(serialization.Encoding.PEM))
            _write(directory / "proxy.json", json.dumps({
                "scope": scope, "port": port, "spki": manifest.spki,
                "request_token": manifest.request_token,
                "browser_token": manifest.browser_token,
            }).encode())
            return manifest
        except BaseException:
            _discard(directory)
            raise

    @classmethod
    def read(cls, scope: str) -> ComputerManifest:
        directory = computer_run_directory(scope)
        try:
            info = directory.lstat()
            if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700
                    or info.st_uid != os.getuid()):
                raise ValueError
            row = json.loads(_read(directory / "proxy.json"))
            if row["scope"] != scope:
                raise EvidenceError("eval computer proxy manifest belongs to another scope")
            port = row["port"]
            if type(port) is not int or not 1024 <= port <= 65535:
                raise ValueError
            ca = x509.load_pem_x509_certificate(_read(directory / "ca.pem"))
            key = serialization.load_pem_private_key(_read(directory / "ca-key.pem"), None)
            if (not isinstance(key, ec.EllipticCurvePrivateKey)
                    or ca.public_key() != key.public_key()):
                raise ValueError
            token, browser = row["request_token"], row["browser_token"]
            if token == browser or any(not re.fullmatch(r"[0-9a-f]{64}", value)
                                       for value in (token, browser)):
                raise ValueError
            manifest = cls(scope, port, directory, ca, key, token, browser)
            if row["spki"] != manifest.spki:
                raise ValueError
            return manifest
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise EvidenceError("eval computer proxy manifest is unavailable") from exc

    @classmethod
    def discard(cls, scope: str) -> None:
        _discard(computer_run_directory(scope))


def _write(path: Path, value: bytes) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(value)


def _read(path: Path) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
        info = os.fstat(file.fileno())
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid()):
            raise ValueError
        return file.read()


def _discard(directory: Path) -> None:
    try:
        info = directory.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise EvidenceError("eval computer proxy directory ownership is unavailable")
    for name in ("proxy.json", "ca-key.pem", "ca.pem"):
        (directory / name).unlink(missing_ok=True)
    directory.rmdir()
