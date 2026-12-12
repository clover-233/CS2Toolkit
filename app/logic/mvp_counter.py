"""Local-only, per-kit MVP totals; never included in a portable music kit."""
import hashlib
import json
import os
from pathlib import Path
import tempfile


class MvpCounterStore:
    def __init__(self, work_dir):
        self.path = Path(work_dir) / 'mvp-counts.json'
        self.data = {'schema': 1, 'kits': {}}
        self.writable = True
        try:
            if self.path.is_file():
                data = json.loads(self.path.read_text(encoding='utf-8'))
                if data.get('schema') != 1 or not isinstance(data.get('kits'), dict):
                    raise ValueError('Invalid count schema')
                for entry in data['kits'].values():
                    if (not isinstance(entry, dict) or type(entry.get('count')) is not int
                            or entry['count'] < 0 or not isinstance(entry.get('seen'), list)):
                        raise ValueError('Invalid counter entry')
                self.data = data
        except (OSError, ValueError, TypeError, AttributeError):
            # Keep a damaged file intact; do not overwrite the user's old totals.
            self.writable = False

    def count(self, kit_id):
        return self.data['kits'].get(kit_id, {}).get('count', 0)

    def increment(self, kit_id, event_key):
        if not self.writable:
            raise OSError('MVP count file unavailable')
        token = hashlib.sha256(event_key.encode('utf-8')).hexdigest()
        entry = self.data['kits'].get(kit_id, {'count': 0, 'seen': []})
        if token in entry['seen']:
            return entry['count']
        next_entry = {'count': entry['count'] + 1, 'seen': (entry['seen'] + [token])[-512:]}
        data = {'schema': 1, 'kits': dict(self.data['kits'], **{kit_id: next_entry})}
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                    mode='w', encoding='utf-8', dir=self.path.parent,
                    prefix='.mvp-count-', suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(data, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            self.data = data
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return next_entry['count']
