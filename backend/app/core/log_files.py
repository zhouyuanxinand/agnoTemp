"""单进程的应用 JSONL 文件。按事件的 UTC 日期和编码后字节数切分。"""

import json
import re
from datetime import date
from pathlib import Path
from threading import Lock

MAX_BYTES = 20 * 1024 * 1024


def _parts(directory: Path, day: str) -> list[int]:
    return sorted(
        int(match[1])
        for path in directory.glob(f"{day}-*.log")
        if (match := re.fullmatch(rf"{day}-(0|[1-9][0-9]*)\.log", path.name))
        and not path.is_symlink()
        and path.is_file()
    )


class DailyLog:
    def __init__(self, directory: Path):
        self.directory = directory
        self.day = ""
        self.index = 0
        self.lock = Lock()

    def write(self, day: str, line: str) -> None:
        payload = (line + "\n").encode("utf-8")
        if len(payload) > MAX_BYTES:
            raise ValueError("单条事件超过日志分片大小")
        with self.lock:
            if self.day != day:
                self.directory.mkdir(mode=0o750, parents=True, exist_ok=True)
                self.index = max(_parts(self.directory, day), default=0)
                self.day = day
            while True:
                path = self.directory / f"{day}-{self.index}.log"
                if path.is_symlink():
                    raise OSError("日志分片不能是符号链接")
                with path.open("ab") as stream:
                    if stream.tell() + len(payload) <= MAX_BYTES:
                        stream.write(payload)
                        return
                self.index += 1


def _backwards(stream, end):
    """从记录边界向前读取，内存只保留一个块和跨块的半行。"""
    tail = b""
    while end:
        start = max(0, end - 65536)
        stream.seek(start)
        data = stream.read(end - start) + tail
        stop = len(data)
        while (pos := data.rfind(b"\n", 0, stop - 1)) >= 0:
            yield start + pos + 1, data[pos + 1 : stop]
            stop = pos + 1
        tail = data[:stop]
        end = start
    if tail:
        yield 0, tail


def read_logs(
    directory: Path, day: date, *, correlation_id: str | None, cursor: str | None, allowed
) -> dict:
    """只读本应用的日期分片。游标是分片号和行偏移，不能传路径。"""
    stamp = day.isoformat()
    indices = _parts(directory, stamp)
    last, offset = map(int, cursor.split("-")) if cursor else (None, None)
    needle = f'"correlation_id":"{correlation_id}"'.encode() if correlation_id else None
    result = {"date": stamp, "items": [], "next": None}
    for index in reversed(indices):
        if last is not None and index > last:
            continue
        path = directory / f"{stamp}-{index}.log"
        with path.open("rb") as stream:
            end = stream.seek(0, 2)
            if index == last:
                end = min(offset, end)
            for position, raw in _backwards(stream, end):
                if not raw.endswith(b"\n") or (needle and needle not in raw):
                    continue
                try:
                    line = raw[:-1].decode("utf-8")
                    row = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not allowed(row) or row["timestamp"][:10] != stamp:
                    continue
                result["items"].append({"file": path.name, "line": line})
                if len(result["items"]) == 100:
                    if position or index != indices[0]:
                        result["next"] = f"{index}-{position}"
                    return result
    return result
