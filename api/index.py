"""Vercel이 부르는 자리. 화면과 요청은 내 컴퓨터에서 쓰는 서버와 같은 코드가 받는다."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from doejipi.server import make_handler, public_app  # noqa: E402


class handler(make_handler(public_app())):  # noqa: N801 Vercel은 이 이름의 클래스를 찾는다
    pass
