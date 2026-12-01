"""Gộp toàn bộ một đợt xử lý vào một lệnh duy nhất.

Chi phí token của phiên điều phối tỉ lệ với **số bước**, không tỉ lệ với số bài: mỗi
bước gửi lại toàn bộ lịch sử đã tích luỹ, và không có cơ chế nào cắt tỉa trước ngưỡng
nén tám mươi phần trăm. Quy trình vận hành cũ mô tả năm bước cho mỗi đợt. Lệnh này
gom chúng lại còn một, nên nó là đòn bẩy rẻ nhất trong cả kế hoạch và được làm trước
mọi thứ khác.

Script chạy được hai nửa của đợt và tự biết đang ở nửa nào:

- **Nửa chuẩn bị, 0 token**: kiểm prefix, đóng gói packet, in ra đúng chương trình mà
  phía điều phối cần chạy.
- **Nửa hoàn tất, 0 token**: bung bản ghi, nạp cơ sở dữ liệu, ghi sổ cái, sinh bàn giao.

Phần ở giữa là lượt gọi mô hình, do runtime thực hiện. Script không tự gọi mô hình.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.agent.prefix import prefix_hash              # noqa: E402
from src.core.config import get_data_paths             # noqa: E402
from src.core.stdio import force_utf8_stdio            # noqa: E402
from src.db.preflight import probe_write, resolve_db_path  # noqa: E402
from src.ops import pipeline_spec, trace as tracing      # noqa: E402

force_utf8_stdio()

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PROJECT_ROOT.parent
SCRIPTS = PROJECT_ROOT / "scripts"
_INIT_TASK_DIR = PROJECT_ROOT / "data" / "agent_tasks" / "article"
_INIT_OUT_DIR = PROJECT_ROOT / "data" / "agent_outputs_article"
_INIT_L1_OUT_DIR = PROJECT_ROOT / "data" / "agent_outputs_l1"
_INIT_GOLD_OUT_DIR = PROJECT_ROOT / "data" / "agent_outputs"
TASK_DIR = _INIT_TASK_DIR
OUT_DIR = _INIT_OUT_DIR
L1_OUT_DIR = _INIT_L1_OUT_DIR
GOLD_OUT_DIR = _INIT_GOLD_OUT_DIR


def _task_dir() -> Path:
    return Path(TASK_DIR) if Path(TASK_DIR) != _INIT_TASK_DIR else get_data_paths().article_tasks


def _out_dir() -> Path:
    return Path(OUT_DIR) if Path(OUT_DIR) != _INIT_OUT_DIR else get_data_paths().article_outputs


def _l1_out_dir() -> Path:
    return Path(L1_OUT_DIR) if Path(L1_OUT_DIR) != _INIT_L1_OUT_DIR else get_data_paths().l1_outputs


def _gold_out_dir() -> Path:
    return Path(GOLD_OUT_DIR) if Path(GOLD_OUT_DIR) != _INIT_GOLD_OUT_DIR else get_data_paths().gold_outputs
PYTHON = sys.executable
FINISH_STEPS = pipeline_spec.finish_steps()
# Cùng ngưỡng với tỷ lệ hỏng mười phần trăm của bước bung bản ghi.
MIN_COVERAGE = 0.90
LAST_VERIFY: dict = {}


def _span_id(name: str) -> str | None:
    """Mã span cố định dưới span cha do daemon đặt, None khi chạy tay."""
    parent = os.environ.get(tracing.ENV_PARENT)
    return f"{parent}/{name}" if parent else None


def run(cmd: list[str], *, cwd: Path = PROJECT_ROOT, check: bool = True) -> int:
    """Chạy một lệnh con và in tiêu đề để người vận hành theo dõi được.

    Args:
        cmd: Danh sách phần tử của lệnh.
        cwd: Thư mục làm việc.
        check: Có dừng cả đợt khi lệnh trả mã khác 0 không.

    Returns:
        Mã thoát của lệnh con.

    Raises:
        SystemExit: Khi `check` bật và lệnh con thất bại.
    """
    label = " ".join(Path(c).name if c.endswith(".py") else c for c in cmd[1:3])
    print(f"\n▶ {label}")
    script = next((Path(c).name for c in cmd if c.endswith(".py")), label)
    with tracing.span(script, "script", tracing.SCRIPT_ACTORS.get(script),
                      span_id=_span_id(script)) as sp:
        env = {
            **os.environ,
            "PYTHONIOENCODING": "utf-8",
            "OPS_ALLOW_PARTIAL_INGEST": "1",
            **sp.env(),
        }
        res = subprocess.run(cmd, cwd=str(cwd), env=env)
        sp.set(rc=res.returncode)
        if res.returncode != 0:
            sp.status = "fail"
    if check and res.returncode not in (0,):
        print(f"\n❌ Dừng đợt: lệnh trả mã {res.returncode}. "
              f"Thất bại phải ồn ào, không đi tiếp trong im lặng.")
        raise SystemExit(res.returncode)
    return res.returncode


def check_prefix() -> bool:
    """Kiểm hai vế của prefix trước khi mở đợt.

    Vế một: tệp prefix trên đĩa còn khớp danh mục thực thể không. Lệch thì bảng tra
    của mô hình sai.

    Vế hai: `persona` trong preset còn khớp tệp ấy không. Lệch thì bộ nhớ đệm phía
    nhà cung cấp trượt, vì tiền tố không còn giống nhau từng byte giữa các lô — và
    đây là vế duy nhất hỏng mà không để lại dấu vết nào ngoài hoá đơn.

    Returns:
        True khi cả hai vế đều khớp, ngược lại False.
    """
    res = subprocess.run([PYTHON, str(SCRIPTS / "build_article_prefix.py"), "--check"],
                         cwd=str(PROJECT_ROOT), capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    print((res.stdout or "").strip() or (res.stderr or "").strip())
    return res.returncode == 0


def warm_packet() -> str:
    """Dựng packet tí hon dùng để ghi bộ nhớ đệm cho phần tiền tố tĩnh.

    Bộ nhớ đệm của nhà cung cấp khớp theo tiền tố tính từ token 0, nên nó chỉ được
    ghi khi có một request thật đi qua. Trước đây lô đầu tiên gánh việc này: nó chạy
    một mình, xong rồi các lô còn lại mới được thả song song. Cái giá không nằm ở
    tiền mà ở thời gian — cả đợt phải chờ trọn một lô trăm bài chỉ để ghi mười nghìn
    token tiền tố.

    Một packet một bài rác ghi đúng phần tiền tố ấy trong vài giây, sau đó mọi lô
    chạy song song ngay từ đầu. Phần đắt thêm là bản ghi của bài rác, khoảng 900
    token đầu ra, tức dưới một phần nghìn đô la.

    Returns:
        Nội dung packet hâm cache, đúng định dạng packet thật.
    """
    return json.dumps({
        "d": datetime.now().strftime("%Y-%m-%d"),
        "n": 1,
        "a": [{"i": 0, "t": "Kiểm tra đường truyền, không phải bài thật",
               "p": ["Đây là mục kiểm tra kỹ thuật, không mang nội dung thị trường "
                     "nào và không cần phân tích sâu."]}],
    }, ensure_ascii=False)


def conductor_program(manifest: dict, *, concurrency: int) -> str:
    """Sinh chương trình mà phía điều phối chạy trong đúng một bước.

    Packet lớn hơn trần một lần đọc nên chương trình phân trang theo các cửa sổ dòng
    đã tính sẵn. Các lần đọc đó nằm trong cùng một chương trình nên không sinh thêm
    bước nào của mô hình, và kết quả của chúng ở lại trong chương trình chứ không vào
    ngữ cảnh của phiên điều phối.

    Đợt từ hai lô trở lên mở đầu bằng một lượt hâm bộ nhớ đệm (xem :func:`warm_packet`)
    rồi mới thả các lô, nên **mọi** lô đều trúng tiền tố tĩnh, kể cả lô đầu.

    Đợt một lô thì không hâm. Không có lô thứ hai để hưởng tiền tố đã ghi, nên lượt
    hâm chỉ chuyển chỗ đúng khoản token miss ấy sang một request khác, rồi tính thêm
    một bản ghi đầu ra và một quãng chờ. Hâm cache chỉ có lãi khi có người dùng lại.

    Args:
        manifest: Mô tả đợt do bước đóng gói sinh ra.
        concurrency: Số lô chạy song song tối đa.

    Returns:
        Mã nguồn chương trình dạng chuỗi.
    """
    batches = [{"id": b["batch_id"], "path": b["path"], "n": b["n"],
                "windows": b["windows"]} for b in manifest["batches"]]
    out_dir = str(_out_dir()).replace("\\", "\\\\")
    warm_block = "" if len(batches) < 2 else f"""const WARM = {json.dumps(warm_packet(), ensure_ascii=False)};

