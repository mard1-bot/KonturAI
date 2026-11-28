"""Create and restore an offline KonturAI workspace using SQLite's backup API."""

import argparse
import os
import shutil
import sqlite3
import sys
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory, mkstemp

DATABASE_NAME = "konturai.sqlite3"
CORE_TABLES = {"documents", "conversations", "messages", "memory"}


class MaintenanceError(RuntimeError):
    pass


@contextmanager
def workspace_lock(data_dir: Path):
    # Hold the same file lock for the server lifespan and for restores.
    # Leaving the file in place avoids an inode race between contenders.
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (data_dir / ".workspace.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                if lock.tell() == 0:
                    lock.write(b"\0")
                    lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise MaintenanceError("Хранилище используется. Остановите приложение перед восстановлением.") from error
        yield


def open_readonly(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    connection.execute("PRAGMA trusted_schema = OFF")
    return connection


def validate(connection: sqlite3.Connection) -> None:
    tables = {name for name, in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    if not CORE_TABLES <= tables:
        raise MaintenanceError("В файле отсутствуют таблицы КонтурAI.")
    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise MaintenanceError("Файл базы данных не прошёл проверку целостности.")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise MaintenanceError("В базе данных найдены повреждённые связи.")


def copy_database(database: Path, destination: Path) -> None:
    if destination.exists():
        raise MaintenanceError("Файл назначения уже существует.")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, name = mkstemp(prefix=".backup-", dir=destination.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        with closing(open_readonly(database)) as source, closing(sqlite3.connect(temporary)) as backup:
            source.backup(backup)
            validate(backup)
        os.link(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def restore_database(data_dir: Path, source_path: Path) -> Path | None:
    database = data_dir / DATABASE_NAME
    if database.resolve() == source_path.resolve():
        raise MaintenanceError("Укажите отдельный файл резервной копии.")
    previous = None
    with workspace_lock(data_dir), closing(open_readonly(source_path)) as source:
        source.execute("BEGIN")
        validate(source)
        if database.is_file():
            stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
            previous = data_dir / "backups" / f"before-restore-{stamp}.sqlite3"
            copy_database(database, previous)
        with closing(sqlite3.connect(database)) as target:
            source.backup(target)
            validate(target)
    return previous


@contextmanager
def backup_input(path: Path):
    if str(path) != "-":
        yield path
        return
    with TemporaryDirectory(prefix="konturai-restore-") as directory:
        staged = Path(directory) / "snapshot.sqlite3"
        with staged.open("wb") as stream:
            shutil.copyfileobj(sys.stdin.buffer, stream)
        yield staged


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    root = Path(__file__).resolve().parents[2] / "data"
    parser.add_argument("--data-dir", type=Path, default=Path(os.getenv("KONTURAI_DATA_DIR", root)))
    parser.add_argument("operation", choices=("backup", "verify", "restore"))
    parser.add_argument("file", type=Path, help="Путь к копии или - для чтения копии из stdin")
    args = parser.parse_args()
    try:
        if args.operation == "backup":
            copy_database(args.data_dir / DATABASE_NAME, args.file)
            print(f"Копия создана: {args.file}")
        elif args.operation == "verify":
            with backup_input(args.file) as path, closing(open_readonly(path)) as connection:
                validate(connection)
            print("Копия прошла проверку целостности.")
        else:
            with backup_input(args.file) as path:
                previous = restore_database(args.data_dir, path)
            print("Рабочее пространство восстановлено.")
            if previous:
                print(f"Состояние до восстановления сохранено: {previous}")
    except (MaintenanceError, sqlite3.Error, OSError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
