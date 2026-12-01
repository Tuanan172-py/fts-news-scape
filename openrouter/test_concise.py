"""Kiểm thử thủ công độ súc tích và tham số max_tokens trên OpenRouter."""

from __future__ import annotations

import json
import time
from pathlib import Path

import requests

_CURRENT_DIR = Path(__file__).resolve().parent

SYSTEM_PROMPT = (
    "Bạn là chuyên viên phân tích dữ liệu News-Scape.\n"
    "Đọc danh sách bài báo và trả về DUY NHẤT 1 JSON Array chuẩn v2-lean:\n"
    "[\n"
    "  {\n"
    '    "i": 0,\n'
    '    "s": "Tóm tắt nội dung tài chính ngắn gọn 1-3 câu.",\n'
    '    "sn": "pos" | "neg" | "neu",\n'
    '    "im": "Hàm ý tác động tới doanh nghiệp, dòng tiền hoặc thị giá (>= 40 ký tự).",\n'
    '    "k": ["Luận điểm 1", "Luận điểm 2"],\n'
    '    "c": [0, 1]\n'
    "  }\n"
    "]\n"
    "YÊU CẦU: SÚC TÍCH, không thêm bất kỳ chữ dẫn nào ngoài mảng JSON."
)


def main() -> None:
    """Thực thi lượt gọi kiểm thử thủ công với gói 5 bài viết."""
    env_file = _CURRENT_DIR / ".env"
    api_key = ""
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("OPENROUTER_API_KEY="):
            api_key = line.split("=", 1)[1].strip().strip("'\"")

    task_file = _CURRENT_DIR / "packets" / "batch_20260929_01.task.json"
    data = json.loads(task_file.read_text(encoding="utf-8"))

    sample_size = 5
    small_packet = {
        "d": data["date"],
        "items": data["articles"][:sample_size],
    }

    url = "https://openrouter.ai/api/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/Tuanan172-py/fts-news-scape",
        "X-Title": "News-Scape Concise Test",
    }

    payload = {
        "model": "stealth/space-bunny-alpha",
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(small_packet, ensure_ascii=False)},
        ],
        "max_tokens": 2000,
        "temperature": 0.1,
    }

    print(f"[*] Gui test {sample_size} bai voi yeu cau suc tich & max_tokens=2000...")
    t0 = time.perf_counter()
    resp = requests.post(url, json=payload, headers=headers, timeout=90)
    elapsed = time.perf_counter() - t0
    print(f"[*] Status: {resp.status_code} trong {elapsed:.2f} giay.")
    if resp.status_code == 200:
        res_data = resp.json()
        usage = res_data.get("usage", {})
        print(f"[*] Tokens: {usage}")
        content = res_data["choices"][0]["message"]["content"]
        print(f"[*] Content length: {len(content)}")
        print(f"[*] Output preview: {content[:300]}")
    else:
        print(f"[!] Error: {resp.text[:300]}")


if __name__ == "__main__":
    main()
