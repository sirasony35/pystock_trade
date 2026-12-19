"""환경변수 / .env 파일 로딩.

외부 의존성(python-dotenv) 없이 간단한 KEY=VALUE 형식의 .env 를 읽는다.
이미 설정된 환경변수는 덮어쓰지 않는다.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional, Union

_TRUE_VALUES = {"1", "true", "yes", "on"}


def load_env(path: Union[str, Path] = ".env") -> bool:
    """`.env` 파일을 읽어 os.environ 에 반영한다. 파일이 없으면 False."""
    env_path = Path(path)
    if not env_path.is_file():
        return False
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ.setdefault(key, value)
    return True


def env_str(name: str, default: Optional[str] = None) -> Optional[str]:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in _TRUE_VALUES


def env_int(name: str, default: Optional[int] = None) -> Optional[int]:
    value = env_str(name)
    return int(value) if value is not None else default
