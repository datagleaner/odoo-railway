import json
import re
import zipfile
import zlib
from dataclasses import dataclass

from common import Failure

TABLE = re.compile(rb"CREATE (?:UNLOGGED )?TABLE public\.\S+ \($")
NAME = rb'(?:"(?:[^"]|"")+"|[A-Za-z_][\w$]*)'
COPY = re.compile(rb"COPY (" + NAME + rb"\." + NAME + rb") (?:\(.*\))? ?FROM stdin;$")
INDEX = re.compile(rb"CREATE (?:UNIQUE )?INDEX ")
CONSTRAINT = re.compile(rb"    ADD CONSTRAINT .+ (?:PRIMARY KEY|UNIQUE|FOREIGN KEY|EXCLUDE) ")
END_MARK = b"PostgreSQL database dump complete"


@dataclass
class Archive:
    series: str
    modules: set
    tables: int
    rows: dict
    indexes: int
    constraints: int
    dump_bytes: int
    filestore_bytes: int
    total_bytes: int


def read_dump(lines):
    tables = indexes = constraints = 0
    rows = {}
    table = None
    tail = b""
    for raw in lines:
        line = raw.rstrip(b"\r\n")
        if table:
            if line == b"\\.":
                table = None
            else:
                rows[table] += 1
            continue
        copy = COPY.match(line)
        if copy:
            table = copy[1].decode()
            rows[table] = 0
        elif line.startswith(b"COPY "):
            raise Failure("the database dump has a table this template cannot check")
        tables += bool(TABLE.match(line))
        indexes += bool(INDEX.match(line))
        constraints += bool(CONSTRAINT.match(line))
        tail = (tail + raw)[-4096:]
    if table or END_MARK not in tail or not tables:
        raise Failure("the database dump inside the backup is incomplete")
    return {"tables": tables, "rows": rows, "indexes": indexes, "constraints": constraints}


def inspect(path):
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            for needed in ("dump.sql", "manifest.json"):
                if needed not in names:
                    raise Failure(f"the backup has no {needed}")
            damaged = archive.testzip()
            if damaged:
                raise Failure(f"the backup is damaged at {damaged}")
            manifest = json.loads(archive.read("manifest.json"))
            with archive.open("dump.sql") as dump:
                found = read_dump(dump)
            dump_bytes = archive.getinfo("dump.sql").file_size
            entries = archive.infolist()
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError) as error:
        raise Failure(f"the backup is not a readable zip file: {error}") from None
    if not isinstance(manifest, dict):
        raise Failure("the manifest inside the backup is not valid")
    return Archive(
        series=str(manifest.get("major_version", "unknown")),
        modules=set(manifest.get("modules") or ()),
        dump_bytes=dump_bytes,
        **found,
        filestore_bytes=sum(e.file_size for e in entries if e.filename.startswith("filestore/")),
        total_bytes=sum(e.file_size for e in entries),
    )
