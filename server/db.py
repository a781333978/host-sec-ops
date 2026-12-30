"""SQLite 存储：建库、权限、备份与恢复。"""
import contextlib
import datetime as dt
import os
import sqlite3
import threading

from .common import UserError

DB_NAME = "host_sec_cmdb.db"
SCHEMA_VERSION = "1"


class Store:
    def __init__(self, data_dir):
        self.dir = os.path.abspath(os.path.expanduser(data_dir))
        self.backups = os.path.join(self.dir, "backups")
        for d in (self.dir, self.backups):
            os.makedirs(d, mode=0o700, exist_ok=True)
            os.chmod(d, 0o700)
        self.path = os.path.join(self.dir, DB_NAME)
        self.lock = threading.RLock()
        self._open()

    def _open(self):
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        os.chmod(self.path, 0o600)
        self.con = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        with open(os.path.join(os.path.dirname(__file__), "schema.sql"), encoding="utf-8") as f:
            self.con.executescript(f.read())
        self._upgrade()
        self.con.execute("INSERT OR IGNORE INTO meta VALUES('schema_version',?)", (SCHEMA_VERSION,))
        self.con.execute("INSERT OR IGNORE INTO meta VALUES('revision','0')")

    def _upgrade(self):
        if "offline_category" not in {r[1] for r in self.con.execute("PRAGMA table_info(host_ledger)")}:
            self.con.execute("ALTER TABLE host_ledger ADD COLUMN offline_category TEXT")

    def close(self):
        self.con.close()

    def rows(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args)]

    def one(self, sql, args=()):
        r = self.rows(sql, args)
        return r[0] if r else None

    def scalar(self, sql, args=()):
        with self.lock:
            r = self.con.execute(sql, args).fetchone()
        return r[0] if r else None

    def meta(self, key, default=None):
        v = self.scalar("SELECT value FROM meta WHERE key=?", (key,))
        return default if v is None else v

    def set_meta(self, key, value):
        self.con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, value))

    @contextlib.contextmanager
    def tx(self, bump=False):
        """单事务写入；bump 让此前生成的预览全部失效。"""
        with self.lock:
            self.con.execute("BEGIN IMMEDIATE")
            try:
                yield self.con
                if bump:
                    self.con.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")
                self.con.execute("COMMIT")
            except BaseException:
                self.con.execute("ROLLBACK")
                raise

    def backup(self, tag):
        with self.lock:
            name = "%s-%s.db" % (dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f"), tag)
            p = os.path.join(self.backups, name)
            os.close(os.open(p, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
            dst = sqlite3.connect(p)
            with contextlib.closing(dst):
                self.con.backup(dst)
            return name

    def list_backups(self):
        out = []
        for n in sorted(os.listdir(self.backups), reverse=True):
            if n.endswith(".db"):
                out.append({"name": n, "size": os.path.getsize(os.path.join(self.backups, n))})
        return out

    def restore(self, name):
        if name not in {b["name"] for b in self.list_backups()}:
            raise UserError("找不到这份备份")
        with self.lock:
            src = sqlite3.connect(os.path.join(self.backups, name))
            with contextlib.closing(src):
                if src.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or not src.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='host_ledger'").fetchone():
                    raise UserError("备份文件已损坏，未恢复")
                safety = self.backup("恢复前")
                rev = int(self.meta("revision", "0"))
                src.backup(self.con)
            self._upgrade()
            self.set_meta("revision", str(rev + 1))
            return safety
