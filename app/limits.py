"""파드 하나가 하루에 부를 수 있는 Gemini 호출의 총 상한 (GEMINI_DAILY_CALL_LIMIT).

Gemini의 한도를 recommend와 같은 프로젝트에서 함께 쓰므로, 이 서비스가 한도를 다 쓰지 않게 막는다.
DB가 없어서 메모리에 둔다. 파드가 다시 시작하면 0이 되고, 파드가 여러 개이면 파드마다 따로 센다.

임시(사용자·CN 확인 전): 하루는 KST 자정에 바뀐다. 재시도한 호출도 한 번씩 센다.
"""

from collections.abc import Callable
from datetime import date, datetime
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")


def today_kst() -> date:
    return datetime.now(KST).date()


class DailyCallLimit:
    def __init__(self, limit: int, today: Callable[[], date] = today_kst) -> None:
        self.limit = limit
        self._today = today
        self._day = today()
        self._used = 0

    def _roll(self) -> None:
        day = self._today()
        if day != self._day:
            self._day, self._used = day, 0

    @property
    def used(self) -> int:
        self._roll()
        return self._used

    def acquire(self) -> bool:
        """호출 한 번을 쓴다. 상한을 넘으면 쓰지 않고 False."""
        self._roll()
        if self._used >= self.limit:
            return False
        self._used += 1
        return True
