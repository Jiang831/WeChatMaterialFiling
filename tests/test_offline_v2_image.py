"""Unit tests for pure-offline V2 .dat image decryption via kvcomm / db seed."""
import ctypes
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import time
import unittest
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image
from adapter import Message
from adapter.core import call, diagnostic_scope
from full_media import IMAGE_EXACT, MediaPolicy, extract_media, local_image_reader
import offline_v2_image as v2


def _aes_ecb_encrypt(key16: bytes, pt: bytes) -> bytes:
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        enc = Cipher(algorithms.AES(key16), modes.ECB()).encryptor()
        return enc.update(pt) + enc.finalize()
    except Exception:
        bcrypt = ctypes.WinDLL("bcrypt.dll")
        bcrypt.BCryptOpenAlgorithmProvider.argtypes = [
            ctypes.POINTER(ctypes.c_void_p), ctypes.c_wchar_p, ctypes.c_wchar_p, wintypes.ULONG
        ]
        bcrypt.BCryptOpenAlgorithmProvider.restype = wintypes.LONG
        bcrypt.BCryptCloseAlgorithmProvider.argtypes = [ctypes.c_void_p, wintypes.ULONG]
        bcrypt.BCryptCloseAlgorithmProvider.restype = wintypes.LONG
        bcrypt.BCryptSetProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG
        ]
        bcrypt.BCryptSetProperty.restype = wintypes.LONG
        bcrypt.BCryptGenerateSymmetricKey.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, wintypes.ULONG,
            ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG
        ]
        bcrypt.BCryptGenerateSymmetricKey.restype = wintypes.LONG
        bcrypt.BCryptEncrypt.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p,
            ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG,
            ctypes.POINTER(wintypes.ULONG), wintypes.ULONG
        ]
        bcrypt.BCryptEncrypt.restype = wintypes.LONG
        bcrypt.BCryptDestroyKey.argtypes = [ctypes.c_void_p]
        bcrypt.BCryptDestroyKey.restype = wintypes.LONG

        alg = ctypes.c_void_p()
        assert bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(alg), "AES", None, 0) == 0
        try:
            mode = ctypes.create_unicode_buffer("ChainingModeECB")
            assert bcrypt.BCryptSetProperty(alg, "ChainingMode", ctypes.byref(mode), ctypes.sizeof(mode), 0) == 0
            kh = ctypes.c_void_p()
            kb = ctypes.create_string_buffer(key16, 16)
            assert bcrypt.BCryptGenerateSymmetricKey(alg, ctypes.byref(kh), None, 0, kb, 16, 0) == 0
            try:
                pb = ctypes.create_string_buffer(pt, len(pt))
                out = ctypes.create_string_buffer(len(pt))
                n = wintypes.ULONG(0)
                assert bcrypt.BCryptEncrypt(kh, pb, len(pt), None, None, 0, out, len(pt), ctypes.byref(n), 0) == 0
                return out.raw[: n.value]
            finally:
                bcrypt.BCryptDestroyKey(kh)
        finally:
            bcrypt.BCryptCloseAlgorithmProvider(alg, 0)


def _make_v2_dat(
    plain: bytes,
    aes_key16: bytes,
    xor_key: int,
    *,
    aes_size: int = 1024,
    xor_size: int = 512,
    extra_pad_when_aligned: bool = True,
    footer: bytes = b"",
) -> bytes:
    payload = plain + footer
    aes_len = min(aes_size, len(payload))
    xor_len = min(xor_size, max(0, len(payload) - aes_len))
    aes_plain = payload[:aes_len]
    mid_plain = payload[aes_len : len(payload) - xor_len] if xor_len else payload[aes_len:]
    xor_plain = payload[len(payload) - xor_len :] if xor_len else b""

    rem = aes_len % 16
    if rem:
        pad = 16 - rem
        padded = aes_plain + bytes([pad]) * pad
    elif extra_pad_when_aligned:
        padded = aes_plain + bytes([16]) * 16
    else:
        padded = aes_plain

    aes_ct = _aes_ecb_encrypt(aes_key16, padded)
    xk = xor_key & 0xFF
    xor_ct = bytes(b ^ xk for b in xor_plain)
    header = v2.V2_MAGIC + struct.pack("<LLB", aes_len, xor_len, 0)
    return header + aes_ct + mid_plain + xor_ct


