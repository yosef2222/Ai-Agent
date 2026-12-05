import json
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Config:
    root: Path
    state: Path
    demo: bool = False
    model: str = "assistant"
    gateway_url: str = "http://127.0.0.1:4000/v1"
    gateway_key: str = ""
    budget: float = 2.0
    input_price: float = 1.0
    output_price: float = 4.0
    context_tokens: int = 48000
    output_tokens: int = 2048
    max_steps: int = 12
    sandbox_image: str = "personal-agent-sandbox:local"
    timezone: str = "Asia/Tomsk"
    api_token: str = ""
    otlp: str = ""

    @classmethod
    def load(cls, demo=False):
        # Never overwrite environment supplied by the deployment.
        if Path(".env").exists():
            for line in Path(".env").read_text().splitlines():
                if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        return cls(
            root=Path(os.getenv("AGENT_WORKSPACE", "workspace")).resolve(),
            state=Path(os.getenv("AGENT_STATE", "state")).resolve(), demo=demo,
            model=os.getenv("LLM_MODEL", "assistant"),
            gateway_url=os.getenv("LLM_GATEWAY_URL", "http://127.0.0.1:4000/v1"),
            gateway_key=os.getenv("LLM_GATEWAY_KEY", ""),
            budget=float(os.getenv("LLM_BUDGET_USD", "2")),
            input_price=float(os.getenv("LLM_INPUT_USD_PER_MILLION", "1")),
            output_price=float(os.getenv("LLM_OUTPUT_USD_PER_MILLION", "4")),
            context_tokens=int(os.getenv("LLM_CONTEXT_TOKENS", "48000")),
            output_tokens=int(os.getenv("LLM_OUTPUT_TOKENS", "2048")),
            sandbox_image=os.getenv("SANDBOX_IMAGE", "personal-agent-sandbox:local"),
            timezone=os.getenv("AGENT_TIMEZONE", "Asia/Tomsk"),
            api_token=os.getenv("AGENT_API_TOKEN", ""),
            otlp=os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", ""),
        )

    def mcp_servers(self):
        path = self.state / "mcp.json"
        return json.loads(path.read_text()) if path.exists() else {}
