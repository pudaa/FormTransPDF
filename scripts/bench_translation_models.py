"""
Phase 0 盲测：Hy-MT3-1.8B vs translategemma:4b。

关键背景（2026-11-30 实测）
--------------------------
Hy-MT3 经 Ollama 调用会输出乱码 `onse }}` —— Ollama 从 HF 导入 GGUF 时
把 Jinja 模板推导坏了（`.Prompt` 分支为空）。Ollama 的 /api/chat 与
/api/generate 都不可用。因此 Hy-MT3 改走 llama-server（官方 --jinja 路径），
TranslateGemma 仍走 Ollama（它的模板正常）。

这个组合正好也是**生产形态的预演**：llama-server 提供 OpenAI 兼容接口，
与项目现有两条翻译链路（text.py / engine.py）的协议一致。

用法::

    # 1) 启动 llama-server（用下载的官方二进制）
    llama-server.exe -m <Hy-MT3-1.8B-Q4_K_M.gguf> --port 18080 --jinja \
        -ngl -1 -c 8192 -b 512
    # 2) 跑盲测
    python scripts/bench_translation_models.py

可通过环境变量覆盖端点：
    FORMTRANS_LLAMA_URL  默认 http://127.0.0.1:18080/v1

输出：控制台对照表 + output/bench_translation_models.md。
脚本只做请求与排版，不做判断——好坏由人看。
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

LLAMA_URL = os.environ.get("FORMTRANS_LLAMA_URL", "http://127.0.0.1:18080/v1")
OLLAMA_URL = "http://localhost:11434/api/chat"

# 论文样张：覆盖术语、引用标记、公式变量、换行、标题
# 人工构造的学术句式（非任何真实论文原文）
SAMPLES = [
    {
        "name": "摘要·术语一致",
        "text": (
            "We propose a novel column-aware layout analysis method for academic "
            "PDF translation. Unlike conventional approaches (Smith et al., 2020; "
            "Zhang & Li, 2023), our method preserves the two-column structure "
            "by detecting reading order at the block level."
        ),
    },
    {
        "name": "正文·公式变量",
        "text": (
            "The translation quality score Q is computed as Q = α·B + β·R, where "
            "B denotes BLEU and R denotes the rubric score. As shown in Fig. 3, "
            "Q increases monotonically with the number of parallel constraints [12]."
        ),
    },
    {
        "name": "正文·引用与专名",
        "text": (
            "Wang R, Liang L, Matsumoto M, et al. Reactive oxygen species and NRF2 "
            "signaling in cancer: friends or foes? Biomolecules 13: 353, 2023. "
            "This study was supported by the NSFC under grant No. 62176121."
        ),
    },
    {
        "name": "章节标题·简洁",
        "text": "3.2 Column-Aware Rendering for Multi-Column Academic PDFs",
    },
    {
        "name": "多行·格式保留",
        "text": (
            "Input segments:\n"
            "1. Title: Data Backup and Encryption\n"
            "2. Objective: Understand symmetric encryption\n"
            "3. Assessment: Complete the worksheet in class"
        ),
    },
]

# 注意：Hy-MT3 官方明确"模型没有默认 system_prompt"，指令全放 user
HMT3_PROMPT = (
    "将以下文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}"
)
TG_SYSTEM_PROMPT = (
    "你是一位专业的学术论文翻译助手。请将输入内容从英语翻译成中文。"
    "要求：译文准确流畅、符合学术表达习惯；"
    "公式、变量、数字、单位、引用标记（如 [12]、(Smith et al., 2020)、Fig. 3）保持原样不译；"
    "专业术语按学界通用译法；不要添加任何解释、前后缀、编号或代码块。"
)

# Hy-MT3 官方推荐参数（1.8B / 7B）
HMT3_OPTIONS = {
    "temperature": 0.7, "top_p": 0.6, "top_k": 20, "repeat_penalty": 1.05,
    "max_tokens": 4096,
}


def post_json(url: str, payload: dict, timeout: int = 180) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class LlamaServerBackend:
    """llama-server 的 OpenAI 兼容 /v1/chat/completions（生产形态）。"""

    label = "Hy-MT3-1.8B (llama-server)"

    def translate(self, text: str) -> tuple[str, float]:
        payload = {
            "model": "local-model",  # llama-server 要求 model 字段
            "messages": [{"role": "user", "content": HMT3_PROMPT.format(text=text)}],
            **HMT3_OPTIONS,
        }
        t0 = time.monotonic()
        data = post_json(f"{LLAMA_URL.rstrip('/')}/chat/completions", payload)
        elapsed = time.monotonic() - t0
        content = data["choices"][0]["message"]["content"]
        return str(content).strip(), elapsed


class OllamaBackend:
    """Ollama /api/chat（TranslateGemma 模板正常）。"""

    label = "TranslateGemma-4B (Ollama)"

    def __init__(self, model: str):
        self._model = model

    def translate(self, text: str) -> tuple[str, float]:
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": TG_SYSTEM_PROMPT},
                {"role": "user", "content": text},
            ],
            "stream": False,
            "options": {"temperature": 0.2},
        }
        t0 = time.monotonic()
        data = post_json(OLLAMA_URL, payload)
        elapsed = time.monotonic() - t0
        content = data.get("message", {}).get("content", "")
        return str(content).strip(), elapsed


def main() -> None:
    backends: list = []
    try:
        LlamaServerBackend().translate("Hello")
        backends.append(LlamaServerBackend())
        print("[OK] llama-server 可达：", LLAMA_URL)
    except Exception as e:  # noqa: BLE001
        print(f"[跳过] llama-server 不可用（{LLAMA_URL}）：{e}")
    try:
        with urllib.request.urlopen("http://localhost:11434/api/tags", timeout=5) as r:
            tags = json.loads(r.read().decode("utf-8"))
        installed = {m.get("name", "") for m in tags.get("models", [])}
        if "translategemma:4b" in installed:
            backends.append(OllamaBackend("translategemma:4b"))
            print("[OK] Ollama 可达：translategemma:4b")
        else:
            print("[跳过] Ollama 里没有 translategemma:4b")
    except Exception as e:  # noqa: BLE001
        print(f"[跳过] Ollama 不可用：{e}")

    if len(backends) < 2:
        print("至少需要两个后端才能对比，当前：", [b.label for b in backends])
        return

    results = []
    for sample in SAMPLES:
        print(f"\n{'=' * 70}\n样张：{sample['name']}\n原文：{sample['text']}")
        results.append(f"## {sample['name']}\n\n原文：\n\n```\n{sample['text']}\n```\n")
        for backend in backends:
            try:
                out, sec = backend.translate(sample["text"])
            except Exception as e:  # noqa: BLE001
                out, sec = f"[请求失败] {e}", 0.0
            print(f"\n[{backend.label}] ({sec:.1f}s)\n{out}")
            results.append(f"\n### {backend.label} ({sec:.1f}s)\n\n{out}\n")

    report = ROOT / "output" / "bench_translation_models.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# 翻译模型盲测对照\n\n"
        "Hy-MT3 走 llama-server（官方 --jinja 路径，OpenAI 兼容接口）；"
        "TranslateGemma 走 Ollama /api/chat。"
        "Hy-MT3 经 Ollama 调用会输出乱码，已确认是 Ollama 模板推导 bug。\n\n"
    )
    report.write_text(header + "\n".join(results), encoding="utf-8")
    print(f"\n报告已写入：{report}")


if __name__ == "__main__":
    main()
