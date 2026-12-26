import json
import sqlite3
from contextlib import closing, suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from .analysis import KeywordResult


@dataclass(frozen=True)
class KeywordPreferences:
    maximum_monthly_volume: int = 0
    ai_enabled: bool = False
    ai_model: str = ''


def load_preferences(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return KeywordPreferences()
    if not isinstance(data, dict):
        return KeywordPreferences()
    volume = data.get('maximum_monthly_volume')
    model = data.get('ai_model')
    return KeywordPreferences(
        maximum_monthly_volume=volume if type(volume) is int and 0 <= volume <= 2_147_483_647 else 0,
        ai_enabled=data.get('ai_enabled') is True,
        ai_model=model if isinstance(model, str) else '',
    )


def save_preferences(path, preferences):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                prefix=f'.{path.name}.', delete=False) as output:
            temporary = Path(output.name)
            json.dump(asdict(preferences), output, indent=2)
            output.write('\n')
        temporary.replace(path)
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


class KeywordStorage:
    def __init__(self, path='data/keywords.db'):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS keywords (key TEXT PRIMARY KEY, data TEXT NOT NULL)')

    def save(self, results):
        saved_keys = set()
        with closing(sqlite3.connect(self.path)) as db, db:
            for result in results:
                if result.status == 'error':
                    continue
                saved = db.execute(
                    'INSERT INTO keywords(key, data) VALUES (?, ?) '
                    'ON CONFLICT(key) DO UPDATE SET data=excluded.data WHERE ?',
                    (result.key, json.dumps(result.to_dict(), ensure_ascii=False), result.status == 'complete'),
                )
                if saved.rowcount:
                    saved_keys.add(result.key)
        return saved_keys

    def list(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            return [KeywordResult(**json.loads(row[0])) for row in db.execute('SELECT data FROM keywords ORDER BY key')]

    def delete(self, keys):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany('DELETE FROM keywords WHERE key=?', [(key,) for key in keys])

