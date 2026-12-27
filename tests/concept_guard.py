"""4.8.0 보안 S-M3: 시험이 실제 게이트웨이(저장소 키 URL)를 부르지 않게 하는 공용 안전장치.

install(testcase)를 setUp 맨 앞에서 부르면 그 시험 동안
- register.call_concept_tool / register._call_concept_tool_async / (4.9.0) _call_concept_tool_listed_async / (4.10.0) open_concept_session을 '호출 금지' 대역으로 바꾸고(부르면 AssertionError,
  호출 기록을 남김 - 작업 스레드 안에서 예외가 삼켜져도 정리 단계에서 시험을 실패시킨다),
- concept_sync 관리자(_MANAGER)를 임시 폴더 대기열을 쓰는 새 관리자로 바꿔(저장소 루트의 concept_queue.json을 읽거나
  만들지 않음) 시험이 끝나면 멈추고 원래 값으로 되돌린다.
시험 안에서 mock.patch로 다시 바꾸는 것(가짜 게이트웨이 등)은 그대로 우선한다.
"""
import tempfile
from pathlib import Path
from unittest import mock

import concept_sync
import register


class GatewayLeak(AssertionError):
    pass


def install(testcase):
    calls = []

    def blocked(store, tool, args, *a, **kw):
        calls.append(("call_concept_tool", tool))
        raise GatewayLeak("시험에서 실제 게이트웨이 개념 도구 호출 금지")

    async def blocked_async(url, tool, args):
        calls.append(("_call_concept_tool_async", tool))
        raise GatewayLeak("시험에서 실제 게이트웨이 개념 도구 호출 금지")

    async def blocked_listed_async(url, tool, args):
        calls.append(("_call_concept_tool_listed_async", tool))
        raise GatewayLeak("시험에서 실제 게이트웨이 개념 도구 호출 금지")

    def blocked_session(store, timeout):
        calls.append(("open_concept_session", store))
        raise GatewayLeak("시험에서 실제 게이트웨이 세션 열기 금지")

    patches = [mock.patch.object(register, "open_concept_session", blocked_session),
               mock.patch.object(register, "call_concept_tool", blocked),
               mock.patch.object(register, "_call_concept_tool_async", blocked_async),
               mock.patch.object(register, "_call_concept_tool_listed_async", blocked_listed_async)]
    for p in patches:
        p.start()
    tmp = tempfile.TemporaryDirectory()
    module = concept_sync
    old_manager = module._MANAGER
    manager = module.ConceptSync(Path(tmp.name) / module.QUEUE_FILE_NAME, url_fp_fn=lambda store: "")
    module._MANAGER = manager

    def cleanup():
        try:
            manager.shutdown()
            thread = manager._thread
            if thread is not None and hasattr(thread, "join"):
                thread.join(5)
        finally:
            module._MANAGER = old_manager
            for p in reversed(patches):
                p.stop()
            tmp.cleanup()
        if calls:
            raise GatewayLeak(f"시험이 실제 게이트웨이 호출을 시도함: {calls}")

    testcase.addCleanup(cleanup)
    return calls