def _make_real_exif_jpeg(description_len: int = 4200) -> bytes:
    buf = io.BytesIO()
    im = Image.new("RGB", (64, 48), (40, 120, 200))
    exif = im.getexif()
    exif[0x010E] = "A" * description_len
    exif[0x010F] = "TestCamera"
    im.save(buf, format="JPEG", exif=exif.tobytes())
    raw = buf.getvalue()
    # Ensure APP1 Exif is the first segment with length >= 256 (pt[4] != 0),
    # which triggers upstream v1.3.0.5..1.3.0.13's _jpeg_like() false rejection.
    if raw[2:4] != b"\xff\xe1":
        # Move APP1 before JFIF APP0 when Pillow emits APP0 first.
        pos = 2
        app1 = None
        rest = bytearray(b"\xff\xd8")
        while pos < len(raw) and raw[pos] == 0xFF:
            marker = raw[pos + 1]
            if marker in (0xDA, 0xD9):
                rest.extend(raw[pos:])
                break
            seg_len = struct.unpack_from(">H", raw, pos + 2)[0]
            seg = raw[pos : pos + 2 + seg_len]
            if marker == 0xE1 and app1 is None:
                app1 = seg
            else:
                rest.extend(seg)
            pos += 2 + seg_len
        assert app1 is not None
        raw = b"\xff\xd8" + app1 + bytes(rest[2:])
    assert raw[:4] == b"\xff\xd8\xff\xe1" and raw[4] != 0 and raw[6:12] == b"Exif\x00\x00"
    return raw


def _make_jpeg_with_segment(marker_byte: int, seg_payload: bytes) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (40, 120, 200)).save(buf, format="JPEG")
    raw = buf.getvalue()
    assert raw[:2] == b"\xff\xd8"
    seg_len = len(seg_payload) + 2
    segment = bytes([0xFF, marker_byte]) + struct.pack(">H", seg_len) + seg_payload
    return b"\xff\xd8" + segment + raw[2:]


def _make_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 200, 90)).save(buf, format="PNG")
    return buf.getvalue()


class _FakeDownloader:
    def __init__(self, db, save_dir=None, image_key=None, cfg_dword=None, *, image_key_scan_timeout=None):
        self.db = db
        self.save_dir = save_dir
        self._image_key = image_key
        self._cfg_dword = cfg_dword
        self._image_key_scan_timeout = image_key_scan_timeout
        self.files_by_md5 = {}
        self.upstream_calls = []
        self.wxgf_converted = 0

    @staticmethod
    def original_ready(size, mid_size=0):
        return size >= 64

    def _img_md5(self, row):
        return row.get("md5")

    def _image_files(self, user, md5):
        return self.files_by_md5.get((user, md5), {})

    def _wxgf_to_jpg(self, data):
        self.wxgf_converted += 1
        return _make_jpeg_with_segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")

    def download_image(self, user, local_id, save_dir=None, aes_key=None, xor_key=None, tier=None, shard=None):
        self.upstream_calls.append((user, local_id, tier, shard))
        return "UPSTREAM_FALLBACK_SENTINEL"


