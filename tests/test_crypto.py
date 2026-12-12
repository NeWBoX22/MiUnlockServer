import base64
import json

import pytest

from miunlock_server import unlock_crypto as c

SS = base64.b64encode(b"0123456789abcdef").decode()


def test_nonce_signature_matches_reference():
    params, sig = c.sign("/api/v2/nonce", {"r": "abcdefghijklmnop"}, SS)
    assert params["sign"] == "XFv1P9ZNVnpcSmiLr6qagzk9mbNl8+I8ZiNAhzYdai4a5siB1WbPx0YtlPWwCd8y"
    assert sig == "rL9oqbyaxIk982Izm6yjIkL9PaU="


def test_aha_unlock_with_data_matches_reference():
    data = json.dumps({"product": "alioth", "operate": "unlock"}, separators=(",", ":"))
    params, sig = c.sign("/api/v3/ahaUnlock", {"appId": "1", "nonce": "NONCE123", "data": data}, SS)
    assert params["sign"] == "xJSzERpFGMO/m/TbpkCQQWCpeCvIK5K4psHm4GetYMAfhR1vH7yzuGGeweYG/G9t"
    assert sig == "8oPs+vjXvQtyo8t3ZcVfGPzxBE0="


def test_ssecurity_never_leaves_in_params():
    params, _ = c.sign("/api/v2/nonce", {"r": "x"}, SS)
    assert {"sid", "sign", "signature", "r"} <= set(params)
    assert SS not in params.values()


def test_decrypt_response_reference():
    body = "Pf2pu9ZFqWS5nkGPvg5qOMl26gEX1jnoMIIVr/OH0kKj6/ZF13cK3evev7hJuIqC"
    js = c.decrypt_response(body, SS)
    assert js["code"] == 0 and js["nonce"] == "TESTNONCE"


def test_bad_key_is_rejected():
    with pytest.raises(ValueError):
        c.decode_key("")
    with pytest.raises(ValueError):
        c.decode_key(base64.b64encode(b"short").decode())


def test_md5():
    assert c.md5_hex("hello") == "5d41402abc4b2a76b9719d911017c592"
