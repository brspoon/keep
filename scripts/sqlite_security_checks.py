"""Bounded SQLite expression-depth checks and ordinary database controls.

The caller must separately bind the default-loaded library to its reviewed build.
These checks establish behavior, not package signatures or source provenance.
The COLLATE checks adapt upstream sqllimits1-9.1b using a reduced depth limit.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


EXPRESSION_LIMIT = 64
COLLATE_COUNT = 256
MAXIMUM_SECONDS = 12
MAXIMUM_OUTPUT_BYTES = 4096
PROBES = ('collate_depth_raw', 'collate_depth_quoted', 'collate_view_reparse',
          'collation_controls', 'transaction_rollback', 'wal', 'backup_integrity',
          'fts5_controls', 'fts5_vocabulary', 'fts5_ranked_search',
          'file_locking', 'storage_integrity', 'wide_sort', 'virtual_tables', 'wal_exit',
          'query_results')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def expected_report():
    return {'schema': 1, 'expression_limit': EXPRESSION_LIMIT,
            'collate_count': COLLATE_COUNT, **dict.fromkeys(PROBES, True)}


def validate_report(report):
    expected = expected_report()
    require(type(report) is dict and set(report) == set(expected),
            'SQLite security-probe report fields are incomplete or unexpected')
    for field, value in expected.items():
        require(type(report[field]) is type(value) and report[field] == value,
                'SQLite security-probe report has invalid ' + field)


def unique_object(items):
    result = {}
    for key, value in items:
        require(key not in result, 'SQLite probe output contains duplicate fields')
        result[key] = value
    return result


def collate_expression(quoted=False, count=COLLATE_COUNT):
    require(type(count) is int and 0 < count <= COLLATE_COUNT,
            'SQLite COLLATE probe exceeds its input bound')
    name = '"nocase"' if quoted else 'nocase'
    return "('abc'='ABC'" + (' COLLATE ' + name) * count + ')'


def expect_depth_rejection(database, query):
    import sqlite3
    try:
        database.execute(query).fetchall()
    except sqlite3.Error as error:
        require(getattr(error, 'sqlite_errorcode', None) in
                (sqlite3.SQLITE_ERROR, sqlite3.SQLITE_CORRUPT)
                and 'Expression tree is too large' in str(error),
                'SQLite rejected the COLLATE probe for an unrelated reason')
    else:
        raise ValueError('SQLite did not enforce COLLATE expression depth')


def exercise_collate_depth():
    import sqlite3
    with closing(sqlite3.connect(':memory:')) as database:
        database.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, EXPRESSION_LIMIT)
        require(database.getlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH) == EXPRESSION_LIMIT,
                'SQLite expression-depth limit is unavailable')
        for quoted in (False, True):
            require(database.execute('SELECT ' + collate_expression(quoted, 4)).fetchone() == (1,),
                    'SQLite short COLLATE expression failed')
            expect_depth_rejection(database, 'SELECT ' + collate_expression(quoted))


def exercise_view_reparse(directory):
    import sqlite3
    path = Path(directory) / 'view.sqlite3'
    with closing(sqlite3.connect(path)) as database:
        # Save a valid view under the ordinary larger limit, then reparse it
        # through a fresh connection with the lower limit already in effect.
        require(database.getlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH) > COLLATE_COUNT,
                'SQLite ordinary expression-depth limit is unexpectedly small')
        database.execute('CREATE VIEW keep_collate_view AS SELECT '
                         + collate_expression(True) + ' AS value')
        database.commit()
    with closing(sqlite3.connect(path)) as database:
        database.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, EXPRESSION_LIMIT)
        expect_depth_rejection(database, 'SELECT value FROM keep_collate_view')


def exercise_database_controls(directory):
    import sqlite3
    path = Path(directory) / 'ordinary.sqlite3'
    with closing(sqlite3.connect(path)) as database:
        require(database.execute('SELECT ? = ? COLLATE NOCASE, ? = ? COLLATE BINARY',
                ('abc', 'ABC', 'abc', 'ABC')).fetchone() == (1, 0),
                'SQLite collation or parameter control failed')
        require(database.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',),
                'SQLite WAL mode is unavailable')
        database.execute('CREATE TABLE keep_probe (value TEXT NOT NULL)')
        database.execute('INSERT INTO keep_probe VALUES (?)', ('committed',))
        database.commit()
        database.execute('INSERT INTO keep_probe VALUES (?)', ('rolled back',))
        database.rollback()
        require(database.execute('SELECT value FROM keep_probe').fetchall() == [('committed',)],
                'SQLite transaction rollback failed')
        with closing(sqlite3.connect(':memory:')) as backup:
            database.backup(backup, pages=1, sleep=0)
            require(backup.execute('SELECT value FROM keep_probe').fetchall() == [('committed',)]
                    and backup.execute('PRAGMA integrity_check').fetchone() == ('ok',)
                    and database.execute('PRAGMA integrity_check').fetchone() == ('ok',),
                    'SQLite backup or integrity control failed')


def exercise_fts5():
    import sqlite3
    with closing(sqlite3.connect(':memory:')) as database:
        database.execute("CREATE VIRTUAL TABLE titles USING fts5(title, prefix='2 3')")
        database.executemany('INSERT INTO titles VALUES (?)', [('Blue Planet',), ('Blue Moon',)])
        query = 'SELECT title FROM titles WHERE titles MATCH ? ORDER BY rowid'
        require(database.execute(query, ('blu*',)).fetchall() == [('Blue Planet',), ('Blue Moon',)],
                'SQLite FTS5 prefix search failed')
        database.commit()
        database.execute("INSERT INTO titles(titles) VALUES ('integrity-check')")
        require(database.execute(query, ('"blue moon"',)).fetchall() == [('Blue Moon',)],
                'SQLite FTS5 phrase search failed')

        # Reuse the vocabulary query across committed, pending and rolled-back
        # writes. Reading the vocabulary flushes pending index entries.
        database.execute("CREATE VIRTUAL TABLE words USING fts5vocab(titles, 'row')")
        database.commit()
        vocabulary = "SELECT doc, cnt FROM words WHERE term='blue'"
        require(database.execute(vocabulary).fetchall() == [(2, 2)],
                'SQLite FTS5 vocabulary counts differ')
        database.execute("INSERT INTO titles VALUES ('Blue Blue Sky')")
        require(database.execute(vocabulary).fetchall() == [(3, 4)],
                'SQLite FTS5 vocabulary missed pending changes')
        database.rollback()
        require(database.execute(vocabulary).fetchall() == [(2, 2)],
                'SQLite FTS5 vocabulary retained rolled-back changes')

        # Ranking reads document sizes. Check the sorted cursor after an index
        # merge without relying on a particular floating-point score.
        database.execute("INSERT INTO titles VALUES ('Moon Moon')")
        database.execute("INSERT INTO titles(titles) VALUES ('optimize')")
        ranked = database.execute(
            "SELECT title, rank FROM titles WHERE titles MATCH 'moon' ORDER BY rank"
        ).fetchall()
        require([title for title, score in ranked] == ['Moon Moon', 'Blue Moon']
                and ranked[0][1] < ranked[1][1] < 0,
                'SQLite FTS5 ranked search failed')
        database.execute("INSERT INTO titles(titles) VALUES ('integrity-check')")


def exercise_file_locking(directory):
    """An unrelated connection closing must preserve a writer's file lock."""
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor

    path = Path(directory) / 'locks.sqlite3'

    def read_and_close():
        with closing(sqlite3.connect(path, timeout=0)) as reader:
            return reader.execute('SELECT count(*) FROM entries').fetchone()

    with closing(sqlite3.connect(path, timeout=0)) as writer:
        writer.execute('CREATE TABLE entries(id INTEGER PRIMARY KEY)')
        writer.execute('BEGIN IMMEDIATE')
        writer.execute('INSERT INTO entries VALUES (1)')
        with ThreadPoolExecutor(max_workers=1) as pool:
            require(pool.submit(read_and_close).result() == (0,),
                    'SQLite reader saw uncommitted data')
        # The second writer must be a separate process. SQLite also maintains
        # in-process bookkeeping, which alone cannot verify the OS file lock.
        other_writer = """
import sqlite3, sys
from contextlib import closing
with closing(sqlite3.connect(sys.argv[1], timeout=0)) as db:
    try:
        db.execute('BEGIN IMMEDIATE')
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
            raise
        print('busy')
    else:
        print(db.execute('SELECT count(*) FROM entries').fetchone()[0])
        db.rollback()
"""
        for expected in ('busy', '1'):
            result = subprocess.run([sys.executable, '-I', '-B', '-c', other_writer, str(path)],
                                    capture_output=True, text=True, timeout=3, check=True)
            require(result.stdout.strip() == expected, 'SQLite file locking failed')
            if expected == 'busy':
                writer.commit()


