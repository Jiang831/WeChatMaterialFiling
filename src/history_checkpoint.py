"""Cross-run local inventory for one approved full scan. Never an incremental read filter."""
import hashlib
import json
import os
import struct
import tempfile
from pathlib import Path

from collection_core import CoreError
from target_publish import checked


HEADER = struct.Struct('>8s32sqQQ')
MAGIC = b'WMFhist1'


def token(value):
    return hashlib.sha256(json.dumps(value, separators=(',', ':')).encode()).digest()


def encode(scope, high, labels, keys):
    body = (HEADER.pack(MAGIC, scope, high, len(labels), len(keys))
            + b''.join(sorted(labels)) + b''.join(sorted(keys)))
    return body + hashlib.sha256(body).digest()


def fingerprint(scope, shards, rows, cancelled=None):
    # Retain no sender, content, chat label, database path or plaintext row identifier.
    keys = set()
    high = -1
    for i, row in enumerate(rows):
        if i % 512 == 0 and cancelled and cancelled():
            return None
        if type(row[0]) is not int or not 0 <= row[0] < 2**63 or row[1] not in shards:
            raise CoreError('SCAN_INDEX_INVALID')
        keys.add(hashlib.sha256(scope + token(row)).digest())
        high = max(high, row[0])
    if not shards or len(keys) != len(rows):
        raise CoreError('SCAN_INDEX_INVALID')
    labels = {hashlib.sha256(scope + token(shard)).digest() for shard in shards}
    return encode(scope, high, labels, keys)


def decode(data, scope):
    if len(data) < HEADER.size + 32 or hashlib.sha256(data[:-32]).digest() != data[-32:]:
        raise CoreError('HISTORY_CHECKPOINT_INVALID')
    signature, owner, high, parts, count = HEADER.unpack_from(data)
    if (signature != MAGIC or owner != scope or not parts or high < -1 or (high == -1) != (count == 0)
            or len(data) != HEADER.size + 32 * (parts + count + 1)):
        raise CoreError('HISTORY_CHECKPOINT_INVALID')
    def block(start, n):
        values = {data[i:i+32] for i in range(start, start + 32*n, 32)}
        if len(values) != n:
            raise CoreError('HISTORY_CHECKPOINT_INVALID')
        return values
    return high, block(HEADER.size, parts), block(HEADER.size + 32*parts, count)


