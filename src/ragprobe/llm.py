"""Minimal client for any OpenAI-compatible chat endpoint (DeepSeek by default).

Configure with environment variables:
  RAGPROBE_LLM_API_KEY   (falls back to DEEPSEEK_API_KEY)
  RAGPROBE_LLM_BASE_URL  default https://api.deepseek.com
  RAGPROBE_LLM_MODEL     default deepseek-flash
"""
from __future__ import annotations

import json
import os
import threading
import time


def load_dotenv(path: str = '.env'):
    """Read KEY=VALUE lines from a .env file into os.environ (existing variables win)."""
    if not os.path.exists(path):
        return
    for line in open(path, encoding='utf-8-sig'):
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


class LLM:
    def __init__(self, base_url: str | None = None, api_key: str | None = None, model: str | None = None):
        from openai import OpenAI
        load_dotenv()
        key = api_key or os.environ.get('RAGPROBE_LLM_API_KEY') or os.environ.get('DEEPSEEK_API_KEY')
        if not key:
            raise RuntimeError('No API key: set RAGPROBE_LLM_API_KEY or DEEPSEEK_API_KEY, '
                               'as an environment variable or in a .env file in the current folder.')
        self.base_url = base_url or os.environ.get('RAGPROBE_LLM_BASE_URL', 'https://api.deepseek.com')
        self.model = model or os.environ.get('RAGPROBE_LLM_MODEL', 'deepseek-flash')
        self.client = OpenAI(api_key=key, base_url=self.base_url, timeout=120)
        self.usage = {'calls': 0, 'prompt_tokens': 0, 'completion_tokens': 0}
        self._lock = threading.Lock()

    def json(self, system: str, user: str, temperature: float = 0.3, retries: int = 3) -> dict:
        """One chat call that must return a JSON object."""
        last = None
        for attempt in range(retries):
            try:
                r = self.client.chat.completions.create(
                    model=self.model, temperature=temperature,
                    response_format={'type': 'json_object'},
                    messages=[{'role': 'system', 'content': system}, {'role': 'user', 'content': user}])
                with self._lock:
                    self.usage['calls'] += 1
                    if r.usage:
                        self.usage['prompt_tokens'] += r.usage.prompt_tokens
                        self.usage['completion_tokens'] += r.usage.completion_tokens
                return json.loads(r.choices[0].message.content)
            except json.JSONDecodeError as e:
                last = e
            except Exception as e:  # network / rate limit: back off and retry
                last = e
                time.sleep(2 ** attempt)
        raise RuntimeError(f'LLM call failed after {retries} attempts: {last!r}')
