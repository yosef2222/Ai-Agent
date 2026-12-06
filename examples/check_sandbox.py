"""Real Docker integration checks; requires a built sandbox image."""
import json
import shutil
import tempfile
from pathlib import Path
from assistant.config import Config
from assistant.mcp import MCPClient
from assistant.sandbox import Sandbox


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        config = Config(root=root, state=root/'unused', demo=True)
        sandbox = Sandbox(config)
        linux = sandbox.run("printf 'isolated' > result.txt; python3 --version")
        assert linux['exit_code'] == 0, linux
        assert (root/'result.txt').read_text() == 'isolated'
        powershell = sandbox.run('$PSVersionTable.PSVersion.ToString()', shell='pwsh')
        assert powershell['exit_code'] == 0 and powershell['output'].strip().startswith('7.'), powershell
        readonly = sandbox.run('echo forbidden > /etc/agent-test')
        assert readonly['exit_code'] != 0, readonly
        network = sandbox.run('python3 -c "import socket; socket.create_connection((\'1.1.1.1\',443),timeout=2)"')
        assert network['exit_code'] != 0, network
        try:
            sandbox.run('sleep 10', timeout=1)
        except TimeoutError:
            timeout = 'container terminated on timeout'
        else:
            raise AssertionError('Timeout did not fire')
        shutil.copyfile(Path(__file__).with_name('mcp_server.py'), root/'mcp_server.py')
        client = MCPClient(sandbox.mcp_command(['python3', '/workspace/mcp_server.py']), timeout=20)
        try:
            assert client.tools()[0]['name'] == 'echo'
            mcp = client.call('echo', {'text': 'MCP isolated'})
            assert mcp['content'][0]['text'] == 'MCP isolated'
        finally:
            client.close()
            sandbox.close()
        print(json.dumps({'linux': linux, 'powershell': powershell,
            'readonly_root_denied': True, 'network_denied': True, 'timeout': timeout,
            'mcp_in_docker': mcp, 'status': 'PASS'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
