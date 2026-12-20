"""기록 파일 저장. 쓰다가 꺼져도 이전 내용이 남도록 새 파일로 쓴 뒤 바꿔치기한다."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    for i in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:   # Windows 에서는 다른 프로그램(웹 화면 등)이 읽는 순간 바꿀 수 없다
            if i == 39:
                raise
            time.sleep(0.05)
