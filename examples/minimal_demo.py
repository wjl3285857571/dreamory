"""dreaming 最小示例：空临时目录起步，存一轮原文 → 递送一次 → 检索一次。"""
import tempfile
from pathlib import Path

from core.config import default_config
from core.delivery import SynthesisDelivery
from core.journal import Journal
from core.search import RawSearch
from core.storage import RawStorage

home = Path(tempfile.mkdtemp(prefix="dreaming-demo-"))   # 空数据目录
dreams = home / "dreams"
dreams.mkdir(parents=True, exist_ok=True)
(dreams / "SYNTHESIS.md").write_text("## 综合稿\n### 要点\n下一轮要看的递送正文。", encoding="utf-8")

RawStorage(home).record_turn("demo-session", "你好，记一轮原文", "收到，已存档。")  # 存原文

Journal(home).append("other-session", "fact", "把登录问题解决了")  # 记事

config = default_config(home)
synth = SynthesisDelivery(home).prefetch("", session_id="demo-session", config=config)  # 取递送
notes = Journal(home).deliver("demo-session", config)
print("== 递送 ==")
print("\n\n".join(p for p in (synth, notes) if p) or "(本会话无新增递送)")

result = RawSearch(home).search("登录")  # 检索
print("== 检索 ==")
print(result["results"][0]["snippet"] if result["results"] else result["note"])
