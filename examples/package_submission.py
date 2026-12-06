"""Build a submission archive from an explicit allowlist; never include .env/state."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from assistant.security import secret_path


def submission_files(base):
    names = ['README.md', 'pyproject.toml', '.env.example', '.gitignore', '.dockerignore',
        'Dockerfile.sandbox', 'compose.yaml', 'litellm.yaml', 'litellm.deepseek.yaml']
    def ordinary(path):
        return path.is_file() and not path.is_symlink() and path.stat().st_nlink==1
    files = [base/name for name in names if ordinary(base/name)]
    for folder in ('assistant','tests','examples','workspace','docs','infra'):
        for path in (base/folder).rglob('*'):
            if ordinary(path) and not secret_path(path.relative_to(base)):files.append(path)
    return files


def main():
    base=Path(__file__).resolve().parents[1]
    files=submission_files(base)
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
