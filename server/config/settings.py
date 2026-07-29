"""集中配置加载。"""
import os
import re
from pathlib import Path
import yaml

CONFIG_DIR = Path(__file__).resolve().parent
ROOT = CONFIG_DIR.parent.parent
DATA_DIR = ROOT / "data"
EXAMPLES_DIR = ROOT / "examples"
DB_PATH = DATA_DIR / "app.db"
SESSIONS_DIR = DATA_DIR / "sessions"   # 各会话中间产物落盘目录

_ENV_VALUE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")


def _expand_env_values(value):
    if isinstance(value, dict):
        return {key: _expand_env_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_expand_env_values(item) for item in value]
    if isinstance(value, str):
        match = _ENV_VALUE.match(value.strip())
        if match:
            name = match.group(1)
            if name not in os.environ:
                raise RuntimeError(f"LLM 配置引用的环境变量 {name} 未设置")
            return os.environ[name]
    return value


def load_llm_config() -> dict:
    path = CONFIG_DIR / "llm.yaml"
    if not path.is_file():
        # Backward compatibility for the original single-provider config.
        path = CONFIG_DIR / "llm_api.yaml"
    if not path.is_file():
        raise RuntimeError(
            "缺少 LLM 配置；请把 server/config/llm.example.yaml "
            "复制为 server/config/llm.yaml"
        )
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise RuntimeError(f"{path.name} 顶层必须是 YAML 对象")
    return _expand_env_values(config)


def load_asr_config() -> dict:
    path = CONFIG_DIR / "asr.yaml"
    if not path.is_file():
        raise RuntimeError(
            "缺少 ASR 配置；请把 server/config/asr.example.yaml "
            "复制为 server/config/asr.yaml"
        )
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise RuntimeError("asr.yaml 顶层必须是 YAML 对象")
    return config