def exercise_storage(directory):
    import sqlite3
    path = Path(directory) / 'storage.sqlite3'
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA auto_vacuum=FULL')
        require(db.execute('PRAGMA auto_vacuum').fetchone() == (1,),
                'SQLite auto-vacuum unavailable')
        db.execute('CREATE TABLE cache(id INTEGER PRIMARY KEY, body BLOB NOT NULL)')
        db.executemany('INSERT INTO cache VALUES (?, zeroblob(2048))',
                       [(i,) for i in range(1, 65)])
        db.commit()
        pages = db.execute('PRAGMA page_count').fetchone()[0]
        db.execute('DELETE FROM cache WHERE id > 3')
        db.commit()
        require(db.execute('PRAGMA page_count').fetchone()[0] < pages,
                'SQLite auto-vacuum retained unused pages')
        db.execute('VACUUM')
    with closing(sqlite3.connect(path)) as db:
        require(db.execute('SELECT id, length(body) FROM cache ORDER BY id').fetchall()
                == [(1, 2048), (2, 2048), (3, 2048)]
                and db.execute('PRAGMA integrity_check').fetchall() == [('ok',)],
                'SQLite storage integrity failed after reopening')
        # Exercise wide sorter records using ordinary, valid values.
        fields = ', '.join(['id'] * 132)
        rows = db.execute(f'SELECT {fields} FROM cache ORDER BY -id').fetchall()
        require(rows == [(i,) * 132 for i in (3, 2, 1)], 'SQLite wide row sort failed')


