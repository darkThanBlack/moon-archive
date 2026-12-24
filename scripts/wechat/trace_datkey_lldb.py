#!/usr/bin/env python3
"""lldb module: log every AES key passed to CommonCrypto CCCrypt* (len 16/24/32) to a jsonl.

Used to hunt the WeChat 4.x ".dat V2" (07085632) key: attach lldb during image viewing /
voice playback and collect candidate keys, then test them offline against a V2 file.

Load inside lldb:  command script import trace_datkey_lldb.py
Env: WECHAT_DATKEY_OUT (default ~/dav/archive/raw/wechat/datkey_candidates.jsonl)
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


def _grab(frame, key_reg, len_reg):
    st = _state
    try:
        kreg = frame.FindRegister(key_reg)
        lreg = frame.FindRegister(len_reg)
        if not (kreg.IsValid() and lreg.IsValid()):
            return False
        kp = kreg.GetValueAsUnsigned()
        kl = lreg.GetValueAsUnsigned()
        if kp == 0 or kl not in (16, 24, 32):
            return False
        err = lldb.SBError()
        data = frame.GetThread().GetProcess().ReadMemory(kp, kl, err)
        if not err.Success():
            return False
        hx = bytes(data).hex()
        key = (kl, hx)
        if key in st["seen"]:
            return False
        st["seen"].add(key)
        st["n"] += 1
        with open(OUT, "a") as f:
            f.write(json.dumps({"length": kl, "key": hx}) + "\n")
        if st["n"] % 200 == 0:
            print("[datkey] candidates: %d" % st["n"], flush=True)
    except Exception as e:
        print("[datkey] err: %s" % e, flush=True)
    return False


def _cb_cccrypt(frame, bp_loc, dict_):
    return _grab(frame, "x3", "x4")


def _cb_cccryptor_create(frame, bp_loc, dict_):
    return _grab(frame, "x3", "x4")


def _cb_cccryptor_create_with_mode(frame, bp_loc, dict_):
    return _grab(frame, "x5", "x6")


def __lldb_init_module(debugger, internal_dict):
    target = debugger.GetSelectedTarget()
    for name, cb in (
            ("CCCrypt", "trace_datkey_lldb._cb_cccrypt"),
            ("CCCryptorCreate", "trace_datkey_lldb._cb_cccryptor_create"),
            ("CCCryptorCreateWithMode", "trace_datkey_lldb._cb_cccryptor_create_with_mode"),
    ):
        bp = target.BreakpointCreateByName(name)
        if bp.IsValid():
            bp.SetScriptCallbackFunction(cb)
            print("[datkey] breakpoint on %s (%d loc)" % (name, bp.GetNumLocations()), flush=True)
        else:
            print("[datkey] WARN: no breakpoint for %s" % name, flush=True)
    print("[datkey] output: %s" % OUT, flush=True)
