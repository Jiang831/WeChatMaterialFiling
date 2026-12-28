"""Pure-offline WeChat 4.x V2 .dat image decryption via kvcomm / db seed.

Read-only with respect to WeChat data and processes:
- Never opens Weixin.exe process memory or touches SQLite databases directly.
- Derives V2 AES/XOR keys offline from local kvcomm `key_<code>_*.statistic` files
  or already-extracted `db.cfg_dword` / `db.image_digest`.
- Validates full AES-128-ECB decryption, PKCS#7 alignment (both padded and
  unpadded 16-byte-aligned records), XOR tail, container footer trimming (<=32B),
  and image structure without upstream's buggy Exif header slice check.
- Falls back cleanly to the wrapped upstream MediaDownloader for legacy V1/XOR
  files or accounts without offline key material.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import struct
import tempfile
from ctypes import wintypes
from pathlib import Path
from typing import Callable, Optional, Tuple

V2_MAGIC = b"\x07\x08\x56\x32\x08\x07"
FOOTER_MAX = 32
MAX_DAT_BYTES = 132 * 1024 * 1024  # Slightly above WMF's 128 MiB image limit
FALLBACK = object()

_JPEG_END = b"\xff\xd9"
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_END = b"\x49\x45\x4e\x44\xae\x42\x60\x82"
_AES_BACKEND: Optional[Tuple[str, Callable[[bytes, bytes], bytes]]] = None
_XOR_TABLES = [bytes(i ^ k for i in range(256)) for k in range(256)]


def _build_windows_cng_aes_ecb() -> Callable[[bytes, bytes], bytes]:
    bcrypt = ctypes.WinDLL("bcrypt.dll")
    bcrypt.BCryptOpenAlgorithmProvider.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        wintypes.ULONG,
    ]
    bcrypt.BCryptOpenAlgorithmProvider.restype = wintypes.LONG
    bcrypt.BCryptCloseAlgorithmProvider.argtypes = [ctypes.c_void_p, wintypes.ULONG]
    bcrypt.BCryptCloseAlgorithmProvider.restype = wintypes.LONG
    bcrypt.BCryptSetProperty.argtypes = [
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        wintypes.ULONG,
        wintypes.ULONG,
    ]
    bcrypt.BCryptSetProperty.restype = wintypes.LONG
    bcrypt.BCryptGenerateSymmetricKey.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
        wintypes.ULONG,
    ]
    bcrypt.BCryptGenerateSymmetricKey.restype = wintypes.LONG
    bcrypt.BCryptDecrypt.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
        wintypes.ULONG,
    ]
    bcrypt.BCryptDecrypt.restype = wintypes.LONG
    bcrypt.BCryptDestroyKey.argtypes = [ctypes.c_void_p]
    bcrypt.BCryptDestroyKey.restype = wintypes.LONG

    alg = ctypes.c_void_p()
    st = bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(alg), "AES", None, 0)
    if st != 0:
        raise RuntimeError(f"BCryptOpenAlgorithmProvider failed: 0x{st & 0xffffffff:08x}")
    mode_buf = ctypes.create_unicode_buffer("ChainingModeECB")
    st = bcrypt.BCryptSetProperty(
        alg, "ChainingMode", ctypes.byref(mode_buf), ctypes.sizeof(mode_buf), 0
    )
    if st != 0:
        bcrypt.BCryptCloseAlgorithmProvider(alg, 0)
        raise RuntimeError(f"BCryptSetProperty ECB failed: 0x{st & 0xffffffff:08x}")

    def decrypt_ecb(key16: bytes, ct: bytes) -> bytes:
        raw_key = bytes(key16)
        raw_ct = bytes(ct)
        if len(raw_key) != 16 or not raw_ct or len(raw_ct) % 16 != 0:
            raise ValueError("Invalid AES-128-ECB block input")
        key_buf = ctypes.create_string_buffer(raw_key, 16)
        ct_buf = ctypes.create_string_buffer(raw_ct, len(raw_ct))
        key_handle = ctypes.c_void_p()
        rc = bcrypt.BCryptGenerateSymmetricKey(
            alg, ctypes.byref(key_handle), None, 0, key_buf, 16, 0
        )
        if rc != 0:
            raise RuntimeError(f"BCryptGenerateSymmetricKey failed: 0x{rc & 0xffffffff:08x}")
        try:
            out = ctypes.create_string_buffer(len(raw_ct))
            out_len = wintypes.ULONG(0)
            rc = bcrypt.BCryptDecrypt(
                key_handle, ct_buf, len(raw_ct), None, None, 0, out, len(raw_ct), ctypes.byref(out_len), 0
            )
            if rc != 0:
                raise RuntimeError(f"BCryptDecrypt failed: 0x{rc & 0xffffffff:08x}")
            return out.raw[: out_len.value]
        finally:
            bcrypt.BCryptDestroyKey(key_handle)

    # Keep alg handle attached to the closure so it stays valid for the process lifetime.
    decrypt_ecb._alg_handle = alg  # type: ignore[attr-defined]
    return decrypt_ecb


def get_aes_ecb_decryptor() -> Callable[[bytes, bytes], bytes]:
    """Return a verified AES-128-ECB decryptor (cryptography or Windows CNG)."""
    global _AES_BACKEND
    if _AES_BACKEND is not None:
        return _AES_BACKEND[1]
    name = ""
    fn: Optional[Callable[[bytes, bytes], bytes]] = None
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        def _crypto_dec(key16: bytes, ct: bytes) -> bytes:
            dec = Cipher(algorithms.AES(key16), modes.ECB()).decryptor()
            return dec.update(ct) + dec.finalize()

        name, fn = "cryptography", _crypto_dec
    except Exception:
        if os.name == "nt":
            name, fn = "windows-cng", _build_windows_cng_aes_ecb()
    if fn is None:
        raise RuntimeError("No AES-128-ECB backend available")
    # NIST FIPS-197 Appendix B known-answer self-test.
    kat_pt = fn(
        bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c"),
        bytes.fromhex("3ad77bb40d7a3660a89ecaf32466ef97"),
    )
    if kat_pt != bytes.fromhex("6bc1bee22e409f96e93d7e117393172a"):
        raise RuntimeError(f"AES-128-ECB self-test failed for {name}")
    _AES_BACKEND = (name, fn)
    return fn


def aes_key_bytes(key: str | bytes) -> bytes:
    """Encode an explicit or derived key into exactly 16 AES key bytes."""
    data = key if isinstance(key, (bytes, bytearray)) else key.encode("latin-1")
    return bytes(data[:16]) if len(data) >= 16 else bytes(data).ljust(16, b"\x00")


def clean_account_id(name: str) -> str:
    """Strip trailing `_<hex>=4+` suffix from an account folder name."""
    if "_" in name:
        base, suffix = name.rsplit("_", 1)
        if (
            len(base) >= 4
            and len(suffix) >= 4
            and all(c in "0123456789abcdefABCDEF" for c in suffix)
        ):
            return base
    return name


def identify_magic(pt: bytes) -> Optional[str]:
    """Identify image/container magic from decrypted leading bytes (supports all JPEG markers)."""
    if len(pt) < 4:
        return None
    if pt[:3] == b"\xff\xd8\xff" and 0xC0 <= pt[3] <= 0xFE:
        return "jpg"
    if pt[:8] == _PNG_SIG or (len(pt) < 8 and pt[:4] == b"\x89PNG"):
        return "png"
    if pt[:6] in (b"GIF87a", b"GIF89a") or (len(pt) < 6 and pt[:4] == b"GIF8"):
        return "gif"
    if pt[:4] == b"RIFF" and (len(pt) < 12 or pt[8:12] == b"WEBP"):
        return "webp"
    if pt[:4] == b"wxgf":
        return "wxgf"
    if pt[:2] == b"BM" and (len(pt) < 10 or pt[6:10] == b"\x00\x00\x00\x00"):
        return "bmp"
    return None


def strip_container_footer(plain: bytes, kind: str) -> bytes:
    """Trim trailing WeChat V2 container footer (<=32B) after JPEG/PNG end markers."""
    mark = _JPEG_END if kind == "jpg" else _PNG_END if kind == "png" else None
    if not mark or len(plain) <= len(mark) or plain.endswith(mark):
        return plain
    idx = plain.rfind(mark)
    if idx > 0 and len(plain) - idx - len(mark) <= FOOTER_MAX:
        return plain[: idx + len(mark)]
    return plain


def _infer_tail_xor(kind: str, xor_tail: bytes) -> Optional[int]:
    """Infer single-byte XOR key from the encrypted tail when xor_key was omitted."""
    if not xor_tail:
        return None
    mark = (
        _JPEG_END
        if kind == "jpg"
        else _PNG_END
        if kind == "png"
        else b"\x00;"
        if kind == "gif"
        else None
    )
    if not mark:
        return None
    max_back = min(len(xor_tail), len(mark) + FOOTER_MAX)
    window = xor_tail[-max_back:]
    mlen = len(mark)
    for off in range(len(window) - mlen + 1):
        end_pos = len(window) - off
        start_pos = end_pos - mlen
        if start_pos < 0:
            break
        seg = window[start_pos:end_pos]
        cand = seg[-1] ^ mark[-1]
        if all((b ^ cand) == m for b, m in zip(seg, mark)):
            return cand
    return None


def _valid_bmp(out: bytes) -> bool:
    if len(out) < 54 or out[:2] != b"BM" or out[6:10] != b"\x00\x00\x00\x00":
        return False
    dib = struct.unpack_from("<I", out, 14)[0]
    if dib not in (12, 40, 52, 56, 108, 124):
        return False
    pixel_off = struct.unpack_from("<I", out, 10)[0]
    return 54 <= pixel_off < len(out)


def validate_decrypted_structure(out: bytes, kind: str) -> bool:
    """Verify full decrypted payload structure to prevent false-positive key matches."""
    if kind == "jpg":
        return (
            len(out) >= 12
            and out[:3] == b"\xff\xd8\xff"
            and 0xC0 <= out[3] <= 0xFE
            and _JPEG_END in out[3:]
        )
    if kind == "png":
        return len(out) >= 24 and out[:8] == _PNG_SIG and out.endswith(_PNG_END)
    if kind == "gif":
        return len(out) >= 14 and out[:6] in (b"GIF87a", b"GIF89a") and out.endswith(b";")
    if kind == "webp":
        return (
            len(out) >= 16
            and out[:4] == b"RIFF"
            and out[8:12] == b"WEBP"
            and struct.unpack_from("<I", out, 4)[0] == len(out) - 8
        )
    if kind == "bmp":
        return _valid_bmp(out)
    if kind == "wxgf":
        return len(out) >= 20 and out[:4] == b"wxgf" and b"\x00\x00\x00\x01" in out
    return False


def decrypt_v2_bytes(
    data: bytes,
    aes_key: str | bytes,
    xor_key: Optional[int] = None,
    *,
    aes_dec: Optional[Callable[[bytes, bytes], bytes]] = None,
    strip_footer: bool = True,
) -> Optional[Tuple[bytes, str, int]]:
    """Decrypt and structurally validate a V2 .dat buffer.

    Returns ``(plaintext_bytes, format_ext, resolved_xor_key)`` or ``None``.
    """
    if len(data) < 31 or data[:6] != V2_MAGIC:
        return None
    aes_size, xor_size = struct.unpack_from("<LL", data, 6)
    end = len(data) - xor_size
    if aes_size == 0 or end < 15:
        return None
    aligned = ((aes_size + 15) // 16) * 16
    if 15 + aligned > end:
        return None

    dec = aes_dec or get_aes_ecb_decryptor()
    key16 = aes_key_bytes(aes_key)

    # Fast 1-block rejection before decrypting the entire AES segment.
    first = dec(key16, data[15:31])
    head_kind = identify_magic(first[: min(16, aes_size)])
    if head_kind is None:
        return None

    raw_off = 15 + aligned
    if aligned == 16:
        pt = first
    else:
        pt = first + dec(key16, data[31:raw_off])

    if aligned == aes_size:
        # Aligned records may include an extra 16-byte PKCS#7 padding block or omit it.
        if end - raw_off >= 16 and dec(key16, data[raw_off : raw_off + 16]) == b"\x10" * 16:
            raw_off += 16
    else:
        pad = aligned - aes_size
        if pt[aes_size:] != bytes([pad]) * pad:
            return None
        pt = pt[:aes_size]

    kind = identify_magic(pt[:16])
    if kind is None:
        return None

    mid = data[raw_off:end]
    if xor_size > 0:
        xk = xor_key if xor_key is not None else _infer_tail_xor(kind, data[end:])
        if xk is None:
            return None
        xk &= 0xFF
        tail = data[end:].translate(_XOR_TABLES[xk])
    else:
        xk = (xor_key & 0xFF) if xor_key is not None else 0
        tail = b""

    raw_plain = pt + mid + tail
    trimmed = strip_container_footer(raw_plain, kind)
    if not validate_decrypted_structure(trimmed, kind):
        return None
    return (trimmed if strip_footer else raw_plain), kind, xk


def discover_kvcomm_codes(db=None, *, extra_dirs: Tuple[Path, ...] = ()) -> list[int]:
    """Read candidate cfgDword integers from local kvcomm `key_<code>_*.statistic` files."""
    dirs: list[Path] = list(extra_dirs)
    appdata = os.environ.get("APPDATA")
    if appdata:
        base = Path(appdata) / "Tencent" / "xwechat"
        if base.is_dir():
            try:
                with os.scandir(base) as it:
                    for entry in it:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        ep = Path(entry.path)
                        for rel in ("kvcomm", os.path.join("net", "kvcomm"), os.path.join("ilink", "kvcomm")):
                            cand = ep / rel
                            if cand.is_dir():
                                dirs.append(cand)
            except OSError:
                pass
            direct = base / "kvcomm"
            if direct.is_dir():
                dirs.append(direct)

    for anchor in (getattr(db, "db_dir", None), getattr(db, "account_dir", None)):
        if not anchor:
            continue
        p = Path(os.path.abspath(str(anchor)))
        for root in (p, p.parent):
            for rel in ("kvcomm", os.path.join("net", "kvcomm"), os.path.join("ilink", "kvcomm")):
                cand = root / rel
                if cand.is_dir():
                    dirs.append(cand)

    entries: list[Tuple[float, int]] = []
    seen_dirs = set()
    seen_codes = set()
    for d in dirs:
        try:
            key = str(d.resolve()).lower()
        except OSError:
            continue
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        try:
            with os.scandir(d) as it:
                for item in it:
                    fn = item.name
                    if not (fn.startswith("key_") and fn.endswith(".statistic")):
                        continue
                    code_txt = fn[4:].split("_", 1)[0]
                    if not code_txt.isdigit():
                        continue
                    code = int(code_txt)
                    if code in seen_codes:
                        continue
                    seen_codes.add(code)
                    try:
                        mtime = item.stat().st_mtime
                    except OSError:
                        mtime = 0.0
                    entries.append((mtime, code))
        except OSError:
            continue
    entries.sort(reverse=True)
    return [code for _, code in entries]


def derive_image_keys(cfg_dword: int, ident: str) -> Tuple[bytes, int]:
    """Derive 16-byte ASCII AES key and single-byte XOR key from cfgDword + account id."""
    digest = hashlib.md5(f"{cfg_dword}{ident}".encode("utf-8"), usedforsecurity=False).hexdigest()
    return digest[:16].encode("ascii"), cfg_dword & 0xFF


def _account_cache_id(account: str) -> str:
    return hashlib.sha256(account.encode("utf-8")).hexdigest()[:16]


def _session_cache_path(db) -> Optional[Path]:
    workdir = getattr(db, "workdir", None)
    if not workdir:
        return None
    try:
        p = Path(workdir)
        return p / "wmf_v2_image_keys.json"
    except (TypeError, ValueError):
        return None


def _load_session_key(db, account: str) -> Optional[Tuple[bytes, int]]:
    path = _session_cache_path(db)
    if path is None or not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8") as fp:
            saved = json.load(fp)
        entry = saved.get(_account_cache_id(account))
        if not isinstance(entry, dict):
            return None
        aes_hex = entry.get("aes_hex")
        xor_val = entry.get("xor")
        if (
            isinstance(aes_hex, str)
            and re.fullmatch(r"[0-9a-f]{32}", aes_hex)
            and type(xor_val) is int
            and 0 <= xor_val <= 0xFF
        ):
            return bytes.fromhex(aes_hex), xor_val
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    return None


def _save_session_key(db, account: str, aes_key16: bytes, xor_key: int) -> None:
    path = _session_cache_path(db)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        saved = {}
        if path.is_file():
            try:
                with path.open("r", encoding="utf-8") as fp:
                    loaded = json.load(fp)
                if isinstance(loaded, dict):
                    saved = loaded
            except (OSError, ValueError, json.JSONDecodeError):
                saved = {}
        key_id = _account_cache_id(account)
        entry = {"aes_hex": aes_key16.hex(), "xor": int(xor_key) & 0xFF}
        if saved.get(key_id) == entry:
            return
        saved[key_id] = entry
        fd, tmp_name = tempfile.mkstemp(prefix=".wmf-v2k-", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                json.dump(saved, fp, ensure_ascii=True)
                fp.flush()
            os.replace(tmp_name, path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
    except OSError:
        pass


def _account_id_forms(db) -> list[str]:
    forms: list[str] = []
    for raw in (getattr(db, "wxid", None), getattr(db, "account", None)):
        if not isinstance(raw, str) or not raw.strip():
            continue
        cleaned = clean_account_id(raw.strip())
        for item in (cleaned, raw.strip()):
            if item and item not in forms:
                forms.append(item)
    return forms


def resolve_and_decrypt_v2(
    reader,
    data: bytes,
    *,
    explicit_aes: Optional[str | bytes] = None,
    explicit_xor: Optional[int] = None,
    extra_kvcomm_dirs: Tuple[Path, ...] = (),
    strip_footer: bool = True,
) -> Optional[Tuple[bytes, str]]:
    """Decrypt a V2 .dat buffer using explicit -> cache -> db seed -> kvcomm."""
    db = getattr(reader, "db", None)
    account = getattr(db, "account", None) or getattr(db, "wxid", None) or ""
    aes_dec = get_aes_ecb_decryptor()

    def try_pair(ak: str | bytes, xk: Optional[int], persist: bool = False) -> Optional[Tuple[bytes, str]]:
        res = decrypt_v2_bytes(data, ak, xk, aes_dec=aes_dec, strip_footer=strip_footer)
        if res is None:
            return None
        out, kind, resolved_xor = res
        ak16 = aes_key_bytes(ak)
        try:
            reader._wmf_v2_key = (ak16, resolved_xor)
        except Exception:
            pass
        if persist and db is not None and account:
            _save_session_key(db, account, ak16, resolved_xor)
        return out, kind

    # 1) Explicit call-site key or reader-configured key.
    for cand_key in (explicit_aes, getattr(reader, "_image_key", None)):
        if cand_key:
            hit = try_pair(cand_key, explicit_xor, persist=False)
            if hit is not None:
                return hit

    # 2) In-memory verified cache on this reader instance.
    cached = getattr(reader, "_wmf_v2_key", None)
    if isinstance(cached, tuple) and len(cached) == 2:
        hit = try_pair(cached[0], explicit_xor if explicit_xor is not None else cached[1], persist=False)
        if hit is not None:
            return hit

    # 3) Temporary session-scoped cache in db.workdir.
    if db is not None and account:
        session_cached = _load_session_key(db, account)
        if session_cached is not None:
            hit = try_pair(
                session_cached[0],
                explicit_xor if explicit_xor is not None else session_cached[1],
                persist=False,
            )
            if hit is not None:
                return hit

    # 4) Already-extracted db.image_digest / db.cfg_dword (4.1.x & 4.2.1.11).
    cfg_dword = getattr(reader, "_cfg_dword", None)
    if cfg_dword is None and db is not None:
        cfg_dword = getattr(db, "cfg_dword", None)
    digest = getattr(db, "image_digest", None) if db is not None else None
    if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{32}", digest):
        xk = explicit_xor if explicit_xor is not None else (cfg_dword & 0xFF if isinstance(cfg_dword, int) and cfg_dword > 0 else None)
        hit = try_pair(digest[:16].encode("ascii"), xk, persist=True)
        if hit is not None:
            return hit
    id_forms = _account_id_forms(db) if db is not None else []
    if isinstance(cfg_dword, int) and cfg_dword > 0:
        for ident in id_forms:
            ak16, xk = derive_image_keys(cfg_dword, ident)
            hit = try_pair(ak16, explicit_xor if explicit_xor is not None else xk, persist=True)
            if hit is not None:
                return hit

    # 5) Pure-offline kvcomm derivation (4.1.x & 4.2.1.52/53/57+).
    if id_forms:
        for code in discover_kvcomm_codes(db, extra_dirs=extra_kvcomm_dirs):
            for ident in id_forms:
                ak16, xk = derive_image_keys(code, ident)
                hit = try_pair(ak16, explicit_xor if explicit_xor is not None else xk, persist=True)
                if hit is not None:
                    return hit
                # Secondary check: raw 16-byte MD5 digest (documented community variant).
                raw16 = hashlib.md5(f"{code}{ident}".encode("utf-8"), usedforsecurity=False).digest()
                hit = try_pair(raw16, explicit_xor if explicit_xor is not None else xk, persist=True)
                if hit is not None:
                    return hit

    return None


def decrypt_v2_bytes_matching(
    reader,
    data: bytes,
    expected_size: int,
    expected_md5: str,
    *,
    extra_kvcomm_dirs: Tuple[Path, ...] = (),
) -> Optional[Tuple[bytes, str]]:
    """Decrypt a V2 or plain buffer and accept only exact (size, md5) match.

    Some WeChat images carry a 24-byte trailing footer included in the message's
    declared ``datasize``/``fullmd5``, while others append an external V2 footer.
    Checking both the unstripped and footer-trimmed buffers against the exact
    cryptographic (size, md5) resolves the ambiguity with zero false positives.
    """
    if (
        type(expected_size) is not int
        or expected_size <= 0
        or not isinstance(expected_md5, str)
        or not re.fullmatch(r"[0-9a-f]{32}", expected_md5)
        or expected_md5 == "0" * 32
    ):
        return None
    if len(data) >= 31 and data[:6] == V2_MAGIC:
        res = resolve_and_decrypt_v2(
            reader, data, strip_footer=False, extra_kvcomm_dirs=extra_kvcomm_dirs
        )
        if res is None:
            return None
        raw_plain, kind = res
        if (
            len(raw_plain) == expected_size
            and hashlib.md5(raw_plain, usedforsecurity=False).hexdigest() == expected_md5
        ):
            return raw_plain, kind
        trimmed = strip_container_footer(raw_plain, kind)
        if (
            trimmed is not raw_plain
            and len(trimmed) == expected_size
            and hashlib.md5(trimmed, usedforsecurity=False).hexdigest() == expected_md5
        ):
            return trimmed, kind
        return None
    if (
        len(data) == expected_size
        and hashlib.md5(data, usedforsecurity=False).hexdigest() == expected_md5
    ):
        kind = identify_magic(data[:16])
        if kind is not None and validate_decrypted_structure(strip_container_footer(data, kind), kind):
            return data, kind
    return None


def _select_tier_file(reader, files: dict, tier: Optional[str]) -> Optional[Tuple[str, str]]:
    """Mirror upstream MediaDownloader.download_image tier selection without silent downgrade."""
    mid_sz = (files.get("mid") or (None, 0))[1]
    ready_fn = getattr(reader, "original_ready", None)

    def orig_ok(size: int) -> bool:
        if callable(ready_fn):
            try:
                return bool(ready_fn(size, mid_sz))
            except TypeError:
                return bool(ready_fn(size))
        return size > 0

    if tier is None:
        if "mid" in files:
            return files["mid"][0], ""
        if "thumb" in files:
            return files["thumb"][0], "_thumb"
        return None
    if tier == "original":
        hit = files.get("original")
        if not hit or not orig_ok(hit[1]):
            return None
        return hit[0], "_h"
    if tier == "best":
        hit = files.get("original")
        if hit and orig_ok(hit[1]):
            return hit[0], "_h"
        if "mid" in files:
            return files["mid"][0], ""
        if "thumb" in files:
            return files["thumb"][0], "_thumb"
        return None
    if tier == "full":
        hit = files.get("original")
        if hit and orig_ok(hit[1]):
            return hit[0], "_h"
        if "mid" in files:
            return files["mid"][0], ""
        return None
    if tier in ("mid", "thumb"):
        hit = files.get(tier)
        if not hit:
            return None
        return hit[0], ("" if tier == "mid" else "_thumb")
    return None


def _safe_output_stem(user: str, local_id: int, suffix: str) -> str:
    clean_user = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(user)).strip(". ") or "chat"
    return f"{clean_user}_{local_id}{suffix}"


def _write_output(reader, data: bytes, kind: str, stem: str, save_dir: Optional[str], *, keep_wxgf: bool) -> str:
    ext = kind
    payload = data
    if kind == "wxgf" and not keep_wxgf:
        conv = getattr(reader, "_wxgf_to_jpg", None)
        if callable(conv):
            jpg = conv(data)
            if isinstance(jpg, (bytes, bytearray)) and jpg[:3] == b"\xff\xd8\xff":
                payload = bytes(jpg)
                ext = "jpg"
    out_dir = Path(save_dir or getattr(reader, "save_dir", "")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    target = (out_dir / f"{stem}.{ext}").resolve()
    if not target.is_relative_to(out_dir):
        raise ValueError("UNSAFE_OUTPUT_PATH")
    if target.is_symlink() or (hasattr(target, "is_junction") and target.is_junction()):
        raise ValueError("UNSAFE_OUTPUT_PATH")
    try:
        with target.open("xb") as fp:
            fp.write(payload)
    except FileExistsError:
        fd, tmp_name = tempfile.mkstemp(prefix=f"{stem}-", suffix=f".{ext}", dir=out_dir)
        try:
            with os.fdopen(fd, "wb") as fp:
                fp.write(payload)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        target = Path(tmp_name).resolve()
    return str(target)


def try_download_v2_image(
    reader,
    user: str,
    local_id: int,
    *,
    save_dir: Optional[str] = None,
    aes_key: Optional[str] = None,
    xor_key: Optional[int] = None,
    tier: Optional[str] = None,
    shard: Optional[str] = None,
    keep_wxgf: bool = False,
    extra_kvcomm_dirs: Tuple[Path, ...] = (),
):
    """Attempt pure-offline V2 decryption; return FALLBACK to let upstream handle non-V2/misses."""
    db = getattr(reader, "db", None)
    get_row = getattr(db, "get_message_row", None)
    img_md5 = getattr(reader, "_img_md5", None)
    img_files = getattr(reader, "_image_files", None)
    if not (callable(get_row) and callable(img_md5) and callable(img_files)):
        return FALLBACK

    row = get_row(user, local_id, local_type=3, shard=shard)
    if not row or row.get("local_type") != 3:
        return None
    md5 = img_md5(row)
    if not md5:
        return None
    files = img_files(user, md5)
    if not files:
        return None
    selected = _select_tier_file(reader, files, tier)
    if selected is None:
        return None
    dat_path, suffix = selected
    if not dat_path or not os.path.isfile(dat_path):
        return None

    try:
        st = os.stat(dat_path)
        if st.st_size < 31 or st.st_size > MAX_DAT_BYTES:
            return FALLBACK
        with open(dat_path, "rb") as fp:
            magic = fp.read(6)
            if magic != V2_MAGIC:
                return FALLBACK
            raw = magic + fp.read()
    except OSError:
        return FALLBACK

    try:
        decrypted = resolve_and_decrypt_v2(
            reader,
            raw,
            explicit_aes=aes_key,
            explicit_xor=xor_key,
            extra_kvcomm_dirs=extra_kvcomm_dirs,
        )
    except Exception:
        return FALLBACK

    if decrypted is None:
        return FALLBACK

    out_bytes, kind = decrypted
    stem = _safe_output_stem(user, local_id, suffix)
    return _write_output(reader, out_bytes, kind, stem, save_dir, keep_wxgf=keep_wxgf)


_DOWNLOAD_PARAMS = ("user", "local_id", "save_dir", "aes_key", "xor_key", "tier", "shard")
_DOWNLOAD_PARAM_SET = frozenset(_DOWNLOAD_PARAMS)


def try_download_v2_call(reader, args: tuple, kwargs: dict, *, keep_wxgf: bool = False):
    """Forward arbitrary download_image(*args, **kwargs) calls safely into offline V2."""
    if len(args) > len(_DOWNLOAD_PARAMS) or any(k not in _DOWNLOAD_PARAM_SET for k in kwargs):
        return FALLBACK
    bound = {}
    for name, value in zip(_DOWNLOAD_PARAMS, args):
        if name in kwargs:
            return FALLBACK
        bound[name] = value
    bound.update(kwargs)
    if "user" not in bound or "local_id" not in bound:
        return FALLBACK
    return try_download_v2_image(
        reader,
        bound["user"],
        bound["local_id"],
        save_dir=bound.get("save_dir"),
        aes_key=bound.get("aes_key"),
        xor_key=bound.get("xor_key"),
        tier=bound.get("tier"),
        shard=bound.get("shard"),
        keep_wxgf=keep_wxgf,
    )

