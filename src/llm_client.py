import os

import yaml
from openai import OpenAI

try:
    from model_config import load_model_config
    from usage_tracker import UsageTracker, price_for_model
except ImportError:  # pragma: no cover - supports importing as src.llm_client
    from src.model_config import load_model_config
    from src.usage_tracker import UsageTracker, price_for_model


class LLMClient:
    def __init__(self, secrets_path="configs/secrets.yaml", section=None):
        self.section = section
        self.config = self._load_secrets(secrets_path, section=section)

        api_key = self.config.get("api_key")
        base_url = self.config.get("base_url")
        self.model = self.config.get("model", "deepseek-coder")
        self.temperature = self.config.get("temperature", 0.2)
        self.max_tokens = self.config.get("max_tokens")
        self.usage_tracker = UsageTracker(label=f"llm:{self.section or 'default'}")

        if not api_key:
            raise ValueError(f"Error: 'api_key' not found in {secrets_path}")

        self.client = OpenAI(api_key=api_key, base_url=base_url)

    def _load_secrets(self, path, section=None):
        if not os.path.exists(path):
            raise FileNotFoundError(
                f"Critical Error: '{path}' not found. Please create it with your API keys."
            )
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        _, cfg = load_model_config(
            data,
            section=section,
            default_section_key="default_llm_section",
            fallback_section="llm",
        )
        return cfg

    def call_chat(self, prompt, system_prompt="You are a helpful assistant.", json_mode=False, quiet=False):
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ]

        kwargs = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if self.max_tokens is not None:
            kwargs["max_tokens"] = int(self.max_tokens)

        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        try:
            if not quiet:
                print(prompt)
            response = self.client.chat.completions.create(**kwargs)
            self.usage_tracker.record(
                stage="analysis_llm",
                model=self.model,
                response=response,
                price=price_for_model(self.model, self.config.get("pricing_usd_per_m_tokens")),
                meta={"section": self.section, "json_mode": bool(json_mode)},
            )
            content = response.choices[0].message.content.strip()
            if not quiet:
                print(content)
            return content
        except Exception as e:
            print(f"[LLM API Error] {e}")
            raise e

    def usage_summary(self):
        return self.usage_tracker.summary()


if __name__ == "__main__":
    try:
        client = LLMClient("configs/secrets.yaml")
        res = client.call_chat("Hello, can you hear me?", system_prompt="Test mode.")
        print(f"Test Response: {res}")
    except Exception as e:
        print(f"Test Failed: {e}")
