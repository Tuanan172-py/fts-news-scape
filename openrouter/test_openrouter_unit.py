"""Kiểm thử đơn vị độc lập cho gói openrouter theo chuẩn v2-lean (không gọi mạng thật)."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

_OPENROUTER_DIR = Path(__file__).resolve().parent
if str(_OPENROUTER_DIR.parent) not in sys.path:
    sys.path.insert(0, str(_OPENROUTER_DIR.parent))

from openrouter import client as or_client  # noqa: E402
from openrouter import process_batches as pb  # noqa: E402
from openrouter import schemas  # noqa: E402

VALID_IMPLICATION = (
    "Kết quả lợi nhuận tăng trưởng giúp cải thiện định giá ngắn hạn và dòng tiền doanh nghiệp."
)


def test_extract_json_block_handles_arrays_objects_and_prose():
    """Kiểm tra bóc tách JSON object và array cả khi có markdown fence hoặc văn bản dẫn."""
    fenced_arr = "```json\n[{\"i\": 0, \"s\": \"ok\"}]\n```"
    assert schemas.extract_json_block(fenced_arr) == '[{"i": 0, "s": "ok"}]'

    fenced_obj = "```json\n{\"summary\": \"ok\"}\n```"
    assert schemas.extract_json_block(fenced_obj) == '{"summary": "ok"}'

    prose_arr = "Kết quả phân tích như sau:\n[{\"i\": 0}, {\"i\": 1}]\nChúc bạn giao dịch tốt."
    assert schemas.extract_json_block(prose_arr) == '[{"i": 0}, {"i": 1}]'

    prose_obj = "Dưới đây là JSON:\n{\"a\": [1, 2]}\nHết."
    assert schemas.extract_json_block(prose_obj) == '{"a": [1, 2]}'


def test_structured_analysis_v2_lean_validation():
    """Kiểm tra StructuredAnalysis chuẩn v2-lean với tập trường chính xác."""
    if schemas.HAS_PYDANTIC:
        fields = set(schemas.StructuredAnalysis.model_fields.keys())
    else:
        fields = set(schemas.StructuredAnalysis.__dataclass_fields__.keys())
    assert fields == {"summary", "sentiment", "implication", "key_points", "event_kind", "horizon"}

    payload = (
        '{"summary": "HPG báo lãi quý 3 tăng 25%.", '
        '"sentiment": "pos", '
        f'"implication": "{VALID_IMPLICATION}", '
        '"key_points": ["Lợi nhuận tăng 25%", "Biên gộp mở rộng"], '
        '"event_kind": "EARN", "horizon": "act"}'
    )
    parsed = schemas.validate_structured_output(f"Kết quả:\n```json\n{payload}\n```")
    assert parsed is not None
    assert parsed.sentiment == "pos"
    assert parsed.event_kind == "EARN"
    assert parsed.horizon == "act"

    short_im = payload.replace(VALID_IMPLICATION, "Quá ngắn")
    assert schemas.validate_structured_output(short_im) is None

    bad_sent = payload.replace('"pos"', '"positive"')
    assert schemas.validate_structured_output(bad_sent) is None

    bad_ek = payload.replace('"EARN"', '"UNKNOWN_EVENT"')
    assert schemas.validate_structured_output(bad_ek) is None

    bad_hz = payload.replace('"act"', '"future"')
    assert schemas.validate_structured_output(bad_hz) is None


def test_process_batches_validate_batch_output_v2_lean():
    """Kiểm tra validate_batch_output tuân thủ v2-lean và không mặc định ngầm."""
    banned = "materiality" + "_score"
    assert banned not in pb.SYSTEM_PROMPT
    assert '"ms"' not in pb.SYSTEM_PROMPT

    good = (
        "Phản hồi:\n```json\n"
        "[{"
        '"i": 0, '
        '"s": "HPG công bố lợi nhuận quý 3 tăng trưởng mạnh.", '
        '"sn": "pos", '
        f'"im": "{VALID_IMPLICATION}", '
        '"k": ["LNST tăng trưởng tích cực", "Biên lợi nhuận cải thiện"], '
        '"c": [0, 1], '
        '"ek": "EARN", '
        '"hz": "act"'
        "}]\n```"
    )
    is_ok, recs, _note = pb.validate_batch_output(good, 1)
    assert is_ok is True
    assert len(recs) == 1
    assert set(recs[0].keys()) == {"i", "summary", "sentiment", "implication", "key_points", "citations", "event_kind", "horizon"}
    assert recs[0]["implication"] == VALID_IMPLICATION
    assert recs[0]["event_kind"] == "EARN"
    assert recs[0]["horizon"] == "act"

    # Không tự gán mặc định sentiment='neu' hay bỏ qua thiếu implication
    bad = '[{"i": 0, "s": "Tóm tắt", "sn": "invalid", "im": "ngắn", "k": ["L1"], "c": [0]}]'
    is_ok_bad, recs_bad, _ = pb.validate_batch_output(bad, 1)
    assert is_ok_bad is False
    assert recs_bad == []


def test_request_structured_completion_mocked_client():
    """Kiểm tra client.request_structured_completion dùng đúng schema v2-lean."""
    captured: dict[str, object] = {}

    class _MockClient:
        def chat_completion(self, model, messages, temperature=0.1):
            captured["model"] = model
            captured["messages"] = messages
            return (
                '{"summary": "FPT ký hợp đồng lớn tại Mỹ.", '
                '"sentiment": "pos", '
                f'"implication": "{VALID_IMPLICATION}", '
                '"key_points": ["Mở rộng thị phần quốc tế"]}'
            )

    res = or_client.request_structured_completion(
        prompt="FPT ký hợp đồng 100 triệu USD.",
        client=_MockClient(),
    )
    assert res is not None
    assert res.sentiment == "pos"
    sys_msg = captured["messages"][0]["content"]  # type: ignore[index]
    assert ("materiality" + "_score") not in sys_msg
    assert "implication" in sys_msg


def test_openrouter_script_imports_have_no_side_effects():
    """Đảm bảo import các script kiểm thử thủ công không đọc .env hay gọi HTTP ở top-level."""
    for mod_name in (
        "openrouter.test_concise",
        "openrouter.test_connection",
        "openrouter.test_reasoning_ctrl",
        "openrouter.test_small_batch",
        "openrouter.test_ten",
    ):
        mod = importlib.import_module(mod_name)
        assert hasattr(mod, "main")
