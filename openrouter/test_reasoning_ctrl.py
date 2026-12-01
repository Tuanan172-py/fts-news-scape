"""Kiểm thử thủ công tham số reasoning effort trên OpenRouter."""

from __future__ import annotations

import sys
from pathlib import Path

import requests


def main() -> None:
    """Gửi truy vấn thử nghiệm các mức reasoning effort tới OpenRouter."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    api_key = ""
    for line in (Path(__file__).resolve().parent / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("OPENROUTER_API_KEY="):
            api_key = line.split("=", 1)[1].strip().strip("'\"")

    for effort in ("low", "minimal", "0"):
        payload = {
            "model": "stealth/space-bunny-alpha",
            "messages": [{"role": "user", "content": "1+1=?"}],
            "reasoning": {"effort": effort},
        }
        resp = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}"},
        )
        print(f"Effort: {effort} -> Status: {resp.status_code}, Body: {resp.text[:200]}")


if __name__ == "__main__":
    main()
