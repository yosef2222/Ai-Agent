import os
import subprocess
import tempfile
import uuid
from pathlib import Path


class Sandbox:
    def __init__(self, config):
        self.config = config

    def run(self, command, shell="sh", timeout=20):
        if shell not in {"sh", "pwsh"}:
            raise ValueError("shell: sh или pwsh")
        timeout = min(max(int(timeout), 1), 60)
        name = "agent-job-" + uuid.uuid4().hex[:12]
        # No Docker socket, host environment, credentials, network or host root mounted.
        argv = ["docker", "run", "--rm", "--name", name, "--network=none", "--read-only",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=64",
            "--memory=256m", "--cpus=1", "--user", f"{getattr(os, 'getuid', lambda: 1000)()}:{getattr(os, 'getgid', lambda: 1000)()}",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m", "--workdir", "/workspace",
            "--mount", f"type=bind,source={self.config.root},target=/workspace", self.config.sandbox_image]
        argv += ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command] if shell == "pwsh" else ["sh", "-c", command]
        # Files instead of PIPE avoid keeping unbounded shell output in memory.
        with tempfile.TemporaryFile() as output:
            try:
                result = subprocess.run(argv, stdout=output, stderr=subprocess.STDOUT, timeout=timeout)
                output.seek(0)
                return {"exit_code": result.returncode, "output": output.read(16000).decode(errors="replace")}
            except FileNotFoundError:
                raise RuntimeError("Установите Docker и соберите sandbox: docker build -f Dockerfile.sandbox -t personal-agent-sandbox:local .") from None
            except subprocess.TimeoutExpired:
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10)
                raise TimeoutError("Лимит времени sandbox истёк; контейнер остановлен") from None

    def mcp_command(self, command):
        # MCP servers are trusted, owner-configured integrations, also isolated.
        return ["docker", "run", "--rm", "-i", "--network=none", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--pids-limit=64", "--memory=256m", "--cpus=1",
            "--user", f"{getattr(os, 'getuid', lambda: 1000)()}:{getattr(os, 'getgid', lambda: 1000)()}",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m", "--workdir", "/workspace",
            "--mount", f"type=bind,source={self.config.root},target=/workspace", self.config.sandbox_image, *command]