class OfflineV2ImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.appdata = self.base / "appdata"
        self.workdir = self.base / "session_work"
        self.workdir.mkdir()
        self.db_dir = self.base / "xwechat_files"
        self.acct_dir = self.db_dir / "acct_demo_a1b2"
        self.acct_dir.mkdir(parents=True)

    def _make_db(self, account="acct_demo_a1b2", wxid="acct_demo", cfg_dword=None, image_digest=None, rows=None):
        rows = rows or {}
        return SimpleNamespace(
            account=account,
            wxid=wxid,
            db_dir=str(self.db_dir),
            account_dir=str(self.acct_dir),
            workdir=str(self.workdir),
            cfg_dword=cfg_dword,
            image_digest=image_digest,
            get_message_row=lambda user, lid, local_type=None, shard=None: rows.get((user, lid)),
        )

    def test_exif_large_segment_and_app5_and_app13_decrypt_via_kvcomm(self):
        # Upstream v1.3.0.5..1.3.0.13 falsely rejects Exif APP1 length >= 256 (pt[4] != 0)
        # and APP5 / APP13 markers. Verify offline V2 accepts all of them byte-for-byte.
        code = 314159265
        kv_dir = self.appdata / "Tencent" / "xwechat" / "net_1" / "kvcomm"
        kv_dir.mkdir(parents=True)
        (kv_dir / f"key_{code}_stat.statistic").write_bytes(b"ok")

        aes_key, xor_key = v2.derive_image_keys(code, "acct_demo")
        exif_jpg = _make_real_exif_jpeg(4200)
        app5_jpg = _make_jpeg_with_segment(0xE5, b"APP5META" + b"\x01" * 20)
        app13_jpg = _make_jpeg_with_segment(0xED, b"Photoshop 3.0\x00" + b"\x02" * 40)

        for idx, jpg in enumerate((exif_jpg, app5_jpg, app13_jpg), 1):
            dat_path = self.acct_dir / f"img_{idx}_h.dat"
            dat_path.write_bytes(_make_v2_dat(jpg, aes_key, xor_key, aes_size=1024, xor_size=256))
            md5 = hashlib.md5(jpg, usedforsecurity=False).hexdigest()
            row = {
                "local_id": idx,
                "local_type": 3,
                "sort_seq": idx,
                "shard": "message_0.db",
                "md5": md5,
                "content": f'<msg><img hdlength="{len(jpg)}" md5="{md5}" originsourcemd5="{md5}"/></msg>',
            }
            db = self._make_db(rows={("grp@chatroom", idx): row})
            Reader = local_image_reader(_FakeDownloader)
            stage = self.base / f"stage_{idx}"
            stage.mkdir()
            reader = Reader(db, save_dir=str(stage), image_key_scan_timeout=5)
            reader.files_by_md5[("grp@chatroom", md5)] = {"original": (str(dat_path), dat_path.stat().st_size)}
            reader.image_status = lambda *a, **kw: {"tiers": {"original": dat_path.stat().st_size}}

            adapter = SimpleNamespace(account="acct_demo_a1b2", db=db, media=reader)
            msg = Message("acct_demo_a1b2", "grp@chatroom", "message_0.db", idx, idx, "image", None, 1767225600)
            events = []
            with patch.dict(os.environ, {"APPDATA": str(self.appdata)}), diagnostic_scope(events):
                result = extract_media(adapter, msg, stage, MediaPolicy("original_only"))

            self.assertEqual(result.status, "local_media_verified", msg=f"idx={idx} result={result!r} events={events!r}")
            self.assertEqual(result.quality, IMAGE_EXACT)
            self.assertEqual(Path(result.path).read_bytes(), jpg)
            self.assertEqual(reader.upstream_calls, [])
            self.assertEqual(events, [])

    def test_aligned_aes_with_and_without_extra_padding_and_24b_footer(self):
        aes_key, xor_key = v2.derive_image_keys(98765432, "acct_demo")
        jpg = _make_jpeg_with_segment(0xE1, b"Exif\x00\x00II*\x00" + b"\x00" * 512)
        png = _make_png()

        for extra_pad in (True, False):
            dat_jpg = _make_v2_dat(
                jpg, aes_key, xor_key, aes_size=1024, xor_size=128,
                extra_pad_when_aligned=extra_pad, footer=b"F" * 24,
            )
            out_jpg = v2.decrypt_v2_bytes(dat_jpg, aes_key, xor_key)
            self.assertIsNotNone(out_jpg)
            self.assertEqual(out_jpg[0], jpg)
            self.assertEqual(out_jpg[1], "jpg")

            dat_png = _make_v2_dat(
                png, aes_key, xor_key, aes_size=256, xor_size=64,
                extra_pad_when_aligned=extra_pad, footer=b"P" * 24,
            )
            out_png = v2.decrypt_v2_bytes(dat_png, aes_key, xor_key)
            self.assertIsNotNone(out_png)
            self.assertEqual(out_png[0], png)
            self.assertEqual(out_png[1], "png")

        # Unaligned aes_size + >32B legitimate JPEG trailing data must not be stripped.
        long_trail_jpg = jpg + b"T" * 64
        dat_unaligned = _make_v2_dat(long_trail_jpg, aes_key, xor_key, aes_size=509, xor_size=90)
        out_trail = v2.decrypt_v2_bytes(dat_unaligned, aes_key, xor_key)
        self.assertIsNotNone(out_trail)
        self.assertEqual(out_trail[0], long_trail_jpg)

    def test_wxgf_native_mid_keeps_raw_wxgf_while_standard_converts(self):
        code = 42424242
        aes_key, xor_key = v2.derive_image_keys(code, "acct_demo")
        kv_dir = self.appdata / "Tencent" / "xwechat" / "net" / "kvcomm"
        kv_dir.mkdir(parents=True)
        (kv_dir / f"key_{code}_a.statistic").write_bytes(b"1")

        wxgf_payload = b"wxgf\x13" + bytes(20) + b"\x00\x00\x00\x01\x40\x01" + b"\xaa" * 200
        dat_path = self.acct_dir / "mid_wxgf.dat"
        dat_path.write_bytes(_make_v2_dat(wxgf_payload, aes_key, xor_key, aes_size=64, xor_size=32))

        row = {"local_id": 9, "local_type": 3, "md5": "a" * 32}
        db = self._make_db(rows={("grp@chatroom", 9): row})
        Reader = local_image_reader(_FakeDownloader)
        out_native = self.base / "out_native"
        out_std = self.base / "out_std"
        reader = Reader(db, save_dir=str(out_std))
        reader.files_by_md5[("grp@chatroom", "a" * 32)] = {"mid": (str(dat_path), dat_path.stat().st_size)}

        with patch.dict(os.environ, {"APPDATA": str(self.appdata)}):
            # Wire files_by_md5 on the lazy ordinary reader too.
            orig_factory = reader._ordinary_factory

            def factory():
                ord_r = orig_factory()
                ord_r.files_by_md5 = reader.files_by_md5
                return ord_r

            reader._ordinary_factory = factory
            p_native = reader.download_native_mid("grp@chatroom", 9, save_dir=str(out_native), tier="mid")
            p_std = reader.download_image("grp@chatroom", 9, save_dir=str(out_std), tier="mid")

        self.assertTrue(p_native.endswith(".wxgf"))
        self.assertEqual(Path(p_native).read_bytes(), wxgf_payload)
        self.assertTrue(p_std.endswith(".jpg"))
        self.assertEqual(reader.wxgf_converted, 1)
        self.assertEqual(reader.upstream_calls, [])

    def test_kvcomm_prefers_newest_and_supports_raw_account_and_session_cache(self):
        old_code, new_code = 11111111, 22222222
        kv_old = self.appdata / "Tencent" / "xwechat" / "net" / "kvcomm"
        kv_new = self.appdata / "Tencent" / "xwechat" / "net_1" / "kvcomm"
        kv_old.mkdir(parents=True)
        kv_new.mkdir(parents=True)
        f_old = kv_old / f"key_{old_code}_0.statistic"
        f_new = kv_new / f"key_{new_code}_0.statistic"
        f_old.write_bytes(b"old")
        f_new.write_bytes(b"new")
        os.utime(f_old, (1700000000, 1700000000))
        os.utime(f_new, (1700005000, 1700005000))

        with patch.dict(os.environ, {"APPDATA": str(self.appdata)}):
            self.assertEqual(v2.discover_kvcomm_codes(), [new_code, old_code])

        # Derive using FULL raw account id (with hex suffix), not just stripped id.
        aes_key, xor_key = v2.derive_image_keys(new_code, "acct_demo_a1b2")
        jpg = _make_jpeg_with_segment(0xE1, b"Exif\x00\x00MM\x00*" + b"\x00" * 600)
        dat_path = self.acct_dir / "raw_id_h.dat"
        dat_path.write_bytes(_make_v2_dat(jpg, aes_key, xor_key, aes_size=512, xor_size=128))

        row = {"local_id": 11, "local_type": 3, "md5": "b" * 32}
        db = self._make_db(rows={("grp@chatroom", 11): row})
        Reader = local_image_reader(_FakeDownloader)
        out1 = self.base / "out1"
        r1 = Reader(db, save_dir=str(out1))
        r1.files_by_md5[("grp@chatroom", "b" * 32)] = {"original": (str(dat_path), dat_path.stat().st_size)}

        with patch.dict(os.environ, {"APPDATA": str(self.appdata)}):
            p1 = call(r1.download_image, "grp@chatroom", 11, save_dir=str(out1), tier="original")
        self.assertEqual(Path(p1).read_bytes(), jpg)

        # Session cache file must not expose raw account identifier.
        cache_file = self.workdir / "wmf_v2_image_keys.json"
        self.assertTrue(cache_file.is_file())
        raw_cache_text = cache_file.read_text(encoding="utf-8")
        self.assertNotIn("acct_demo", raw_cache_text)

        # Remove kvcomm entirely; a fresh reader sharing workdir must still succeed from session cache.
        f_old.unlink()
        f_new.unlink()
        out2 = self.base / "out2"
        r2 = Reader(db, save_dir=str(out2))
        r2.files_by_md5 = r1.files_by_md5
        with patch.dict(os.environ, {"APPDATA": str(self.appdata)}):
            p2 = call(r2.download_image, "grp@chatroom", 11, save_dir=str(out2), tier="original")
        self.assertEqual(Path(p2).read_bytes(), jpg)
        self.assertEqual(r2.upstream_calls, [])

    def test_db_seed_used_when_kvcomm_missing_and_fallback_when_no_key(self):
        cfg = 55667788
        aes_key, xor_key = v2.derive_image_keys(cfg, "acct_demo")
        jpg = _make_jpeg_with_segment(0xE1, b"Exif\x00\x00MM\x00*" + b"\x00" * 800)
        dat_path = self.acct_dir / "seed_h.dat"
        dat_path.write_bytes(_make_v2_dat(jpg, aes_key, xor_key, aes_size=512, xor_size=64))
        row = {"local_id": 21, "local_type": 3, "md5": "c" * 32}

        # With db.cfg_dword (no kvcomm files), offline channel still decrypts Exif JPEG.
        db_seed = self._make_db(cfg_dword=cfg, rows={("grp@chatroom", 21): row})
        Reader = local_image_reader(_FakeDownloader)
        out_seed = self.base / "out_seed"
        r_seed = Reader(db_seed, save_dir=str(out_seed))
        r_seed.files_by_md5[("grp@chatroom", "c" * 32)] = {"original": (str(dat_path), dat_path.stat().st_size)}
        with patch.dict(os.environ, {"APPDATA": str(self.appdata)}):
            p = r_seed.download_image("grp@chatroom", 21, save_dir=str(out_seed), tier="original")
        self.assertEqual(Path(p).read_bytes(), jpg)
        self.assertEqual(r_seed.upstream_calls, [])

        # With neither kvcomm nor db seed nor cache, falls back cleanly to upstream.
        empty_work = self.base / "empty_work"
        empty_work.mkdir()
        db_none = self._make_db(cfg_dword=None, rows={("grp@chatroom", 21): row})
        db_none.workdir = str(empty_work)
        r_none = Reader(db_none, save_dir=str(self.base / "out_none"))
        r_none.files_by_md5 = r_seed.files_by_md5
        with patch.dict(os.environ, {"APPDATA": str(self.appdata)}):
            fb = r_none.download_image("grp@chatroom", 21, save_dir=str(self.base / "out_none"), tier="original")
        self.assertEqual(fb, "UPSTREAM_FALLBACK_SENTINEL")
        self.assertEqual(len(r_none.upstream_calls), 1)

        # Non-V2 file (legacy XOR) falls back cleanly to upstream without touching keys.
        legacy_path = self.acct_dir / "legacy.dat"
        legacy_path.write_bytes(bytes(b ^ 0x88 for b in jpg))
        r_seed.files_by_md5[("grp@chatroom", "c" * 32)] = {"original": (str(legacy_path), legacy_path.stat().st_size)}
        fb_legacy = r_seed.download_image("grp@chatroom", 21, save_dir=str(self.base / "out_legacy"), tier="original")
        self.assertEqual(fb_legacy, "UPSTREAM_FALLBACK_SENTINEL")

        # Missing original tier returns None without silent downgrade to mid.
        r_seed.files_by_md5[("grp@chatroom", "c" * 32)] = {"mid": (str(dat_path), dat_path.stat().st_size)}
        self.assertIsNone(r_seed.download_image("grp@chatroom", 21, save_dir=str(out_seed), tier="original"))

    def test_wrong_key_bad_padding_and_truncated_data_rejected(self):
        aes_key, xor_key = v2.derive_image_keys(12345678, "acct_demo")
        wrong_key, _ = v2.derive_image_keys(87654321, "acct_demo")
        jpg = _make_jpeg_with_segment(0xE1, b"Exif\x00\x00MM\x00*" + b"\x00" * 400)
        dat = _make_v2_dat(jpg, aes_key, xor_key, aes_size=509, xor_size=64)

        self.assertIsNone(v2.decrypt_v2_bytes(dat, wrong_key, xor_key))
        self.assertIsNone(v2.decrypt_v2_bytes(dat, aes_key, (xor_key + 1) & 0xFF))
        self.assertIsNone(v2.decrypt_v2_bytes(dat[:20], aes_key, xor_key))
        # Corrupt the last AES block (padding bytes) -> PKCS#7 check rejects.
        bad_pad = bytearray(dat)
        bad_pad[15 + 511] ^= 0xFF
        self.assertIsNone(v2.decrypt_v2_bytes(bytes(bad_pad), aes_key, xor_key))
        # Tail XOR inference works when xor_key=None.
        inferred = v2.decrypt_v2_bytes(dat, aes_key, None)
        self.assertIsNotNone(inferred)
        self.assertEqual(inferred[0], jpg)
        self.assertEqual(inferred[2], xor_key)

    def test_decrypt_v2_strip_footer_false_and_exact_md5_matching(self):
        cfg = 24681357
        aes_key, xor_key = v2.derive_image_keys(cfg, "acct_demo")
        jpg = _make_jpeg_with_segment(0xE1, b"Exif\x00\x00MM\x00*" + b"\x00" * 300)
        trailer = bytes.fromhex("353dd90b00000000ce926abbcc390007227d292135545223")
        self.assertEqual(len(trailer), 24)
        jpg_with_trailer = jpg + trailer
        dat = _make_v2_dat(jpg_with_trailer, aes_key, xor_key, aes_size=128, xor_size=64)

        stripped = v2.decrypt_v2_bytes(dat, aes_key, xor_key, strip_footer=True)
        unstripped = v2.decrypt_v2_bytes(dat, aes_key, xor_key, strip_footer=False)
        self.assertIsNotNone(stripped)
        self.assertIsNotNone(unstripped)
        self.assertEqual(stripped[0], jpg)
        self.assertEqual(unstripped[0], jpg_with_trailer)

        db = self._make_db(cfg_dword=cfg)
        reader = _FakeDownloader(db)
        md5_full = hashlib.md5(jpg_with_trailer).hexdigest()
        md5_trimmed = hashlib.md5(jpg).hexdigest()

        # Matches unstripped when XML datasize/fullmd5 includes the 24B trailer.
        hit_full = v2.decrypt_v2_bytes_matching(reader, dat, len(jpg_with_trailer), md5_full)
        self.assertEqual(hit_full, (jpg_with_trailer, "jpg"))
        # Matches stripped when XML datasize/fullmd5 excludes external V2 container footer.
        hit_trimmed = v2.decrypt_v2_bytes_matching(reader, dat, len(jpg), md5_trimmed)
        self.assertEqual(hit_trimmed, (jpg, "jpg"))
        # Rejects wrong size, wrong md5, and zero md5.
        self.assertIsNone(v2.decrypt_v2_bytes_matching(reader, dat, len(jpg_with_trailer) - 1, md5_full))
        self.assertIsNone(v2.decrypt_v2_bytes_matching(reader, dat, len(jpg_with_trailer), "a" * 32))
        self.assertIsNone(v2.decrypt_v2_bytes_matching(reader, dat, len(jpg_with_trailer), "0" * 32))
        # Plain unencrypted image also verifies exact (size, md5).
        self.assertEqual(
            v2.decrypt_v2_bytes_matching(reader, jpg_with_trailer, len(jpg_with_trailer), md5_full),
            (jpg_with_trailer, "jpg"),
        )


if __name__ == "__main__":
    unittest.main()