// Một lượt gọi tí hon đi trước để ghi bộ nhớ đệm cho phần tiền tố tĩnh, rồi MỌI lô
// chạy song song và đều trúng cache. Trước đây lô đầu gánh việc hâm cache, tức cả
// đợt phải chờ trọn một lô trăm bài trước khi có gì khác được chạy.
// Hâm cache là tối ưu, không phải điều kiện chạy: hỏng thì đợt vẫn đi tiếp, chỉ là
// lô đầu tiên trả giá token mới cho phần tiền tố.
try {{
  await tools.agent_article({{ description: "warm {manifest['wave']}", prompt: WARM }});
}} catch (e) {{ /* bỏ qua có chủ ý */ }}

"""

    return f"""// Đợt {manifest['wave']} — {manifest['articles']} bài, {len(batches)} lô.
// Chạy TRỌN chương trình này trong MỘT lệnh run_code. Không tách thành nhiều bước.
const BATCHES = {json.dumps(batches, ensure_ascii=False)};
const OUT = "{out_dir}";
const CONCURRENCY = {concurrency};

// Ghép lại nội dung packet từ các cửa sổ dòng. Công cụ đọc trả về đối tượng
// {{path, offset, lines: [{{number, text}}], totalLines}}. Dạng chuỗi có số dòng đứng
// đầu mỗi dòng vẫn được bóc, để chương trình không vỡ khi runtime đổi định dạng.
// Không bóc được dòng nào thì ném lỗi kèm kiểu dữ liệu nhận được, thay vì trả về
// một packet rỗng không nói lên nguyên nhân.
async function readPacket(b) {{
  let text = "";
  for (const [offset, limit] of b.windows) {{
    const r = await tools.read({{ file_path: b.path, offset, limit }});
    if (Array.isArray(r?.lines)) {{
      for (const l of r.lines) text += (typeof l === "string" ? l : (l?.text ?? "")) + "\\n";
      continue;
    }}
    const body = typeof r === "string" ? r : (r?.content ?? r?.text ?? "");
    let matched = 0;
    for (const line of String(body).split("\\n")) {{
      const m = line.match(/^\\s*(\\d+): ?(.*)$/);
      if (m) {{ text += m[2] + "\\n"; matched++; }}
    }}
    if (!matched) {{
      const keys = r && typeof r === "object" ? Object.keys(r).join(",") : "-";
      throw new Error(`đọc ${{b.id}} tại dòng ${{offset}}: nhận ${{typeof r}} [${{keys}}], không bóc được dòng nào`);
    }}
  }}
  if (!text.trim()) throw new Error(`đọc ${{b.id}}: ghép xong vẫn rỗng`);
  return text;
}}

// Đọc trọn mọi packet TRƯỚC khi gọi mô hình. Đọc hỏng thì dừng cả đợt khi chưa tiêu
// token nào; trước đây lỗi đọc chỉ lộ ra sau khi lượt hâm cache đã chạy.
const PACKETS = {{}};
const readFailed = [];
for (const b of BATCHES) {{
  try {{ PACKETS[b.id] = await readPacket(b); }}
  catch (e) {{ readFailed.push({{ id: b.id, why: String(e?.message ?? e) }}); }}
}}
if (readFailed.length) {{
  return {{ wave: "{manifest['wave']}", batches: 0, failed: readFailed,
           stopped: "đọc packet hỏng, chưa gọi mô hình" }};
}}

async function runBatch(b) {{
  const packet = PACKETS[b.id];
  const res = await tools.agent_article({{
    description: "article " + b.id,
    prompt: packet
  }});
  // Công cụ gọi agent trả về {{kind, runId, output:[{{type:"text", text}}]}}. Ghi thẳng
  // đối tượng ấy ra đĩa thì tệp mang lớp vỏ, và bộ bung bản ghi đọc nhầm lớp vỏ
  // thành một bản ghi rác — đúng thứ đã xảy ra với các tệp _cNN của W1 và W2.
  const parts = Array.isArray(res?.output)
    ? res.output.filter(o => o?.type === "text").map(o => o.text).join("")
    : "";
  const text = typeof res === "string" ? res
             : (parts || res?.text || res?.content || JSON.stringify(res));
  await tools.write({{ file_path: OUT + "\\\\" + b.id + ".output.json", content: text }});
  return {{ id: b.id, ok: true, chars: text.length }};
}}

{warm_block}const done = [];
for (let i = 0; i < BATCHES.length; i += CONCURRENCY) {{
  const slice = BATCHES.slice(i, i + CONCURRENCY);
  // Một lô ném lỗi không được kéo đổ cả `Promise.all`: các lô khác đã ghi xong đầu
  // ra, và người vận hành cần biết đúng lô nào hỏng vì sao.
  done.push(...await Promise.all(slice.map(b => runBatch(b).catch(e => (
    {{ id: b.id, ok: false, why: String(e?.message ?? e).slice(0, 200) }})))));
}}

// Chỉ trả về con số. Nội dung packet và đầu ra của lô KHÔNG được vào ngữ cảnh.
return {{ wave: "{manifest['wave']}", batches: done.length,
         failed: done.filter(d => !d.ok).map(d => ({{ id: d.id, why: d.why }})) }};
