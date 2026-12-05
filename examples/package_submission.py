"""Build a submission archive from an explicit allowlist; never include .env/state."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED


def main():
    base = Path(__file__).resolve().parents[1]
    names = ['README.md', 'pyproject.toml', '.env.example', '.gitignore', '.dockerignore',
        'Dockerfile.sandbox', 'compose.yaml', 'litellm.yaml', 'litellm.deepseek.yaml']
    files = [base/name for name in names if (base/name).is_file()]
    for folder in ('assistant', 'tests', 'examples', 'workspace', 'docs', 'infra'):
        for path in (base/folder).rglob('*'):
            if path.is_file() and not path.is_symlink() and '__pycache__' not in path.parts and path.name != '.env':
                files.append(path)
    target = base/'personal-agent-lab.zip'
    with ZipFile(target, 'w', ZIP_DEFLATED) as archive:
        for path in sorted(files):
            archive.write(path, 'personal-agent-lab/' + str(path.relative_to(base)))
    with ZipFile(target) as archive:
        assert archive.testzip() is None
        assert not any('/state/' in p or '/state-live/' in p or p.endswith('/.env') for p in archive.namelist())
    print('Submission archive created; secrets and runtime state excluded.')


if __name__ == '__main__':
    main()
