"""Assinatura/cifra das requisições a unlock.update.* (portado de UnlockCrypto.kt)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Dict, Tuple

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

IV = b"0102030405060708"
SIGN_KEY = b"2tBeoEyJTunmWUGq7bQH2Abn0k2NhhurOaqBfyxCuLVgn4AVj7swcawe53uDUno"
SID = "miui_unlocktool_client"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def aes_encrypt(key: bytes, data: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    enc = Cipher(algorithms.AES(key), modes.CBC(IV)).encryptor()
    return enc.update(padder.update(data) + padder.finalize()) + enc.finalize()


def aes_decrypt(key: bytes, data: bytes) -> bytes:
    dec = Cipher(algorithms.AES(key), modes.CBC(IV)).decryptor()
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(dec.update(data) + dec.finalize()) + unpadder.finalize()


def decode_key(ssecurity: str) -> bytes:
    clean = ssecurity.strip()
    if not clean:
        raise ValueError("ssecurity vazio — faça login de novo")
    try:
        key = base64.b64decode(clean, validate=True)
    except Exception as exc:
        raise ValueError("ssecurity não é base64 — sessão corrompida") from exc
    if len(key) != 16:
        raise ValueError(f"ssecurity deu {len(key)} bytes em vez de 16 — faça login de novo")
    return key


def sign(path: str, params: Dict[str, str], ssecurity: str) -> Tuple[Dict[str, str], str]:
    """Devolve (parâmetros prontos p/ a URL, signature)."""
    key = decode_key(ssecurity)
    raw = dict(params)
    raw["sid"] = SID
    if "data" in raw:
        raw["data"] = b64(raw["data"].encode("utf-8"))
    order = sorted(raw)
    sign_params = "&".join(f"{k}={raw[k]}" for k in order)
    sign_str = f"POST\n{path}\n{sign_params}"
    hash_hex = hmac.new(SIGN_KEY, sign_str.encode("utf-8"), hashlib.sha1).hexdigest()
    current_sign = b64(aes_encrypt(key, hash_hex.encode("ascii")))

    encrypted = {k: b64(aes_encrypt(key, raw[k].encode("utf-8"))) for k in order}
    parts = [f"{k}={encrypted[k]}" for k in order] + [f"sign={current_sign}", ssecurity]
    signature = b64(hashlib.sha1(f"POST&{path}&{'&'.join(parts)}".encode("utf-8")).digest())

    out = dict(encrypted)
    out["sign"] = current_sign
    out["signature"] = signature
    return out, signature


def decrypt_response(body: str, ssecurity: str) -> dict:
    text = body.strip()
    if not text:
        raise ValueError("resposta vazia")
    try:
        key = decode_key(ssecurity)
        inner = aes_decrypt(key, base64.b64decode(text))
        return json.loads(base64.b64decode(inner).decode("utf-8"))
    except Exception as exc:
        raise ValueError("resposta do servidor não decifrada — confira a zona e a sessão da conta") from exc


def md5_hex(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()
