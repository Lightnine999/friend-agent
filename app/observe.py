"""Langfuse 계측을 한곳에 모아 둔다.

한 턴의 관찰 단위(교안 섹션 4의 표):
  chat-turn(트레이스) ─ safety(span), choose-tools(generation), tool:<도구 이름>(span),
                        reply(generation), memory-update(generation), memory-summary(generation)
  greeting(트레이스, 모델을 부르므로 generation 으로 남긴다)

- LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY 가 없으면 계측을 끈다. 그때는 모든 함수가 아무것도 하지 않는 NOOP 을 돌려줘
  앱은 그대로 돈다(CI, 키를 넣지 않은 동료의 컴퓨터).
- 관찰 단위는 부모를 직접 넘겨 만든다(start_observation). /api/chat 은 스트리밍이라 제너레이터가 여러 스레드에서
  이어서 실행되므로, 스레드마다 달라지는 '현재 관찰 단위(context)'에 기대지 않는다.
- Langfuse 에는 이 모듈이 만든 관찰 단위만 보낸다(should_export_span=is_langfuse_span).
  Anthropic SDK 같은 라이브러리가 스스로 만드는 OpenTelemetry 기록까지 보내면 모델 호출이 두 번 잡혀 비용이 두 배가 된다.
- 입력과 출력 원문은 남기되, 보내기 전에 전화번호, 이메일, 카드 번호를 가린다(mask).
- 서버 로그에는 원문을 남기지 않는다(AGENTS.md). 여기서는 계측이 켜졌는지만 로그로 남긴다.

근거 문서(Langfuse Python SDK v5, langfuse==5.3.0):
- https://langfuse.com/docs/observability/sdk/instrumentation   (start_observation, as_type, update, end)
- https://langfuse.com/docs/observability/sdk/advanced-features (mask, should_export_span, completion_start_time)
- https://langfuse.com/docs/observability/features/token-and-cost-tracking (usage_details)
- https://langfuse.com/docs/observability/features/queuing-batching (flush)
"""
import os
import re
from contextlib import contextmanager

from app.logs import log

# 보내기 전에 가릴 패턴. 카드 번호를 전화번호보다 먼저 가린다(카드 번호 일부가 전화번호처럼 보이지 않게).
MASKS = [
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[이메일]"),
    (re.compile(r"(?<!\d)\d{4}[- ]?\d{4}[- ]?\d{4}[- ]?\d{4}(?!\d)"), "[카드번호]"),
    (re.compile(r"(?<!\d)0\d{1,2}[- ]?\d{3,4}[- ]?\d{4}(?!\d)"), "[전화번호]"),
]


def mask_text(text):
    for pattern, label in MASKS:
        text = pattern.sub(label, text)
    return text


def mask(*, data, **kwargs):
    """Langfuse 가 입력, 출력, 메타데이터를 보내기 전에 부르는 함수. 안쪽 문자열까지 모두 가린다."""
    if isinstance(data, str):
        return mask_text(data)
    if isinstance(data, dict):
        return {k: mask(data=v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [mask(data=v) for v in data]
    return data


class _Noop:
    """계측이 꺼져 있을 때 쓰는 빈 관찰 단위. 무엇을 불러도 아무 일도 하지 않는다."""

    def start_observation(self, **kwargs):
        return self

    def update(self, **kwargs):
        return self

    def end(self, **kwargs):
        return self


NOOP = _Noop()
_client = None


def init():
    """앱이 시작할 때 한 번 부른다(.env 를 읽은 뒤). 키가 없으면 계측을 끈다."""
    global _client
    public_key = os.environ.get("LANGFUSE_PUBLIC_KEY", "").strip()
    secret_key = os.environ.get("LANGFUSE_SECRET_KEY", "").strip()
    if not (public_key and secret_key):
        _client = None
        log("INFO", "Langfuse 키가 없어 계측을 끕니다.")
        return None

    from langfuse import Langfuse, is_langfuse_span

    _client = Langfuse(
        public_key=public_key,
        secret_key=secret_key,
        base_url=os.environ.get("LANGFUSE_BASE_URL", "").strip() or None,
        mask=mask,
        should_export_span=is_langfuse_span,
    )
    log("INFO", "Langfuse 계측을 켭니다.", base_url=os.environ.get("LANGFUSE_BASE_URL", ""))
    return _client


def enabled():
    return _client is not None


def trace(name, as_type="span", **kwargs):
    """트레이스의 맨 위 관찰 단위를 만든다. 이 이름이 트레이스 이름이 된다. 다 쓰면 .end() 를 부른다."""
    if _client is None:
        return NOOP
    return _client.start_observation(name=name, as_type=as_type, **kwargs)


@contextmanager
def step(parent, name, as_type="span", **kwargs):
    """부모 아래에 관찰 단위 하나를 열고, with 블록이 끝나면 닫는다. 오류가 나면 ERROR 로 표시한다."""
    obs = (parent or NOOP).start_observation(name=name, as_type=as_type, **kwargs)
    try:
        yield obs
    except Exception as error:
        obs.update(level="ERROR", status_message=type(error).__name__)
        raise
    finally:
        obs.end()


def usage_details(usage):
    """LLM 클래스가 채운 usage dict 를 Langfuse 의 usage_details 형식으로 바꾼다. 비용 계산에 쓰인다."""
    usage = usage or {}
    return {"input": int(usage.get("input", 0) or 0), "output": int(usage.get("output", 0) or 0)}


def flush():
    """쌓아 둔 기록을 바로 보낸다. Cloud Run 은 응답 뒤 CPU를 거의 주지 않으므로 응답을 닫기 전에 부른다."""
    if _client is None:
        return
    try:
        _client.flush()
    except Exception as error:  # 관측 도구가 실패해도 답은 그대로 보낸다
        log("WARNING", "Langfuse 전송 실패", error=type(error).__name__)
