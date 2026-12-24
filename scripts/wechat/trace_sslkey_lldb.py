#!/usr/bin/env python3
"""lldb tracer v2: log candidate AES keys from BoringSSL EVP_*/AES_* and CommonCrypto CCCrypt*.

Writes jsonl lines {"src":..., "length":..., "key": hex} to WECHAT_DATKEY_OUT
(default ~/dav/archive/raw/wechat/datkey_candidates.jsonl).
"""
import json
import os

try:
    import lldb
except ImportError:
    lldb = None

OUT = os.environ.get("WECHAT_DATKEY_OUT",
                     os.path.join(os.path.expanduser(os.environ.get("ARCHIVE_ROOT") or "~/dav/archive"), 'raw/wechat/datkey_candidates.jsonl'))
_state = {"seen": set(), "n": 0}
_HANDLERS = {}


def _log(src, length, data):
    st = _state
    hx = bytes(data).hex()
    k = (src, length, hx)
    if k in st["seen"]:
        return
    st["seen"].add(k)
    st["n"] += 1
    with open(OUT, "a") as f:
        f.write(json.dumps({"src": src, "length": length, "key": hx}) + "\n")
    if st["n"] % 200 == 0:
        print("[sslkey] candidates: %d" % st["n"], flush=True)


def _read(frame, reg, n):
    r = frame.FindRegister(reg)
    if not r.IsValid():
        return None
    p = r.GetValueAsUnsigned()
    if p == 0:
        return None
    err = lldb.SBError()
    d = frame.GetThread().GetProcess().ReadMemory(p, n, err)
    if not err.Success():
        return None
    return bytes(d)


def _h_evp(frame):
    # int EVP_DecryptInit_ex(EVP_CIPHER_CTX *ctx, const EVP_CIPHER *cipher, ENGINE *impl,
    #                        const unsigned char *key, const unsigned char *iv)
    d = _read(frame, "x3", 32)
    if d:
        _log("evp", 32, d)


def _h_aes_set(frame):
    # int AES_set_decrypt_key(const uint8_t *userKey, const int bits, AES_KEY *key)
    bits = frame.FindRegister("x1").GetValueAsUnsigned()
    n = bits // 8 if bits in (128, 192, 256) else 16
    d = _read(frame, "x0", n)
    if d:
        _log("aes_set", n, d)


def _h_cccrypt(frame):
    kl = frame.FindRegister("x4").GetValueAsUnsigned()
    if kl in (16, 24, 32):
        d = _read(frame, "x3", kl)
        if d:
            _log("cccrypt", kl, d)


def _h_cccrypt_mode(frame):
    kl = frame.FindRegister("x6").GetValueAsUnsigned()
    if kl in (16, 24, 32):
        d = _read(frame, "x5", kl)
        if d:
            _log("cccrypt_mode", kl, d)


_HANDLERS.update({
    "EVP_DecryptInit_ex": _h_evp,
    "EVP_DecryptInit": _h_evp,
    "EVP_EncryptInit_ex": _h_evp,
    "EVP_CipherInit_ex": _h_evp,
    "AES_set_decrypt_key": _h_aes_set,
    "AES_set_encrypt_key": _h_aes_set,
    "CCCrypt": _h_cccrypt,
    "CCCryptorCreate": _h_cccrypt,
    "CCCryptorCreateWithMode": _h_cccrypt_mode,
})


def _make_cb(fn):
    def cb(frame, bp_loc, dict_):
        try:
            fn(frame)
        except Exception as e:
            print("[sslkey] err: %s" % e, flush=True)
        return False
    return cb


def __lldb_init_module(debugger, internal_dict):
    target = debugger.GetSelectedTarget()
    for name, fn in _HANDLERS.items():
        gname = "cb_" + name.replace("_", "_")
        globals()[gname] = _make_cb(fn)
        bp = target.BreakpointCreateByName(name)
        if bp.IsValid() and bp.GetNumLocations() > 0:
            bp.SetScriptCallbackFunction("trace_sslkey_lldb." + gname)
            print("[sslkey] bp %s (%d loc)" % (name, bp.GetNumLocations()), flush=True)
        else:
            print("[sslkey] no symbol: %s" % name, flush=True)
    print("[sslkey] output: %s" % OUT, flush=True)
