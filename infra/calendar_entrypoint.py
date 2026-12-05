"""Start a real personal CalDAV service with a separately generated local password."""
import os
import subprocess
from pathlib import Path
import bcrypt

password = os.environ['CALDAV_PASSWORD']
user = os.environ.get('CALDAV_USERNAME', 'owner')
if not password or any(c in user for c in ':\r\n'):
    raise SystemExit('Calendar credentials are not configured')
users = Path('/tmp/calendar-users')
users.write_text(user + ':' + bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode() + '\n')
users.chmod(0o600)
config = Path('/tmp/calendar-config')
config.write_text('''[server]
hosts = 0.0.0.0:5232
[auth]
type = htpasswd
htpasswd_filename = /tmp/calendar-users
htpasswd_encryption = bcrypt
[rights]
type = owner_only
[storage]
filesystem_folder = /data
[logging]
level = warning
''')
raise SystemExit(subprocess.call(['radicale', '--config', str(config)]))