class LocalHistory:
    """Advance only after all work succeeds. An older or equal sequence is still scanned."""
    def __init__(self, pilot, rule, *, remember=False):
        self.scope = token((rule.rule_id, rule.account, rule.chat))
        self.path = Path(pilot) / ('history-' + self.scope.hex() + '.wmf')
        self.seen_path = self.path.with_suffix('.seen')
        self.remember = remember
        self.seen = None
        self.before = self.candidate = None
        self.consistent = False
        self.stats = {}

    def read(self, path=None):
        try:
            p = checked(path if path is not None else self.path)
            if p.stat().st_nlink != 1:
                raise CoreError('HISTORY_CHECKPOINT_INVALID')
            return p.read_bytes()
        except FileNotFoundError:
            return None

    def compare(self, shards, rows, cancelled=None):
        self.consistent = False
        self.candidate = None
        self.stats = {}
        current = fingerprint(self.scope, shards, rows, cancelled)
        if current is None:
            return False
        try:
            self.before = self.read()
            self.candidate = current
            self.seen = self.read(self.seen_path) if self.remember else None
            self.stats = dict(history_baseline=int(self.before is not None))
            old_shards,old_rows=set(),set()
            high=-1
            for prior in (self.before,self.seen):
                if prior is not None:
                    upper,labels,keys=decode(prior,self.scope)
                    old_shards.update(labels)
                    old_rows.update(keys)
                    high=max(high,upper)
            if old_shards or self.remember:
                new_high, new_shards, new_rows = decode(current, self.scope)
                late = 0
                for i, row in enumerate(rows):
                    if i % 512 == 0 and cancelled and cancelled():
                        return False
                    if row[0] <= high and hashlib.sha256(self.scope + token(row)).digest() not in old_rows:
                        late += 1
                self.stats.update(history_missing=len(old_rows-new_rows),
                                  history_missing_shards=len(old_shards-new_shards), history_late=late)
                if self.remember:
                    # This union is evidence of observation only. Never use it to skip work.
                    combined=encode(self.scope,max(high,new_high),old_shards|new_shards,old_rows|new_rows)
                    state=self._replace(self.seen_path,self.seen,combined,cancelled)
                    if state=='HELD':return False
                    if state=='STALE':raise CoreError('HISTORY_OBSERVATIONS_CHANGED')
                    self.seen=combined
        except (CoreError, OSError):
            self.candidate = None
            self.stats = dict(history_unreadable=1)
        return True

    def confirm(self, snapshot, cancelled=None):
        # A newly visible row at the last read is evidence even if collection
        # has finished. A later disappearance must not make the next run look clean.
        self.consistent=False
        if snapshot is False:
            return False
        data = fingerprint(self.scope, *snapshot, cancelled)
        if data is None:
            return False
        self.consistent = self.candidate is not None and data == self.candidate
        if self.remember and not self.consistent and self.seen is not None and self.candidate is not None:
            high,labels,keys=decode(self.seen,self.scope)
            upper,shards,rows=decode(data,self.scope)
            union=encode(self.scope,max(high,upper),labels|shards,keys|rows)
            try:
                state=self._replace(self.seen_path,self.seen,union,cancelled)
                if state=='HELD':return False
                if state=='STALE':raise CoreError('HISTORY_OBSERVATIONS_CHANGED')
                self.seen=union
            except (OSError,CoreError):
                self.candidate=None
        return True

    def readiness(self, result, cancelled=None):
        coverage = result.get('coverage', {})
        collection = result.get('collection', {})
        publication = result.get('publication', {})
        if not self.candidate:
            return 'UNAVAILABLE'
        if self.stats.get('history_missing') or self.stats.get('history_missing_shards'):
            return 'GAP'
        if (result.get('status') != 'COMPLETE_OBSERVED' or collection.get('status') != 'COMPLETE_OBSERVED'
                or coverage.get('cursor_committed') is not False or coverage.get('coverage_proven') is not False
                or coverage.get('messages') != HEADER.unpack_from(self.candidate)[4]
                or coverage.get('index_shards') != HEADER.unpack_from(self.candidate)[3]
                or coverage.get('all_local') is not True or coverage.get('observed_end') is not True
                or coverage.get('budget_exhausted') is not False or coverage.get('previously_absent') != 0
                or coverage.get('index_passes') != 2 or coverage.get('index_matched') != coverage.get('messages')
                or coverage.get('reverse_matched') != coverage.get('messages')
                or type(collection.get('processed')) is not int or collection['processed'] != collection.get('selected')
                or collection.get('counts',{}).get('failed') or collection.get('counts',{}).get('pending')
                or collection.get('upgrade',{}).get('failed')
                or any(publication.get('counts',{}).get(k) for k in ('failed','legacy_unknown','missing_needs_confirmation',
                                                                     'changed','unavailable','outside_current_root'))
                or collection.get('state', {}).get('items', {}).get('pending')
                or collection.get('state', {}).get('items', {}).get('handled')
                or any(collection.get('recovery', {}).get(k) for k in ('deferred','unresolved','budget_exhausted'))
                or any(v for k,v in collection.get('missing_recovery', {}).items() if k != 'recollected_exact')
                or publication.get('status') not in ('PUBLISHED_OBSERVED_ARCHIVES','NO_ELIGIBLE_FILES')
                or (cancelled and cancelled())):
            return 'HELD'
        if not self.consistent:
            return 'CHANGED'
        if self.remember and (coverage.get('history_final_match') is not True
                              or coverage.get('receipts_verified') is not True
                              or type(coverage.get('verified_identities')) is not int
                              or coverage['verified_identities']!=collection['selected']):
            return 'UNVERIFIED'
        return 'READY'

    def finish(self, result, cancelled=None):
        state=self.readiness(result,cancelled)
        if state!='READY':
            return state
        try:
            if self.remember and self.read(self.seen_path)!=self.seen:
                return 'STALE'
            return self._replace(self.path,self.before,self.candidate,cancelled)
        except (OSError, CoreError):
            return 'UNAVAILABLE'

    def _replace(self, path, previous, data, cancelled):
        # Called within the existing product writer lock. Recheck for a stale reader
        # and flush a same-directory temporary file before changing the selection.
        if self.read(path) != previous:
            return 'STALE'
        if previous == data:
            return 'UNCHANGED'
        fd, temp = tempfile.mkstemp(dir=self.path.parent, prefix='.wmf-history-', suffix='.partial')
        try:
            with os.fdopen(fd, 'wb') as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            if self.read(path) != previous:
                return 'STALE'
            if cancelled and cancelled():
                return 'HELD'
            os.replace(temp, path)
            return 'SAVED'
        finally:
            Path(temp).unlink(missing_ok=True)
