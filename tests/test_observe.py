"""Langfuse 계측 구조를 확인한다. 실제 Langfuse 로는 보내지 않고, 보낼 기록을 메모리에 모아 이름과 순서만 본다."""
import json

import pytest
from fastapi.testclient import TestClient
from langfuse import Langfuse, is_langfuse_span
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import observe
from app.main import app

client = TestClient(app)


EXPORTER = InMemorySpanExporter()
# Langfuse 는 공개키마다 클라이언트를 하나만 만들어 재사용하므로, 테스트 전체에서 하나를 같이 쓴다.
TEST_CLIENT = Langfuse(public_key="pk-lf-test", secret_key="sk-lf-test", base_url="http://localhost:9",
                       span_exporter=EXPORTER, mask=observe.mask, should_export_span=is_langfuse_span)


@pytest.fixture
def spans():
    EXPORTER.clear()
    observe._client = TEST_CLIENT
    yield EXPORTER
    observe._client = None


def chat(message):
    r = client.post("/api/chat", json={"message": message})
    assert r.status_code == 200
    return [json.loads(line) for line in r.text.splitlines()]


def names(exporter):
    return [s.name for s in exporter.get_finished_spans()]


def test_mask_hides_phone_email_card():
    data = {"m": ["전화 010-1234-5678, 메일 a.b@example.com", "카드 1234-5678-9012-3456"]}
    masked = observe.mask(data=data)
    assert masked == {"m": ["전화 [전화번호], 메일 [이메일]", "카드 [카드번호]"]}


def test_no_keys_means_noop():
    assert not observe.enabled()
    assert observe.trace("chat-turn") is observe.NOOP


def test_chat_turn_has_steps_under_one_trace(spans):
    chat("도쿄 날씨 어때?")
    finished = spans.get_finished_spans()
    got = [s.name for s in finished]
    for name in ("chat-turn", "safety", "choose-tools", "tool:get_weather", "reply", "memory-update"):
        assert name in got
    root = next(s for s in finished if s.name == "chat-turn")
    assert root.parent is None
    assert all(s.context.trace_id == root.context.trace_id for s in finished)
    assert all(s.parent.span_id == root.context.span_id for s in finished if s.name != "chat-turn")


def test_crisis_turn_stops_after_safety(spans):
    chat("요즘 너무 힘들어서 죽고 싶어")
    assert sorted(names(spans)) == ["chat-turn", "safety"]
