"""Settings read from the environment. See backend/.env.example."""
import os
import secrets


def _list(name, default=''):
    return [v.strip() for v in os.environ.get(name, default).split(',') if v.strip()]


# Supabase: Project Settings > Database > Connection string (URI). Use the session pooler
# (port 5432) or the direct connection. postgres:// and postgresql:// are both accepted.
DATABASE_URL = os.environ.get('DATABASE_URL', 'postgresql://postgres@localhost:5432/luggage')

SECRET_KEY = os.environ.get('SECRET_KEY') or ''
if not SECRET_KEY:
    if os.environ.get('ENV', 'dev') == 'production':
        raise RuntimeError('SECRET_KEY must be set in production.')
    SECRET_KEY = secrets.token_hex(32)  # dev only: sign-ins end when the server restarts
ALGORITHM = 'HS256'
TOKEN_HOURS = int(os.environ.get('TOKEN_HOURS', '12'))

# Wrong passwords allowed per email before sign-in pauses, and for how long
LOGIN_TRIES = 10
LOGIN_WINDOW_MIN = 15

# Shared secret the DMS sends in X-Luggage-Key
DMS_KEY = os.environ.get('DMS_KEY', '')
CORS_ORIGINS = _list('CORS_ORIGINS', 'http://localhost:5173')

# First admin, created on start-up when there are no users yet
ADMIN_EMAIL = os.environ.get('ADMIN_EMAIL', '')
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', '')
ADMIN_NAME = os.environ.get('ADMIN_NAME', 'Admin')

PLANTS = ['B15', 'Cosmus']
HOME = 'B15'             # finished goods are barcoded, stored and dispatched here
JOB_WORKERS = {'Cosmus'}  # outside makers: their packs must come back to HOME before release
ROLES = ['admin', 'planning', 'warehouse', 'production', 'sales', 'viewer']
MAX_UPLOAD_MB = int(os.environ.get('MAX_UPLOAD_MB', '15'))


def async_url(url):
    for p in ('postgres://', 'postgresql://'):
        if url.startswith(p):
            return 'postgresql+asyncpg://' + url[len(p):]
    return url