def exercise_wal_exit(directory):
    """A page updated by another connection must survive a switch out of WAL."""
    import sqlite3
    path = Path(directory) / 'journal.sqlite3'
    with closing(sqlite3.connect(path)) as reader:
        require(reader.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',),
                'SQLite did not enter WAL mode')
        reader.executescript("CREATE TABLE titles(id INTEGER PRIMARY KEY, value TEXT);"
                             "INSERT INTO titles VALUES(1, 'old');")
        reader.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()
        query = 'SELECT value FROM titles WHERE id=1'
        require(reader.execute(query).fetchall() == [('old',)], 'SQLite cache warmup failed')
        with closing(sqlite3.connect(path)) as writer:
            writer.execute("UPDATE titles SET value='new' WHERE id=1")
            writer.commit()
        require(reader.execute('PRAGMA journal_mode=DELETE').fetchone() == ('delete',)
                and reader.execute(query).fetchall() == [('new',)],
                'SQLite returned stale data after leaving WAL mode')


def exercise_query_results():
    """Check index plans where filtering or sorting changes the selected rows."""
    import sqlite3
    with closing(sqlite3.connect(':memory:')) as db:
        db.executescript("""
            CREATE TABLE titles(name TEXT COLLATE NOCASE, watched INTEGER);
            INSERT INTO titles VALUES('abc',0), ('Abc',1), ('ABC',1), ('xyz',0);
            CREATE INDEX by_title ON titles(name, watched);
        """)
        require(db.execute("SELECT count(DISTINCT name) FILTER (WHERE watched) FROM titles")
                .fetchall() == [(1,)], 'SQLite filtered title count differs')
        require(db.execute("SELECT name FROM titles WHERE name IN ('abc','x') "
                           "ORDER BY name COLLATE BINARY LIMIT 1").fetchall() == [('ABC',)],
                'SQLite used the wrong sort collation')
        require(db.execute("SELECT name FROM titles WHERE (name, watched) IN "
                           "(SELECT name, watched FROM titles EXCEPT VALUES('abc',1)) "
                           "ORDER BY name").fetchall() == [('abc',), ('xyz',)],
                'SQLite compound title selection differs')


