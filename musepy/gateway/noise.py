"""加密握手：Noise_XX_25519_AESGCM_SHA256 的发起端与应答端。

发起端用于连接 Muse 的通道；应答端只供离线测试搭建模拟网关使用。
只用标准算法（X25519、AES-GCM、SHA-256、HMAC），由 cryptography 库提供。

移植自 Muse4AI（MIT License, Copyright (c) 2026 Andrew Babo）desktop/src/shared/gateway/noise.ts。
"""

from __future__ import annotations

import hashlib
import hmac
import os

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .proto import concat

PROTOCOL_NAME = "Noise_XX_25519_AESGCM_SHA256"
EMPTY = b""
_TAG_LEN = 16


class HandshakeError(Exception):
    def __init__(self, message: str, step: str):
        super().__init__(message)
        self.step = step  # message2 | challenge | crypto


def sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def hmac_sha256(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def hkdf(chaining_key: bytes, ikm: bytes, n: int) -> list[bytes]:
    temp = hmac_sha256(chaining_key, ikm)
    out = []
    prev = EMPTY
    for i in range(1, n + 1):
        prev = hmac_sha256(temp, prev + bytes([i]))
        out.append(prev)
    return out


class CipherState:
    """传输阶段的加解密：计数器作为 IV 的一部分，每加解密一次加一。"""

    def __init__(self):
        self._key: bytes | None = None
        self._aead: AESGCM | None = None
        self.n = 0

    def init(self, key: bytes | None) -> None:
        self._key = key
        self.n = 0
        self._aead = AESGCM(key) if key else None

    def has_key(self) -> bool:
        return self._key is not None

    def _iv(self) -> bytes:
        return b"\x00" * 4 + self.n.to_bytes(8, "big")

    def encrypt(self, ad: bytes, plaintext: bytes) -> bytes:
        if not self._aead:
            return plaintext
        out = self._aead.encrypt(self._iv(), plaintext, ad)
        self.n += 1
        return out

    def decrypt(self, ad: bytes, ciphertext: bytes) -> bytes:
        if not self._aead:
            return ciphertext
        out = self._aead.decrypt(self._iv(), ciphertext, ad)
        self.n += 1
        return out


class SymmetricState:
    def __init__(self):
        name = PROTOCOL_NAME.encode("utf-8")
        self.h = name
        self.ck = name
        self.cs = CipherState()

    def mix_hash(self, data: bytes) -> None:
        self.h = sha256(self.h + data)

    def mix_key(self, ikm: bytes) -> None:
        ck, k = hkdf(self.ck, ikm, 2)
        self.ck = ck
        self.cs.init(k[:32])

    def encrypt_and_hash(self, plaintext: bytes) -> bytes:
        ct = self.cs.encrypt(self.h, plaintext)
        self.mix_hash(ct)
        return ct

    def decrypt_and_hash(self, ciphertext: bytes) -> bytes:
        pt = self.cs.decrypt(self.h, ciphertext)
        self.mix_hash(ciphertext)
        return pt

    def split(self) -> tuple[CipherState, CipherState]:
        k1, k2 = hkdf(self.ck, EMPTY, 2)
        a, b = CipherState(), CipherState()
        a.init(k1[:32])
        b.init(k2[:32])
        return a, b


class KeyPair:
    def __init__(self):
        self._priv = X25519PrivateKey.generate()
        self.pub = self._priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    def dh(self, public_raw: bytes) -> bytes:
        """与对方的原始公钥计算共享密钥。"""
        return self._priv.exchange(X25519PublicKey.from_public_bytes(public_raw))


class Transport:
    """握手完成后的两个加解密状态：send 加密我方发送的数据，recv 解密收到的数据。"""

    def __init__(self, send: CipherState, recv: CipherState):
        self.send = send
        self.recv = recv


def is_challenge_payload(payload2: bytes) -> bool:
    """应答端在第二条握手消息里要求额外验证时的负载格式。"""
    from .proto import decode_fields, get_bytes, num

    try:
        f = decode_fields(payload2)
    except Exception:
        return False
    kind = num(f, 2, 0)
    challenge = get_bytes(f, 3)
    return 1 in f and kind in (1, 2) and challenge is not None and len(challenge) == 32


def initiator_handshake(exchange, deliver, payload1: bytes, is_challenge=is_challenge_payload) -> Transport:
    """发起端握手。

    exchange(msg1) 发出第一条消息并返回第二条；deliver(msg3) 发出第三条。
    """
    ss = SymmetricState()
    ss.mix_hash(EMPTY)                 # 空的 prologue
    s = KeyPair()
    e = KeyPair()
    ss.mix_hash(e.pub)
    msg1 = e.pub + ss.encrypt_and_hash(payload1)
    m2 = exchange(msg1)
    if len(m2) < 80:
        raise HandshakeError("handshake message 2 too short", "message2")
    re_ = m2[:32]
    ss.mix_hash(re_)
    ss.mix_key(e.dh(re_))
    try:
        rs = ss.decrypt_and_hash(m2[32:80])
        ss.mix_key(e.dh(rs))
        payload2 = ss.decrypt_and_hash(m2[80:])
    except HandshakeError:
        raise
    except Exception as err:
        raise HandshakeError(f"handshake decrypt failed: {str(err)[:80]}", "crypto") from err
    if is_challenge(payload2):
        raise HandshakeError("gateway asked for a challenge", "challenge")
    out3 = ss.encrypt_and_hash(s.pub)
    ss.mix_key(s.dh(re_))
    tail = ss.encrypt_and_hash(EMPTY)
    deliver(out3 + tail)
    send, recv = ss.split()
    return Transport(send, recv)


def responder_handshake(receive, send, payload2: bytes) -> tuple[Transport, bytes]:
    """应答端握手，只用于测试里搭建模拟网关。返回传输状态和发起端的第一条负载。"""
    ss = SymmetricState()
    ss.mix_hash(EMPTY)
    s = KeyPair()
    e = KeyPair()
    m1 = receive()
    re_ = m1[:32]
    ss.mix_hash(re_)
    payload1 = ss.decrypt_and_hash(m1[32:])
    ss.mix_hash(e.pub)
    ss.mix_key(e.dh(re_))
    enc_s = ss.encrypt_and_hash(s.pub)
    ss.mix_key(s.dh(re_))
    enc_p = ss.encrypt_and_hash(payload2)
    send(e.pub + enc_s + enc_p)
    m3 = receive()
    rs = ss.decrypt_and_hash(m3[:48])
    ss.mix_key(e.dh(rs))
    ss.decrypt_and_hash(m3[48:])
    c1, c2 = ss.split()
    return Transport(send=c2, recv=c1), payload1


def random_bytes(n: int) -> bytes:
    return os.urandom(n)
