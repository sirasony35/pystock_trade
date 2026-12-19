"""프로그램 중복 실행 방지."""
from __future__ import annotations

import sys
from pathlib import Path


def lock(path: Path, name: str):
    """두 개를 동시에 실행해 기록이 꼬이는 것을 막는다. 프로세스가 끝나면 자동으로 풀린다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+")
    try:
        f.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise SystemExit(f"{name} 프로그램이 이미 실행 중입니다.")
    return f