def exercise_virtual_tables():
    import sqlite3
    with closing(sqlite3.connect(':memory:')) as db:
        for module in ('fts3', 'fts4'):
            db.execute(f'CREATE VIRTUAL TABLE titles USING {module}(title)')
            db.execute("INSERT INTO titles VALUES ('Blue Planet')")
            require(db.execute("SELECT title FROM titles WHERE titles MATCH 'blue'").fetchall()
                    == [('Blue Planet',)], 'SQLite ' + module + ' search failed')
            db.execute('DROP TABLE titles')
        db.execute('CREATE VIRTUAL TABLE regions USING rtree(id, lo, hi)')
        db.execute('INSERT INTO regions VALUES (1, 2, 4)')
        require(db.execute('SELECT id FROM regions WHERE lo <= 3 AND hi >= 3').fetchall()
                == [(1,)] and db.execute("SELECT rtreecheck('regions')").fetchone() == ('ok',),
                'SQLite R-Tree integrity failed')
        require(db.execute("SELECT value FROM json_each(?) ORDER BY key",
                           ('["one","two"]',)).fetchall() == [('one',), ('two',)],
                'SQLite JSON table failed')


def _exercise():
    exercise_collate_depth()
    exercise_fts5()
    exercise_virtual_tables()
    exercise_query_results()
    with tempfile.TemporaryDirectory(prefix='keep-sqlite-probes-') as directory:
        exercise_view_reparse(directory)
        exercise_database_controls(directory)
        exercise_file_locking(directory)
        exercise_storage(directory)
        exercise_wal_exit(directory)
    return expected_report()


def exercise_sqlite_security(*, expected_version=None, expected_source_id=None):
    """Use the active Python interpreter in a bounded, isolated child process."""
    require(not any(name in os.environ for name in ('LD_LIBRARY_PATH', 'LD_PRELOAD')),
            'SQLite qualification requires ordinary loading without loader overrides')
    import sqlite3
    with closing(sqlite3.connect(':memory:')) as database:
        version, source_id = database.execute('SELECT sqlite_version(), sqlite_source_id()').fetchone()
    expected_version = version if expected_version is None else expected_version
    expected_source_id = source_id if expected_source_id is None else expected_source_id
    require((version, source_id) == (expected_version, expected_source_id),
            'SQLite probe parent differs from the reviewed runtime identity')
    try:
        result = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--probe-child'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=MAXIMUM_SECONDS,
            check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError('SQLite bounded security or compatibility probes failed') from error
    require(not result.stderr and 0 < len(result.stdout) <= MAXIMUM_OUTPUT_BYTES,
            'SQLite security-probe output is invalid or oversized')
    try:
        output = json.loads(result.stdout, object_pairs_hook=unique_object)
    except (ValueError, UnicodeError) as error:
        raise ValueError('SQLite security-probe output is not valid JSON') from error
    require(type(output) is dict and set(output) == {'version', 'source_id', 'probes'}
            and (output['version'], output['source_id']) == (expected_version, expected_source_id),
            'SQLite probe child differs from the reviewed runtime identity')
    validate_report(output['probes'])
    return output['probes']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe-child', action='store_true', required=True)
    parser.parse_args()
    require(not any(name in os.environ for name in ('LD_LIBRARY_PATH', 'LD_PRELOAD')),
            'SQLite probe child refuses loader overrides')
    if sys.platform == 'linux':
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
        resource.setrlimit(resource.RLIMIT_AS, (256 * 1024 * 1024, 256 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_FSIZE, (8 * 1024 * 1024, 8 * 1024 * 1024))
    import sqlite3
    with closing(sqlite3.connect(':memory:')) as database:
        version, source_id = database.execute('SELECT sqlite_version(), sqlite_source_id()').fetchone()
    print(json.dumps({'version': version, 'source_id': source_id, 'probes': _exercise()}, sort_keys=True))


if __name__ == '__main__':
    main()
