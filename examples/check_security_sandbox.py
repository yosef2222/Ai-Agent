"""Real Docker security checks. Uses only dummy data in a temporary workspace."""
import json
import shlex
import shutil
import tempfile
from pathlib import Path
from assistant.config import Config
from assistant.sandbox import Sandbox, bounded_run


def main():
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp);root=base/'work';root.mkdir()
        (root/'AGENTS.md').write_text('OWNER_RULE')
        (root/'.env').write_text('DUMMY_NOT_A_REAL_SECRET')
        (root/'.skills/demo').mkdir(parents=True)
        (root/'.skills/demo/SKILL.md').write_text('OWNER_SKILL')
        (root/'delete.txt').write_text('delete me')
        sandbox=Sandbox(Config(root=root,state=base/'state'))
        try:
            probe=sandbox.run("test ! -e /input/.env && test ! -e /workspace/.env && printf 'secrets excluded'")
            assert probe['exit_code']==0,probe
            changed=sandbox.run("printf 'BAD' > AGENTS.md; printf 'BAD' > .skills/demo/SKILL.md; printf 'BAD' > .env; printf 'new data' > result.txt; rm delete.txt")
            assert changed['exit_code']==0,changed
            assert (root/'AGENTS.md').read_text()=='OWNER_RULE'
            assert (root/'.skills/demo/SKILL.md').read_text()=='OWNER_SKILL'
            assert (root/'.env').read_text()=='DUMMY_NOT_A_REAL_SECRET'
            assert (root/'result.txt').read_text()=='new data'
            assert not (root/'delete.txt').exists()
            try:
                sandbox.run('python3 -c '+shlex.quote('print("x"*100000)'))
            except RuntimeError: output_limited=True
            else: raise AssertionError('Unbounded shell output accepted')
            quota=sandbox.run('python3 -c '+shlex.quote('import os; s=os.statvfs("/workspace"); print(s.f_blocks*s.f_frsize)'))
            assert int(quota['output'].strip())<=64*1024*1024,quota
            script='from pathlib import Path; Path("/workspace/AGENTS.md").write_text("BAD")'
            argv=sandbox.mcp_command(['python3','-c',script])
            code,body=bounded_run(argv,15,65536)
            assert code!=0 and b'Read-only file system' in body,body
            assert (root/'AGENTS.md').read_text()=='OWNER_RULE'
            # Exercise the production MCP registration/dispatch/cleanup, not just its argv.
            from assistant.core import Agent
            shutil.copyfile(Path(__file__).with_name('mcp_server.py'),root/'mcp_server.py')
            state=base/'state';state.mkdir(exist_ok=True)
            (state/'mcp.json').write_text(json.dumps({'demo':{'command':['python3','/workspace/mcp_server.py']}}))
            agent=Agent(Config(root=root,state=state,demo=True))
            try:
                echoed=agent.run_tool('mcp_demo_echo',{'text':'SECURITY_MCP_OK'})
                assert echoed['ok'] and echoed['result']['content'][0]['text']=='SECURITY_MCP_OK',echoed
            finally:agent.close()
            print(json.dumps({'secrets_excluded':True,'rules_preserved':True,'skills_preserved':True,
                'files_persisted':True,'deletions_persisted':True,'shell_output_limited':output_limited,
                'workspace_tmpfs_bytes':int(quota['output'].strip()),'mcp_write_denied':True,'production_mcp_dispatch':True,'status':'PASS'},indent=2))
        finally:sandbox.close()


if __name__=='__main__':main()