"""


def pending_batches(wave: str) -> tuple[list[str], list[str]]:
    """Xác định các lô đã chạy và chưa chạy của một đợt.

    Args:
        wave: Mã đợt.

    Returns:
        Cặp danh sách mã lô đã có đầu ra và mã lô còn thiếu.
    """
    packets = sorted(glob.glob(str(_task_dir() / f"article_{wave}_*.task.json")))
    ids = [Path(p).name.replace(".task.json", "") for p in packets]
    out_dir = _out_dir()
    have = {i for i in ids if (out_dir / f"{i}.output.json").exists()}
    return [i for i in ids if i in have], [i for i in ids if i not in have]


def missing_indices(batch_id: str) -> tuple[list[str], dict, dict]:
    """Xác định những bài đã gửi nhưng chưa nhận được bản ghi.

    Đây là cơ chế thay cho việc chia lô phòng xa: thay vì đoán trước một cái trần
    chưa đo rồi chia nhỏ mọi lô, gửi trọn lô rồi đối chiếu số bản ghi nhận được với
    số bài đã gửi. Chi phí khi ấy tỉ lệ với thứ thật sự mất.

    Args:
        batch_id: Mã lô.

    Returns:
        Bộ ba gồm danh sách chỉ số còn thiếu, nội dung packet và bảng ánh xạ.
    """
    from src.agent.article_contract import parse_and_validate

    task_dir = _task_dir()
    packet_path = task_dir / f"{batch_id}.task.json"
    map_path = task_dir / f"{batch_id}.map.json"
    out_path = _out_dir() / f"{batch_id}.output.json"
    if not (packet_path.exists() and map_path.exists()):
        return [], {}, {}
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    mapping = json.loads(map_path.read_text(encoding="utf-8"))
    if not out_path.exists():
        return list(mapping.get("index", {}).keys()), packet, mapping
    parsed = parse_and_validate(out_path.read_text(encoding="utf-8"), packet)
    have = {str(i) for i in parsed.records}
    return [i for i in mapping.get("index", {}) if i not in have], packet, mapping


def wave_received_ids(
    wave: str,
    *,
    task_dir: Path | None = None,
    out_dir: Path | None = None,
) -> set[str]:
    """Thu tập định danh bài đã nhận được bản ghi hợp lệ ở bất kỳ lô nào của đợt.

    Bài thiếu ở lô gốc nhưng đã có trong lô vá vẫn là bài đã nhận. Chỉ nhìn lô gốc
    thì mỗi lần chạy lại `--repair` lại đóng gói bù đúng những bài đã vá xong.

    Args:
        wave: Mã đợt.
        task_dir: Thư mục chứa packet của đợt (mặc định dùng `_task_dir()`).
        out_dir: Thư mục chứa đầu ra mô hình (mặc định dùng `_out_dir()`).

    Returns:
        Tập định danh bài có bản ghi trong đầu ra của mô hình.
    """
    from src.agent.article_contract import parse_and_validate

    resolved_task_dir = Path(task_dir) if task_dir is not None else _task_dir()
    resolved_out_dir = Path(out_dir) if out_dir is not None else _out_dir()
    got: set[str] = set()
    for p in glob.glob(str(resolved_task_dir / f"article_{wave}_*.map.json")):
        batch_id = Path(p).name.replace(".map.json", "")
        out_path = resolved_out_dir / f"{batch_id}.output.json"
        if not out_path.exists():
            continue
        index = json.loads(Path(p).read_text(encoding="utf-8")).get("index") or {}
        packet_path = resolved_task_dir / f"{batch_id}.task.json"
        if not packet_path.exists():
            continue
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        parsed = parse_and_validate(out_path.read_text(encoding="utf-8"), packet)
        got |= {index[str(i)] for i in parsed.records if str(i) in index}
    return got


def _resolve_runner(runner_type: str, model_override: str | None = None):
    """Khởi tạo đối tượng runner và tiêu đề hiển thị theo cấu hình mô hình hiệu lực.

    Args:
        runner_type: Loại runner (`agy` hoặc `openrouter`).
        model_override: Mã mô hình ghi đè từ cờ `--model` nếu có.

    Returns:
        Bộ đôi `(runner, tiêu_đề_hiển_thị)`.
    """
    if runner_type == "agy":
        from src.agent.agy_runner import AgyRunner

        runner = AgyRunner(model=model_override)
        runner.resolve_model()
        return runner, f"AGY RUNNER ({runner.model})"
    if runner_type == "openrouter":
        from src.agent.openrouter_runner import OpenRouterRunner

        runner = OpenRouterRunner(model=model_override) if model_override else OpenRouterRunner()
        return runner, f"OPENROUTER RUNNER ({runner.model})"
    raise ValueError(f"Runner không hợp lệ: {runner_type}")


def cmd_repair(args: argparse.Namespace) -> int:
    """Đóng gói lại đúng những bài chưa nhận được bản ghi rồi sinh chương trình chạy bù.

    Không cần tới cơ sở dữ liệu: nội dung bài đã nằm sẵn trong packet gốc, nên đường
    vá này cũng tiêu 0 token. Mỗi bài thiếu chỉ vào đúng một packet vá trong một lần
    chạy, dù nó thiếu ở nhiều thế hệ packet. Packet đóng lúc Silver chưa có mang đoạn
    trích RSS ngắn nên trích dẫn cũ không đối chiếu được vào thân bài mới: những bài
    này được đóng gói lại từ Silver đầy đủ (làm mới) thay vì vá quanh bản ghi cũ.

    Args:
        args: Tham số dòng lệnh đã phân tích.

    Returns:
        Mã thoát 0 khi có việc để vá hoặc không còn gì thiếu, 2 khi chưa có đầu ra.
    """
    from scripts.article_pack import fresh_wave_paragraphs, write_packet
    from src.agent.article_contract import eligible_citation_paragraphs

    def _eligible(paras: list) -> int:
        return len(eligible_citation_paragraphs(paras or []))

    task_dir = _task_dir()
    packets = sorted(glob.glob(str(task_dir / f"article_{args.wave}_*.task.json")))
    if not packets:
        print(f"Không có packet nào của đợt {args.wave}.")
        return 2

    have, _missing = pending_batches(args.wave)
    if not have:
        print(f"⚠️  Đợt {args.wave}: chưa lô nào có đầu ra, nên không có gì để "
              f"đối chiếu. Chạy chương trình điều phối trước đã.")
        return 2

    repairs: list[dict] = []
    total_missing = 0
    received = wave_received_ids(args.wave)
    # Thân bài hiện tại (Silver đầy đủ) để đóng gói mới cho bài thiếu và phát
    # hiện packet cũ. Không đọc được thì giữ nguyên hành vi cũ (packet gốc).
    wave_ids: set[str] = set()
    for packet_path in packets:
        try:
            _mapping = json.loads(Path(packet_path.replace(".task.json", ".map.json"))
                                   .read_text(encoding="utf-8"))
            wave_ids.update(str(v) for v in (_mapping.get("index") or {}).values())
        except (OSError, ValueError):
            continue
    fresh_paras = fresh_wave_paragraphs(wave_ids)
    # Bài đã có nội dung đạt trong DB thì không cần chạy lại dù packet cũ: bản
    # ghi của nó đã qua cổng và nằm trong độ phủ của đợt.
    passing: set[str] = set()
    try:
        import sqlite3 as _sqlite3

        _conn = _sqlite3.connect(f"file:{resolve_db_path()}?mode=ro", uri=True)
        try:
            for _row in _conn.execute(
                    "SELECT article_id, MAX(dod_pass) FROM agent_outputs GROUP BY article_id"):
                if _row[1]:
                    passing.add(_row[0])
        finally:
            _conn.close()
    except Exception:
        passing = set()
    # Một bài thiếu ở nhiều thế hệ packet (gốc + các lô vá) chỉ được đóng gói bù
    # đúng một lần trong một lần chạy: packet duyệt trước (thế hệ cũ hơn, xếp trước
    # theo thứ tự tên) giữ bài, các thế hệ sau bỏ qua. Không có tập này, một lần
    # chạy đẻ ra nhiều packet vá chồng lấp cho cùng các bài (E1), đốt token trùng
    # lặp và làm lệch đếm hỏng của expand.
    claimed: set[str] = set()
    for packet_path in packets:
        batch_id = Path(packet_path).name.replace(".task.json", "")
        missing, packet, mapping = missing_indices(batch_id)
        # Gói làm mới sinh bản ghi thay thế cho bản cũ: bài thiếu bản ghi trong
        # gói này thì đóng lại kể cả khi nó đã có bản ghi cũ ở gói khác.
        is_refresh = (mapping.get("kind") == "refresh")
        fresh = [i for i in missing
                 if mapping["index"][i] not in claimed
                 and (is_refresh or mapping["index"][i] not in received)]
        if not fresh:
            continue
        for i in fresh:
            claimed.add(mapping["index"][i])
        missing = fresh
        total_missing += len(missing)
        arts = {str(a.get("i")): a for a in (packet.get("a") or [])}
        orig_pub = mapping.get("published_at") or {}
        items: list[dict] = []
        index: dict[str, str] = {}
        tier: dict[str, int] = {}
        reason: dict[str, str] = {}
        published_at: dict[str, str] = {}
        for new_i, old_i in enumerate(missing):
            src = arts.get(old_i) or {}
            paras = fresh_paras.get(mapping["index"][old_i]) or src.get("p", [])
            items.append({"i": new_i, "t": src.get("t", ""), "p": paras})
            index[str(new_i)] = mapping["index"][old_i]
            tier[str(new_i)] = (mapping.get("tier") or {}).get(old_i, 2)
            reason[str(new_i)] = (mapping.get("reason") or {}).get(old_i, "")
            published_at[str(new_i)] = str(orig_pub.get(str(old_i)) or "")

        seq = 1
        while (task_dir / f"{batch_id}_r{seq:02d}.task.json").exists():
            seq += 1
        rid = f"{batch_id}_r{seq:02d}"
        new_map = {"batch_id": rid, "wave": args.wave,
                   "created_at": datetime.now().isoformat(timespec="seconds"),
                   "index": index, "tier": tier, "reason": reason,
                   "published_at": published_at}
        rpath, _mpath, budget = write_packet(rid, items, new_map, task_dir)
        repairs.append({"batch_id": rid, "path": str(rpath), "n": len(items),
                        "windows": budget["windows"], "from": batch_id})

    # Làm mới packet cũ: bài chưa có nội dung đạt trong DB mà thân Silver hiện
    # tại giàu đoạn văn hơn hẳn packet đang giữ (packet đóng lúc Silver chưa có,
    # chỉ còn đoạn trích RSS ngắn). Trích dẫn cũ không đối chiếu được vào thân
    # mới nên vá quanh bản ghi cũ chỉ thêm vòng hỏng. Bài đã đạt thì không đụng
    # tới để khỏi đốt token trùng lặp. Nhóm theo packet gốc, mỗi gói vá tối đa
    # 25 bài để vừa trần đầu ra của provider miễn phí.
    stale_by_batch: dict[str, list[tuple[str, dict]]] = {}
    refreshed: set[str] = set()
    for packet_path in packets:
        batch_id = Path(packet_path).name.replace(".task.json", "")
        try:
            packet = json.loads(Path(packet_path).read_text(encoding="utf-8"))
            mapping = json.loads(Path(packet_path.replace(".task.json", ".map.json"))
                                 .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        arts = {str(a.get("i")): a for a in (packet.get("a") or [])}
        for old_i, article_id in (mapping.get("index") or {}).items():
            if article_id in claimed:
                continue
            if article_id in passing or article_id in refreshed:
                continue
            current = fresh_paras.get(article_id)
            if not current or _eligible(current) < 2:
                continue
            src = arts.get(str(old_i)) or {}
            if _eligible(current) <= _eligible(src.get("p", [])):
                continue
            stale_by_batch.setdefault(batch_id, []).append((old_i, src))
            refreshed.add(article_id)
    total_refresh = 0
    for batch_id, stale in sorted(stale_by_batch.items()):
        try:
            origin_map = json.loads((task_dir / f"{batch_id}.map.json")
                                    .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            origin_map = {}
        for chunk_start in range(0, len(stale), 25):
            chunk = stale[chunk_start:chunk_start + 25]
            orig_pub = origin_map.get("published_at") or {}
            items, index, tier, reason, published_at = [], {}, {}, {}, {}
            for new_i, (old_i, src) in enumerate(chunk):
                items.append({"i": new_i, "t": src.get("t", ""),
                              "p": fresh_paras[(origin_map.get("index") or {}).get(
                                  str(old_i), "")] or src.get("p", [])})
                article_id = (origin_map.get("index") or {}).get(str(old_i), "")
                index[str(new_i)] = article_id
                tier[str(new_i)] = (origin_map.get("tier") or {}).get(str(old_i), 2)
                reason[str(new_i)] = (origin_map.get("reason") or {}).get(str(old_i), "")
                published_at[str(new_i)] = str(orig_pub.get(str(old_i)) or "")
                claimed.add(article_id)
            total_refresh += len(items)
            seq = 1
            while (task_dir / f"{batch_id}_r{seq:02d}.task.json").exists():
                seq += 1
            rid = f"{batch_id}_r{seq:02d}"
            new_map = {"batch_id": rid, "wave": args.wave,
                       "created_at": datetime.now().isoformat(timespec="seconds"),
                       "index": index, "tier": tier, "reason": reason,
                       "published_at": published_at,
                       "kind": "refresh"}
            rpath, _mpath, budget = write_packet(rid, items, new_map, task_dir)
            repairs.append({"batch_id": rid, "path": str(rpath), "n": len(items),
                            "windows": budget["windows"], "from": batch_id + " (làm mới)"})
    total_missing += total_refresh

    if not repairs:
        print(f"✅  Đợt {args.wave}: không lô nào thiếu bài. Không cần vá.")
        return 0

    print("=" * 84)
    print(f" 🩹  ĐỢT {args.wave} — ĐÓNG GÓI BÙ {total_missing:,} BÀI CÒN THIẾU")
    print("=" * 84)
    for r in repairs:
        print(f"  {r['batch_id']:30} {r['n']:>4} bài  (thiếu từ {r['from']})")

    manifest = {"wave": args.wave, "articles": total_missing, "batches": repairs}
    program = conductor_program(manifest, concurrency=len(repairs))
    prog_path = task_dir / f"wave_{args.wave}.repair.ts"
    prog_path.write_text(program, encoding="utf-8")
    if getattr(args, "runner", "dsh") in ("agy", "openrouter"):
        runner_type = getattr(args, "runner", "dsh")
        print()
        print("-" * 84)
        print(f"RUNNER {runner_type.upper()} ĐÃ CHỌN — thực thi tự động gói vá:")
        print("-" * 84)
        runner, _title = _resolve_runner(runner_type, getattr(args, "model", None))

        concurrency = min(len(repairs), args.concurrency or 2)
        res = runner.run_wave(manifest, _out_dir(), concurrency=concurrency)
        print(f"Hoàn tất gói vá: {res['batches_ok']}/{res['batches_total']} lô đạt OK, "
              f"trích xuất {res['items_extracted']} bài, {res['total_tokens']:,} tokens.")
        for r in res.get("results", []):
            status_symbol = "✅" if r["ok"] else "⚠️"
            print(f"  {status_symbol} {r['batch_id']}: {r['status']} ({r['items']} bài) {r['error']}")
        print("=" * 84)
        return 0 if res["batches_ok"] == res["batches_total"] else 1

    print()
    print(f"Chạy TRỌN nội dung tệp sau trong MỘT lệnh run_code:")
    print(f"  {prog_path}")
    print(f"Xong thì quay lại: python scripts/article_run.py --wave {args.wave} --finish")
    print("=" * 84)
    return 0


def cmd_prepare(args: argparse.Namespace) -> int:
    """Chuẩn bị đợt: kiểm prefix, đóng gói packet, in chương trình điều phối.

    Args:
        args: Tham số dòng lệnh đã phân tích.

    Returns:
        Mã thoát 0 khi chuẩn bị xong, khác 0 khi không có việc hoặc prefix lệch.
    """
    if not check_prefix():
        print("\n❌ Prefix lệch danh mục. Chạy `build_article_prefix.py` rồi cập nhật "
              "persona trong preset trước khi mở đợt, nếu không sẽ vỡ bộ nhớ đệm.")
        return 1

    # Nửa chuẩn bị chỉ đọc DB và ghi tệp trong kho, nên chạy được dưới workspace-write.
    # Chỉ báo trước cho người vận hành; chốt chặn thật nằm ở `--finish`, trước bước nạp.
    # Đầu ra của mô hình nằm trên đĩa, nên thiếu quyền ghi không làm mất token nào:
    # chạy lại `--finish` với quyền phù hợp là đủ.
    probe = probe_write()
    if not probe.ok:
        print(f"\nⓘ  Phiên này không ghi được DB ({probe.reason}). Đợt vẫn mở được; "
              f"bước `--finish` phải chạy với danger-full-access.")

    pack_cmd = [PYTHON, str(SCRIPTS / "article_pack.py"),
                "--wave", args.wave, "--batch", str(args.batch),
                "--limit", str(args.limit), "--json"]
    if args.today:
        pack_cmd.append("--today")
    if args.date:
        pack_cmd += ["--date", args.date]
    if getattr(args, "exclude_file", None):
        pack_cmd += ["--exclude-file", args.exclude_file]

    with tracing.span("article_pack.py", "script", "article-packer",
                      span_id=_span_id("article_pack.py")) as sp:
        res = subprocess.run(pack_cmd, cwd=str(PROJECT_ROOT), capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
        sp.set(rc=res.returncode)
        if res.returncode == 2:
            sp.status = "skipped"
        elif res.returncode != 0:
            sp.status = "fail"
        else:
            try:
                packed = json.loads(res.stdout.strip().splitlines()[-1])
                sp.set(articles=packed.get("articles"), tier1=packed.get("tier1"),
                       batches=len(packed.get("batches") or []))
            except (ValueError, IndexError):
                pass
    if res.returncode != 0:
        print(res.stdout.strip() or res.stderr.strip())
        return res.returncode
    manifest = json.loads(res.stdout.strip().splitlines()[-1])

    print("=" * 84)
    print(f" 🌊  ĐỢT {manifest['wave']} — ĐÃ CHUẨN BỊ, CHƯA TIÊU TOKEN NÀO")
    print("=" * 84)
    n_batches = len(manifest["batches"])
    print(f"Bài      : {manifest['articles']:,} ({manifest['tier1']:,} tầng ưu tiên)")
    # Khoá `max_completion_tokens` chưa bao giờ tồn tại trong manifest, nên dòng này
    # vẫn in "trần đầu ra 0 token" ở mọi đợt. Chia lô từ lâu chỉ còn theo `--batch`.
    print(f"Lượt gọi : {n_batches} lô song song, tối đa "
          f"{manifest.get('per_call', '?')} bài mỗi lô (một lệnh run_code)")
    warm_note = (", sau một lượt hâm bộ nhớ đệm tí hon" if n_batches > 1
                 else " (một lô nên không cần hâm bộ nhớ đệm)")
    print(f"Bước     : 1 — cả {n_batches} lượt nằm trong cùng một lệnh run_code"
          f"{warm_note}")
    print(f"Dự toán  : quota {manifest['est_quota_total']:,} token "
          f"(miss {manifest['est_miss_total']:,} · hit {manifest['est_hit_total']:,} · "
          f"out {manifest['est_out_total']:,})")
    pfx_note = ("mọi lô trúng cache" if manifest.get("warmed")
                else "lô duy nhất trả giá token mới")
    print(f"Prefix   : hash {prefix_hash()} · {manifest.get('prefix_tokens', 0):,} "
          f"token tĩnh, {pfx_note}")
    print(f"Manifest : {manifest['manifest']}")

    # Ghi ngày dữ liệu của đợt vào manifest. Bàn giao đọc lại khoá này để thống kê
    # đúng ngày, thay vì mặc định lấy ngày chạy lệnh: đợt chạy bù cho một ngày cũ
    # mà lấy ngày hiện tại thì bàn giao luôn báo độ phủ 0 dù hậu kiểm đã đạt.
    resolved_date = args.date or (datetime.now().strftime("%Y-%m-%d") if args.today else None)
    manifest_path = Path(manifest["manifest"])
    if resolved_date and manifest_path.exists():
        try:
            on_disk = json.loads(manifest_path.read_text(encoding="utf-8"))
            on_disk["date"] = resolved_date
            manifest_path.write_text(json.dumps(on_disk, ensure_ascii=False, indent=1),
                                     encoding="utf-8")
        except (OSError, ValueError) as exc:
            print(f"   ⚠️  Không ghi được ngày dữ liệu vào manifest: {exc}")

    concurrency = args.concurrency or len(manifest["batches"])
    program = conductor_program(manifest, concurrency=concurrency)
    prog_path = _task_dir() / f"wave_{args.wave}.conductor.ts"
    prog_path.write_text(program, encoding="utf-8")

    if getattr(args, "runner", "dsh") in ("agy", "openrouter"):
        runner_type = getattr(args, "runner", "dsh")
        print()
        print("-" * 84)
        print(f"RUNNER {runner_type.upper()} ĐÃ CHỌN — thực thi tự động:")
        print("-" * 84)
        if args.analyze:
            return cmd_analyze(args)
        model_hint = f" --model {args.model}" if getattr(args, "model", None) else ""
        print(f"  Để chạy phân tích các lô qua {runner_type}, gõ lệnh:")
        print(f"    python scripts/article_run.py --wave {args.wave} --runner {runner_type}{model_hint} --analyze")
        print()
        print("  Sau khi hoàn tất, nạp CSDL bằng lệnh:")
        print(f"    python scripts/article_run.py --wave {args.wave} --finish")
        print("=" * 84)
        return 0

    print()
    print("-" * 84)
    print("BƯỚC KẾ TIẾP — chạy trong phiên DSH, preset `news-scape-conductor`:")
    print("-" * 84)
    print(f"  Dán trọn nội dung tệp sau vào MỘT lệnh run_code:")
    print(f"    {prog_path}")
    print()
    print("  Sau khi chương trình chạy xong, quay lại đây:")
    print(f"    python scripts/article_run.py --wave {args.wave} --finish")
    print("=" * 84)
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    """Thực thi phân tích nhận thức cho các lô của đợt bằng runner agy hoặc openrouter.

    Args:
        args: Tham số dòng lệnh đã phân tích.

    Returns:
        Mã thoát 0 khi mọi lô đạt yêu cầu, 1 khi có lô thất bại, 2 khi thiếu manifest.
    """
    manifest_path = _task_dir() / f"wave_{args.wave}.json"
    if not manifest_path.exists():
        print(f"❌ Không tìm thấy manifest của đợt: {manifest_path}. Chạy chuẩn bị trước.")
        return 2

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    runner_type = getattr(args, "runner", "dsh")
    if runner_type in ("agy", "openrouter"):
        runner, title = _resolve_runner(runner_type, getattr(args, "model", None))
    else:
        print(f"❌ --analyze chỉ chạy với --runner agy hoặc openrouter, nhận '{runner_type}'. "
              "Runner dsh chạy qua chương trình điều phối wave_<mã>.conductor.ts.")
        return 2

    concurrency = args.concurrency or 2
    print("=" * 84)
    print(f" 🤖  BẮT ĐẦU PHÂN TÍCH {title} (WAVE {args.wave}) — CONCURRENCY {concurrency}")
    print("=" * 84)
    res = runner.run_wave(manifest, _out_dir(), concurrency=concurrency)
    print(f"Hoàn tất: {res['batches_ok']}/{res['batches_total']} lô đạt OK, "
          f"trích xuất {res['items_extracted']} bài, {res['total_tokens']:,} tokens.")
    for r in res.get("results", []):
        status_symbol = "✅" if r["ok"] else "⚠️"
        print(f"  {status_symbol} {r['batch_id']}: {r['status']} ({r['items']} bài) {r['error']}")
    print("=" * 84)
    return 0 if res["batches_ok"] == res["batches_total"] else 1


def cmd_finish(args: argparse.Namespace) -> int:
    """Hoàn tất đợt: bung bản ghi, nạp cơ sở dữ liệu, hậu kiểm, ghi sổ cái, sinh bàn giao.

    Dòng "HOÀN TẤT" chỉ được in khi mọi bước ghi dữ liệu thành công và hậu kiểm đạt
    ngưỡng. `--only` chạy lại đúng những bước đã hỏng thay vì cả chuỗi.

    Args:
        args: Tham số dòng lệnh đã phân tích.

    Returns:
        Mã thoát 0 khi hoàn tất, 1 khi một bước ghi hỏng hoặc độ phủ dưới ngưỡng,
        2 khi chưa có đầu ra nào để xử lý.
    """
    steps = parse_steps(args.only)
    rerun = f"python scripts/article_run.py --wave {args.wave} --finish --only"

    if "expand" in steps:
        have, missing = pending_batches(args.wave)
        if not have:
            print(f"Chưa có đầu ra nào cho đợt {args.wave}. "
                  f"Chạy chương trình điều phối trước, rồi quay lại lệnh này.")
            return 2
        if missing:
            print(f"⚠️  Còn {len(missing)} lô chưa có đầu ra: {', '.join(missing[:5])}"
                  f"{' …' if len(missing) > 5 else ''}")
            print("   Vẫn xử lý phần đã có; chạy lại lệnh này sau khi những lô kia xong.")

    # Neo quy kết chi phí vào đúng thời điểm đóng gói đợt. Lấy mốc rộng hơn sẽ gộp
    # nhầm những phiên DSH không liên quan đang mở song song và thổi phồng con số
    # token mỗi bài lên hàng trăm lần.
    manifest_path = _task_dir() / f"wave_{args.wave}.json"
    manifest = {}
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    started = manifest.get("created_epoch")
    if not started:
        started = time.time() - args.window_min * 60
        print(f"⚠️  Manifest không có mốc thời gian đóng gói; lùi lại "
              f"{args.window_min} phút. Con số quy kết có thể gộp nhầm phiên khác.")

    # Thử quyền ghi trước khi bung và nạp. Lỗi sandbox chỉ lộ ra dưới dạng
    # "attempt to write a readonly database" ở giữa bước nạp, nghe như lỗi thuộc tính
    # tệp và dẫn người sửa đi sai hướng.
    if "ingest" in steps:
        probe = probe_write()
        if not probe.ok:
            fail_banner(args.wave, [f"DB không ghi được: {probe.path} — {probe.reason}",
                                    probe.hint()],
                        f"{rerun} ingest,verify,ledger,handoff")
            return 1

    if "expand" in steps:
        expand_cmd = [PYTHON, str(SCRIPTS / "article_expand.py"), "--wave", args.wave]
        if getattr(args, "runner", "dsh") == "dsh":
            expand_cmd += ["--default-provider", "dsh", "--default-model", "deepseek-flash"]
        expand_rc = run(expand_cmd, check=False)
        if expand_rc != 0:
            # Lệnh chạy lại phải BỎ QUA bước vừa hỏng, không lặp lại nó. Bung bản ghi
            # đã ghi kết quả ra đĩa trước khi trả mã, và tỷ lệ hỏng là thuộc tính của
            # đầu ra mô hình nên chạy lại cho ra đúng con số ấy. In `--finish` trần ở
            # đây là một vòng lặp vô hạn theo cấu trúc: người vận hành chạy lại, gặp
            # đúng khung này, và không có lối ra nào ngoài tự đoán ra `--only`.
            why = ("Tỷ lệ hỏng vượt ngưỡng. Xem lại persona của worker rồi chạy lại "
                   "đúng các lô hỏng." if expand_rc == 1
                   else f"Bước bung bản ghi trả mã {expand_rc}.")
            fail_banner(args.wave, [why], f"{rerun} ingest,verify,ledger,handoff")
            return 1

    # Nạp dữ liệu là bước ghi, không phải bước phụ trợ: hỏng thì dừng đợt ngay. Trước
    # đây hai lệnh này chạy với check=False, nên đợt W365 in "HOÀN TẤT" và thoát 0
    # trong khi cơ sở dữ liệu không nhận được dòng nào.
    # Chỉ nạp tệp của đúng đợt này. Quét cả thư mục thì mỗi lần hoàn tất lại nạp lại
    # mọi tệp cũ, kể cả tệp của lane L1/Gold đã ngừng, và dòng `failed` của lệnh nạp
    # đầy những lỗi không thuộc đợt.
    if "ingest" in steps:
        failed = []
        for script, out_dir in (("l1_ingest.py", _l1_out_dir()), ("agent_ingest.py", _gold_out_dir())):
            files = sorted(glob.glob(str(out_dir / f"article_{args.wave}_*.output.json")))
            if not files:
                failed.append(f"không có tệp đầu ra nào của đợt trong {out_dir.name}/ "
                              f"— chạy bước expand trước")
                continue
            rc = run([PYTHON, str(SCRIPTS / script), *files], check=False)
            if rc != 0:
                failed.append(f"{script} trả mã {rc}: có bản ghi bị DoD loại hoặc tệp "
                              f"không đọc được, xem các dòng FAILED phía trên")
        if failed:
            fail_banner(args.wave, failed, f"{rerun} ingest,verify,ledger,handoff")
            return 1

    # Số `done/failed` của hai lệnh nạp là số cộng dồn trên cả thư mục, không phải
    # của đợt này. Chỉ đối chiếu theo đúng tập bài trong bảng ánh xạ của đợt mới trả
    # lời được câu "đợt này có vào cơ sở dữ liệu đủ không".
    verify_ok = True
    if "verify" in steps:
        with tracing.span("verify_wave", "gate", "article-expander",
                          span_id=_span_id("verify_wave")) as sp:
            rc_verify = verify_wave(args.wave, min_coverage=args.min_coverage)
            sp.set(rc=rc_verify, min_coverage=args.min_coverage, **LAST_VERIFY)
            if rc_verify != 0:
                sp.status = "fail"
        verify_ok = rc_verify == 0

    soft: list[str] = []
    if "ledger" in steps:
        items = manifest.get("articles", 0)
        ledger_cmd = [PYTHON, str(SCRIPTS / "token_ledger.py"), "append",
                      "--wave", args.wave, "--items", str(items),
                      "--since", str(started), "--workers-only"]
        if manifest.get("est_miss_total") is not None:
            ledger_cmd += ["--est-miss", str(manifest["est_miss_total"]),
                           "--est-out", str(manifest["est_out_total"])]
        runner = getattr(args, "runner", "dsh")
        if runner in ("agy", "openrouter"):
            ledger_cmd += ["--source", runner]
        elif manifest.get("runner") in ("agy", "openrouter"):
            ledger_cmd += ["--source", manifest["runner"]]
        if run(ledger_cmd, check=False) != 0:
            soft.append("sổ cái token không ghi được dòng mới")

    if "handoff" in steps:
        if run([PYTHON, str(SCRIPTS / "handoff.py"),
                "--wave", args.wave, "--prefix-hash", prefix_hash() or ""],
               check=False) != 0:
            soft.append("không sinh được tệp bàn giao")
        run([PYTHON, str(SCRIPTS / "ctx_probe.py")], check=False)

    if not verify_ok:
        fail_banner(args.wave, [f"Độ phủ của đợt dưới ngưỡng {args.min_coverage:.0%}. "
                                f"Xem danh sách bài thiếu ở bảng hậu kiểm phía trên."] + soft,
                    f"python scripts/article_run.py --wave {args.wave} --repair")
        return 1

    print("\n" + "=" * 84)
    print(f" ✅  ĐỢT {args.wave} HOÀN TẤT" + (f" — bước: {','.join(steps)}"
                                            if args.only else ""))
    for s in soft:
        print(f"   ⚠️  {s} (không chặn đợt)")
    print("=" * 84)
    print("Đọc tệp bàn giao mới nhất rồi ĐÓNG PHIÊN nếu áp suất ngữ cảnh ở mức vàng.")
    print("Mở phiên mới rẻ hơn mang theo ngữ cảnh đã phình: bộ nhớ đệm nằm ở phía nhà")
    print("cung cấp chứ không gắn với phiên.")
    print("=" * 84)
    return 0


def parse_steps(only: str | None) -> list[str]:
    """Chuyển tham số `--only` thành danh sách bước của nửa hoàn tất.

    Args:
        only: Chuỗi tên bước phân tách bằng dấu phẩy, hoặc None để chạy mọi bước.

    Returns:
        Danh sách bước theo đúng thứ tự chạy.

    Raises:
        SystemExit: Khi có tên bước không hợp lệ.
    """
    if not only:
        return list(FINISH_STEPS)
    wanted = {s.strip() for s in only.split(",") if s.strip()}
    unknown = wanted - set(FINISH_STEPS)
    if unknown:
        raise SystemExit(f"Bước không hợp lệ: {', '.join(sorted(unknown))}. "
                         f"Chọn trong: {', '.join(FINISH_STEPS)}")
    return [s for s in FINISH_STEPS if s in wanted]


def fail_banner(wave: str, reasons: list[str], next_cmd: str) -> None:
    """In khung báo đợt chưa hoàn tất kèm lý do và đúng một lệnh chạy lại.

    Args:
        wave: Mã đợt.
        reasons: Các dòng lý do; dòng rỗng bị bỏ qua.
        next_cmd: Lệnh cần chạy sau khi sửa nguyên nhân.
    """
    print("\n" + "=" * 84)
    print(f" ❌  ĐỢT {wave} CHƯA HOÀN TẤT")
    print("=" * 84)
    for r in reasons:
        if r:
            print(f"   {r}")
    print(f"\n   Sửa xong thì chạy: {next_cmd}")
    print("=" * 84)


def wave_article_ids(wave: str, *, task_dir: Path | None = None) -> list[str]:
    """Thu tập định danh bài của một đợt từ các bảng ánh xạ trên đĩa.

    Bảng ánh xạ của lô vá trỏ về đúng những bài của lô gốc, nên lấy hợp của mọi bảng
    không làm phình số bài.

    Args:
        wave: Mã đợt.
        task_dir: Thư mục chứa packet của đợt (mặc định dùng `_task_dir()`).

    Returns:
        Danh sách định danh bài đã khử trùng lặp, theo thứ tự ổn định.
    """
    resolved_task_dir = Path(task_dir) if task_dir is not None else _task_dir()
    ids: dict[str, None] = {}
    for p in sorted(glob.glob(str(resolved_task_dir / f"article_{wave}_*.map.json"))):
        mapping = json.loads(Path(p).read_text(encoding="utf-8"))
        for aid in (mapping.get("index") or {}).values():
            ids[str(aid)] = None
    return list(ids)


def coverage_of(conn, article_ids: list[str]) -> dict[str, set[str]]:
    """Đếm bài của đợt đã có bản ghi đạt và trượt nghiệm thu trong cơ sở dữ liệu.

    Args:
        conn: Kết nối SQLite chỉ đọc.
        article_ids: Định danh bài của đợt.

    Returns:
        Từ điển các tập `l1_ok`, `l1_fail`, `gold_ok`, `gold_fail`.
    """
    out = {k: set() for k in ("l1_ok", "l1_fail", "gold_ok", "gold_fail")}
    for i in range(0, len(article_ids), 500):
        chunk = article_ids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        for table, key in (("l1_outputs", "l1"), ("agent_outputs", "gold")):
            rows = conn.execute(
                f"SELECT article_id, max(dod_pass) FROM {table} "
                f"WHERE article_id IN ({marks}) GROUP BY article_id", chunk)
            for aid, passed in rows:
                out[f"{key}_ok" if passed else f"{key}_fail"].add(aid)
    return out


def verify_wave(wave: str, *, min_coverage: float) -> int:
    """Đối chiếu tập bài của đợt với những gì thật sự nằm trong cơ sở dữ liệu.

    Args:
        wave: Mã đợt.
        min_coverage: Tỷ lệ bài tối thiểu phải có bản ghi đạt ở mỗi lớp.

    Returns:
        Mã thoát 0 khi cả hai lớp đạt ngưỡng, 1 khi thiếu, 2 khi không có bảng ánh xạ.
    """
    import sqlite3

    ids = wave_article_ids(wave)
    print(f"\n▶ hậu kiểm đợt {wave}")
    if not ids:
        print(f"   ⚠️  Không có bảng ánh xạ nào của đợt {wave}; không có gì để đối chiếu.")
        return 2
    db = resolve_db_path()
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        cov = coverage_of(conn, ids)
    finally:
        conn.close()

    n = len(ids)
    rc = 0
    LAST_VERIFY.clear()
    LAST_VERIFY["articles"] = n
    print(f"   {'lớp':22} {'đạt':>6} {'trượt':>6} {'chưa có':>8} {'độ phủ':>8}")
    for key, label in (("l1", "nhận diện thực thể"), ("gold", "phân tích nội dung")):
        ok, bad = cov[f"{key}_ok"], cov[f"{key}_fail"]
        absent = n - len(ok) - len(bad)
        ratio = len(ok) / n
        LAST_VERIFY.update({f"{key}_ok": len(ok), f"{key}_fail": len(bad),
                            f"{key}_absent": absent, f"{key}_coverage": round(ratio, 4)})
        flag = "✅" if ratio >= min_coverage else "❌"
        if ratio < min_coverage:
            rc = 1
        print(f"   {label:22} {len(ok):>6} {len(bad):>6} {absent:>8} {ratio:>7.1%} {flag}")
        lacking = [a for a in ids if a not in ok][:5]
        if lacking:
            print(f"      thiếu, ví dụ: {', '.join(a[:12] for a in lacking)}")
    print(f"   tổng bài của đợt: {n} · ngưỡng {min_coverage:.0%}")
    return rc


def cmd_where(_args: argparse.Namespace) -> int:
    """In hợp đồng đường dẫn và quyền ghi của đường xử lý bài đăng, 0 token.

    Mọi câu hỏi "tệp ở đâu, chạy từ thư mục nào, DB có ghi được không" đều có câu trả
    lời ở đây. Phía điều phối không cần đọc mã nguồn hay liệt kê thư mục.

    Args:
        _args: Tham số dòng lệnh đã phân tích, không dùng.

    Returns:
        Mã thoát 0 khi DB ghi được, 1 khi không.
    """
    dp = get_data_paths()
    probe = probe_write()
    print("=" * 84)
    print(" 📍  HỢP ĐỒNG ĐƯỜNG DẪN — ARTICLE LANE")
    print("=" * 84)
    print(f"python        : {PYTHON}")
    print(f"cwd chuẩn     : {PROJECT_ROOT}")
    print("                mọi lệnh `scripts/...` chạy từ đây, không chạy từ gốc kho")
    print(f"DB            : {probe.path}")
    print(f"DB ghi        : {'✅ ' if probe.ok else '❌ '}{probe.reason}")
    if not probe.ok:
        print(f"                {probe.hint()}")
    print(f"packet đợt    : {_task_dir()}")
    print(f"đầu ra mô hình: {_out_dir()}")
    print(f"bàn giao      : {dp.state / 'HANDOFF-latest.md'}")
    print(f"giao hàng     : {dp.users_output}")
    print("preset DSH    : news-scape-conductor, quyền workspace-write")
    print("=" * 84)
    return 0 if probe.ok else 1


def main(argv=None) -> int:
    """Chạy giao diện dòng lệnh điều phối một đợt.

    Args:
        argv: Danh sách tham số dòng lệnh. Mặc định lấy từ `sys.argv`.

    Returns:
        Mã thoát của nửa đợt được chọn.
    """
    ap = argparse.ArgumentParser(description="Chạy trọn một đợt xử lý bài đăng")
    ap.add_argument("--wave", default=datetime.now().strftime("%Y%m%dT%H%M"),
                    help="Mã đợt")
    ap.add_argument("--batch", type=int, default=0,
                    help="Số bài mỗi lô; 0 = tự chọn theo số bài để gọn trong một sóng")
    ap.add_argument("--limit", type=int, default=100,
                    help="Tổng số bài của đợt — đây là đơn vị bạn quản lý")
    ap.add_argument("--concurrency", type=int, default=0,
                    help="Số lô chạy song song; 0 nghĩa là chạy hết cùng lúc. "
                         "Lượt hâm bộ nhớ đệm nằm riêng ở đầu chương trình nên "
                         "không lô nào phải chờ lô khác nữa")
    ap.add_argument("--date", help="Chỉ lấy bài xuất bản ngày YYYY-MM-DD")
    ap.add_argument("--today", action="store_true", help="Chỉ lấy bài hôm nay")
    ap.add_argument("--finish", action="store_true",
                    help="Chạy nửa hoàn tất thay vì nửa chuẩn bị")
    ap.add_argument("--repair", action="store_true",
                    help="Đóng gói lại đúng những bài lô đã gửi mà chưa nhận được "
                         "bản ghi, rồi sinh chương trình chạy bù")
    ap.add_argument("--resume", action="store_true",
                    help="Tự chọn nửa phù hợp dựa trên trạng thái đợt")
    ap.add_argument("--window-min", type=int, default=60,
                    help="Khoảng thời gian lùi lại khi gộp số đo token")
    ap.add_argument("--check-prefix", action="store_true",
                    help="Chỉ kiểm prefix rồi thoát")
    ap.add_argument("--where", action="store_true",
                    help="In hợp đồng đường dẫn, cwd chuẩn và quyền ghi DB rồi thoát")
    ap.add_argument("--only",
                    help="Chỉ chạy các bước hoàn tất đã nêu, phân tách bằng dấu phẩy: "
                         + ",".join(FINISH_STEPS))
    ap.add_argument("--min-coverage", type=float, default=MIN_COVERAGE,
                    help="Tỷ lệ bài tối thiểu của đợt phải vào DB ở mỗi lớp")
    ap.add_argument("--runner", choices=["dsh", "agy", "openrouter"], default="dsh",
                    help="Runner nhận thức: 'dsh' (DeepSeek Flash), 'agy' (Gemini 4 Hydrogen Low), hoặc 'openrouter' (stealth/space-bunny-alpha)")
    ap.add_argument("--model", default=None,
                    help="Ghi đè mã mô hình cho runner (ưu tiên hơn MONOCLE_AGY_MODEL và ops.yaml)")
    ap.add_argument("--exclude-file",
                    help="Tệp định danh bài không được đóng gói (ops_daemon giữ chỗ)")
    ap.add_argument("--analyze", action="store_true",
                    help="Chạy phân tích trực tiếp cho các lô của wave (dùng cho --runner agy)")
    ap.add_argument("--mode", choices=["backlog", "bench", "adhoc"],
                    help="Chế độ chạy tay: backlog (dọn bài tồn, nạp DB), bench (thử agent, "
                         "không nạp DB, đầu ra ở data/agent_bench/<đợt>), adhoc. Daemon phát "
                         "lệnh thì bỏ qua")
    ap.add_argument("--force", action="store_true",
                    help="Bỏ qua kiểm va chạm với đợt daemon đang chạy và khoá provider")
    args = ap.parse_args(argv)

    if args.where:
        return cmd_where(args)

    if args.check_prefix:
        return 0 if check_prefix() else 1

    if args.only and not args.finish:
        ap.error("--only chỉ dùng cùng --finish")

    from src.ops import manual

    manifest_exists = (_task_dir() / f"wave_{args.wave}.json").exists()
    phase = ("finish" if args.finish else "repair" if args.repair else
             "analyze" if args.analyze and manifest_exists else "prepare")
    gate = manual.begin(args.wave, args.mode, phase, args.runner, force=args.force,
                        target_date=args.date)
    if gate.refusal:
        print(f"❌ {gate.refusal}")
        return 3
    if gate.store is not None and gate.mode == "bench":
        global OUT_DIR
        OUT_DIR = gate.bench_dir
        OUT_DIR.mkdir(parents=True, exist_ok=True)
    if gate.store is not None and phase == "prepare" and not args.exclude_file:
        held = gate.exclude_ids()
        if held:
            excl = _task_dir() / f"exclude_{args.wave}.txt"
            excl.parent.mkdir(parents=True, exist_ok=True)
            excl.write_text("\n".join(sorted(held)), encoding="utf-8")
            args.exclude_file = str(excl)
    rc = 1
    try:
        rc = _dispatch(args)
        return rc
    finally:
        ids = None
        if phase == "prepare":
            ids = lambda: sorted(wave_article_ids(args.wave))  # noqa: E731
        elif phase == "repair":
            ids = lambda: sorted(set(wave_article_ids(args.wave)) - wave_received_ids(args.wave))  # noqa: E731
        gate.finish(rc, ids)


def _dispatch(args: argparse.Namespace) -> int:
    """Chạy đúng nửa của đợt theo cờ dòng lệnh.

    Args:
        args: Tham số dòng lệnh đã phân tích.

    Returns:
        Mã thoát của nửa đã chạy.
    """
    if args.analyze and not args.finish and not args.repair and not args.resume:
        manifest_path = _task_dir() / f"wave_{args.wave}.json"
        if not manifest_path.exists():
            return cmd_prepare(args)
        return cmd_analyze(args)

    if args.repair:
        return cmd_repair(args)

    if args.resume:
        have, missing = pending_batches(args.wave)
        if have and not missing:
            return cmd_finish(args)
        if have and missing:
            print(f"Đợt {args.wave} còn dở: {len(have)} lô xong, {len(missing)} lô chưa.")
            print("Chạy lại chương trình điều phối cho các lô còn thiếu, hoặc dùng "
                  "--finish để xử lý phần đã có.")
            return 2
        return cmd_prepare(args)

    return cmd_finish(args) if args.finish else cmd_prepare(args)


if __name__ == "__main__":
    raise SystemExit(main())
