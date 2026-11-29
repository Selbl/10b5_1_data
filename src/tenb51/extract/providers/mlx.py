"""In-process mlx-lm on Apple Silicon, with Outlines for schema-constrained output.

Untested on real hardware from CI: needs ``pip install 'tenb51[mlx]'`` on a Mac.
Ollama is the default because it is easier to install and share.
"""

from __future__ import annotations

import json
from typing import Any

from tenb51.extract.providers.base import Completion, ModelInfo, Provider, ProviderError

# Hugging Face repo of an 8-bit MLX conversion; check the exact name on
# huggingface.co/mlx-community and override with --model.
DEFAULT_MODEL = "mlx-community/Qwen3.6-35B-A3B-8bit"


class MlxProvider(Provider):
    name = "mlx"
    default_model = DEFAULT_MODEL
    is_local = True

    def __init__(self, model: str | None = None, **options: Any) -> None:
        super().__init__(model, **options)
        self.max_tokens = int(options.get("max_tokens", 4096))
        self._model: Any = None
        self._tokenizer: Any = None

    def _load(self) -> None:
        if self._model is not None:
            return
        try:
            import mlx_lm
            import outlines
        except ImportError as exc:
            raise ProviderError("install the extra on a Mac: pip install 'tenb51[mlx]'") from exc
        model, tokenizer = mlx_lm.load(self.model)
        self._tokenizer = tokenizer
        self._model = outlines.from_mlxlm(model, tokenizer)

    def complete(self, system: str, user: str, schema: dict[str, Any]) -> Completion:
        self._load()
        from outlines.types import JsonSchema

        prompt = self._tokenizer.apply_chat_template(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            add_generation_prompt=True,
            tokenize=False,
        )
        text = self._model(prompt, output_type=JsonSchema(json.dumps(schema)), max_tokens=self.max_tokens)
        return Completion(text=text, stop_reason="stop")

    def info(self) -> ModelInfo:
        quant = self.options.get("quantization")
        if quant is None:
            for bits in ("8bit", "6bit", "4bit"):
                if bits in self.model.lower():
                    quant = bits
        return ModelInfo(self.name, self.model, quant, self.options.get("model_digest"))
